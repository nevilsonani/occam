"""Configuration, and the rules about what a safe production configuration is.

Everything is read from the environment with an `OCCAM_` prefix. The settings
object is built once and cached, so configuration cannot drift between two
parts of a running process.

`production_problems()` is the important part of this module: it turns "is this
deployment safe" into a list of strings that the CLI exits non-zero on and CI
asserts. A warning in a log nobody reads is not a control.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Any
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PLACEHOLDER_SECRET = "change-me-in-production"
MINIMUM_SECRET_LENGTH = 32

# libpq understands these; asyncpg does not and raises on them. Managed
# providers (Neon, Supabase, RDS) put them in the URL they hand you, so we
# strip them here and apply TLS through connect args instead of asking the
# operator to edit a string they were told to paste verbatim.
_LIBPQ_ONLY_PARAMS = frozenset({"sslmode", "channel_binding", "sslrootcert", "options"})


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class ReasoningProvider(StrEnum):
    """Which engine serves reasoning requests by default.

    `DETERMINISTIC` needs no network and no key, which is why it is the
    default: the system must run end to end on a laptop and in CI. See ADR-005.
    """

    DETERMINISTIC = "deterministic"
    LOCAL = "local"
    ANTHROPIC = "anthropic"
    OPENAI = "openai"


class EmbeddingProvider(StrEnum):
    HASHING = "hashing"
    SENTENCE_TRANSFORMERS = "sentence_transformers"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OCCAM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # -- Service identity ---------------------------------------------------
    service_name: str = "occam-api"
    environment: Environment = Environment.DEVELOPMENT
    debug: bool = False
    version: str = "1.0.0"

    # -- HTTP ---------------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 8000
    root_path: str = ""

    # `NoDecode` is load-bearing. pydantic-settings JSON-decodes complex field
    # types *before* any validator runs, so a plain comma-separated value --
    # the form every deployment guide and compose file uses -- raises at import
    # time with an opaque JSON error. Opting out lets `_split_csv` accept both.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    trusted_hosts: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["*"])
    max_request_bytes: int = 4 * 1024 * 1024

    # -- Security -----------------------------------------------------------
    secret_key: str = PLACEHOLDER_SECRET
    access_token_minutes: int = 30
    refresh_token_days: int = 14
    bcrypt_rounds: int = 12

    # -- Storage ------------------------------------------------------------
    database_url: str = "sqlite+aiosqlite:///./occam.db"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_seconds: int = 30
    db_echo: bool = False
    redis_url: str | None = None

    # -- Reasoning ----------------------------------------------------------
    reasoning_provider: ReasoningProvider = ReasoningProvider.DETERMINISTIC
    reasoning_fallback_chain: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["deterministic"]
    )
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-5"
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    reasoning_timeout_seconds: float = 30.0
    reasoning_max_retries: int = 2

    # -- Embeddings ---------------------------------------------------------
    embedding_provider: EmbeddingProvider = EmbeddingProvider.HASHING
    embedding_dimensions: int = 384
    sentence_transformers_model: str = "all-MiniLM-L6-v2"

    # -- Investigation budgets ----------------------------------------------
    # Three independent ceilings, checked in one guard. See ADR-008.
    max_investigation_steps: int = 20
    max_investigation_tokens: int = 60_000
    max_investigation_seconds: float = 120.0
    max_hypotheses_per_round: int = 5
    min_confidence_to_report: float = 0.35

    # -- Telemetry ingest ---------------------------------------------------
    log_template_similarity: float = 0.5
    log_template_max_depth: int = 4
    baseline_window_multiplier: int = 6
    max_log_events_per_batch: int = 5_000

    # -- Retrieval ----------------------------------------------------------
    retrieval_candidates: int = 60
    retrieval_top_k: int = 12
    hybrid_lexical_weight: float = 0.5

    # -- Rate limiting and cost ---------------------------------------------
    rate_limit_per_minute: int = 600
    rate_limit_burst: int = 120
    auth_rate_limit_per_minute: int = 12
    tenant_daily_token_budget: int = 2_000_000

    # -- Background work ----------------------------------------------------
    embed_worker: bool = True
    worker_concurrency: int = 4
    job_lease_seconds: int = 120
    job_max_attempts: int = 5

    # -- Logging ------------------------------------------------------------
    log_level: str = "INFO"
    log_format: str = "json"

    @field_validator("cors_origins", "trusted_hosts", "reasoning_fallback_chain", mode="before")
    @classmethod
    def _split_csv(cls, value: Any) -> Any:
        """Accept a CSV string, a JSON array, or an actual list.

        All three forms appear in the wild: compose files write CSV, Kubernetes
        manifests often write JSON, and tests pass lists. Handling the decode
        here rather than relying on pydantic-settings is what `NoDecode` above
        buys us.
        """
        if value is None or isinstance(value, list):
            return value
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            import json

            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                pass
            else:
                if isinstance(decoded, list):
                    return [str(item).strip() for item in decoded if str(item).strip()]
        return [part.strip() for part in text.split(",") if part.strip()]

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalise_database_url(cls, value: Any) -> Any:
        """Accept the connection string a provider hands you, unchanged.

        Rewrites `postgres://` and `postgresql://` to the asyncpg driver and
        drops libpq-only query parameters. An operator who has to hand-edit a
        connection string will eventually hand-edit it wrong.
        """
        if not isinstance(value, str) or not value:
            return value

        url = value.strip()
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]

        if "+asyncpg" not in url or "?" not in url:
            return url

        parts = urlsplit(url)
        kept = [
            pair
            for pair in parts.query.split("&")
            if pair and pair.split("=", 1)[0].lower() not in _LIBPQ_ONLY_PARAMS
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(kept), parts.fragment))

    @field_validator("log_format")
    @classmethod
    def _known_log_format(cls, value: str) -> str:
        if value not in {"json", "console"}:
            raise ValueError("log_format must be 'json' or 'console'")
        return value

    @field_validator("hybrid_lexical_weight", "log_template_similarity")
    @classmethod
    def _unit_interval(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("must be between 0 and 1 inclusive")
        return value

    # -- Derived ------------------------------------------------------------

    @property
    def uses_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def uses_postgres(self) -> bool:
        return "postgresql" in self.database_url

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @property
    def sync_database_url(self) -> str:
        """The same database through a synchronous driver, for Alembic.

        Derived rather than configured: two URLs that can disagree is a way to
        run migrations against the wrong database.
        """
        url = self.database_url
        if url.startswith("sqlite+aiosqlite"):
            return url.replace("sqlite+aiosqlite", "sqlite")
        if url.startswith("postgresql+asyncpg"):
            return url.replace("postgresql+asyncpg", "postgresql+psycopg2")
        return url

    def redacted_database_url(self) -> str:
        """The URL with the password removed, safe to print.

        Terminals get screenshotted and pasted into issues.
        """
        try:
            parts = urlsplit(self.database_url)
        except ValueError:
            return "<unparseable>"
        if not parts.hostname:
            return self.database_url
        userinfo = ""
        if parts.username:
            userinfo = parts.username + (":***" if parts.password else "") + "@"
        port = f":{parts.port}" if parts.port else ""
        return urlunsplit((parts.scheme, f"{userinfo}{parts.hostname}{port}", parts.path, "", ""))

    def reasoning_chain(self) -> list[str]:
        """The ordered engines to try, always terminating in `deterministic`.

        The terminal entry is appended rather than required, because a chain
        whose last entry can fail for lack of a network is not a fallback
        chain -- it is a list of things that can all go wrong at once.
        """
        chain = [self.reasoning_provider.value]
        for name in self.reasoning_fallback_chain:
            if name and name not in chain:
                chain.append(name)
        if ReasoningProvider.DETERMINISTIC.value not in chain:
            chain.append(ReasoningProvider.DETERMINISTIC.value)
        return chain

    def production_problems(self) -> list[str]:
        """Everything wrong with this configuration for production use.

        Empty list means safe to deploy. The CLI exits non-zero on any entry
        and CI asserts that a placeholder secret fails the pipeline.
        """
        problems: list[str] = []

        if self.secret_key == PLACEHOLDER_SECRET:
            problems.append("OCCAM_SECRET_KEY is still the placeholder value")
        elif len(self.secret_key) < MINIMUM_SECRET_LENGTH:
            problems.append(
                f"OCCAM_SECRET_KEY is shorter than {MINIMUM_SECRET_LENGTH} characters"
            )

        if self.uses_sqlite:
            problems.append("SQLite is not a production database; set OCCAM_DATABASE_URL")

        if "*" in self.cors_origins:
            problems.append("OCCAM_CORS_ORIGINS contains '*'; list real origins")

        if "*" in self.trusted_hosts:
            problems.append("OCCAM_TRUSTED_HOSTS contains '*'; list real hostnames")

        if self.debug:
            problems.append("OCCAM_DEBUG is enabled")

        # A provider named but unreachable is the dishonesty ADR-004 exists to
        # prevent: the deployment would silently serve deterministic results
        # while claiming to be model-backed.
        if self.reasoning_provider is ReasoningProvider.ANTHROPIC and not self.anthropic_api_key:
            problems.append("reasoning_provider=anthropic but OCCAM_ANTHROPIC_API_KEY is unset")
        if self.reasoning_provider is ReasoningProvider.OPENAI and not self.openai_api_key:
            problems.append("reasoning_provider=openai but OCCAM_OPENAI_API_KEY is unset")

        return problems


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings. Tests use this; application code must not."""
    get_settings.cache_clear()
