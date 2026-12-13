"""FastAPI entry point: `uvicorn app.main:app --reload`

Endpoints (the contract the frontend relies on):

  GET  /api/health                         liveness check (used by the host)
  GET  /api/dashboard                      services + health + alerts + scenarios
  POST /api/chaos/{scenario}               break something (fires an alert)
  POST /api/chaos/reset                    healthy world again
  GET  /api/incidents                      past agent reports
  POST /api/investigations                 start agent on an alert   -> SSE stream
  POST /api/investigations/{id}/decision   approve / reject the fix  -> SSE stream
  *    /mcp/                               MCP server (agent tools), needs a bearer token

Interactive docs: http://localhost:8000/docs
"""

import asyncio
import hmac
import json
import logging
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from app import ops_tools, simulator
from app.agent.guardrails import GuardrailViolation, screen_user_note
from app.agent.runtime import AgentNotConfigured, langfuse_enabled, runtime
from app.config import MCP_TOKEN, settings
from app.db import init_db, session_scope
from app.mcp_server import mcp
from app.models import Alert

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("api")

mcp_app = mcp.streamable_http_app()  # must be created before session_manager is used


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Runs once at startup (before `yield`) and once at shutdown (after).
    init_db()
    with session_scope() as s:
        simulator.seed(s)
    log.info("Langfuse tracing: %s", "ON" if langfuse_enabled() else "off (no keys)")
    async with mcp.session_manager.run():  # the MCP server needs its own background task group
        yield
    await runtime.close()
    if langfuse_enabled():  # traces are sent in batches in the background: send the rest now
        from langfuse import get_client
        get_client().flush()


app = FastAPI(title="AI On-Call Agent", lifespan=lifespan)

# CORS: the browser blocks JS on http://localhost:3000 from reading responses from
# http://localhost:8000 (a different "origin") unless the server opts in like this.
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])


class RequireBearerToken:
    """Tiny ASGI middleware: reject any request to the wrapped app without the right
    `Authorization: Bearer <token>` header. Written as raw ASGI (not FastAPI's
    BaseHTTPMiddleware) so it never buffers the MCP server's streamed responses."""

    def __init__(self, app, token: str):
        self.app, self.expected = app, f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            given = dict(scope["headers"]).get(b"authorization", b"")
            # compare_digest takes the same time whether the first or last byte differs,
            # so an attacker can't guess the token byte by byte from response times.
            if not hmac.compare_digest(given, self.expected):
                await JSONResponse({"detail": "MCP endpoint requires a valid bearer token"}, 401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


# The MCP server is only meant for our own agent (or a developer with the token).
app.mount("/mcp", RequireBearerToken(mcp_app, MCP_TOKEN))


# ---------------------------------------------------------------------------
# Simple in-memory rate limiter to protect the LLM budget
# ---------------------------------------------------------------------------
_hits: dict[str, deque] = defaultdict(deque)
WINDOW_SECONDS = 3600


def client_ip(request: Request) -> str:
    """The real client IP, without trusting anything the client can forge.

    Each proxy APPENDS the address it received the request from to X-Forwarded-For:
        X-Forwarded-For: <whatever the client sent>, <client IP as seen by proxy 1>
    A client can put anything in the left part, so the first entry is worthless for
    security. With N trusted proxies in front of us, the N-th entry from the RIGHT
    was written by our own proxy and is the true client address.
    """
    peer = request.client.host if request.client else "unknown"
    hops = settings.trusted_proxy_hops
    if hops <= 0:
        return peer  # nobody in front of us: the TCP peer IS the client
    chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    return chain[-hops] if len(chain) >= hops else peer


def _within_limit(key: str, limit: int, now: float) -> bool:
    q = _hits[key]
    while q and now - q[0] > WINDOW_SECONDS:
        q.popleft()
    return len(q) < limit


def check_rate_limit(request: Request) -> None:
    now, ip = time.time(), client_ip(request)
    if not _within_limit(ip, settings.investigations_per_hour_per_ip, now):
        raise HTTPException(429, "Rate limit reached for this demo (per visitor). Please try again later.")
    if not _within_limit("*global*", settings.investigations_per_hour_total, now):
        raise HTTPException(429, "The demo's hourly investigation budget is used up. Please try again later.")
    _hits[ip].append(now)
    _hits["*global*"].append(now)
    # Forget visitors whose window has expired, so the dict can't grow forever.
    for key in [k for k, q in _hits.items() if not q or now - q[-1] > WINDOW_SECONDS]:
        del _hits[key]


# ---------------------------------------------------------------------------
# Dashboard + chaos
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/dashboard")
def dashboard():
    return ops_tools.dashboard()


@app.post("/api/chaos/reset")
def chaos_reset():
    with session_scope() as s:
        simulator.reset(s)
    return {"ok": True}


@app.post("/api/chaos/{scenario}")
def chaos_inject(scenario: str):
    try:
        with session_scope() as s:
            alert = simulator.inject(s, scenario)
            return {"ok": True, "alert_id": alert.id}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/incidents")
def incidents():
    return ops_tools.list_incidents()


# ---------------------------------------------------------------------------
# Agent (Server-Sent Events)
# ---------------------------------------------------------------------------
class StartInvestigation(BaseModel):
    alert_id: int
    note: str | None = Field(None, max_length=1000, description="Optional extra context from the engineer")


class Decision(BaseModel):
    approved: bool
    comment: str | None = Field(None, max_length=500)


def sse(event: dict) -> str:
    """One SSE message: 'data: <json>' followed by a blank line."""
    return f"data: {json.dumps(event, default=str)}\n\n"


async def event_stream(thread_id: str, graph_input, alert_id: int | None, on_finish=None):
    yield sse({"type": "run_started", "thread_id": thread_id})
    try:
        async for event in runtime.stream(thread_id, graph_input, alert_id):
            yield sse(event)
    except asyncio.CancelledError:
        # The browser disconnected (user pressed Stop). Starlette cancels this
        # generator, which cancels the graph and the in-flight LLM request.
        log.info("Investigation %s cancelled by client", thread_id)
        raise
    except AgentNotConfigured as exc:
        yield sse({"type": "error", "message": str(exc), "retryable": False})
    except Exception as exc:  # graceful: tell the UI, let the user retry
        log.exception("Investigation %s failed", thread_id)
        yield sse({"type": "error", "message": f"{type(exc).__name__}: {str(exc)[:300]}", "retryable": True})
    finally:  # runs on success, error AND cancellation
        if on_finish:
            on_finish()


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}  # disable proxy buffering


