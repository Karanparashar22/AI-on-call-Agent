"""Operations tools: the business logic behind every tool the agent can use.

Layering (why this file has no AI and no MCP code in it):

    agent (LangGraph)  ──MCP protocol──▶  mcp_server.py  ──calls──▶  ops_tools.py  ──▶  DB
    API routes / tests ─────────────────────────────────────────────▶  ops_tools.py

Every read tool calls `advance_time()` first so it sees fresh data.

Tool design notes (these matter a lot for agent quality):
- Return compact, pre-aggregated data. An LLM reading 300 raw log lines wastes
  tokens and misses the signal; 5 grouped lines with counts is better.
- Raise ValueError with a helpful message on bad input (e.g. list valid service
  names). The agent sees that message and can correct itself on the next step.
"""

from collections import Counter
from datetime import timedelta

from sqlalchemy import select

from app import simulator
from app.db import session_scope, utcnow
from app.models import Alert, Deploy, Incident, LogEntry, MetricPoint, Service


def _fmt(ts) -> str:
    return ts.strftime("%H:%M:%S") + " UTC"


# ---------------------------------------------------------------------------
# READ tools - safe, exposed to the LLM via MCP
# ---------------------------------------------------------------------------
def list_services() -> dict:
    with session_scope() as s:
        rows = s.scalars(select(Service).order_by(Service.name)).all()
        deps = {x.name: [d for d in x.depends_on.split(",") if d] for x in rows}
        # The reverse edge ("who calls me") is what the agent needs to work out the
        # blast radius: if payments breaks, everything in its called_by list suffers too.
        return {"services": [
            {"name": x.name, "description": x.description, "version": x.current_version,
             "replicas": x.replicas, "depends_on": deps[x.name],
             "called_by": [other for other, d in deps.items() if x.name in d]}
            for x in rows
        ]}


def get_active_alerts() -> dict:
    with session_scope() as s:
        simulator.advance_time(s)
        alerts = s.scalars(select(Alert).where(Alert.status == "firing").order_by(Alert.fired_at)).all()
        return {"alerts": [{"id": a.id, "service": a.service_name, "title": a.title, "severity": a.severity,
                            "fired_at": _fmt(a.fired_at)} for a in alerts]}


def classify_health(m: dict) -> str:
    if m["error_rate"] >= 0.2 or m["p95_latency_ms"] >= 3000:
        return "down"
    if m["error_rate"] >= 0.03 or m["p95_latency_ms"] >= 1000 or m["cpu_pct"] >= 90:
        return "degraded"
    return "healthy"


def check_health(service: str) -> dict:
    """Live probe of the service *right now* (not historical data)."""
    with session_scope() as s:
        svc = simulator.get_service(s, service)
        world = {x.name: x for x in s.scalars(select(Service))}
        m = simulator.sample_metrics(svc, utcnow(), world)
        return {"service": service, "status": classify_health(m), "version": svc.current_version,
                "replicas": svc.replicas, "live_metrics": m}


def get_metrics(service: str, minutes: int = 30) -> dict:
    """Metric history, averaged into 5-minute buckets to keep the output small."""
    minutes = max(5, min(minutes, 60))
    with session_scope() as s:
        simulator.get_service(s, service)
        simulator.advance_time(s)
        since = utcnow() - timedelta(minutes=minutes)
        points = s.scalars(select(MetricPoint).where(MetricPoint.service_name == service,
                                                     MetricPoint.timestamp >= since)
                           .order_by(MetricPoint.timestamp)).all()
        buckets: list[dict] = []
        for i in range(0, len(points), 5):
            chunk = points[i:i + 5]
            n = len(chunk)
            buckets.append({
                "from": _fmt(chunk[0].timestamp), "to": _fmt(chunk[-1].timestamp),
                "error_rate": round(sum(p.error_rate for p in chunk) / n, 3),
                "p95_latency_ms": round(sum(p.p95_latency_ms for p in chunk) / n),
                "cpu_pct": round(sum(p.cpu_pct for p in chunk) / n, 1),
                "requests_per_min": round(sum(p.requests_per_min for p in chunk) / n),
                "db_pool_in_use": f"{max(p.db_pool_in_use for p in chunk)}/{simulator.DB_POOL_SIZE}",
            })
        return {"service": service, "window_minutes": minutes, "buckets": buckets}


def query_logs(service: str, level: str | None = None, contains: str | None = None,
               minutes: int = 30, limit: int = 15) -> dict:
    """Recent logs, grouped by identical message (with counts and first/last seen)."""
    minutes = max(1, min(minutes, 60))
    limit = max(1, min(limit, 30))
    with session_scope() as s:
        simulator.get_service(s, service)
        simulator.advance_time(s)
        q = select(LogEntry).where(LogEntry.service_name == service,
                                   LogEntry.timestamp >= utcnow() - timedelta(minutes=minutes))
        if level:
            level = level.upper()
            if level not in {"INFO", "WARN", "ERROR"}:
                raise ValueError("level must be one of INFO, WARN, ERROR")
            q = q.where(LogEntry.level == level)
        if contains:
            q = q.where(LogEntry.message.ilike(f"%{contains}%"))
        rows = s.scalars(q.order_by(LogEntry.timestamp)).all()

        # Group lines that are identical except for numbers (ids, durations).
        def key(e: LogEntry) -> tuple[str, str]:
            return e.level, "".join("#" if c.isdigit() else c for c in e.message)

        counts = Counter(key(e) for e in rows)
        first: dict = {}
        last: dict = {}
        sample: dict = {}
        for e in rows:
            k = key(e)
            first.setdefault(k, e.timestamp)
            sample.setdefault(k, e.message)
            last[k] = e.timestamp
        groups = sorted(counts, key=lambda k: (-counts[k], first[k]))[:limit]
        return {"service": service, "total_lines": len(rows), "groups": [
            {"level": k[0], "count": counts[k], "first_seen": _fmt(first[k]), "last_seen": _fmt(last[k]),
             "message": sample[k]} for k in groups]}


