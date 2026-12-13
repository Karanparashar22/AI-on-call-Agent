"""Database plumbing: engine, session factory, base class for models."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

# check_same_thread=False: SQLite by default refuses to be used from a thread other
# than the one that opened it. FastAPI runs sync code in a thread pool, so we turn it off.
_connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}

engine = create_engine(settings.database_url, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


@contextmanager
def session_scope() -> Iterator[Session]:
    """`with session_scope() as s:` -> commits on success, rolls back on error, always closes."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def utcnow() -> datetime:
    """Naive UTC 'now'. We store naive UTC everywhere because SQLite drops timezones."""
    return datetime.now(UTC).replace(tzinfo=None)


def init_db() -> None:
    from app import models  # noqa: F401  (import registers the tables on Base)

    Base.metadata.create_all(engine)