@app.post("/api/investigations")
def start_investigation(body: StartInvestigation, request: Request):
    try:
        note = screen_user_note(body.note)
    except GuardrailViolation as exc:
        raise HTTPException(400, str(exc))
    with session_scope() as s:
        alert = s.get(Alert, body.alert_id)
        if not alert:
            raise HTTPException(404, f"Alert {body.alert_id} not found")
        if alert.status != "firing":
            raise HTTPException(409, f"Alert {body.alert_id} is already resolved")
        alert_info = {"id": alert.id, "service": alert.service_name, "title": alert.title,
                      "severity": alert.severity, "fired_at": alert.fired_at.strftime("%H:%M UTC"),
                      "status": alert.status}
    check_rate_limit(request)

    thread_id = str(uuid.uuid4())
    task = (f"Alert #{alert_info['id']} [{alert_info['severity']}] fired at {alert_info['fired_at']} "
            f"on service '{alert_info['service']}': {alert_info['title']}. Investigate and find the root cause.")
    if note:
        task += f"\nNote from the on-call engineer: {note}"
    initial_state = {"messages": [HumanMessage(task)], "alert": alert_info, "steps": 0}
    return StreamingResponse(event_stream(thread_id, initial_state, alert_info["id"]),
                             media_type="text/event-stream", headers=SSE_HEADERS)


@app.post("/api/investigations/{thread_id}/decision")
async def decide(thread_id: str, body: Decision):
    # 1) Claim the decision BEFORE any await, so a second click can't slip in.
    if not runtime.try_claim(thread_id):
        raise HTTPException(409, "A decision for this investigation is already being processed.")
    try:
        waiting = await runtime.awaiting_approval(thread_id)
    except AgentNotConfigured as exc:
        runtime.release(thread_id)
        raise HTTPException(503, str(exc))
    except Exception:
        runtime.release(thread_id)
        raise
    if not waiting:
        runtime.release(thread_id)
        raise HTTPException(409, "This investigation is not waiting for approval (unknown, or already decided).")
    # 2) Release the claim when the stream ends. By then the checkpoint has moved past
    #    the approval node, so any later request gets the 409 above.
    return StreamingResponse(
        event_stream(thread_id, runtime.resume_command(body.approved, body.comment), None,
                     on_finish=lambda: runtime.release(thread_id)),
        media_type="text/event-stream", headers=SSE_HEADERS)
