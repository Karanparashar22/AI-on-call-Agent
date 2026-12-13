"""The on-call agent, built as a LangGraph state machine.

    START
      │
      ▼
  ┌────────┐  code (not the LLM) runs the 4 standard first tools in parallel
  │ triage │
  └────────┘
      │
      ▼
  ┌─────────────┐  LLM wants tools &        ┌───────┐
  │ investigate │── steps < limit ─────────▶│ tools │  (runs MCP tools)
  │ (LLM + tools│◀──────────────────────────└───────┘
  └─────────────┘
      │ LLM is done, or step limit hit
      ▼
  ┌──────────┐  structured output: Diagnosis (+ optional RemediationPlan)
  │ diagnose │  then guardrails.validate_plan() checks the plan against reality
  └──────────┘
      │ has valid plan?            no ───────────────────────────┐
      ▼ yes                                                       │
  ┌──────────┐  interrupt(): graph PAUSES, state is checkpointed, │
  │ approval │  UI shows Approve/Reject, a 2nd HTTP request resumes│
  └──────────┘                                                    │
      │ approved?  no ───────────────────────────────────────────┤
      ▼ yes                                                       │
  ┌─────────┐   runs the fix in code (not the LLM), re-checks health
  │ execute │                                                     │
  └─────────┘                                                     │
      ▼                                                           │
  ┌────────┐ ◀────────────────────────────────────────────────────┘
  │ report │  structured IncidentReport (cheaper model), saved to DB
  └────────┘
      ▼
     END

Why a custom graph instead of a prebuilt ReAct agent? Because the dangerous part
(changing production) must NOT be a tool the LLM can call whenever it likes.
The graph makes "investigate -> propose -> human approves -> code executes" a
fixed, auditable sequence, while still letting the LLM freely decide HOW to investigate.
"""

import asyncio
import json
import time
from datetime import datetime, timedelta
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt

from app import ops_tools
from app.agent import guardrails, prompts
from app.agent.schemas import Diagnosis, IncidentReport, RemediationPlan, ReportNarrative
from app.db import session_scope, utcnow
from app.models import Alert, Incident


def _describe_plan(plan: dict) -> str:
    if plan["action"] == "rollback_deploy":
        return f"Roll back {plan['service']} to {plan['target_version']}"
    if plan["action"] == "scale_service":
        return f"Scale {plan['service']} to {plan['replicas']} replicas"
    return f"Restart {plan['service']}"


class AgentState(TypedDict, total=False):
    # `add_messages` is a *reducer*: when a node returns {"messages": [m]}, the new
    # message is APPENDED to the list instead of replacing it.
    messages: Annotated[list[AnyMessage], add_messages]
    alert: dict
    steps: int
    diagnosis: dict | None
    plan_rejected_reason: str | None
    decision: dict | None
    remediation_result: dict | None
    report: dict | None
    # Timestamps (ISO strings, so the checkpointer can store them) for the report
    # timeline and the approval expiry.
    started_at: str
    proposed_at: str | None
    decided_at: str | None
    executed_at: str | None


