"""
Scheduled data-collection CLI jobs for ModelScope.
Invoked by GitHub Actions workflows or manually by an administrator.

Usage:
  python -m backend.scheduler.jobs discover_models
  python -m backend.scheduler.jobs update_pricing
  python -m backend.scheduler.jobs update_benchmarks
  python -m backend.scheduler.jobs reconcile_db
  python -m backend.scheduler.jobs data_quality_check
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone

from backend.collectors.huggingface import HuggingFaceCollector
from backend.collectors.openrouter import OpenRouterCollector
from backend.collectors.swebench import SWEBenchCollector
from backend.config import FRONTEND_DATA_DIR
from backend.scheduler.quota_guard import evaluate_quota_status
from backend.scheduler.supabase_sync import sync_to_supabase
from backend.services.sqlite_store import SQLiteStore


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _record_run(store: SQLiteStore, job_name: str, source_slug: str, status: str, added=0, updated=0, prices=0, benches=0, dups=0, duration_ms=0, error=None) -> None:
    now = _now()
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO update_history
            (job_name, source_slug, status, models_added, models_updated, prices_changed, benchmarks_added, duplicates_skipped, duration_ms, error_message, started_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (job_name, source_slug, status, added, updated, prices, benches, dups, duration_ms, error, now),
        )
        conn.execute(
            """UPDATE data_sources SET last_checked_at = ?,
            last_success_at = CASE WHEN ? = 'success' THEN ? ELSE last_success_at END,
            status = CASE WHEN ? = 'success' THEN 'healthy' WHEN ? = 'skipped_quota' THEN 'quota_paused' ELSE 'degraded' END,
            last_error = ?,
            records_fetched = CASE WHEN ? > 0 THEN ? ELSE records_fetched END
            WHERE slug = ?""",
            (now, status, now, status, status, error, added + updated + benches, added + updated + benches, source_slug),
        )


def _ensure_default_metadata(store: SQLiteStore) -> None:
    now = _now()
    with store.connect() as conn:
        sources = [
            ("openrouter", "OpenRouter Public Models API", "api", "https://openrouter.ai/api/v1/models", "healthy", now, "Public catalog endpoint, no API key required."),
            ("huggingface", "Hugging Face Hub Public API", "api", "https://huggingface.co/api/models", "healthy", now, "Anonymous public read API (optional free HF_TOKEN)."),
            ("swebench", "SWE-bench Official Leaderboard", "leaderboard", "https://raw.githubusercontent.com/SWE-bench/swe-bench.github.io/master/data/leaderboards.json", "healthy", now, "Subsets kept strictly separate."),
            ("official_labs", "Official Provider Docs & Releases", "official_docs", "https://openai.com | https://anthropic.com | https://ai.google.dev | https://deepseek.com", "healthy", now, "Manual/RSS verification for major releases."),
        ]
        for s in sources:
            conn.execute(
                """INSERT OR IGNORE INTO data_sources
                (slug, name, source_type, base_url, status, last_checked_at, rate_limit_note)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                s,
            )
        benchmarks = [
            ("swe-bench-verified", "SWE-bench Verified", "Verified (500 subset)", "coding", "%", "Human-validated 500-problem subset of real GitHub issues. Pass@1 resolution rate.", "SWE-bench Team", "https://www.swebench.com/", "Real-world software engineering issue resolution benchmark."),
            ("swe-bench-lite", "SWE-bench Lite", "Lite (300 subset)", "coding", "%", "300-instance streamlined subset for faster evaluation.", "SWE-bench Team", "https://www.swebench.com/", "Streamlined GitHub issue resolution subset."),
            ("swe-bench-test", "SWE-bench Full Test", "Test (2,294)", "coding", "%", "Full 2,294-problem SWE-bench evaluation set.", "SWE-bench Team", "https://www.swebench.com/", "Full test split across Python repositories."),
            ("swe-bench-multilingual", "SWE-bench Multilingual", "Multilingual", "coding", "%", "Multi-language real repository issue resolution.", "SWE-bench Team", "https://www.swebench.com/", "Non-Python repository software engineering tasks."),
            ("swe-bench-multimodal", "SWE-bench Multimodal", "Multimodal", "multimodal", "%", "Issue resolution requiring visual/UI context.", "SWE-bench Team", "https://www.swebench.com/", "Visual web/frontend repository issue resolution."),
        ]
        for b in benchmarks:
            conn.execute(
                """INSERT OR IGNORE INTO benchmarks
                (id, name, version, category, unit, methodology, evaluation_provider, source_url, description)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                b,
            )


def bootstrap_store_from_catalog(store: SQLiteStore) -> int:
    """
    When running on a fresh GitHub Actions runner (where data/*.db is gitignored),
    hydrate SQLite from the committed frontend/data/catalog.json so partial jobs
    never drop previously tracked models or benchmarks.
    """
    _ensure_default_metadata(store)
    with store.connect() as conn:
        existing_count = conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]
    if existing_count > 0:
        return 0

    catalog_path = FRONTEND_DATA_DIR / "catalog.json"
    if not catalog_path.exists():
        return 0

    try:
        cat = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception:
        return 0

    restored = 0
    now = _now()
    with store.connect() as conn:
        for b in (cat.get("benchmarks") or []):
            if not b.get("id"):
                continue
            conn.execute(
                """INSERT OR IGNORE INTO benchmarks
                (id, name, version, category, unit, methodology, evaluation_provider, source_url, description)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    b["id"], b.get("name") or b["id"], b.get("version") or "v1",
                    b.get("category") or "coding", b.get("unit") or "%",
                    b.get("methodology") or "", b.get("evaluation_provider") or "Public",
                    b.get("source_url"), b.get("description"),
                ),
            )

        for m in (cat.get("models") or []):
            if not m.get("id"):
                continue
            rec = {
                **m,
                "pricing": {
                    "input_price_per_1m": m.get("input_price_per_1m"),
                    "output_price_per_1m": m.get("output_price_per_1m"),
                    "cached_input_per_1m": m.get("cached_input_per_1m"),
                    "reasoning_per_1m": m.get("reasoning_per_1m"),
                    "image_price": m.get("image_price"),
                    "audio_price_per_1m": m.get("audio_price_per_1m"),
                    "is_free_tier": m.get("is_free_tier", False),
                    "source_name": m.get("pricing_source") or "OpenRouter API",
                    "effective_date": m.get("pricing_effective_date"),
                },
            }
            if store.upsert_model_record(conn, rec) == "added":
                restored += 1

        lbs = cat.get("leaderboards") or {}
        for bid, lb in lbs.items():
            for r in (lb.get("results") or []):
                if not r.get("model_name_raw"):
                    continue
                exists = conn.execute(
                    "SELECT id FROM benchmark_results WHERE benchmark_id=? AND model_name_raw=? AND COALESCE(evaluation_date,'')=?",
                    (bid, r["model_name_raw"], r.get("evaluation_date") or ""),
                ).fetchone()
                if not exists:
                    conn.execute(
                        """INSERT INTO benchmark_results
                        (benchmark_id, model_id, model_name_raw, model_org, score, benchmark_version, provenance, evaluation_date, agent_harness, cost_usd, source_name, source_url, is_verified, is_open_weight, recorded_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            bid, r.get("model_id"), r["model_name_raw"], r.get("model_org"),
                            r.get("score"), r.get("benchmark_version") or bid,
                            r.get("provenance") or "community", r.get("evaluation_date"),
                            r.get("agent_harness"), r.get("cost_usd"),
                            r.get("source_name") or "SWE-bench Official Leaderboard",
                            r.get("source_url"), int(bool(r.get("is_verified"))),
                            int(bool(r.get("is_open_weight"))), now,
                        ),
                    )
    return restored


def _fetch_all_approved_models(store: SQLiteStore) -> list[dict]:
    """Paginate across ALL approved models (fixes previous 100-row truncation bug)."""
    all_items: list[dict] = []
    page = 1
    page_size = 100
    while True:
        chunk = store.list_models(page=page, page_size=page_size)
        items = chunk.get("items") or []
        all_items.extend(items)
        if len(all_items) >= int(chunk.get("total") or 0) or not items:
            break
        page += 1
        if page > 50:  # Safety cap: 5,000 models max
            break
    return all_items


def export_sitemap(models: list[dict], site_origin: str = "https://modelscope.pages.dev") -> int:
    """Generate sitemap.xml with all public pages and shareable model detail URLs."""
    from urllib.parse import quote
    from xml.sax.saxutils import escape as xml_escape

    today = _now()[:10]
    static_urls = [
        ("/", "daily", "1.0"),
        ("/pages/models.html", "daily", "0.9"),
        ("/pages/finder.html", "weekly", "0.8"),
        ("/pages/compare.html", "weekly", "0.8"),
        ("/pages/dashboard.html", "daily", "0.8"),
        ("/pages/benchmarks.html", "daily", "0.8"),
        ("/pages/pricing.html", "daily", "0.8"),
        ("/pages/efficiency.html", "weekly", "0.7"),
    ]
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for path, freq, prio in static_urls:
        lines.append(f"  <url><loc>{xml_escape(site_origin + path)}</loc><lastmod>{today}</lastmod><changefreq>{freq}</changefreq><priority>{prio}</priority></url>")
    for m in models:
        mid = str(m.get("id") or "").strip()
        if not mid or mid.endswith((":batch", ":tee")):
            continue
        loc = f"{site_origin}/pages/model-detail.html?id={quote(mid, safe='')}"
        lastmod = str(m.get("updated_at") or today)[:10]
        lines.append(f"  <url><loc>{xml_escape(loc)}</loc><lastmod>{xml_escape(lastmod)}</lastmod><changefreq>weekly</changefreq><priority>0.6</priority></url>")
    lines.append("</urlset>\n")
    (FRONTEND_DATA_DIR.parent / "sitemap.xml").write_text("\n".join(lines), encoding="utf-8")
    return len(lines) - 3


def export_static_catalog(store: SQLiteStore) -> dict:
    """Export complete static JSON snapshot + sitemap.xml for Cloudflare Pages Free."""
    FRONTEND_DATA_DIR.mkdir(parents=True, exist_ok=True)
    summary = store.get_dashboard_summary()
    all_models = _fetch_all_approved_models(store)
    for m in all_models:
        raw_url = str(m.get("official_url") or "")
        if raw_url and not raw_url.startswith(("http://", "https://")) and m.get("source_slug") == "openrouter":
            m["official_url"] = f"https://openrouter.ai/{m['id']}"
    benchmarks = store.get_benchmarks()
    leaderboards = {b["id"]: store.get_leaderboard(b["id"], limit=200) for b in benchmarks}
    pricing = store.get_pricing_overview()
    snapshot = {
        "generated_at": _now(),
        "summary": summary,
        "models": all_models,
        "benchmarks": benchmarks,
        "leaderboards": leaderboards,
        "pricing": pricing,
    }
    (FRONTEND_DATA_DIR / "catalog.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    sitemap_urls = export_sitemap(all_models)
    return {"exported_models": len(all_models), "exported_benchmarks": len(benchmarks), "sitemap_urls": sitemap_urls}


def _build_name_lookup(conn) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for row in conn.execute("SELECT id, name FROM models").fetchall():
        lookup[_norm_key(row["id"].split("/", 1)[-1])] = row["id"]
        lookup[_norm_key(row["name"].split(":", 1)[-1])] = row["id"]
    return lookup


def run_job(job_name: str, store: SQLiteStore | None = None, allow_live_fetch: bool = True, sync_supabase: bool = False) -> dict:
    store = store or SQLiteStore()
    bootstrap_store_from_catalog(store)

    quota = evaluate_quota_status(sqlite_path=store.db_path)
    if not quota["can_run_collectors"]:
        _record_run(store, job_name, "system", "skipped_quota", error="Free-tier quota reached; safe-stop engaged.")
        return {"job": job_name, "status": "skipped_quota", "quota": quota}

    t0 = time.time()
    result: dict = {}

    if job_name in ("discover_models", "update_pricing"):
        or_res = OpenRouterCollector().collect(use_cache=True) if allow_live_fetch else None
        if or_res and or_res.status == "success":
            added = updated = hf_added = 0
            hf_by_id: dict[str, dict] = {}
            hf_records: list[dict] = []

            if job_name == "discover_models" and allow_live_fetch:
                hf_res = HuggingFaceCollector().collect(limit=50, sort="downloads", use_cache=True)
                if hf_res.status == "success":
                    hf_records = hf_res.records
                    hf_by_id = {m["hugging_face_id"].lower(): m for m in hf_records if m.get("hugging_face_id")}
                    _record_run(store, "discover_models_hf", "huggingface", "success", added=0, updated=len(hf_records), dups=hf_res.duplicates_skipped, duration_ms=hf_res.duration_ms)

            with store.connect() as conn:
                seen_hf: set[str] = set()
                for rec in or_res.records:
                    hf_id = (rec.get("hugging_face_id") or "").lower()
                    if hf_id and hf_id in hf_by_id:
                        hf = hf_by_id[hf_id]
                        seen_hf.add(hf_id)
                        if hf.get("license_name"):
                            rec["license_name"] = hf["license_name"]
                        rec["gguf_available"] = bool(hf.get("gguf_available"))
                        rec["popularity_downloads"] = hf.get("popularity_downloads")
                        rec["popularity_likes"] = hf.get("popularity_likes")
                    action = store.upsert_model_record(conn, rec)
                    if action == "added":
                        added += 1
                    elif action == "updated":
                        updated += 1

                for hf in hf_records[:25]:
                    hid = hf.get("hugging_face_id") or ""
                    if not hid or hid.lower() in seen_hf:
                        continue
                    hf_rec = {
                        "id": f"hf/{hid.lower()}",
                        "canonical_slug": hid.lower(),
                        "name": hid,
                        "developer_slug": hf["developer_slug"],
                        "hugging_face_id": hid,
                        "description": f"Open-weight model tracked from Hugging Face Hub ({hf.get('pipeline_tag') or 'text-generation'}).",
                        "model_type": "open_weight",
                        "license_name": hf.get("license_name") or "Verify on HF",
                        "weights_available": hf["weights_available"],
                        "api_available": False,
                        "local_deploy_support": True,
                        "gguf_available": hf["gguf_available"],
                        "release_date": hf.get("created_at"),
                        "official_url": hf["official_url"],
                        "source_slug": "huggingface",
                        "popularity_downloads": hf.get("popularity_downloads"),
                        "popularity_likes": hf.get("popularity_likes"),
                    }
                    if store.upsert_model_record(conn, hf_rec) == "added":
                        hf_added += 1

            _record_run(store, job_name, "openrouter", "success", added=added + hf_added, updated=updated, dups=or_res.duplicates_skipped, duration_ms=or_res.duration_ms)
            exp = export_static_catalog(store)
            result = {"job": job_name, "status": "success", "added": added, "hf_added": hf_added, "updated": updated, **exp}
        else:
            err = or_res.error_message if or_res else "Live fetch disabled"
            _record_run(store, job_name, "openrouter", "failed", error=err, duration_ms=int((time.time() - t0) * 1000))
            return {"job": job_name, "status": "failed", "error": err}

    elif job_name == "update_benchmarks":
        sw_res = SWEBenchCollector().collect(use_cache=True) if allow_live_fetch else None
        if sw_res and sw_res.status == "success":
            benches = 0
            linked = 0
            with store.connect() as conn:
                lookup = _build_name_lookup(conn)
                for r in sw_res.records:
                    exists = conn.execute(
                        "SELECT id FROM benchmark_results WHERE benchmark_id=? AND model_name_raw=? AND COALESCE(evaluation_date,'')=?",
                        (r["benchmark_id"], r["model_name_raw"], r.get("evaluation_date") or ""),
                    ).fetchone()
                    if not exists:
                        matched_id = lookup.get(_norm_key(r["model_name_raw"]))
                        if matched_id:
                            linked += 1
                        conn.execute(
                            """INSERT INTO benchmark_results
                            (benchmark_id, model_id, model_name_raw, model_org, score, benchmark_version, provenance, evaluation_date, agent_harness, cost_usd, source_name, source_url, is_verified, is_open_weight, recorded_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                r["benchmark_id"], matched_id, r["model_name_raw"], r["model_org"], r["score"],
                                r["benchmark_version"], r["provenance"], r["evaluation_date"],
                                r["agent_harness"], r["cost_usd"], r["source_name"], r["source_url"],
                                int(r["is_verified"]), int(r["is_open_weight"]), _now(),
                            ),
                        )
                        benches += 1
            _record_run(store, job_name, "swebench", "success", benches=benches, dups=sw_res.duplicates_skipped, duration_ms=sw_res.duration_ms)
            exp = export_static_catalog(store)
            result = {"job": job_name, "status": "success", "benchmarks_added": benches, "linked": linked, **exp}
        else:
            err = sw_res.error_message if sw_res else "Live fetch disabled"
            _record_run(store, job_name, "swebench", "failed", error=err, duration_ms=int((time.time() - t0) * 1000))
            return {"job": job_name, "status": "failed", "error": err}

    elif job_name in ("reconcile_db", "data_quality_check"):
        overview = store.get_admin_overview()
        _record_run(store, job_name, "system", "success", duration_ms=int((time.time() - t0) * 1000))
        exp = export_static_catalog(store)
        result = {"job": job_name, "status": "success", "quality_score": overview["kpis"]["data_quality_score"], "issues": overview["quality_issues"], **exp}
    else:
        raise ValueError(f"Unknown job: {job_name}")

    if sync_supabase:
        result["supabase_sync"] = sync_to_supabase(store, job_name=job_name)
    return result


if __name__ == "__main__":
    job = sys.argv[1] if len(sys.argv) > 1 else "data_quality_check"
    do_sync = "--sync-supabase" in sys.argv or "--sync" in sys.argv
    print(json.dumps(run_job(job, sync_supabase=do_sync), indent=2))
