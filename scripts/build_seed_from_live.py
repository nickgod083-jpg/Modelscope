"""
Populate ModelScope's SQLite DB, static Cloudflare Pages JSON snapshot, and Supabase seed.sql
using REAL downloaded public API snapshots (OpenRouter, Hugging Face, SWE-bench).

Zero fabricated benchmark scores or invented pricing!
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.collectors.huggingface import normalize_hf_model
from backend.collectors.openrouter import normalize_openrouter_model
from backend.collectors.swebench import normalize_swebench_results
from backend.scheduler.jobs import export_static_catalog
from backend.services.sqlite_store import SQLiteStore

RAW_DIR = ROOT / "frontend" / "data"


def _sql_str(val) -> str:
    if val is None:
        return "NULL"
    s = str(val).replace("'", "''")
    return f"'{s}'"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def build_all() -> dict:
    store = SQLiteStore()
    now = _now()

    or_path = RAW_DIR / "raw_openrouter.json"
    hf_path = RAW_DIR / "raw_huggingface.json"
    hf_trend_path = RAW_DIR / "raw_hf_trending.json"
    sw_path = RAW_DIR / "raw_swebench.json"

    or_models = []
    if or_path.exists():
        raw_or = json.loads(or_path.read_text(encoding="utf-8"))
        or_models = [normalize_openrouter_model(m) for m in (raw_or.get("data") or []) if m.get("id")]

    hf_models = []
    for p in (hf_path, hf_trend_path):
        if p.exists():
            raw_hf = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw_hf, list):
                hf_models.extend(normalize_hf_model(m) for m in raw_hf if m.get("id"))

    hf_by_id = {m["hugging_face_id"].lower(): m for m in hf_models}

    sw_results = []
    if sw_path.exists():
        raw_sw = json.loads(sw_path.read_text(encoding="utf-8"))
        sw_results = normalize_swebench_results(raw_sw)

    # Seed metadata tables
    with store.connect() as conn:
        sources = [
            ("openrouter", "OpenRouter Public Models API", "api", "https://openrouter.ai/api/v1/models", "healthy", now, now, None, 0, len(or_models), "Public catalog endpoint, no API key required."),
            ("huggingface", "Hugging Face Hub Public API", "api", "https://huggingface.co/api/models", "healthy", now, now, None, 0, len(hf_models), "Anonymous public read API (optional free HF_TOKEN)."),
            ("swebench", "SWE-bench Official Leaderboard", "leaderboard", "https://raw.githubusercontent.com/SWE-bench/swe-bench.github.io/master/data/leaderboards.json", "healthy", now, now, None, 0, len(sw_results), "Public GitHub dataset; Verified/Lite/Test/Multilingual/Multimodal kept separate."),
            ("official_labs", "Official Provider Docs & Releases", "official_docs", "https://openai.com | https://anthropic.com | https://ai.google.dev | https://deepseek.com", "healthy", now, None, None, 0, 0, "Manual/RSS verification for major releases."),
        ]
        for s in sources:
            conn.execute(
                """INSERT INTO data_sources
                (slug, name, source_type, base_url, status, last_checked_at, last_success_at, last_error, retry_count, records_fetched, rate_limit_note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    status=excluded.status, last_checked_at=excluded.last_checked_at,
                    last_success_at=excluded.last_success_at, records_fetched=excluded.records_fetched""",
                s,
            )

        hardware = [
            ("rtx-4060-8gb", "NVIDIA RTX 4060 (8 GB)", "NVIDIA", 8.0, 16.0, "consumer_gpu"),
            ("t4-16gb", "NVIDIA Tesla T4 (16 GB)", "NVIDIA", 16.0, 32.0, "datacenter_gpu"),
            ("rtx-4090-24gb", "NVIDIA RTX 4090 (24 GB)", "NVIDIA", 24.0, 32.0, "consumer_gpu"),
            ("dual-t4-32gb", "2× NVIDIA Tesla T4 (32 GB)", "NVIDIA", 32.0, 30.0, "datacenter_gpu"),
            ("a6000-48gb", "NVIDIA RTX A6000 / L40S (48 GB)", "NVIDIA", 48.0, 64.0, "workstation_gpu"),
            ("a100-80gb", "NVIDIA A100 / H100 (80 GB)", "NVIDIA", 80.0, 128.0, "datacenter_gpu"),
        ]
        for hw in hardware:
            conn.execute("INSERT OR IGNORE INTO hardware_configurations (slug, name, vendor, vram_gb, ram_gb, category) VALUES (?, ?, ?, ?, ?, ?)", hw)

        benchmarks = [
            ("swe-bench-verified", "SWE-bench Verified", "Verified (500 subset)", "coding", "%", "Human-validated 500-problem subset of real GitHub issues. Pass@1 resolution rate.", "SWE-bench Team", "https://www.swebench.com/", "Real-world software engineering issue resolution benchmark."),
            ("swe-bench-lite", "SWE-bench Lite", "Lite (300 subset)", "coding", "%", "300-instance streamlined subset for faster evaluation.", "SWE-bench Team", "https://www.swebench.com/", "Streamlined GitHub issue resolution subset."),
            ("swe-bench-test", "SWE-bench Full Test", "Test (2,294)", "coding", "%", "Full 2,294-problem SWE-bench evaluation set.", "SWE-bench Team", "https://www.swebench.com/", "Full test split across Python repositories."),
            ("swe-bench-multilingual", "SWE-bench Multilingual", "Multilingual", "coding", "%", "Multi-language real repository issue resolution.", "SWE-bench Team", "https://www.swebench.com/", "Non-Python repository software engineering tasks."),
            ("swe-bench-multimodal", "SWE-bench Multimodal", "Multimodal", "multimodal", "%", "Issue resolution requiring visual/UI context.", "SWE-bench Team", "https://www.swebench.com/", "Visual web/frontend repository issue resolution."),
        ]
        for b in benchmarks:
            conn.execute(
                """INSERT INTO benchmarks (id, name, version, category, unit, methodology, evaluation_provider, source_url, description)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET version=excluded.version, methodology=excluded.methodology""",
                b,
            )

        # Upsert real OpenRouter models enriched with HF tags/license/downloads where IDs match
        added = updated = 0
        seen_hf = set()
        for m in or_models:
            hf_id = (m.get("hugging_face_id") or "").lower()
            if hf_id and hf_id in hf_by_id:
                hf = hf_by_id[hf_id]
                seen_hf.add(hf_id)
                if hf.get("license_name"):
                    m["license_name"] = hf["license_name"]
                m["gguf_available"] = bool(hf.get("gguf_available"))
                m["popularity_downloads"] = hf.get("popularity_downloads")
                m["popularity_likes"] = hf.get("popularity_likes")
            action = store.upsert_model_record(conn, m)
            if action == "added":
                added += 1
            else:
                updated += 1

        # Add standalone top Hugging Face models not already listed on OpenRouter
        hf_extra = 0
        for hf in hf_models[:25]:
            hid = hf["hugging_face_id"]
            if hid.lower() in seen_hf:
                continue
            rec = {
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
            if store.upsert_model_record(conn, rec) == "added":
                hf_extra += 1

        # Build simple normalized name map to link SWE-bench scores ONLY on confident matches
        name_lookup = {}
        for row in conn.execute("SELECT id, name FROM models").fetchall():
            name_lookup[_norm_key(row["id"].split("/", 1)[-1])] = row["id"]
            name_lookup[_norm_key(row["name"].split(":", 1)[-1])] = row["id"]

        conn.execute("DELETE FROM benchmark_results")
        bench_inserted = 0
        linked = 0
        for r in sw_results:
            raw_k = _norm_key(r["model_name_raw"])
            matched_id = name_lookup.get(raw_k)
            if not matched_id and r.get("model_name_raw"):
                # Try strict prefix match for exact version names
                for k, mid in name_lookup.items():
                    if len(raw_k) >= 8 and (raw_k == k):
                        matched_id = mid
                        break
            if matched_id:
                linked += 1
            conn.execute(
                """INSERT INTO benchmark_results
                (benchmark_id, model_id, model_name_raw, model_org, score, benchmark_version, provenance, evaluation_date, agent_harness, cost_usd, source_name, source_url, is_verified, is_open_weight, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    r["benchmark_id"], matched_id, r["model_name_raw"], r["model_org"],
                    r["score"], r["benchmark_version"], r["provenance"], r["evaluation_date"],
                    r["agent_harness"], r["cost_usd"], r["source_name"], r["source_url"],
                    int(r["is_verified"]), int(r["is_open_weight"]), now,
                ),
            )
            bench_inserted += 1

        # Record initial sync log
        conn.execute(
            """INSERT INTO update_history
            (job_name, source_slug, status, models_added, models_updated, benchmarks_added, duplicates_skipped, duration_ms, started_at)
            VALUES ('initial_live_seed', 'openrouter+hf+swebench', 'success', ?, ?, ?, 0, 0, ?)""",
            (added + hf_extra, updated, bench_inserted, now),
        )

    export_static_catalog(store)

    # Generate supabase/seed.sql (representative real subset to keep SQL readable & free-tier friendly)
    seed_lines = [
        "-- ModelScope Seed Data (REAL public data from OpenRouter, Hugging Face & SWE-bench)",
        f"-- Generated: {now}",
        "-- Zero fabricated benchmark scores or prices.",
        "",
        "insert into public.data_sources (slug, name, source_type, base_url, status, records_fetched, rate_limit_note) values",
        f"  ('openrouter', 'OpenRouter Public Models API', 'api', 'https://openrouter.ai/api/v1/models', 'healthy', {len(or_models)}, 'Public catalog endpoint, no API key required.'),",
        f"  ('huggingface', 'Hugging Face Hub Public API', 'api', 'https://huggingface.co/api/models', 'healthy', {len(hf_models)}, 'Anonymous public read API.'),",
        f"  ('swebench', 'SWE-bench Official Leaderboard', 'leaderboard', 'https://raw.githubusercontent.com/SWE-bench/swe-bench.github.io/master/data/leaderboards.json', 'healthy', {len(sw_results)}, 'Subsets kept strictly separate.')",
        "on conflict (slug) do update set records_fetched = excluded.records_fetched;",
        "",
        "insert into public.benchmarks (id, name, version, category, unit, methodology, evaluation_provider, source_url, description) values",
        "  ('swe-bench-verified', 'SWE-bench Verified', 'Verified (500 subset)', 'coding', '%', 'Human-validated 500-problem subset Pass@1.', 'SWE-bench Team', 'https://www.swebench.com/', 'Real GitHub issue resolution.'),",
        "  ('swe-bench-lite', 'SWE-bench Lite', 'Lite (300 subset)', 'coding', '%', '300-instance streamlined subset.', 'SWE-bench Team', 'https://www.swebench.com/', 'Fast evaluation split.'),",
        "  ('swe-bench-multilingual', 'SWE-bench Multilingual', 'Multilingual', 'coding', '%', 'Multi-language repository issue resolution.', 'SWE-bench Team', 'https://www.swebench.com/', 'Non-Python SWE tasks.'),",
        "  ('swe-bench-multimodal', 'SWE-bench Multimodal', 'Multimodal', 'multimodal', '%', 'Visual issue resolution.', 'SWE-bench Team', 'https://www.swebench.com/', 'UI/visual tasks.')",
        "on conflict (id) do nothing;",
        "",
    ]

    top_seed_models = store.list_models(sort="newest", page=1, page_size=60)["items"]
    for m in top_seed_models:
        seed_lines.append(
            f"insert into public.models (id, canonical_slug, name, developer_slug, hugging_face_id, model_type, license_name, weights_available, api_available, local_deploy_support, gguf_available, release_date, official_url, review_status) "
            f"values ({_sql_str(m['id'])}, {_sql_str(m['canonical_slug'])}, {_sql_str(m['name'])}, {_sql_str(m['developer_slug'])}, {_sql_str(m['hugging_face_id'])}, {_sql_str(m['model_type'])}, {_sql_str(m['license_name'])}, {str(m['weights_available']).lower()}, {str(m['api_available']).lower()}, {str(m['local_deploy_support']).lower()}, {str(m['gguf_available']).lower()}, {_sql_str(m['release_date'])}, {_sql_str(m['official_url'])}, 'approved') on conflict (id) do nothing;"
        )
        if m.get("input_price_per_1m") is not None or m.get("output_price_per_1m") is not None:
            seed_lines.append(
                f"insert into public.pricing (model_id, provider_slug, pricing_unit, input_price_per_1m, output_price_per_1m, is_free_tier, source_name) "
                f"values ({_sql_str(m['id'])}, 'openrouter', 'usd_per_1m_tokens', {m['input_price_per_1m'] if m['input_price_per_1m'] is not None else 'NULL'}, {m['output_price_per_1m'] if m['output_price_per_1m'] is not None else 'NULL'}, {str(m['is_free_tier']).lower()}, 'OpenRouter API');"
            )

    (ROOT / "supabase" / "seed.sql").write_text("\n".join(seed_lines) + "\n", encoding="utf-8")

    return {
        "openrouter_loaded": len(or_models),
        "hf_loaded": len(hf_models),
        "hf_extra_added": hf_extra,
        "swebench_results": bench_inserted,
        "swebench_linked": linked,
        "db_added": added,
        "db_updated": updated,
    }


if __name__ == "__main__":
    print(json.dumps(build_all(), indent=2))