def content_to_text(content: Any) -> str:
    """LLM / MCP content can be a str or a list of blocks like {"type": "text", "text": ...}."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, str):
                out.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                out.append(block.get("text", ""))
        return "".join(out)
    return json.dumps(content, default=str)


def _hhmm(iso: str | None) -> str | None:
    return datetime.fromisoformat(iso).strftime("%H:%M") if iso else None


def build_graph(llm: BaseChatModel, fast_llm: BaseChatModel, tools: list[BaseTool],
                checkpointer: BaseCheckpointSaver, max_steps: int, tool_timeout: float,
                structured_method: str | None = None, approval_ttl: timedelta = timedelta(minutes=15)):
    tools_by_name = {t.name: t for t in tools}
    # How the schema is enforced differs per provider: "json_schema" uses the provider's
    # native constrained decoding; "function_calling" fakes it with a forced tool call.
    so_kwargs = {"method": structured_method} if structured_method else {}
    # with_retry: transient failures (rate limits, 5xx, malformed output) are retried
    # with exponential backoff before we give up and surface an error to the user.
    investigator = llm.bind_tools(tools).with_retry(stop_after_attempt=3)
    diagnoser = llm.with_structured_output(Diagnosis, **so_kwargs).with_retry(stop_after_attempt=3)
    reporter = fast_llm.with_structured_output(ReportNarrative, **so_kwargs).with_retry(stop_after_attempt=3)

    async def call_tool(call: dict) -> ToolMessage:
        """Run one tool call (MCP), stream it to the UI, wrap the output as untrusted data."""
        write = get_stream_writer()
        write({"type": "tool_call", "id": call["id"], "name": call["name"], "args": call["args"]})
        started = time.perf_counter()
        ok = True
        try:
            tool = tools_by_name.get(call["name"])
            if tool is None:
                raise ValueError(f"Unknown tool '{call['name']}'. Available: {', '.join(tools_by_name)}")
            raw = await asyncio.wait_for(tool.ainvoke(call["args"]), timeout=tool_timeout)
            text = content_to_text(raw)
        except asyncio.TimeoutError:
            ok, text = False, f"ERROR: tool timed out after {tool_timeout}s"
        except Exception as exc:  # graceful: the model sees the error and can adapt
            ok, text = False, f"ERROR: {type(exc).__name__}: {exc}"
        if text.startswith("Error") or text.startswith("ERROR"):
            ok = False
        write({"type": "tool_result", "id": call["id"], "name": call["name"], "ok": ok,
               "duration_ms": round((time.perf_counter() - started) * 1000), "output": text[:4000]})
        return ToolMessage(content=guardrails.wrap_untrusted(call["name"], text),
                           tool_call_id=call["id"], name=call["name"])

    # ------------------------------------------------------------------ nodes
    async def triage(state: AgentState) -> dict:
        """Deterministic first step: the facts EVERY investigation needs, fetched by code
        in parallel instead of by 3-4 sequential LLM turns (the model we use makes only
        one tool call per turn). Saves ~30-40 s and tokens, and guarantees a baseline."""
        write = get_stream_writer()
        write({"type": "step", "node": "triage"})
        service = state["alert"]["service"]
        wanted = [("list_services", {}), ("check_health", {"service": service}),
                  ("list_recent_deploys", {"hours": 24}), ("get_metrics", {"service": service, "minutes": 30})]
        calls = [{"name": n, "args": a, "id": f"triage_{i}", "type": "tool_call"}
                 for i, (n, a) in enumerate(wanted) if n in tools_by_name]
        if not calls:
            return {"started_at": utcnow().isoformat()}
        results = await asyncio.gather(*(call_tool(c) for c in calls))
        # Shown to the LLM as if it had requested these calls itself: an AIMessage with
        # tool_calls followed by one ToolMessage per call (the format every provider expects).
        request = AIMessage(content="Automatic triage: gathering baseline facts.", tool_calls=calls)
        return {"messages": [request, *results], "started_at": utcnow().isoformat()}

    async def investigate(state: AgentState) -> dict:
        write = get_stream_writer()  # sends custom events to whoever is streaming the graph
        step = state.get("steps", 0) + 1
        write({"type": "step", "node": "investigate", "step": step, "max_steps": max_steps})
        started = time.perf_counter()
        system = SystemMessage(prompts.INVESTIGATOR_SYSTEM.format(max_steps=max_steps))
        response: AIMessage = await investigator.ainvoke([system, *state["messages"]])
        write({"type": "llm_call", "node": "investigate", "latency_ms": round((time.perf_counter() - started) * 1000),
               "usage": response.usage_metadata or {}})
        return {"messages": [response], "steps": step}

    async def run_tools(state: AgentState) -> dict:
        last: AIMessage = state["messages"][-1]
        # Independent tool calls run concurrently.
        results = await asyncio.gather(*(call_tool(c) for c in last.tool_calls))
        return {"messages": list(results)}

    async def diagnose(state: AgentState) -> dict:
        write = get_stream_writer()
        write({"type": "step", "node": "diagnose"})
        messages = list(state["messages"])
        extra: list[AnyMessage] = []
        last = messages[-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            # Step limit hit while the model still wanted tools. Every tool call must
            # have a matching result or the LLM API rejects the conversation.
            write({"type": "step_limit_reached", "max_steps": max_steps})
            extra = [ToolMessage(content="Not executed: investigation step limit reached.",
                                 tool_call_id=c["id"], name=c["name"]) for c in last.tool_calls]
        started = time.perf_counter()
        diagnosis: Diagnosis = await diagnoser.ainvoke(
            [SystemMessage(prompts.INVESTIGATOR_SYSTEM.format(max_steps=max_steps)), *messages, *extra,
             HumanMessage(prompts.DIAGNOSE_INSTRUCTION)])
        write({"type": "llm_call", "node": "diagnose", "latency_ms": round((time.perf_counter() - started) * 1000)})

        rejected = None
        if diagnosis.remediation:
            rejected = guardrails.validate_plan(diagnosis.remediation)
            if rejected:
                write({"type": "plan_rejected", "reason": rejected, "plan": diagnosis.remediation.model_dump()})
                diagnosis.remediation = None
        write({"type": "diagnosis", "diagnosis": diagnosis.model_dump()})
        return {"messages": extra, "diagnosis": diagnosis.model_dump(), "plan_rejected_reason": rejected,
                "proposed_at": utcnow().isoformat()}

    def approval(state: AgentState) -> dict:
        # interrupt() stops the graph here and hands this payload to the caller.
        # The state is saved by the checkpointer under the thread_id. When the API
        # later calls graph.astream(Command(resume=...)), this node RE-RUNS from the
        # top and interrupt() returns the resume value instead of pausing.
        # => never put side effects BEFORE interrupt() in a node.
        expires = datetime.fromisoformat(state["proposed_at"]) + approval_ttl
        decision = interrupt({"plan": state["diagnosis"]["remediation"],
                              "summary": state["diagnosis"]["summary"],
                              "expires_at": expires.isoformat() + "Z"})
        return {"decision": decision, "decided_at": utcnow().isoformat()}

    async def execute(state: AgentState) -> dict:
        write = get_stream_writer()
        write({"type": "step", "node": "execute"})
        plan = RemediationPlan(**state["diagnosis"]["remediation"])
        # LAST GATE: the human approved a plan made from data that may now be stale
        # (minutes passed, someone reset the world, the fix already happened...).
        # Re-check everything against the current state right before acting.
        blocked = await asyncio.to_thread(guardrails.check_still_actionable, plan, state["alert"]["id"],
                                          datetime.fromisoformat(state["proposed_at"]), approval_ttl)
        if blocked:
            result, ok, executed = {"error": f"Not executed: {blocked}"}, False, False
        else:
            executed = True
            try:
                result = await asyncio.to_thread(ops_tools.execute_remediation, plan.action, plan.service,
                                                 plan.target_version, plan.replicas)
                ok = True
            except Exception as exc:
                result, ok = {"error": f"{type(exc).__name__}: {exc}"}, False
        # Verify: did the fix actually work? (A "successful" wrong fix leaves it broken.)
        try:
            health = await asyncio.to_thread(ops_tools.check_health, plan.service)
        except ValueError as exc:
            health = {"service": plan.service, "status": "unknown", "error": str(exc)}
        outcome = {"ok": ok, "executed": executed, "blocked_reason": blocked, "result": result,
                   "health_after": health}
        write({"type": "remediation_result", **outcome})
        return {"remediation_result": outcome, "executed_at": utcnow().isoformat()}

    async def report(state: AgentState) -> dict:
        write = get_stream_writer()
        write({"type": "step", "node": "report"})
        diag = state.get("diagnosis") or {}
        plan = diag.get("remediation")
        decision = state.get("decision")
        outcome = state.get("remediation_result")

        # --- Facts computed by CODE (never by the LLM) ---------------------------
        services = list(dict.fromkeys([state["alert"]["service"], diag.get("root_cause_service"),
                                       *diag.get("affected_services", [])]))
        recovery: dict[str, str] = {}
        for name in filter(None, services):
            try:
                recovery[name] = (await asyncio.to_thread(ops_tools.check_health, name))["status"]
            except ValueError:
                pass  # the LLM named a service that doesn't exist - leave it out
        with session_scope() as s:
            alert_row = s.get(Alert, state["alert"]["id"])
            alert_resolved = alert_row is not None and alert_row.status == "resolved"
        status = "resolved" if alert_resolved and all(v == "healthy" for v in recovery.values()) else "unresolved"

        proposed = _describe_plan(plan) if plan else (
            f"None (proposed fix blocked by validation: {state['plan_rejected_reason']})"
            if state.get("plan_rejected_reason") else "None (no safe fix identified)")
        if not plan:
            human = "not requested"
        else:
            human = "approved" if (decision or {}).get("approved") else "rejected"
            if (decision or {}).get("comment"):
                human += f' (comment: "{decision["comment"]}")'
        if outcome is None:
            taken = "No action executed."
        elif not outcome["executed"]:
            taken = outcome["result"]["error"]
        elif outcome["ok"]:
            taken = (f"{proposed}: executed. {plan['service']} health afterwards: "
                     f"{outcome['health_after']['status']}.")
        else:
            taken = f"{proposed}: failed - {outcome['result']['error']}"

        # --- Narrative written by the (cheaper) LLM ------------------------------
        # Context engineering: the report doesn't need the whole tool transcript,
        # just the conclusions -> fewer tokens, cheaper model.
        facts = {
            "alert": state["alert"],
            "diagnosis": diag,
            "proposed_fix_rejected_by_validation": state.get("plan_rejected_reason"),
            "proposed_action": proposed,
            "human_decision": human,
            "remediation_taken": taken,
            "incident_status_now": status,
            "service_health_now": recovery,
            "times_utc": {"alert_fired": state["alert"].get("fired_at"),
                          "investigation_started": _hhmm(state.get("started_at")),
                          "diagnosis_ready": _hhmm(state.get("proposed_at")),
                          "human_decision": _hhmm(state.get("decided_at")),
                          "fix_executed": _hhmm(state.get("executed_at")),
                          "report_written": utcnow().strftime("%H:%M")},
        }
        started = time.perf_counter()
        narrative: ReportNarrative = await reporter.ainvoke(
            [SystemMessage(prompts.REPORT_SYSTEM), HumanMessage(json.dumps(facts, default=str, indent=1))])
        write({"type": "llm_call", "node": "report", "latency_ms": round((time.perf_counter() - started) * 1000)})

        rep = IncidentReport(
            **narrative.model_dump(), status=status,
            root_cause=diag.get("root_cause", "unknown"), root_cause_service=diag.get("root_cause_service", "unknown"),
            affected_services=diag.get("affected_services", []), evidence=diag.get("evidence", []),
            confidence=diag.get("confidence", "low"), proposed_action=proposed, human_decision=human,
            remediation_taken=taken, recovery_status=recovery)
        data = rep.model_dump()
        with session_scope() as s:
            s.add(Incident(alert_id=state["alert"]["id"], service_name=state["alert"]["service"], title=rep.title,
                           root_cause=rep.root_cause, status=rep.status, report=data, created_at=utcnow()))
        write({"type": "report", "report": data})
        return {"report": data}

    # ---------------------------------------------------------------- routing
    def after_investigate(state: AgentState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls and state["steps"] < max_steps:
            return "tools"
        return "diagnose"

    def after_diagnose(state: AgentState) -> str:
        return "approval" if state["diagnosis"].get("remediation") else "report"

    def after_approval(state: AgentState) -> str:
        return "execute" if (state.get("decision") or {}).get("approved") else "report"

    # ------------------------------------------------------------------ graph
    g = StateGraph(AgentState)
    g.add_node("triage", triage)
    g.add_node("investigate", investigate)
    g.add_node("tools", run_tools)
    g.add_node("diagnose", diagnose)
    g.add_node("approval", approval)
    g.add_node("execute", execute)
    g.add_node("report", report)

    g.add_edge(START, "triage")
    g.add_edge("triage", "investigate")
    g.add_conditional_edges("investigate", after_investigate, ["tools", "diagnose"])
    g.add_edge("tools", "investigate")
    g.add_conditional_edges("diagnose", after_diagnose, ["approval", "report"])
    g.add_conditional_edges("approval", after_approval, ["execute", "report"])
    g.add_edge("execute", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer)