def list_recent_deploys(service: str | None = None, hours: int = 24) -> dict:
    hours = max(1, min(hours, 24 * 7))
    with session_scope() as s:
        q = select(Deploy).where(Deploy.deployed_at >= utcnow() - timedelta(hours=hours))
        if service:
            simulator.get_service(s, service)
            q = q.where(Deploy.service_name == service)
        rows = s.scalars(q.order_by(Deploy.deployed_at.desc())).all()
        return {"deploys": [{"id": d.id, "service": d.service_name, "version": d.version,
                             "previous_version": d.previous_version, "deployed_at": _fmt(d.deployed_at),
                             "minutes_ago": int((utcnow() - d.deployed_at).total_seconds() // 60),
                             "author": d.author, "message": d.commit_message, "status": d.status} for d in rows]}


def get_deploy_diff(deploy_id: int) -> dict:
    with session_scope() as s:
        d = s.get(Deploy, deploy_id)
        if not d:
            raise ValueError(f"No deploy with id {deploy_id}. Use list_recent_deploys to find ids.")
        return {"id": d.id, "service": d.service_name, "version": d.version, "message": d.commit_message,
                "diff": d.diff[:3000]}


# ---------------------------------------------------------------------------
# WRITE actions - NOT exposed to the LLM. Executed by the graph only after a
# human approves (see agent/graph.py -> execute node).
# ---------------------------------------------------------------------------
REMEDIATION_ACTIONS = ("rollback_deploy", "restart_service", "scale_service")


def execute_remediation(action: str, service: str, target_version: str | None = None,
                        replicas: int | None = None) -> dict:
    """Apply one approved fix. Raises ValueError for anything invalid - nothing is
    changed in that case, because session_scope() rolls the transaction back."""
    if action not in REMEDIATION_ACTIONS:
        raise ValueError(f"Unknown action '{action}'. Valid: {', '.join(REMEDIATION_ACTIONS)}")
    with session_scope() as s:
        simulator.get_service(s, service)  # ValueError listing valid names if unknown
        if action == "rollback_deploy":
            if not target_version:
                raise ValueError("rollback_deploy needs target_version")
            return simulator.rollback(s, service, target_version)
        if action == "restart_service":
            return simulator.restart(s, service)
        # scale_service. bool is a subclass of int in Python, so reject it explicitly.
        if replicas is None or isinstance(replicas, bool) or not isinstance(replicas, int):
            raise ValueError("scale_service needs an integer replicas value")
        return simulator.scale(s, service, replicas)


# ---------------------------------------------------------------------------
# Used by the API / dashboard (not agent tools)
# ---------------------------------------------------------------------------
def dashboard() -> dict:
    with session_scope() as s:
        simulator.advance_time(s)
        world = {x.name: x for x in s.scalars(select(Service).order_by(Service.name))}
        since = utcnow() - timedelta(minutes=30)
        services = []
        for svc in world.values():
            live = simulator.sample_metrics(svc, utcnow(), world)
            history = s.scalars(select(MetricPoint).where(MetricPoint.service_name == svc.name,
                                                          MetricPoint.timestamp >= since)
                                .order_by(MetricPoint.timestamp)).all()
            services.append({
                "name": svc.name, "description": svc.description, "version": svc.current_version,
                "replicas": svc.replicas, "depends_on": [d for d in svc.depends_on.split(",") if d],
                "status": classify_health(live), "live_metrics": live,
                "history": [{"t": p.timestamp.strftime("%H:%M"), "error_rate": p.error_rate,
                             "p95_latency_ms": p.p95_latency_ms} for p in history],
            })
        alerts = s.scalars(select(Alert).order_by(Alert.fired_at.desc()).limit(20)).all()
        return {
            "services": services,
            "alerts": [{"id": a.id, "service": a.service_name, "title": a.title, "severity": a.severity,
                        "status": a.status, "fired_at": a.fired_at.isoformat() + "Z"} for a in alerts],
            "scenarios": [{"id": k, "service": v["service"], "title": v["title"], "description": v["description"],
                           "active": world[v["service"]].fault == k} for k, v in simulator.SCENARIOS.items()],
        }


def list_incidents() -> dict:
    with session_scope() as s:
        rows = s.scalars(select(Incident).order_by(Incident.created_at.desc()).limit(20)).all()
        return {"incidents": [{"id": i.id, "alert_id": i.alert_id, "service": i.service_name, "title": i.title,
                               "status": i.status, "root_cause": i.root_cause,
                               "created_at": i.created_at.isoformat() + "Z", "report": i.report} for i in rows]}
