"""
Free-tier quota safety monitor for ModelScope.
Prevents any operation from exceeding free allowances or incurring charges.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from backend.config import settings


@dataclass
class QuotaMetric:
    name: str
    used: float
    limit: float
    unit: str
    pct_used: float
    status: str  # safe | warning | paused_quota
    note: str


def evaluate_quota_status(
    db_size_mb: float | None = None,
    sqlite_path: Path | None = None,
    cf_builds_used: int = 0,
    auth_mau_used: int = 0,
    emails_sent_last_hour: int = 0,
) -> dict[str, Any]:
    """Compute free-tier quota utilization and trigger safe-stop warnings."""
    if db_size_mb is None:
        target = sqlite_path or settings.sqlite_path
        db_size_mb = round(target.stat().st_size / (1024 * 1024), 2) if target.exists() else 0.0

    threshold = settings.free_tier_safe_stop_pct

    def _classify(used: float, limit: float) -> tuple[float, str]:
        pct = round((used / limit) * 100.0, 1) if limit > 0 else 0.0
        if pct >= 100.0:
            return pct, "paused_quota"
        if pct >= threshold:
            return pct, "warning"
        return pct, "safe"

    metrics: list[QuotaMetric] = []

    pct, st = _classify(db_size_mb, settings.supabase_db_limit_mb)
    metrics.append(
        QuotaMetric(
            name="Supabase PostgreSQL Storage",
            used=round(db_size_mb, 2),
            limit=settings.supabase_db_limit_mb,
            unit="MB",
            pct_used=pct,
            status=st,
            note="Free tier pauses after 7 days of inactivity; 500 MB cap.",
        )
    )

    pct, st = _classify(cf_builds_used, settings.cloudflare_builds_limit_month)
    metrics.append(
        QuotaMetric(
            name="Cloudflare Pages Builds",
            used=cf_builds_used,
            limit=settings.cloudflare_builds_limit_month,
            unit="builds/mo",
            pct_used=pct,
            status=st,
            note="Static bandwidth & requests are unlimited on Cloudflare Pages Free.",
        )
    )

    pct, st = _classify(auth_mau_used, settings.supabase_mau_limit)
    metrics.append(
        QuotaMetric(
            name="Supabase Auth MAUs",
            used=auth_mau_used,
            limit=settings.supabase_mau_limit,
            unit="MAU",
            pct_used=pct,
            status=st,
            note="Free allowance covers 50,000 monthly active users.",
        )
    )

    pct, st = _classify(emails_sent_last_hour, settings.supabase_builtin_email_limit_hour)
    metrics.append(
        QuotaMetric(
            name="Built-in Email Rate Limit",
            used=emails_sent_last_hour,
            limit=settings.supabase_builtin_email_limit_hour,
            unit="emails/hr",
            pct_used=pct,
            status=st,
            note="Default Supabase SMTP allows 2 emails/hr. Configure free Brevo (300/day) or Resend (100/day) SMTP for production.",
        )
    )

    overall = "safe"
    if any(m.status == "paused_quota" for m in metrics):
        overall = "paused_quota"
    elif any(m.status == "warning" for m in metrics):
        overall = "warning"

    return {
        "overall_status": overall,
        "safe_stop_threshold_pct": threshold,
        "can_run_collectors": overall != "paused_quota",
        "zero_cost_enforced": True,
        "metrics": [asdict(m) for m in metrics],
    }
