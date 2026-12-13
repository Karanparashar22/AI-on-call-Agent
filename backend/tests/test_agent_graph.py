"""Tests the agent graph end to end with a SCRIPTED fake LLM (see fakes.py):
routing, step limit, tool execution, interrupt/resume for human approval,
stale/expired/duplicate approvals, executing the fix and the report."""

import asyncio
from datetime import timedelta

import pytest
from fakes import DIAGNOSIS, REPORT, ScriptedModel, make_graph
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from app import ops_tools, simulator
from app.agent.schemas import RemediationPlan
from app.db import session_scope


async def collect(graph, graph_input, config):
    events = []
    async for mode, chunk in graph.astream(graph_input, config, stream_mode=["custom", "updates"]):
        if mode == "custom":
            events.append(chunk)
        elif "__interrupt__" in chunk:
            events.append({"type": "approval_required"})
    return events


def start_state():
    with session_scope() as s:
        alert = simulator.inject(s, "bad_deploy")
        info = {"id": alert.id, "service": "payments", "title": alert.title}
    return {"messages": [("user", "investigate")], "alert": info, "steps": 0}


def test_full_flow_with_human_approval():
    model = ScriptedModel(
        script=[AIMessage("Checking payments", tool_calls=[
                    {"name": "check_health", "args": {"service": "payments"}, "id": "c1"},
                    {"name": "list_recent_deploys", "args": {"service": "payments"}, "id": "c2"}]),
                AIMessage("Found it: deploy 1.4.2.")],
        structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
    graph = make_graph(model)
    config = {"configurable": {"thread_id": "t1"}}

    events = asyncio.run(collect(graph, start_state(), config))
    types = [e["type"] for e in events]
    # 2 from automatic triage (only tools the fake toolset has) + 2 requested by the model
    triage_ids = [e["id"] for e in events if e["type"] == "tool_result" and e["id"].startswith("triage_")]
    assert len(triage_ids) == 2 and types.count("tool_result") == 4
    assert "diagnosis" in types and types[-1] == "approval_required"
    assert ops_tools.check_health("payments")["status"] != "healthy"  # nothing changed yet!

    events = asyncio.run(collect(graph, Command(resume={"approved": True}), config))
    result = next(e for e in events if e["type"] == "remediation_result")
    assert result["ok"] and result["health_after"]["status"] == "healthy"
    report = next(e for e in events if e["type"] == "report")["report"]
    # Facts in the report come from code, not from the LLM:
    assert report["status"] == "resolved"
    assert report["human_decision"] == "approved"
    assert report["recovery_status"] == {"payments": "healthy", "orders": "healthy"}
    assert report["proposed_action"] == "Roll back payments to 1.4.1"
    assert ops_tools.list_incidents()["incidents"][0]["title"] == "Payments outage"


def test_rejected_fix_is_not_executed():
    model = ScriptedModel(script=[AIMessage("done")],
                          structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
    graph = make_graph(model)
    config = {"configurable": {"thread_id": "t2"}}
    asyncio.run(collect(graph, start_state(), config))
    events = asyncio.run(collect(graph, Command(resume={"approved": False}), config))
    assert not any(e["type"] == "remediation_result" for e in events)
    assert ops_tools.check_health("payments")["status"] != "healthy"
    report = next(e for e in events if e["type"] == "report")["report"]
    assert report["status"] == "unresolved" and report["human_decision"] == "rejected"


def test_stale_approval_is_not_executed_after_reset():
    """TOCTOU: the world changes between proposal and approval -> the plan must not run."""
    model = ScriptedModel(script=[AIMessage("done")],
                          structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
    graph = make_graph(model)
    config = {"configurable": {"thread_id": "t5"}}
    asyncio.run(collect(graph, start_state(), config))
    with session_scope() as s:
        simulator.reset(s)  # someone resets the environment while the approval card is open
    events = asyncio.run(collect(graph, Command(resume={"approved": True}), config))
    result = next(e for e in events if e["type"] == "remediation_result")
    assert result["executed"] is False and "no longer exists" in result["blocked_reason"]


def test_approval_already_fixed_by_someone_else_is_blocked():
    model = ScriptedModel(script=[AIMessage("done")],
                          structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
    graph = make_graph(model)
    config = {"configurable": {"thread_id": "t6"}}
    asyncio.run(collect(graph, start_state(), config))
    ops_tools.execute_remediation("rollback_deploy", "payments", "1.4.1")  # a human fixed it manually
    events = asyncio.run(collect(graph, Command(resume={"approved": True}), config))
    result = next(e for e in events if e["type"] == "remediation_result")
    assert result["executed"] is False and "already resolved" in result["blocked_reason"]


def test_expired_approval_is_not_executed():
    model = ScriptedModel(script=[AIMessage("done")],
                          structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
    graph = make_graph(model, approval_ttl=timedelta(seconds=0))  # expires immediately
    config = {"configurable": {"thread_id": "t7"}}
    events = asyncio.run(collect(graph, start_state(), config))
    assert events[-1]["type"] == "approval_required"
    events = asyncio.run(collect(graph, Command(resume={"approved": True}), config))
    result = next(e for e in events if e["type"] == "remediation_result")
    assert result["executed"] is False and "expired" in result["blocked_reason"]
    assert ops_tools.check_health("payments")["status"] != "healthy"


def test_resuming_a_finished_investigation_does_not_execute_twice():
    model = ScriptedModel(script=[AIMessage("done")],
                          structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
    graph = make_graph(model)
    config = {"configurable": {"thread_id": "t8"}}
    asyncio.run(collect(graph, start_state(), config))
    first = asyncio.run(collect(graph, Command(resume={"approved": True}), config))
    assert sum(e["type"] == "remediation_result" for e in first) == 1
    second = asyncio.run(collect(graph, Command(resume={"approved": True}), config))
    assert not any(e["type"] == "remediation_result" for e in second)


@pytest.mark.parametrize("scenario,service,plan", [
    ("db_pool_exhaustion", "orders", RemediationPlan(action="restart_service", service="orders",
                                                     rationale="free leaked DB connections", risk="brief blip")),
    ("traffic_spike", "inventory", RemediationPlan(action="scale_service", service="inventory", replicas=6,
                                                   rationale="absorb 4x traffic", risk="cost")),
])
def test_restart_and_scale_plans_run_through_the_graph(scenario, service, plan):
    diag = DIAGNOSIS.model_copy(update={"root_cause_service": service, "affected_services": [service],
                                        "remediation": plan})
    model = ScriptedModel(script=[AIMessage("done")], structured={"Diagnosis": diag, "ReportNarrative": REPORT})
    graph = make_graph(model)
    with session_scope() as s:
        alert = simulator.inject(s, scenario)
        state = {"messages": [("user", "investigate")], "alert": {"id": alert.id, "service": service}, "steps": 0}
    config = {"configurable": {"thread_id": f"t-{scenario}"}}
    asyncio.run(collect(graph, state, config))
    events = asyncio.run(collect(graph, Command(resume={"approved": True}), config))
    result = next(e for e in events if e["type"] == "remediation_result")
    assert result["ok"] and result["health_after"]["status"] == "healthy"
    assert next(e for e in events if e["type"] == "report")["report"]["status"] == "resolved"


def test_paused_investigation_survives_a_restart(tmp_path):
    """The SQLite checkpointer stores the paused graph on disk: a NEW graph object
    (as after a server restart) can resume it."""
    db = str(tmp_path / "checkpoints.db")
    config = {"configurable": {"thread_id": "durable"}}

    async def first_process():
        async with AsyncSqliteSaver.from_conn_string(db) as saver:
            model = ScriptedModel(script=[AIMessage("done")],
                                  structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
            return await collect(make_graph(model, checkpointer=saver), start_state(), config)

    async def second_process():
        async with AsyncSqliteSaver.from_conn_string(db) as saver:
            model = ScriptedModel(script=[], structured={"Diagnosis": DIAGNOSIS, "ReportNarrative": REPORT})
            graph = make_graph(model, checkpointer=saver)
            assert (await graph.aget_state(config)).next == ("approval",)
            return await collect(graph, Command(resume={"approved": True}), config)

    assert asyncio.run(first_process())[-1]["type"] == "approval_required"
    events = asyncio.run(second_process())
    assert next(e for e in events if e["type"] == "remediation_result")["ok"]


def test_step_limit_stops_a_looping_model():
    looping = AIMessage("again", tool_calls=[{"name": "check_health", "args": {"service": "orders"}, "id": "x"}])
    model = ScriptedModel(script=[looping], repeat_last=True,
                          structured={"Diagnosis": DIAGNOSIS.model_copy(update={"remediation": None}),
                                      "ReportNarrative": REPORT})
    graph = make_graph(model, max_steps=3)
    events = asyncio.run(collect(graph, start_state(), {"configurable": {"thread_id": "t3"}}))
    types = [e["type"] for e in events]
    assert types.count("step") >= 3 and "step_limit_reached" in types
    assert "report" in types  # still finishes gracefully


def test_hallucinated_plan_is_blocked_by_validation():
    bad = DIAGNOSIS.model_copy(update={"remediation": RemediationPlan(
        action="rollback_deploy", service="payments", target_version="0.0.1", rationale="r", risk="r")})
    model = ScriptedModel(script=[AIMessage("done")], structured={"Diagnosis": bad, "ReportNarrative": REPORT})
    events = asyncio.run(collect(make_graph(model), start_state(), {"configurable": {"thread_id": "t4"}}))
    types = [e["type"] for e in events]
    assert "plan_rejected" in types and "approval_required" not in types
