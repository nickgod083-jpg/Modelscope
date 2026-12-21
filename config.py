"""ModelScope configuration — strict zero-cost defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"
FRONTEND_DATA_DIR = FRONTEND_DIR / "data"


def _load_dotenv_if_present() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv_if_present()


@dataclass(frozen=True)
class Settings:
    env: str = os.getenv("MODELSCOPE_ENV", "development")
    host: str = os.getenv("MODELSCOPE_HOST", "127.0.0.1")
    port: int = int(os.getenv("MODELSCOPE_PORT", "8000"))

    database_url: str = os.getenv("DATABASE_URL", f"sqlite:///{(DATA_DIR / 'modelscope.db').as_posix()}")
    sqlite_path: Path = field(default_factory=lambda: DATA_DIR / "modelscope.db")

    supabase_url: str = os.getenv("SUPABASE_URL", "")
    supabase_anon_key: str = os.getenv("SUPABASE_ANON_KEY", "")
    supabase_service_role_key: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    supabase_db_url: str = os.getenv("SUPABASE_DB_URL", "")

    secret_key: str = os.getenv("MODELSCOPE_SECRET_KEY", "dev-only-change-in-production-modelscope")
    admin_emails: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            e.strip().lower()
            for e in os.getenv("MODELSCOPE_ADMIN_EMAILS", "admin@modelscope.local").split(",")
            if e.strip()
        )
    )

    openrouter_api_base: str = os.getenv("OPENROUTER_API_BASE", "https://openrouter.ai/api/v1")
    huggingface_api_base: str = os.getenv("HUGGINGFACE_API_BASE", "https://huggingface.co/api")
    hf_token: str = os.getenv("HF_TOKEN", "")
    swebench_leaderboard_url: str = os.getenv(
        "SWEBENCH_LEADERBOARD_URL",
        "https://raw.githubusercontent.com/SWE-bench/swe-bench.github.io/master/data/leaderboards.json",
    )

    collector_cache_ttl_seconds: int = int(os.getenv("COLLECTOR_CACHE_TTL_SECONDS", "3600"))
    collector_max_retries: int = int(os.getenv("COLLECTOR_MAX_RETRIES", "3"))
    collector_timeout_seconds: int = int(os.getenv("COLLECTOR_TIMEOUT_SECONDS", "25"))
    collector_rate_limit_delay: float = float(os.getenv("COLLECTOR_RATE_LIMIT_DELAY_SECONDS", "0.5"))

    free_tier_safe_stop_pct: float = float(os.getenv("FREE_TIER_SAFE_STOP_PCT", "85"))
    supabase_db_limit_mb: float = float(os.getenv("SUPABASE_DB_LIMIT_MB", "500"))
    cloudflare_builds_limit_month: int = int(os.getenv("CLOUDFLARE_BUILDS_LIMIT_MONTH", "500"))
    supabase_mau_limit: int = int(os.getenv("SUPABASE_MAU_LIMIT", "50000"))
    supabase_builtin_email_limit_hour: int = int(os.getenv("SUPABASE_BUILTIN_EMAIL_LIMIT_HOUR", "2"))


settings = Settings()
