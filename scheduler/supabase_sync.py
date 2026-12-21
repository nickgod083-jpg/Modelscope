"""
Zero-dependency Supabase PostgreSQL sync helper for ModelScope scheduled jobs.

Uses Supabase's built-in PostgREST API (pure Python stdlib urllib.request) so
GitHub Actions runners do NOT need pip installs to keep the live cloud DB fresh.

Security & Free-Tier Guarantees:
- Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from environment / Actions Secrets ONLY.
- Never prints, logs, or commits secret keys.
- Skips cleanly when secrets are not configured (returns status='skipped_unconfigured').
- Respects quota_guard.py safe-stop (returns status='skipped_quota').
- Only upserts public catalog tables (never modifies users, saved_models, watchlists, etc.).
- Writing a run log to update_history also prevents Supabase Free from auto-pausing (7-day rule).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from backend.scheduler.quota_guard import evaluate_quota_status
from backend.services.sqlite_store import SQLiteStore


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _chunks(items: list[dict[str, Any]], size: int = 50) -> list[list[dict[str, Any]]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _rest_request(
    base_url: str,
    service_key: str,
    method: str,
    table_and_query: str,
    payload: Any = None,
    prefer: str = "resolution=merge-duplicates,return=minimal",
    timeout: int = 30,
) -> tuple[int, str]:
    url = f"{base_url.rstrip('/')}/rest/v1/{table_and_query}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _safe_date(val: Any) -> str | None:
    if not val:
        return None
    s = str(val).strip()[:10]
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    return None


def sync_to_supabase(
    store: SQLiteStore,
    job_name: str = "scheduled_sync",
    supabase_url: str | None = None,
    service_role_key: str | None = None,
    db_url: str | None = None,
) -> dict[str, Any]:
    """Sync local SQLite catalog tables into Supabase PostgreSQL via PostgREST or optional psycopg."""
    url = (supabase_url if supabase_url is not None else os.getenv("SUPABASE_URL", "")).strip()
    key = (service_role_key if service_role_key is not None else os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")).strip()
    pg_url = (db_url if db_url is not None else os.getenv("SUPABASE_DB_URL", "")).strip()

    if not url or not key:
        if pg_url:
            return _try_psycopg_sync(store, job_name, pg_url)
        return {
            "status": "skipped_unconfigured",
            "reason": "SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_DB_URL) secrets not set.",
        }

    quota = evaluate_quota_status(sqlite_path=store.db_path)
    if not quota["can_run_collectors"]:
        return {"status": "skipped_quota", "reason": "Free-tier quota safe-stop engaged.", "quota": quota}

    try:
        with store.connect() as conn:
            sources = [
                {
                    "slug": r["slug"],
                    "name": r["name"],
                    "source_type": r["source_type"] if r["source_type"] in ("api", "leaderboard", "official_docs", "manual") else "api",
                    "base_url": r["base_url"],
                    "status": r["status"] if r["status"] in ("healthy", "degraded", "rate_limited", "offline", "quota_paused") else "healthy",
                    "last_checked_at": r["last_checked_at"],
                    "last_success_at": r["last_success_at"],
                    "last_error": r["last_error"],
                    "retry_count": int(r["retry_count"] or 0),
                    "records_fetched": int(r["records_fetched"] or 0),
                    "rate_limit_note": r["rate_limit_note"],
                }
                for r in conn.execute("SELECT * FROM data_sources").fetchall()
            ]

            benchmarks = [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "version": r["version"],
                    "category": r["category"] if r["category"] in ("reasoning", "coding", "math", "knowledge", "instruction", "agentic", "multimodal", "composite") else "coding",
                    "unit": r["unit"] or "%",
                    "methodology": r["methodology"],
                    "evaluation_provider": r["evaluation_provider"],
                    "source_url": r["source_url"],
                    "description": r["description"],
                }
                for r in conn.execute("SELECT * FROM benchmarks").fetchall()
            ]

            models = [
                {
                    "id": r["id"],
                    "canonical_slug": r["canonical_slug"],
                    "name": r["name"],
                    "developer_slug": r["developer_slug"],
                    "hugging_face_id": r["hugging_face_id"],
                    "description": r["description"],
                    "model_type": r["model_type"] if r["model_type"] in ("proprietary", "open_weight") else "proprietary",
                    "license_name": r["license_name"],
                    "commercial_use": None if r["commercial_use"] is None else bool(r["commercial_use"]),
                    "weights_available": bool(r["weights_available"]),
                    "api_available": bool(r["api_available"]),
                    "local_deploy_support": bool(r["local_deploy_support"]),
                    "gguf_available": bool(r["gguf_available"]),
                    "release_date": _safe_date(r["release_date"]),
                    "knowledge_cutoff": r["knowledge_cutoff"],
                    "official_url": r["official_url"],
                    "review_status": r["review_status"] if r["review_status"] in ("approved", "pending", "rejected") else "approved",
                    "popularity_downloads": r["popularity_downloads"],
                    "popularity_likes": r["popularity_likes"],
                    "updated_at": r["updated_at"] or _now(),
                }
                for r in conn.execute("SELECT * FROM models").fetchall()
            ]

            specs = [
                {
                    "model_id": r["model_id"],
                    "architecture": r["architecture"],
                    "total_params_b": r["total_params_b"],
                    "active_params_b": r["active_params_b"],
                    "num_experts": r["num_experts"],
                    "active_experts": None,
                    "context_window": r["context_window"],
                    "max_output_tokens": r["max_output_tokens"],
                    "input_modalities": json.loads(r["input_modalities"] or '["text"]'),
                    "output_modalities": json.loads(r["output_modalities"] or '["text"]'),
                    "tool_calling": None if r["tool_calling"] is None else bool(r["tool_calling"]),
                    "structured_output": None if r["structured_output"] is None else bool(r["structured_output"]),
                    "reasoning_mode": None if r["reasoning_mode"] is None else bool(r["reasoning_mode"]),
                    "tokenizer": r["tokenizer"],
                }
                for r in conn.execute("SELECT * FROM specifications").fetchall()
            ]

            latest_prices = [
                dict(r)
                for r in conn.execute("SELECT * FROM pricing WHERE is_latest = 1").fetchall()
            ]

            bench_rows = [
                {
                    "benchmark_id": r["benchmark_id"],
                    "model_id": r["model_id"],
                    "model_name_raw": r["model_name_raw"],
                    "score": r["score"],
                    "benchmark_version": r["benchmark_version"],
                    "provenance": r["provenance"] if r["provenance"] in ("independent", "provider", "community", "unavailable") else "community",
                    "evaluation_date": _safe_date(r["evaluation_date"]),
                    "agent_harness": r["agent_harness"],
                    "cost_usd": r["cost_usd"],
                    "source_name": r["source_name"],
                    "source_url": r["source_url"],
                    "is_verified": bool(r["is_verified"]),
                }
                for r in conn.execute("SELECT * FROM benchmark_results").fetchall()
            ]

        # 1. Upsert catalog tables (preserves user FKs!)
        if sources:
            _rest_request(url, key, "POST", "data_sources?on_conflict=slug", sources)
        if benchmarks:
            _rest_request(url, key, "POST", "benchmarks?on_conflict=id", benchmarks)
        for batch in _chunks(models, 50):
            _rest_request(url, key, "POST", "models?on_conflict=id", batch)
        for batch in _chunks(specs, 50):
            _rest_request(url, key, "POST", "specifications?on_conflict=model_id", batch)

        # 2. Append-only pricing sync (only insert when latest price differs from remote)
        remote_prices: dict[str, tuple[Any, Any]] = {}
        try:
            _, body = _rest_request(
                url,
                key,
                "GET",
                "pricing?select=model_id,input_price_per_1m,output_price_per_1m&is_latest=eq.true&limit=2000",
                prefer="return=representation",
            )
            for row in json.loads(body or "[]"):
                remote_prices[row["model_id"]] = (
                    float(row["input_price_per_1m"]) if row["input_price_per_1m"] is not None else None,
                    float(row["output_price_per_1m"]) if row["output_price_per_1m"] is not None else None,
                )
        except Exception:
            remote_prices = {}

        to_insert_prices = []
        changed_ids = []
        for lp in latest_prices:
            in_p = float(lp["input_price_per_1m"]) if lp["input_price_per_1m"] is not None else None
            out_p = float(lp["output_price_per_1m"]) if lp["output_price_per_1m"] is not None else None
            cur = remote_prices.get(lp["model_id"])
            if cur == (in_p, out_p):
                continue
            if lp["model_id"] in remote_prices:
                changed_ids.append(lp["model_id"])
            to_insert_prices.append({
                "model_id": lp["model_id"],
                "provider_slug": lp.get("provider_slug") or "openrouter",
                "pricing_unit": lp.get("pricing_unit") or "usd_per_1m_tokens",
                "input_price_per_1m": in_p,
                "output_price_per_1m": out_p,
                "cached_input_per_1m": lp.get("cached_input_per_1m"),
                "cache_write_per_1m": lp.get("cache_write_per_1m"),
                "reasoning_per_1m": lp.get("reasoning_per_1m"),
                "image_price": lp.get("image_price"),
                "audio_price_per_1m": lp.get("audio_price_per_1m"),
                "is_free_tier": bool(lp.get("is_free_tier")),
                "effective_date": _safe_date(lp.get("effective_date")) or _now()[:10],
                "source_name": lp.get("source_name") or "OpenRouter API",
                "is_latest": True,
            })

        for batch_ids in _chunks([{"id": mid} for mid in changed_ids], 50):
            in_list = ",".join(urllib.parse.quote(x["id"], safe="") for x in batch_ids)
            _rest_request(url, key, "PATCH", f"pricing?model_id=in.({in_list})&is_latest=eq.true", {"is_latest": False})
        for batch in _chunks(to_insert_prices, 50):
            _rest_request(url, key, "POST", "pricing", batch, prefer="return=minimal")

        # 3. Sync benchmark results without duplicating existing (benchmark_id, model_name_raw, evaluation_date)
        existing_bench_keys: set[tuple[str, str, str | None]] = set()
        try:
            _, body = _rest_request(
                url,
                key,
                "GET",
                "benchmark_results?select=benchmark_id,model_name_raw,evaluation_date&limit=5000",
                prefer="return=representation",
            )
            for row in json.loads(body or "[]"):
                existing_bench_keys.add((row["benchmark_id"], row["model_name_raw"], row.get("evaluation_date")))
        except Exception:
            existing_bench_keys = set()

        new_benches = [
            b
            for b in bench_rows
            if (b["benchmark_id"], b["model_name_raw"], b.get("evaluation_date")) not in existing_bench_keys
        ]
        for batch in _chunks(new_benches, 50):
            _rest_request(url, key, "POST", "benchmark_results", batch, prefer="return=minimal")

        # 4. Log sync run to keep Supabase Free awake
        _rest_request(
            url,
            key,
            "POST",
            "update_history",
            {
                "job_name": f"{job_name}:supabase_sync",
                "source_slug": "github-actions",
                "status": "success",
                "models_added": 0,
                "models_updated": len(models),
                "prices_changed": len(to_insert_prices),
                "benchmarks_added": len(new_benches),
                "duplicates_skipped": len(bench_rows) - len(new_benches),
                "duration_ms": 0,
            },
            prefer="return=minimal",
        )

        return {
            "status": "success",
            "method": "postgrest",
            "models_synced": len(models),
            "specs_synced": len(specs),
            "prices_inserted": len(to_insert_prices),
            "benchmarks_inserted": len(new_benches),
        }
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        return {"status": "failed", "http_status": exc.code, "error": detail}
    except Exception as exc:
        return {"status": "failed", "error": str(exc)[:300]}


def _try_psycopg_sync(store: SQLiteStore, job_name: str, pg_url: str) -> dict[str, Any]:
    """Optional direct PostgreSQL sync when SUPABASE_DB_URL is set and psycopg is installed."""
    try:
        import psycopg  # type: ignore
    except ImportError:
        return {
            "status": "skipped_missing_driver",
            "reason": "SUPABASE_DB_URL is set, but psycopg is not installed. Prefer SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY for zero-dependency sync.",
        }

    with store.connect() as sconn:
        models = [dict(r) for r in sconn.execute("SELECT * FROM models").fetchall()]
        specs = [dict(r) for r in sconn.execute("SELECT * FROM specifications").fetchall()]
        sources = [dict(r) for r in sconn.execute("SELECT * FROM data_sources").fetchall()]

    with psycopg.connect(pg_url) as pconn:
        with pconn.cursor() as cur:
            for s in sources:
                cur.execute(
                    """INSERT INTO public.data_sources (slug, name, source_type, base_url, status, records_fetched, rate_limit_note)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (slug) DO UPDATE SET status=EXCLUDED.status, records_fetched=EXCLUDED.records_fetched, last_checked_at=now()""",
                    (s["slug"], s["name"], s["source_type"], s["base_url"], s["status"], s["records_fetched"], s["rate_limit_note"]),
                )
            for m in models:
                cur.execute(
                    """INSERT INTO public.models (id, canonical_slug, name, developer_slug, hugging_face_id, description, model_type, license_name, weights_available, api_available, local_deploy_support, gguf_available, release_date, official_url, review_status, popularity_downloads, popularity_likes)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, description=COALESCE(EXCLUDED.description, public.models.description), license_name=COALESCE(EXCLUDED.license_name, public.models.license_name), gguf_available=EXCLUDED.gguf_available OR public.models.gguf_available, popularity_downloads=COALESCE(EXCLUDED.popularity_downloads, public.models.popularity_downloads), popularity_likes=COALESCE(EXCLUDED.popularity_likes, public.models.popularity_likes), updated_at=now()""",
                    (
                        m["id"], m["canonical_slug"], m["name"], m["developer_slug"], m["hugging_face_id"], m["description"],
                        m["model_type"], m["license_name"], bool(m["weights_available"]), bool(m["api_available"]),
                        bool(m["local_deploy_support"]), bool(m["gguf_available"]), _safe_date(m["release_date"]),
                        m["official_url"], m["review_status"], m["popularity_downloads"], m["popularity_likes"],
                    ),
                )
            for sp in specs:
                cur.execute(
                    """INSERT INTO public.specifications (model_id, architecture, total_params_b, active_params_b, context_window, max_output_tokens, input_modalities, output_modalities, tool_calling, structured_output, reasoning_mode, tokenizer)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (model_id) DO UPDATE SET context_window=COALESCE(EXCLUDED.context_window, public.specifications.context_window), max_output_tokens=COALESCE(EXCLUDED.max_output_tokens, public.specifications.max_output_tokens), updated_at=now()""",
                    (
                        sp["model_id"], sp["architecture"], sp["total_params_b"], sp["active_params_b"],
                        sp["context_window"], sp["max_output_tokens"],
                        json.loads(sp["input_modalities"] or '["text"]'),
                        json.loads(sp["output_modalities"] or '["text"]'),
                        None if sp["tool_calling"] is None else bool(sp["tool_calling"]),
                        None if sp["structured_output"] is None else bool(sp["structured_output"]),
                        None if sp["reasoning_mode"] is None else bool(sp["reasoning_mode"]),
                        sp["tokenizer"],
                    ),
                )
            cur.execute(
                "INSERT INTO public.update_history (job_name, source_slug, status, models_updated) VALUES (%s, 'github-actions-pg', 'success', %s)",
                (f"{job_name}:supabase_pg_sync", len(models)),
            )
        pconn.commit()
    return {"status": "success", "method": "psycopg", "models_synced": len(models), "specs_synced": len(specs)}
