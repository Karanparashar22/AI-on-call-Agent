"""App configuration.

Every setting can be overridden with an environment variable of the same name
(case-insensitive), e.g. LLM_MODEL=groq:llama-3.3-70b-versatile.
Locally the values come from backend/.env; in production from the host's dashboard.
"""

import secrets

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# load_dotenv() copies .env into os.environ. pydantic-settings could read .env on its
# own, but libraries like langfuse / langchain-anthropic read os.environ directly,
# so we load it globally once.
load_dotenv()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    # --- Database ---------------------------------------------------------
    # SQLite file locally; a postgresql+psycopg://... URL in production also works.
    database_url: str = "sqlite:///./oncall.db"

    # --- LLM ----------------------------------------------------------------
    # Format is "<provider>:<model>", understood by langchain's init_chat_model.
    llm_model: str = "anthropic:claude-sonnet-5-5"
    # Cheaper/faster model for simple steps (writing the report). Model routing.
    llm_fast_model: str | None = None
    # Override how structured output is requested (json_schema | function_calling | json_mode).
    # Empty = pick the best method for the provider automatically (see agent/runtime.py).
    structured_output_method: str | None = None

    # --- Agent safety limits -----------------------------------------------
    max_investigation_steps: int = 8  # max LLM turns in the investigate loop
    tool_timeout_seconds: float = 15.0
    # A proposed fix must be approved within this many minutes, otherwise it is
    # refused at execution time (the situation it was based on may be outdated).
    approval_ttl_minutes: int = 15

    # --- Agent state ------------------------------------------------------------
    # SQLite file where paused investigations (waiting for approval) are saved, so they
    # survive a backend restart. ":memory:" keeps them in RAM only (used by tests).
    checkpoint_db_path: str = "checkpoints.db"

    # --- MCP ------------------------------------------------------------------
    # Where the agent finds its tools. Defaults to the MCP server mounted in this
    # same app (see main.py). Could point at a completely separate service.
    mcp_server_url: str | None = None
    # Bearer token required to call /mcp/. If empty, a random token is generated at
    # startup, which only this process knows -> the endpoint is private by default.
    # Set it explicitly to use the tools from an outside MCP client (MCP Inspector).
    mcp_auth_token: str | None = None
    port: int = 8000

    # --- Web --------------------------------------------------------------------
    # Comma-separated list of frontend origins allowed to call this API (CORS).
    frontend_origins: str = "http://localhost:3000"
    investigations_per_hour_per_ip: int = 15
    investigations_per_hour_total: int = 100  # global budget guard for the LLM bill
    # How many reverse proxies sit in front of the app (0 locally, 1 on Render).
    # Used to read the real client IP from X-Forwarded-For safely (see main.py).
    trusted_proxy_hops: int = 0

    @property
    def resolved_mcp_url(self) -> str:
        return self.mcp_server_url or f"http://127.0.0.1:{self.port}/mcp/"

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.frontend_origins.split(",") if o.strip()]


settings = Settings()

# The token the in-process agent uses to call its own MCP server (see main.py).
MCP_TOKEN = settings.mcp_auth_token or secrets.token_urlsafe(32)
