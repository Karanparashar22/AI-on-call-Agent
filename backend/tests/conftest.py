import os
import tempfile

# Use a throwaway SQLite file for tests. Must be set BEFORE app modules are imported,
# because app.config reads the environment at import time.
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}"
os.environ["CHECKPOINT_DB_PATH"] = ":memory:"
os.environ["MCP_AUTH_TOKEN"] = "test-token"
os.environ["TRUSTED_PROXY_HOPS"] = "1"
os.environ["INVESTIGATIONS_PER_HOUR_PER_IP"] = "3"

import pytest  # noqa: E402

from app import simulator  # noqa: E402
from app.db import init_db, session_scope  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_world():
    """Every test starts with a freshly seeded, healthy world."""
    init_db()
    with session_scope() as s:
        simulator.reset(s)
    yield
