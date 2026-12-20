"""PulseRoute configuration settings loaded from environment and .env."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = ROOT_DIR / "data"
TRACES_DIR: Path = ROOT_DIR / "traces"
FRONTEND_DIR: Path = ROOT_DIR / "frontend"

load_dotenv(ROOT_DIR / ".env")

_PLACEHOLDER_PREFIXES = ("your_", "changeme", "example", "placeholder")


def _is_real_secret(value: str | None) -> bool:
    if not value:
        return False
    cleaned = value.strip()
    if not cleaned:
        return False
    lowered = cleaned.lower()
    return not any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _to_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Settings:
    """Application settings resolved from environment variables."""

    def __init__(self) -> None:
        self.ROOT_DIR: Path = ROOT_DIR
        self.DATA_DIR: Path = DATA_DIR
        self.TRACES_DIR: Path = TRACES_DIR
        self.FRONTEND_DIR: Path = FRONTEND_DIR

        # LLM (prefer OpenGateway DeepSeek V4.1 Flash when OPEN_GATEWAY_API_KEY is available)
        og_key = os.getenv("OPEN_GATEWAY_API_KEY", "").strip()
        raw_base = os.getenv("DEEPSEEK_BASE_URL", "").strip()
        raw_model = os.getenv("DEEPSEEK_MODEL", "").strip()
        raw_ds_key = os.getenv("DEEPSEEK_API_KEY", "").strip()

        if _is_real_secret(og_key) and not raw_base:
            self.DEEPSEEK_API_KEY: str = og_key
            self.DEEPSEEK_BASE_URL: str = "https://apis.opengateway.ai/v1"
            self.DEEPSEEK_MODEL: str = raw_model or "deepseek/deepseek-v4.1-flash-eco"
        else:
            self.DEEPSEEK_API_KEY = raw_ds_key
            self.DEEPSEEK_BASE_URL = raw_base or "https://api.deepseek.com/v1"
            self.DEEPSEEK_MODEL = raw_model or "deepseek-v4.1-flash"
        self.AGENT_MODE: str = os.getenv("AGENT_MODE", "auto").strip().lower()

        # OpenGateway Decisions API (typed judgment model, not prose).
        # jev-omni (Korean-strong, multimodal) answers noul/choice/score and
        # replaces keyword heuristics; decider-4b remains the cheapest text-only option.
        self.OPEN_GATEWAY_API_KEY: str = og_key
        decision_key = os.getenv("DECISION_API_KEY", "").strip()
        if not _is_real_secret(decision_key):
            if _is_real_secret(og_key):
                decision_key = og_key
            elif "opengateway" in self.DEEPSEEK_BASE_URL.lower() and _is_real_secret(
                self.DEEPSEEK_API_KEY
            ):
                decision_key = self.DEEPSEEK_API_KEY
        decision_base = os.getenv("DECISION_BASE_URL", "").strip()
        if not decision_base:
            decision_base = (
                self.DEEPSEEK_BASE_URL
                if "opengateway" in self.DEEPSEEK_BASE_URL.lower()
                else "https://apis.opengateway.ai/v1"
            )
        self.DECISION_API_KEY: str = decision_key
        self.DECISION_BASE_URL: str = decision_base.rstrip("/")
        self.DECISION_MODEL: str = (
            os.getenv("DECISION_MODEL", "").strip() or "sionic-ai/jev-omni"
        )
        self.DECISION_FALLBACK_MODEL: str = (
            os.getenv("DECISION_FALLBACK_MODEL", "").strip()
            or "openai/gpt-6-luna"
        )
        self.DECISION_TIMEOUT_SECONDS: float = float(
            os.getenv("DECISION_TIMEOUT_SECONDS", "4")
        )
        self.LLM_TIMEOUT_SECONDS: float = float(
            os.getenv("LLM_TIMEOUT_SECONDS", "30")
        )
        self.LIVE_AGENT_TIMEOUT_SECONDS: float = float(
            os.getenv("LIVE_AGENT_TIMEOUT_SECONDS", "45")
        )
        self.HOOK_AGENT_TIMEOUT_SECONDS: float = float(
            os.getenv("HOOK_AGENT_TIMEOUT_SECONDS", "60")
        )

        # LangSmith
        self.LANGSMITH_TRACING: bool = _to_bool(
            os.getenv("LANGSMITH_TRACING"), default=True
        )
        self.LANGSMITH_API_KEY: str = os.getenv("LANGSMITH_API_KEY", "").strip()
        self.LANGSMITH_PROJECT: str = os.getenv(
            "LANGSMITH_PROJECT", "pulseroute-hackathon-2026"
        ).strip()

        # Routing: auto = Naver when keys exist, else keyless OSRM; mock = local table
        self.ROUTING_MODE: str = os.getenv("ROUTING_MODE", "auto").strip().lower()
        self.NCP_CLIENT_ID: str = os.getenv("NCP_CLIENT_ID", "").strip()
        self.NCP_CLIENT_SECRET: str = os.getenv("NCP_CLIENT_SECRET", "").strip()
        self.OSRM_BASE_URL: str = os.getenv(
            "OSRM_BASE_URL", "https://router.project-osrm.org"
        ).strip().rstrip("/")
        self.NOMINATIM_BASE_URL: str = os.getenv(
            "NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org"
        ).strip().rstrip("/")
        self.ROUTING_HTTP_TIMEOUT: float = float(
            os.getenv("ROUTING_HTTP_TIMEOUT", "7")
        )
        self.USER_AGENT: str = os.getenv(
            "PULSEROUTE_USER_AGENT", "PulseRoute/1.0 (schedule agent demo)"
        ).strip()

        # Server & DB
        self.HOST: str = os.getenv("HOST", "0.0.0.0").strip()
        self.PORT: int = int(os.getenv("PORT", "8000"))
        self.DB_PATH: str = os.getenv("DB_PATH", "pulseroute.db").strip()
        self.AUTH_REQUIRED: bool = _to_bool(os.getenv("AUTH_REQUIRED"), default=False)
        self.CORS_ORIGINS: str = os.getenv("CORS_ORIGINS", "").strip()
        self.HOOK_SHARED_SECRET: str = os.getenv("HOOK_SHARED_SECRET", "").strip()
        # 24/7 event-hook automation daemon
        self.AUTOMATION_ENABLED: bool = _to_bool(
            os.getenv("AUTOMATION_ENABLED"), default=True
        )
        self.AUTOMATION_INTERVAL_SECONDS: float = float(
            os.getenv("AUTOMATION_INTERVAL_SECONDS", "15")
        )
        # Process split: run the daemon inside the API process or in backend.worker.
        # A DB lease guarantees only one process executes automation cycles either way.
        self.EMBEDDED_DAEMON: bool = _to_bool(os.getenv("EMBEDDED_DAEMON"), default=True)
        self.AUTOMATION_LEASE_TTL_SECONDS: float = float(
            os.getenv("AUTOMATION_LEASE_TTL_SECONDS", "45")
        )
        # Durable hook queue (Temporal-style retry/backoff).
        self.HOOK_MAX_ATTEMPTS: int = max(1, int(os.getenv("HOOK_MAX_ATTEMPTS", "3")))
        self.HOOK_RETRY_BASE_SECONDS: float = float(
            os.getenv("HOOK_RETRY_BASE_SECONDS", "15")
        )
        # Intervention feedback: expire unanswered proposals and suppress repeats.
        self.INTERVENTION_IGNORE_AFTER_HOURS: float = float(
            os.getenv("INTERVENTION_IGNORE_AFTER_HOURS", "12")
        )
        self.INTERVENTION_REJECT_COOLDOWN_HOURS: float = float(
            os.getenv("INTERVENTION_REJECT_COOLDOWN_HOURS", "1")
        )
        self.INTERVENTION_IGNORE_COOLDOWN_HOURS: float = float(
            os.getenv("INTERVENTION_IGNORE_COOLDOWN_HOURS", "12")
        )
        # External signals (weather/transit) and push relay
        self.PUSH_WEBHOOK_URL: str = os.getenv("PUSH_WEBHOOK_URL", "").strip()
        self.EXTERNAL_SIGNALS_INTERVAL_MINUTES: float = float(
            os.getenv("EXTERNAL_SIGNALS_INTERVAL_MINUTES", "30")
        )
        self.GOOGLE_CLIENT_ID: str = os.getenv("GOOGLE_CLIENT_ID", "").strip()
        self.GOOGLE_CLIENT_SECRET: str = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()

        self.TRACES_DIR.mkdir(parents=True, exist_ok=True)
        self._configure_langsmith_env()

    def _configure_langsmith_env(self) -> None:
        """Disable remote LangSmith uploads when no valid API key is present."""
        if self.LANGSMITH_TRACING and _is_real_secret(self.LANGSMITH_API_KEY):
            os.environ["LANGSMITH_TRACING"] = "true"
            os.environ["LANGCHAIN_TRACING_V2"] = "true"
            os.environ["LANGSMITH_PROJECT"] = self.LANGSMITH_PROJECT
        else:
            os.environ["LANGSMITH_TRACING"] = "false"
            os.environ["LANGCHAIN_TRACING_V2"] = "false"

    @property
    def resolved_db_path(self) -> Path:
        raw = Path(self.DB_PATH)
        return raw if raw.is_absolute() else self.ROOT_DIR / raw

    @property
    def has_ncp_key(self) -> bool:
        return _is_real_secret(self.NCP_CLIENT_ID) and _is_real_secret(
            self.NCP_CLIENT_SECRET
        )

    @property
    def uses_naver_routing(self) -> bool:
        return self.has_ncp_key and self.ROUTING_MODE in {"auto", "naver"}

    @property
    def uses_osrm_routing(self) -> bool:
        return self.ROUTING_MODE in {"auto", "osrm", "live"} and not self.uses_naver_routing

    @property
    def routing_mode_label(self) -> str:
        if self.uses_naver_routing:
            return "naver"
        if self.uses_osrm_routing:
            return "osrm"
        return "mock"

    @property
    def has_deepseek_key(self) -> bool:
        return _is_real_secret(self.DEEPSEEK_API_KEY)

    @property
    def has_decision_key(self) -> bool:
        return _is_real_secret(self.DECISION_API_KEY)

    @property
    def decision_model_enabled(self) -> bool:
        """Decisions API is live only outside mock mode with a real key."""
        return self.AGENT_MODE != "mock" and self.has_decision_key

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip() and origin.strip() != "*"]

    @property
    def cors_allow_all(self) -> bool:
        return self.CORS_ORIGINS.strip() == "*"


settings = Settings()
