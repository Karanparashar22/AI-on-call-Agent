"""Glue between the graph and the web API.

- Lazily builds the agent on first use (LLM clients + tools loaded over MCP).
- Runs the graph and converts what it streams into simple JSON events for the UI.
- Attaches Langfuse tracing when keys are configured.
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import aiosqlite
from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessageChunk
from langchain_mcp_adapters.client import MultiServerMCPClient
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from app.agent.graph import build_graph, content_to_text
from app.config import MCP_TOKEN, settings

log = logging.getLogger("agent")


class AgentNotConfigured(RuntimeError):
    pass


def langfuse_enabled() -> bool:
    """Tracing is optional: on only when both Langfuse keys are set."""
    return bool(os.getenv("LANGFUSE_SECRET_KEY") and os.getenv("LANGFUSE_PUBLIC_KEY"))


# provider prefix -> (env var holding its API key, best structured-output method)
PROVIDERS = {
    "anthropic": ("ANTHROPIC_API_KEY", "json_schema"),
    "google_genai": ("GOOGLE_API_KEY", "json_schema"),
    "groq": ("GROQ_API_KEY", "function_calling"),  # json_schema only works on some Groq models
    "openai": ("OPENAI_API_KEY", "json_schema"),
}


def _check_model(model: str) -> str | None:
    """Fail fast with a clear message instead of a slow, retried auth error later."""
    provider = model.split(":", 1)[0]
    if provider not in PROVIDERS:
        raise AgentNotConfigured(f"Unsupported LLM provider '{provider}'. Use one of: {', '.join(PROVIDERS)}")
    key_var, method = PROVIDERS[provider]
    if not os.getenv(key_var):
        raise AgentNotConfigured(f"{key_var} is not set, but LLM_MODEL uses '{provider}'. Add it to backend/.env")
    return method


class AgentRuntime:
    def __init__(self) -> None:
        self._graph = None
        self._lock = asyncio.Lock()
        self._conn: aiosqlite.Connection | None = None
        self.checkpointer: BaseCheckpointSaver | None = None
        # thread_ids whose approve/reject request is being processed right now.
        self._deciding: set[str] = set()

    async def _make_checkpointer(self) -> BaseCheckpointSaver:
        """Checkpointer = where paused graphs are saved between the "investigate"
        request and the "approve" request. SQLite on disk: a paused investigation
        survives a backend restart. (It is still one file on one machine - several
        servers would need a shared store such as Postgres.)"""
        if settings.checkpoint_db_path == ":memory:":
            return InMemorySaver()
        self._conn = await aiosqlite.connect(settings.checkpoint_db_path)
        saver = AsyncSqliteSaver(self._conn)
        await saver.setup()  # creates its tables on first use
        return saver

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()

    # --- Duplicate-approval guard ----------------------------------------------
    # Two clicks (or two tabs) could send two "approve" requests for the same
    # investigation. Both would see "waiting for approval" and the fix would run
    # twice. try_claim() is a check-and-set with no `await` in between, and the
    # whole app runs on ONE asyncio event loop, so no other request can run between
    # the check and the add: exactly one caller wins.
    def try_claim(self, thread_id: str) -> bool:
        if thread_id in self._deciding:
            return False
        self._deciding.add(thread_id)
        return True

    def release(self, thread_id: str) -> None:
        self._deciding.discard(thread_id)

    async def graph(self):
        async with self._lock:  # two first requests at once must not build it twice
            if self._graph is None:
                if self.checkpointer is None:
                    self.checkpointer = await self._make_checkpointer()
                method = settings.structured_output_method or _check_model(settings.llm_model)
                if settings.llm_fast_model:
                    _check_model(settings.llm_fast_model)
                try:
                    # timeout + max_retries: never hang forever on a slow provider.
                    llm = init_chat_model(settings.llm_model, timeout=60, max_retries=2)
                    fast_llm = (init_chat_model(settings.llm_fast_model, timeout=60, max_retries=2)
                                if settings.llm_fast_model else llm)
                except Exception as exc:
                    raise AgentNotConfigured(
                        f"Could not create the LLM client for '{settings.llm_model}': {exc}. "
                        "Check LLM_MODEL and the provider's API key in backend/.env") from exc
                client = MultiServerMCPClient({"ops": {"transport": "streamable_http",
                                                       "url": settings.resolved_mcp_url,
                                                       "headers": {"Authorization": f"Bearer {MCP_TOKEN}"}}})
                tools = await client.get_tools()  # MCP: list_tools -> LangChain tools
                log.info("Loaded %d tools over MCP: %s", len(tools), [t.name for t in tools])
                self._graph = build_graph(llm, fast_llm, tools, self.checkpointer,
                                          settings.max_investigation_steps, settings.tool_timeout_seconds,
                                          structured_method=method,
                                          approval_ttl=timedelta(minutes=settings.approval_ttl_minutes))
            return self._graph

    def _config(self, thread_id: str, alert_id: int | None = None) -> dict:
        config: dict[str, Any] = {"configurable": {"thread_id": thread_id},
                                  # Hard ceiling on node executions - a second safety net
                                  # behind max_investigation_steps.
                                  "recursion_limit": 4 * settings.max_investigation_steps + 10,
                                  # langfuse_* keys are read by the Langfuse handler: all runs
                                  # of one investigation (start + approval) form one session.
                                  "metadata": {"alert_id": alert_id, "langfuse_session_id": thread_id,
                                               "langfuse_tags": ["oncall-agent"]}}
        if langfuse_enabled():
            from langfuse.langchain import CallbackHandler
            config["callbacks"] = [CallbackHandler()]
        return config

    async def awaiting_approval(self, thread_id: str) -> bool:
        graph = await self.graph()
        state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        return "approval" in (state.next or ())

    async def stream(self, thread_id: str, graph_input: Any, alert_id: int | None = None) -> AsyncIterator[dict]:
        """Run (or resume) the graph, yielding UI events. `graph_input` is either the
        initial state dict or a Command(resume=...)."""
        graph = await self.graph()
        config = self._config(thread_id, alert_id)
        async for mode, chunk in graph.astream(graph_input, config, stream_mode=["custom", "messages", "updates"]):
            if mode == "custom":  # events our nodes emitted with get_stream_writer()
                yield chunk
            elif mode == "messages":  # token-by-token LLM output
                msg, meta = chunk
                if meta.get("langgraph_node") == "investigate" and isinstance(msg, AIMessageChunk):
                    text = content_to_text(msg.content)
                    if text:
                        yield {"type": "thought", "text": text}
            elif mode == "updates" and "__interrupt__" in chunk:
                yield {"type": "approval_required", **chunk["__interrupt__"][0].value}

        state = await graph.aget_state(config)
        yield {"type": "done", "status": "awaiting_approval" if state.next else "completed"}

    def resume_command(self, approved: bool, comment: str | None) -> Command:
        return Command(resume={"approved": approved, "comment": comment})


runtime = AgentRuntime()
