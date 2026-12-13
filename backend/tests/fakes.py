"""Test doubles shared by the graph and API tests.

Why fake the LLM? Real LLM calls are slow, cost money and are non-deterministic.
The unit/API tests check OUR logic (routing, limits, approval, execution, HTTP);
the quality of real LLM decisions is measured separately by evals/run_evals.py.
"""

from datetime import timedelta

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver

from app import ops_tools
from app.agent.graph import build_graph
from app.agent.schemas import Diagnosis, RemediationPlan, ReportNarrative


class ScriptedModel(BaseChatModel):
    """Returns pre-written replies in order, and fixed structured outputs."""

    script: list
    structured: dict
    repeat_last: bool = False

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        msg = self.script[0] if (self.repeat_last and len(self.script) == 1) else self.script.pop(0)
        # Always return a NEW message object. LangGraph's add_messages reducer assigns
        # ids, and a message with an already-seen id REPLACES the old one instead of
        # being appended - reusing one object would silently rewrite history.
        fresh = AIMessage(content=msg.content, tool_calls=msg.tool_calls)
        return ChatResult(generations=[ChatGeneration(message=fresh)])

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        return RunnableLambda(lambda _: self.structured[schema.__name__])


TOOLS = [StructuredTool.from_function(ops_tools.check_health, name="check_health",
                                      description="health"),
         StructuredTool.from_function(ops_tools.list_recent_deploys, name="list_recent_deploys",
                                      description="deploys")]

DIAGNOSIS = Diagnosis(
    summary="Payments failing", root_cause="Deploy 1.4.2 set gateway timeout to 50ms",
    root_cause_service="payments", affected_services=["payments", "orders"],
    evidence=["error rate 35% since 1.4.2"], confidence="high",
    remediation=RemediationPlan(action="rollback_deploy", service="payments", target_version="1.4.1",
                                rationale="revert bad config", risk="lose 1.4.2 changes"))
REPORT = ReportNarrative(title="Payments outage", severity="critical", summary="s", timeline=[],
                         remaining_risks=["r"], follow_ups=["test"])


def make_graph(model, max_steps=5, checkpointer=None, approval_ttl=timedelta(minutes=15)):
    return build_graph(model, model, TOOLS, checkpointer or InMemorySaver(), max_steps=max_steps, tool_timeout=5,
                       approval_ttl=approval_ttl)
