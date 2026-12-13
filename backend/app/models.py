"""Database tables (SQLAlchemy ORM models).

These describe the *simulated production world* the agent investigates:
services, their deploy history, logs, metrics, alerts, plus the incident
reports the agent writes.
"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Service(Base):
    __tablename__ = "services"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    description: Mapped[str] = mapped_column(String(200))
    current_version: Mapped[str] = mapped_column(String(20))
    replicas: Mapped[int] = mapped_column(Integer, default=2)
    depends_on: Mapped[str] = mapped_column(String(200), default="")  # comma-separated names
    # The simulator's hidden "ground truth": which failure is active, and since when.
    # The agent can NOT read these columns directly - it must infer them from
    # logs/metrics/deploys, like a real engineer would.
    fault: Mapped[str | None] = mapped_column(String(50), nullable=True)
    fault_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Deploy(Base):
    __tablename__ = "deploys"

    id: Mapped[int] = mapped_column(primary_key=True)
    service_name: Mapped[str] = mapped_column(String(50), index=True)
    version: Mapped[str] = mapped_column(String(20))
    previous_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    deployed_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    author: Mapped[str] = mapped_column(String(100))
    commit_message: Mapped[str] = mapped_column(String(300))
    diff: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|superseded|rolled_back


class LogEntry(Base):
    __tablename__ = "logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    service_name: Mapped[str] = mapped_column(String(50), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, index=True)
    level: Mapped[str] = mapped_column(String(10))  # INFO|WARN|ERROR
    message: Mapped[str] = mapped_column(Text)


class MetricPoint(Base):
    __tablename__ = "metrics"

    id: Mapped[int] = mapped_column(primary_key=True)
    service_name: Mapped[str] = mapped_column(String(50), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, index=True)
    error_rate: Mapped[float] = mapped_column(Float)  # 0.0 - 1.0
    p95_latency_ms: Mapped[float] = mapped_column(Float)
    cpu_pct: Mapped[float] = mapped_column(Float)
    requests_per_min: Mapped[float] = mapped_column(Float)
    db_pool_in_use: Mapped[int] = mapped_column(Integer)  # out of DB_POOL_SIZE


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    service_name: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(20))  # critical|high|medium
    status: Mapped[str] = mapped_column(String(20), default="firing")  # firing|resolved
    fired_at: Mapped[datetime] = mapped_column(DateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Incident(Base):
    """A report written by the agent at the end of an investigation."""

    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alerts.id"), nullable=True)
    service_name: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(200))
    root_cause: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    report: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime)
