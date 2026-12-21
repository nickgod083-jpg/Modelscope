"""SWE-bench public leaderboard collector (separates subsets & provenance strictly)."""

from __future__ import annotations

import time
from typing import Any

from backend.collectors.base import BaseCollector, CollectorResult
from backend.config import settings


def normalize_swebench_results(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse SWE-bench leaderboards.json keeping Verified/Lite/Test/Multilingual/Multimodal separate."""
    results: list[dict[str, Any]] = []
    for lb in payload.get("leaderboards") or []:
        lb_name = str(lb.get("name") or "").strip()
        if not lb_name:
            continue
        bench_id = f"swe-bench-{lb_name.lower().replace(' ', '-')}"
        for entry in lb.get("results") or []:
            score_raw = entry.get("resolved")
            score = float(score_raw) if score_raw is not None else None
            checked = bool(entry.get("checked"))
            site_raw = entry.get("site")
            if isinstance(site_raw, list):
                source_url = str(site_raw[0]) if site_raw else "https://www.swebench.com/"
            else:
                source_url = str(site_raw) if site_raw else "https://www.swebench.com/"
            cost_raw = entry.get("cost")
            try:
                cost_usd = float(cost_raw) if cost_raw not in (None, "", "N/A") else None
            except (TypeError, ValueError):
                cost_usd = None
            results.append({
                "benchmark_id": bench_id,
                "benchmark_name": f"SWE-bench {lb_name}",
                "benchmark_version": lb_name,
                "model_name_raw": str(entry.get("model_display") or entry.get("name") or "Unknown"),
                "submission_name": str(entry.get("name") or ""),
                "model_org": str(entry.get("model_org") or ""),
                "score": round(score, 2) if score is not None else None,
                "provenance": "independent" if checked else "community",
                "is_verified": checked,
                "is_open_weight": bool(entry.get("os_model")),
                "evaluation_date": str(entry.get("date") or "")[:10] or None,
                "agent_harness": str(entry.get("agent") or ""),
                "cost_usd": cost_usd,
                "source_name": "SWE-bench Official Leaderboard",
                "source_url": source_url,
            })
    return results


class SWEBenchCollector(BaseCollector):
    source_slug = "swebench"
    source_name = "SWE-bench Public Leaderboard"
    base_url = settings.swebench_leaderboard_url

    def collect(self, use_cache: bool = True) -> CollectorResult:
        t0 = time.time()
        try:
            payload, from_cache = self.fetch_json(self.base_url, use_cache=use_cache)
            if not isinstance(payload, dict) or not payload.get("leaderboards"):
                return CollectorResult(
                    source_slug=self.source_slug,
                    status="failed",
                    error_message="SWE-bench returned empty payload; existing records preserved.",
                    duration_ms=int((time.time() - t0) * 1000),
                )
            records = normalize_swebench_results(payload)
            unique, skipped = self.deduplicate_by_key(
                records,
                lambda r: (r["benchmark_id"], r["submission_name"].lower(), r["evaluation_date"]),
            )
            return CollectorResult(
                source_slug=self.source_slug,
                status="success",
                records=unique,
                from_cache=from_cache,
                duration_ms=int((time.time() - t0) * 1000),
                duplicates_skipped=skipped,
            )
        except Exception as exc:
            return CollectorResult(
                source_slug=self.source_slug,
                status="failed",
                error_message=str(exc),
                duration_ms=int((time.time() - t0) * 1000),
            )
