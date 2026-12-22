"""
Zero-dependency SQLite repository & auth service for ModelScope.
Used by standalone_server.py, FastAPI routes, CLI scheduler jobs, and pytest/unittest.

Security guarantees:
- Passwords hashed with PBKDF2-HMAC-SHA256 + per-user random salt (never plaintext).
- Sessions signed with HMAC-SHA256 and verified with constant-time compare_digest.
- Private user data strictly scoped by authenticated user_id (mirrors Supabase RLS).
- Admin mutations require role == 'admin'.
- Empty upstream payloads NEVER overwrite valid existing model records.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from backend.analytics.engine import (
    blended_price_per_1m,
    build_comparison_matrix,
    comparable_price_change_pct,
    estimate_local_vram_gb,
)
from backend.config import settings
from backend.scheduler.quota_guard import evaluate_quota_status

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    theme_preference TEXT NOT NULL DEFAULT 'dark',
    email_notifications INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_sources (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_type TEXT NOT NULL,
    base_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'healthy',
    last_checked_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    records_fetched INTEGER NOT NULL DEFAULT 0,
    rate_limit_note TEXT
);

CREATE TABLE IF NOT EXISTS developers (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    website_url TEXT,
    is_open_source_focused INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    canonical_slug TEXT NOT NULL,
    name TEXT NOT NULL,
    developer_slug TEXT NOT NULL,
    hugging_face_id TEXT,
    description TEXT,
    model_type TEXT NOT NULL,
    license_name TEXT,
    commercial_use INTEGER,
    weights_available INTEGER NOT NULL DEFAULT 0,
    api_available INTEGER NOT NULL DEFAULT 1,
    local_deploy_support INTEGER NOT NULL DEFAULT 0,
    gguf_available INTEGER NOT NULL DEFAULT 0,
    release_date TEXT,
    knowledge_cutoff TEXT,
    official_url TEXT,
    source_slug TEXT,
    review_status TEXT NOT NULL DEFAULT 'approved',
    popularity_downloads INTEGER,
    popularity_likes INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_models_dev ON models(developer_slug);
CREATE INDEX IF NOT EXISTS idx_models_type ON models(model_type);
CREATE INDEX IF NOT EXISTS idx_models_release ON models(release_date DESC);

CREATE TABLE IF NOT EXISTS specifications (
    model_id TEXT PRIMARY KEY REFERENCES models(id) ON DELETE CASCADE,
    architecture TEXT,
    total_params_b REAL,
    active_params_b REAL,
    num_experts INTEGER,
    context_window INTEGER,
    max_output_tokens INTEGER,
    input_modalities TEXT NOT NULL DEFAULT '["text"]',
    output_modalities TEXT NOT NULL DEFAULT '["text"]',
    tool_calling INTEGER,
    structured_output INTEGER,
    reasoning_mode INTEGER,
    tokenizer TEXT
);

CREATE TABLE IF NOT EXISTS pricing (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id TEXT NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    provider_slug TEXT NOT NULL DEFAULT 'openrouter',
    pricing_unit TEXT NOT NULL DEFAULT 'usd_per_1m_tokens',
    input_price_per_1m REAL,
    output_price_per_1m REAL,
    cached_input_per_1m REAL,
    cache_write_per_1m REAL,
    reasoning_per_1m REAL,
    image_price REAL,
    audio_price_per_1m REAL,
    is_free_tier INTEGER NOT NULL DEFAULT 0,
    effective_date TEXT NOT NULL,
    source_name TEXT NOT NULL,
    is_latest INTEGER NOT NULL DEFAULT 1,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pricing_model_latest ON pricing(model_id, is_latest);

CREATE TABLE IF NOT EXISTS benchmarks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    category TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT '%',
    methodology TEXT NOT NULL,
    evaluation_provider TEXT NOT NULL,
    source_url TEXT,
    description TEXT
);

CREATE TABLE IF NOT EXISTS benchmark_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    benchmark_id TEXT NOT NULL REFERENCES benchmarks(id) ON DELETE CASCADE,
    model_id TEXT,
    model_name_raw TEXT NOT NULL,
    model_org TEXT,
    score REAL,
    benchmark_version TEXT NOT NULL,
    provenance TEXT NOT NULL,
    evaluation_date TEXT,
    agent_harness TEXT,
    cost_usd REAL,
    source_name TEXT NOT NULL,
    source_url TEXT,
    is_verified INTEGER NOT NULL DEFAULT 0,
    is_open_weight INTEGER,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bench_res_bench ON benchmark_results(benchmark_id, score DESC);

CREATE TABLE IF NOT EXISTS hardware_configurations (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    vendor TEXT NOT NULL,
    vram_gb REAL NOT NULL,
    ram_gb REAL,
    category TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS historical_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id TEXT NOT NULL,
    snapshot_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    source_name TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS update_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name TEXT NOT NULL,
    source_slug TEXT,
    status TEXT NOT NULL,
    models_added INTEGER NOT NULL DEFAULT 0,
    models_updated INTEGER NOT NULL DEFAULT 0,
    prices_changed INTEGER NOT NULL DEFAULT 0,
    benchmarks_added INTEGER NOT NULL DEFAULT 0,
    duplicates_skipped INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER,
    error_message TEXT,
    started_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_models (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    is_favourite INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(user_id, model_id)
);

CREATE TABLE IF NOT EXISTS saved_comparisons (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    model_ids TEXT NOT NULL,
    last_viewed_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    alert_on_price_change INTEGER NOT NULL DEFAULT 1,
    alert_on_benchmark INTEGER NOT NULL DEFAULT 1,
    alert_on_release INTEGER NOT NULL DEFAULT 1,
    target_input_price_per_1m REAL,
    created_at TEXT NOT NULL,
    UNIQUE(user_id, model_id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    model_id TEXT,
    notification_type TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recently_viewed (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL,
    viewed_at TEXT NOT NULL,
    UNIQUE(user_id, model_id)
);

CREATE TABLE IF NOT EXISTS password_resets (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_password(password: str, iterations: int = 210_000) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iter_s, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iter_s))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def create_session_token(user: dict[str, Any], ttl_seconds: int = 86_400 * 7) -> str:
    payload = {
        "sub": user["id"],
        "email": user["email"],
        "role": user["role"],
        "name": user.get("display_name", ""),
        "exp": int(time.time()) + ttl_seconds,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(settings.secret_key.encode("utf-8"), raw.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def verify_session_token(token: str) -> dict[str, Any] | None:
    try:
        if not token or "." not in token:
            return None
        raw, sig = token.rsplit(".", 1)
        expected = hmac.new(settings.secret_key.encode("utf-8"), raw.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = raw + "=" * (-len(raw) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if payload.get("exp", 0) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


class SQLiteStore:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path or settings.sqlite_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ------------------------------------------------------------------
    # Data ingestion & idempotent upsert (empty-response protected)
    # ------------------------------------------------------------------
    def upsert_model_record(self, conn: sqlite3.Connection, rec: dict[str, Any], allow_pending: bool = False) -> str:
        """Insert or update a model and record price history on change. Returns 'added'|'updated'|'skipped'."""
        model_id = str(rec.get("id") or "").strip()
        if not model_id:
            return "skipped"

        now = _now_iso()
        dev_slug = str(rec.get("developer_slug") or "unknown").lower()
        dev_name = dev_slug.replace("-", " ").title()
        conn.execute(
            "INSERT OR IGNORE INTO developers (slug, name, is_open_source_focused) VALUES (?, ?, ?)",
            (dev_slug, dev_name, 1 if rec.get("model_type") == "open_weight" else 0),
        )

        existing = conn.execute("SELECT id, review_status FROM models WHERE id = ?", (model_id,)).fetchone()
        review_status = existing["review_status"] if existing else ("pending" if allow_pending else rec.get("review_status", "approved"))

        if not existing:
            conn.execute(
                """INSERT INTO models (
                    id, canonical_slug, name, developer_slug, hugging_face_id, description,
                    model_type, license_name, commercial_use, weights_available, api_available,
                    local_deploy_support, gguf_available, release_date, knowledge_cutoff,
                    official_url, source_slug, review_status, popularity_downloads, popularity_likes,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    model_id,
                    rec.get("canonical_slug") or model_id,
                    rec.get("name") or model_id,
                    dev_slug,
                    rec.get("hugging_face_id"),
                    rec.get("description"),
                    rec.get("model_type") or "proprietary",
                    rec.get("license_name"),
                    None if rec.get("commercial_use") is None else int(bool(rec["commercial_use"])),
                    int(bool(rec.get("weights_available"))),
                    int(bool(rec.get("api_available", True))),
                    int(bool(rec.get("local_deploy_support"))),
                    int(bool(rec.get("gguf_available"))),
                    rec.get("release_date"),
                    rec.get("knowledge_cutoff"),
                    rec.get("official_url"),
                    rec.get("source_slug") or "openrouter",
                    review_status,
                    rec.get("popularity_downloads"),
                    rec.get("popularity_likes"),
                    now,
                    now,
                ),
            )
            action = "added"
        else:
            conn.execute(
                """UPDATE models SET
                    name = COALESCE(?, name),
                    hugging_face_id = COALESCE(?, hugging_face_id),
                    description = COALESCE(?, description),
                    model_type = COALESCE(?, model_type),
                    license_name = COALESCE(?, license_name),
                    weights_available = MAX(weights_available, ?),
                    gguf_available = MAX(gguf_available, ?),
                    release_date = COALESCE(?, release_date),
                    knowledge_cutoff = COALESCE(?, knowledge_cutoff),
                    official_url = COALESCE(?, official_url),
                    popularity_downloads = COALESCE(?, popularity_downloads),
                    popularity_likes = COALESCE(?, popularity_likes),
                    updated_at = ?
                WHERE id = ?""",
                (
                    rec.get("name"),
                    rec.get("hugging_face_id"),
                    rec.get("description"),
                    rec.get("model_type"),
                    rec.get("license_name"),
                    int(bool(rec.get("weights_available"))),
                    int(bool(rec.get("gguf_available"))),
                    rec.get("release_date"),
                    rec.get("knowledge_cutoff"),
                    rec.get("official_url"),
                    rec.get("popularity_downloads"),
                    rec.get("popularity_likes"),
                    now,
                    model_id,
                ),
            )
            action = "updated"

        # Specifications
        conn.execute(
            """INSERT INTO specifications (
                model_id, architecture, total_params_b, active_params_b, num_experts,
                context_window, max_output_tokens, input_modalities, output_modalities,
                tool_calling, structured_output, reasoning_mode, tokenizer
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(model_id) DO UPDATE SET
                architecture = COALESCE(excluded.architecture, architecture),
                total_params_b = COALESCE(excluded.total_params_b, total_params_b),
                active_params_b = COALESCE(excluded.active_params_b, active_params_b),
                context_window = COALESCE(excluded.context_window, context_window),
                max_output_tokens = COALESCE(excluded.max_output_tokens, max_output_tokens),
                input_modalities = excluded.input_modalities,
                output_modalities = excluded.output_modalities,
                tool_calling = COALESCE(excluded.tool_calling, tool_calling),
                structured_output = COALESCE(excluded.structured_output, structured_output),
                reasoning_mode = COALESCE(excluded.reasoning_mode, reasoning_mode),
                tokenizer = COALESCE(excluded.tokenizer, tokenizer)""",
            (
                model_id,
                rec.get("architecture"),
                rec.get("total_params_b"),
                rec.get("active_params_b"),
                rec.get("num_experts"),
                rec.get("context_window"),
                rec.get("max_output_tokens"),
                json.dumps(rec.get("input_modalities") or ["text"]),
                json.dumps(rec.get("output_modalities") or ["text"]),
                None if rec.get("tool_calling") is None else int(bool(rec["tool_calling"])),
                None if rec.get("structured_output") is None else int(bool(rec["structured_output"])),
                None if rec.get("reasoning_mode") is None else int(bool(rec["reasoning_mode"])),
                rec.get("tokenizer"),
            ),
        )

        # Append-only pricing history (preserve old prices!)
        pricing = rec.get("pricing")
        if isinstance(pricing, dict):
            self.record_pricing_if_changed(conn, model_id, pricing)

        return action

    def record_pricing_if_changed(self, conn: sqlite3.Connection, model_id: str, pricing: dict[str, Any]) -> bool:
        in_p = pricing.get("input_price_per_1m")
        out_p = pricing.get("output_price_per_1m")
        latest = conn.execute(
            "SELECT * FROM pricing WHERE model_id = ? AND is_latest = 1 ORDER BY id DESC LIMIT 1",
            (model_id,),
        ).fetchone()
        if latest and latest["input_price_per_1m"] == in_p and latest["output_price_per_1m"] == out_p and latest["cached_input_per_1m"] == pricing.get("cached_input_per_1m"):
            return False

        now = _now_iso()
        eff_date = pricing.get("effective_date") or now[:10]
        if latest:
            conn.execute("UPDATE pricing SET is_latest = 0 WHERE model_id = ? AND is_latest = 1", (model_id,))
            conn.execute(
                "INSERT INTO historical_snapshots (model_id, snapshot_type, payload, snapshot_date, source_name, created_at) VALUES (?, 'pricing', ?, ?, ?, ?)",
                (
                    model_id,
                    json.dumps({
                        "old_input": latest["input_price_per_1m"],
                        "new_input": in_p,
                        "old_output": latest["output_price_per_1m"],
                        "new_output": out_p,
                        "unit": latest["pricing_unit"],
                    }),
                    eff_date,
                    pricing.get("source_name") or "OpenRouter API",
                    now,
                ),
            )
            # Trigger watchlist notifications on price drop/increase
            watchers = conn.execute(
                "SELECT user_id, target_input_price_per_1m FROM watchlists WHERE model_id = ? AND alert_on_price_change = 1",
                (model_id,),
            ).fetchall()
            diff = comparable_price_change_pct(latest["input_price_per_1m"], in_p, latest["pricing_unit"], pricing.get("pricing_unit", "usd_per_1m_tokens"))
            if diff["comparable"] and diff["pct_change"] not in (None, 0):
                ntype = "price_drop" if diff["pct_change"] < 0 else "price_increase"
                for w in watchers:
                    conn.execute(
                        "INSERT INTO notifications (user_id, model_id, notification_type, title, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            w["user_id"],
                            model_id,
                            ntype,
                            f"Price {diff['pct_change']:+.1f}% on {model_id}",
                            f"Input price changed from ${latest['input_price_per_1m']} to ${in_p} per 1M tokens.",
                            now,
                        ),
                    )

        conn.execute(
            """INSERT INTO pricing (
                model_id, provider_slug, pricing_unit, input_price_per_1m, output_price_per_1m,
                cached_input_per_1m, cache_write_per_1m, reasoning_per_1m, image_price,
                audio_price_per_1m, is_free_tier, effective_date, source_name, is_latest, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (
                model_id,
                pricing.get("provider_slug") or "openrouter",
                pricing.get("pricing_unit") or "usd_per_1m_tokens",
                in_p,
                out_p,
                pricing.get("cached_input_per_1m"),
                pricing.get("cache_write_per_1m"),
                pricing.get("reasoning_per_1m"),
                pricing.get("image_price"),
                pricing.get("audio_price_per_1m"),
                int(bool(pricing.get("is_free_tier"))),
                eff_date,
                pricing.get("source_name") or "OpenRouter API",
                now,
            ),
        )
        return latest is not None

    # ------------------------------------------------------------------
    # Public read queries
    # ------------------------------------------------------------------
    def _row_to_model(self, row: sqlite3.Row, benchmarks_map: dict[str, dict[str, float]] | None = None) -> dict[str, Any]:
        mid = row["id"]
        in_p = row["input_price_per_1m"]
        out_p = row["output_price_per_1m"]
        bmap = (benchmarks_map or {}).get(mid, {})
        return {
            "id": mid,
            "canonical_slug": row["canonical_slug"],
            "name": row["name"],
            "developer_slug": row["developer_slug"],
            "hugging_face_id": row["hugging_face_id"],
            "description": row["description"] or "",
            "model_type": row["model_type"],
            "license_name": row["license_name"] or "N/A",
            "weights_available": bool(row["weights_available"]),
            "api_available": bool(row["api_available"]),
            "local_deploy_support": bool(row["local_deploy_support"]),
            "gguf_available": bool(row["gguf_available"]),
            "release_date": row["release_date"],
            "knowledge_cutoff": row["knowledge_cutoff"],
            "official_url": row["official_url"],
            "source_slug": row["source_slug"],
            "review_status": row["review_status"],
            "popularity_downloads": row["popularity_downloads"],
            "popularity_likes": row["popularity_likes"],
            "updated_at": row["updated_at"],
            "architecture": row["architecture"],
            "total_params_b": row["total_params_b"],
            "active_params_b": row["active_params_b"],
            "context_window": row["context_window"],
            "max_output_tokens": row["max_output_tokens"],
            "input_modalities": json.loads(row["input_modalities"] or '["text"]'),
            "output_modalities": json.loads(row["output_modalities"] or '["text"]'),
            "tool_calling": bool(row["tool_calling"]) if row["tool_calling"] is not None else None,
            "structured_output": bool(row["structured_output"]) if row["structured_output"] is not None else None,
            "reasoning_mode": bool(row["reasoning_mode"]) if row["reasoning_mode"] is not None else None,
            "tokenizer": row["tokenizer"],
            "input_price_per_1m": in_p,
            "output_price_per_1m": out_p,
            "cached_input_per_1m": row["cached_input_per_1m"],
            "reasoning_per_1m": row["reasoning_per_1m"],
            "image_price": row["image_price"],
            "audio_price_per_1m": row["audio_price_per_1m"],
            "is_free_tier": bool(row["is_free_tier"]),
            "blended_price_per_1m": blended_price_per_1m(in_p, out_p),
            "pricing_source": row["pricing_source"],
            "pricing_effective_date": row["effective_date"],
            "benchmarks": bmap,
            "best_swebench_verified": bmap.get("swe-bench-verified"),
        }

    def _build_benchmarks_map(self, conn: sqlite3.Connection) -> dict[str, dict[str, float]]:
        rows = conn.execute(
            "SELECT model_id, benchmark_id, MAX(score) AS best_score FROM benchmark_results WHERE model_id IS NOT NULL AND score IS NOT NULL GROUP BY model_id, benchmark_id"
        ).fetchall()
        out: dict[str, dict[str, float]] = {}
        for r in rows:
            out.setdefault(r["model_id"], {})[r["benchmark_id"]] = round(float(r["best_score"]), 2)
        return out

    def list_models(
        self,
        q: str = "",
        model_type: str = "",
        developer: str = "",
        modality: str = "",
        min_context: int = 0,
        gguf_only: bool = False,
        free_only: bool = False,
        tool_calling_only: bool = False,
        reasoning_only: bool = False,
        hide_variants: bool = False,
        sort: str = "newest",
        page: int = 1,
        page_size: int = 25,
        include_pending: bool = False,
    ) -> dict[str, Any]:
        where = ["1=1"]
        params: list[Any] = []
        if not include_pending:
            where.append("m.review_status = 'approved'")
        if q:
            tokens = [t for t in q.strip().lower().replace("-", " ").replace("_", " ").split() if t]
            for tok in tokens:
                like = f"%{tok}%"
                where.append(
                    "(LOWER(REPLACE(REPLACE(m.name, '-', ' '), '_', ' ')) LIKE ? "
                    "OR LOWER(REPLACE(REPLACE(m.id, '-', ' '), '_', ' ')) LIKE ? "
                    "OR LOWER(m.developer_slug) LIKE ?)"
                )
                params.extend([like, like, like])
        if model_type in ("proprietary", "open_weight"):
            where.append("m.model_type = ?")
            params.append(model_type)
        if developer:
            where.append("LOWER(m.developer_slug) = ?")
            params.append(developer.strip().lower())
        if modality:
            where.append("LOWER(s.input_modalities) LIKE ?")
            params.append(f'%"{modality.strip().lower()}"%')
        if min_context > 0:
            where.append("COALESCE(s.context_window, 0) >= ?")
            params.append(min_context)
        if gguf_only:
            where.append("m.gguf_available = 1")
        if free_only:
            where.append("COALESCE(p.is_free_tier, 0) = 1")
        if tool_calling_only:
            where.append("COALESCE(s.tool_calling, 0) = 1")
        if reasoning_only:
            where.append("COALESCE(s.reasoning_mode, 0) = 1")
        if hide_variants:
            where.append("LOWER(m.id) NOT LIKE '%:batch' AND LOWER(m.id) NOT LIKE '%:tee'")

        order_map = {
            "newest": "COALESCE(m.release_date, '0000-00-00') DESC, m.name ASC",
            "price_asc": "CASE WHEN p.input_price_per_1m IS NULL THEN 1 ELSE 0 END, p.input_price_per_1m ASC",
            "price_desc": "CASE WHEN p.input_price_per_1m IS NULL THEN 1 ELSE 0 END, p.input_price_per_1m DESC",
            "context_desc": "COALESCE(s.context_window, 0) DESC",
            "name_asc": "m.name ASC",
            "popular": "COALESCE(m.popularity_downloads, 0) DESC, COALESCE(m.release_date, '') DESC",
        }
        order_by = order_map.get(sort, order_map["newest"])
        where_sql = " AND ".join(where)

        page = max(1, page)
        page_size = min(100, max(1, page_size))
        offset = (page - 1) * page_size

        base_from = """
            FROM models m
            LEFT JOIN specifications s ON s.model_id = m.id
            LEFT JOIN pricing p ON p.model_id = m.id AND p.is_latest = 1
        """

        with self.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) {base_from} WHERE {where_sql}", params).fetchone()[0]
            rows = conn.execute(
                f"""SELECT m.*, s.architecture, s.total_params_b, s.active_params_b, s.num_experts,
                    s.context_window, s.max_output_tokens, s.input_modalities, s.output_modalities,
                    s.tool_calling, s.structured_output, s.reasoning_mode, s.tokenizer,
                    p.input_price_per_1m, p.output_price_per_1m, p.cached_input_per_1m,
                    p.reasoning_per_1m, p.image_price, p.audio_price_per_1m, p.is_free_tier,
                    p.source_name AS pricing_source, p.effective_date
                {base_from}
                WHERE {where_sql}
                ORDER BY {order_by}
                LIMIT ? OFFSET ?""",
                [*params, page_size, offset],
            ).fetchall()
            bmap = self._build_benchmarks_map(conn)
            items = [self._row_to_model(r, bmap) for r in rows]

        return {"total": total, "page": page, "page_size": page_size, "items": items}

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """SELECT m.*, s.architecture, s.total_params_b, s.active_params_b, s.num_experts,
                    s.context_window, s.max_output_tokens, s.input_modalities, s.output_modalities,
                    s.tool_calling, s.structured_output, s.reasoning_mode, s.tokenizer,
                    p.input_price_per_1m, p.output_price_per_1m, p.cached_input_per_1m,
                    p.reasoning_per_1m, p.image_price, p.audio_price_per_1m, p.is_free_tier,
                    p.source_name AS pricing_source, p.effective_date
                FROM models m
                LEFT JOIN specifications s ON s.model_id = m.id
                LEFT JOIN pricing p ON p.model_id = m.id AND p.is_latest = 1
                WHERE m.id = ?""",
                (model_id,),
            ).fetchone()
            if not row:
                return None
            bmap = self._build_benchmarks_map(conn)
            model = self._row_to_model(row, bmap)
            model["benchmark_results"] = [
                dict(r)
                for r in conn.execute(
                    """SELECT br.*, b.name AS benchmark_name, b.category, b.methodology
                    FROM benchmark_results br JOIN benchmarks b ON b.id = br.benchmark_id
                    WHERE br.model_id = ? ORDER BY br.evaluation_date DESC, br.score DESC""",
                    (model_id,),
                ).fetchall()
            ]
            if model.get("total_params_b"):
                model["vram_estimates"] = {
                    q: estimate_local_vram_gb(model["total_params_b"], q, 8192)
                    for q in ("FP16", "Q8_0", "Q4_K_M")
                }
            else:
                model["vram_estimates"] = None
            return model

    def get_model_history(self, model_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            snaps = [dict(r) for r in conn.execute("SELECT * FROM historical_snapshots WHERE model_id = ? ORDER BY created_at DESC LIMIT 50", (model_id,)).fetchall()]
            for s in snaps:
                s["payload"] = json.loads(s["payload"])
            prices = [dict(r) for r in conn.execute("SELECT * FROM pricing WHERE model_id = ? ORDER BY recorded_at DESC LIMIT 50", (model_id,)).fetchall()]
            return {"model_id": model_id, "snapshots": snaps, "pricing_history": prices}

    def get_benchmarks(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT b.*, COUNT(br.id) AS result_count, MAX(br.evaluation_date) AS last_eval_date
                FROM benchmarks b LEFT JOIN benchmark_results br ON br.benchmark_id = b.id
                GROUP BY b.id ORDER BY b.id"""
            ).fetchall()
            return [dict(r) for r in rows]

    def get_leaderboard(self, benchmark_id: str = "swe-bench-verified", provenance: str = "", model_type: str = "", q: str = "", limit: int = 100) -> dict[str, Any]:
        where = ["br.benchmark_id = ?"]
        params: list[Any] = [benchmark_id]
        if provenance in ("independent", "provider", "community"):
            where.append("br.provenance = ?")
            params.append(provenance)
        if model_type == "open_weight":
            where.append("br.is_open_weight = 1")
        elif model_type == "proprietary":
            where.append("br.is_open_weight = 0")
        if q:
            where.append("LOWER(br.model_name_raw) LIKE ?")
            params.append(f"%{q.strip().lower()}%")

        with self.connect() as conn:
            bench = conn.execute("SELECT * FROM benchmarks WHERE id = ?", (benchmark_id,)).fetchone()
            rows = conn.execute(
                f"""SELECT br.* FROM benchmark_results br
                WHERE {' AND '.join(where)}
                ORDER BY CASE WHEN br.score IS NULL THEN 1 ELSE 0 END, br.score DESC, br.evaluation_date DESC
                LIMIT ?""",
                [*params, limit],
            ).fetchall()
            items = []
            for idx, r in enumerate(rows, start=1):
                d = dict(r)
                d["rank"] = idx if d["score"] is not None else None
                items.append(d)
        return {
            "benchmark": dict(bench) if bench else None,
            "total": len(items),
            "results": items,
        }

    def compare_models(self, model_ids: list[str]) -> dict[str, Any]:
        clean_ids = [m.strip() for m in model_ids if m.strip()][:5]
        models = [self.get_model(mid) for mid in clean_ids]
        found = [m for m in models if m is not None]
        if len(found) < 2:
            raise ValueError("Please select at least 2 valid models to compare.")
        return build_comparison_matrix(found)

    def get_dashboard_summary(self) -> dict[str, Any]:
        with self.connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM models WHERE review_status='approved'").fetchone()[0]
            open_w = conn.execute("SELECT COUNT(*) FROM models WHERE review_status='approved' AND model_type='open_weight'").fetchone()[0]
            prop = total - open_w
            free_c = conn.execute("SELECT COUNT(*) FROM pricing p JOIN models m ON m.id=p.model_id WHERE p.is_latest=1 AND p.is_free_tier=1 AND m.review_status='approved'").fetchone()[0]
            bench_count = conn.execute("SELECT COUNT(*) FROM benchmarks").fetchone()[0]
            bench_results_count = conn.execute("SELECT COUNT(*) FROM benchmark_results").fetchone()[0]
            sources = [dict(r) for r in conn.execute("SELECT * FROM data_sources ORDER BY slug").fetchall()]
            pending_count = conn.execute("SELECT COUNT(*) FROM models WHERE review_status='pending'").fetchone()[0]

            releases_by_month = [
                dict(r)
                for r in conn.execute(
                    """SELECT SUBSTR(release_date, 1, 7) AS month, COUNT(*) AS count,
                    SUM(CASE WHEN model_type='open_weight' THEN 1 ELSE 0 END) AS open_weight_count
                    FROM models WHERE release_date IS NOT NULL AND review_status='approved'
                    GROUP BY SUBSTR(release_date, 1, 7) ORDER BY month ASC"""
                ).fetchall()
            ]
            top_coding = [
                dict(r)
                for r in conn.execute(
                    """SELECT model_name_raw, model_org, score, provenance, evaluation_date, is_open_weight, source_url
                    FROM benchmark_results WHERE benchmark_id='swe-bench-verified' AND score IS NOT NULL
                    ORDER BY score DESC LIMIT 12"""
                ).fetchall()
            ]
            recent_releases = self.list_models(sort="newest", page=1, page_size=8)["items"]
            developers = [
                dict(r)
                for r in conn.execute(
                    """SELECT developer_slug, COUNT(*) AS count
                    FROM models WHERE review_status='approved'
                    GROUP BY developer_slug ORDER BY count DESC LIMIT 12"""
                ).fetchall()
            ]
            price_stats = conn.execute(
                """SELECT MIN(input_price_per_1m) AS min_paid_input,
                MAX(input_price_per_1m) AS max_input,
                AVG(input_price_per_1m) AS avg_input,
                AVG(output_price_per_1m) AS avg_output
                FROM pricing WHERE is_latest=1 AND input_price_per_1m > 0"""
            ).fetchone()
            updates = [dict(r) for r in conn.execute("SELECT * FROM update_history ORDER BY id DESC LIMIT 10").fetchall()]

        return {
            "kpis": {
                "total_models": total,
                "open_weight_models": open_w,
                "proprietary_models": prop,
                "open_weight_pct": round((open_w / total) * 100.0, 1) if total else 0.0,
                "free_api_models": free_c,
                "benchmarks_tracked": bench_count,
                "benchmark_results": bench_results_count,
                "data_sources_count": len(sources),
                "pending_reviews": pending_count,
                "top_coding_leader": top_coding[0] if top_coding else None,
            },
            "price_stats": dict(price_stats) if price_stats else {},
            "releases_by_month": releases_by_month,
            "top_coding": top_coding,
            "recent_releases": recent_releases,
            "developers": developers,
            "sources": sources,
            "recent_updates": updates,
            "quota": evaluate_quota_status(sqlite_path=self.db_path),
            "last_updated": _now_iso(),
        }

    def get_pricing_overview(self, model_type: str = "") -> dict[str, Any]:
        where = "m.review_status='approved' AND p.is_latest=1"
        params: list[Any] = []
        if model_type in ("proprietary", "open_weight"):
            where += " AND m.model_type = ?"
            params.append(model_type)
        with self.connect() as conn:
            rows = conn.execute(
                f"""SELECT m.id, m.name, m.developer_slug, m.model_type, s.context_window,
                    p.input_price_per_1m, p.output_price_per_1m, p.cached_input_per_1m,
                    p.reasoning_per_1m, p.image_price, p.audio_price_per_1m,
                    p.is_free_tier, p.effective_date, p.source_name
                FROM models m
                JOIN pricing p ON p.model_id = m.id
                LEFT JOIN specifications s ON s.model_id = m.id
                WHERE {where}
                ORDER BY CASE WHEN p.input_price_per_1m IS NULL THEN 1 ELSE 0 END, p.input_price_per_1m ASC""",
                params,
            ).fetchall()
            items = []
            paid_inputs = []
            paid_outputs = []
            for r in rows:
                d = dict(r)
                d["blended_price_per_1m"] = blended_price_per_1m(d["input_price_per_1m"], d["output_price_per_1m"])
                items.append(d)
                if d["input_price_per_1m"] and d["input_price_per_1m"] > 0:
                    paid_inputs.append(d["input_price_per_1m"])
                if d["output_price_per_1m"] and d["output_price_per_1m"] > 0:
                    paid_outputs.append(d["output_price_per_1m"])
            paid_inputs.sort()
            paid_outputs.sort()
            median_in = paid_inputs[len(paid_inputs) // 2] if paid_inputs else None
            median_out = paid_outputs[len(paid_outputs) // 2] if paid_outputs else None

            snaps = [dict(r) for r in conn.execute("SELECT * FROM historical_snapshots WHERE snapshot_type='pricing' ORDER BY id DESC LIMIT 30").fetchall()]
            for s in snaps:
                s["payload"] = json.loads(s["payload"])

        return {
            "summary": {
                "total_priced": len(items),
                "free_models": sum(1 for i in items if i["is_free_tier"]),
                "median_input_per_1m": median_in,
                "median_output_per_1m": median_out,
                "lowest_paid_input_per_1m": paid_inputs[0] if paid_inputs else None,
            },
            "items": items,
            "recent_changes": snaps,
            "assumptions": "Blended API price uses 3:1 input:output ratio: (3 * Input + 1 * Output) / 4. Cloud API rates are separate from local hardware inference.",
        }

    # ------------------------------------------------------------------
    # Auth & strict per-user private workspace (mirrors Supabase RLS)
    # ------------------------------------------------------------------
    def register_user(self, email: str, password: str, display_name: str = "") -> dict[str, Any]:
        email_norm = email.strip().lower()
        if "@" not in email_norm or "." not in email_norm.split("@")[-1]:
            raise ValueError("Please provide a valid email address.")
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters long.")
        now = _now_iso()
        role = "admin" if email_norm in settings.admin_emails else "user"
        uid = str(uuid.uuid4())
        name = display_name.strip() or email_norm.split("@")[0]
        pw_hash = hash_password(password)
        with self.connect() as conn:
            if conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone():
                raise ValueError("An account with this email already exists.")
            conn.execute(
                "INSERT INTO users (id, email, display_name, password_hash, role, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, email_norm, name, pw_hash, role, now, now),
            )
        user = {"id": uid, "email": email_norm, "display_name": name, "role": role, "theme_preference": "dark"}
        return {"user": user, "token": create_session_token(user)}

    def login_user(self, email: str, password: str) -> dict[str, Any]:
        email_norm = email.strip().lower()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email_norm,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            raise ValueError("Invalid email or password.")
        user = {
            "id": row["id"],
            "email": row["email"],
            "display_name": row["display_name"],
            "role": row["role"],
            "theme_preference": row["theme_preference"],
        }
        return {"user": user, "token": create_session_token(user)}

    def request_password_reset(self, email: str) -> dict[str, Any]:
        email_norm = email.strip().lower()
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone()
            if not row:
                # Never reveal whether an email exists
                return {"message": "If an account exists for that email, recovery instructions have been prepared."}
            token = secrets.token_urlsafe(24)
            conn.execute(
                "INSERT INTO password_resets (token, user_id, expires_at, used) VALUES (?, ?, ?, 0)",
                (token, row["id"], int(time.time()) + 3600),
            )
        return {
            "message": "Password reset token issued (local dev mode — Supabase Auth sends email when configured with SMTP).",
            "dev_reset_token": token if settings.env != "production" else None,
        }

    def reset_password(self, token: str, new_password: str) -> dict[str, Any]:
        if len(new_password) < 8:
            raise ValueError("Password must be at least 8 characters long.")
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM password_resets WHERE token = ? AND used = 0", (token,)).fetchone()
            if not row or row["expires_at"] < int(time.time()):
                raise ValueError("Invalid or expired reset token.")
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (hash_password(new_password), _now_iso(), row["user_id"]),
            )
            conn.execute("UPDATE password_resets SET used = 1 WHERE token = ?", (token,))
        return {"message": "Password updated successfully."}

    def get_user_workspace(self, user_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            saved = [
                dict(r)
                for r in conn.execute(
                    """SELECT sm.model_id, sm.is_favourite, sm.notes, sm.created_at,
                    m.name, m.developer_slug, m.model_type, s.context_window,
                    p.input_price_per_1m, p.output_price_per_1m
                    FROM saved_models sm
                    JOIN models m ON m.id = sm.model_id
                    LEFT JOIN specifications s ON s.model_id = m.id
                    LEFT JOIN pricing p ON p.model_id = m.id AND p.is_latest = 1
                    WHERE sm.user_id = ? ORDER BY sm.created_at DESC""",
                    (user_id,),
                ).fetchall()
            ]
            comparisons = [
                {**dict(r), "model_ids": json.loads(r["model_ids"])}
                for r in conn.execute(
                    "SELECT * FROM saved_comparisons WHERE user_id = ? ORDER BY last_viewed_at DESC",
                    (user_id,),
                ).fetchall()
            ]
            watchlist = [
                dict(r)
                for r in conn.execute(
                    """SELECT w.*, m.name, m.developer_slug, p.input_price_per_1m
                    FROM watchlists w JOIN models m ON m.id = w.model_id
                    LEFT JOIN pricing p ON p.model_id = m.id AND p.is_latest = 1
                    WHERE w.user_id = ? ORDER BY w.created_at DESC""",
                    (user_id,),
                ).fetchall()
            ]
            notifications = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 30",
                    (user_id,),
                ).fetchall()
            ]
            recent = [
                dict(r)
                for r in conn.execute(
                    """SELECT rv.model_id, rv.viewed_at, m.name, m.model_type
                    FROM recently_viewed rv JOIN models m ON m.id = rv.model_id
                    WHERE rv.user_id = ? ORDER BY rv.viewed_at DESC LIMIT 12""",
                    (user_id,),
                ).fetchall()
            ]
        return {
            "saved_models": saved,
            "saved_comparisons": comparisons,
            "watchlists": watchlist,
            "notifications": notifications,
            "recently_viewed": recent,
            "counts": {
                "saved_models": len(saved),
                "favourites": sum(1 for s in saved if s["is_favourite"]),
                "saved_comparisons": len(comparisons),
                "watchlists": len(watchlist),
                "unread_notifications": sum(1 for n in notifications if not n["is_read"]),
            },
        }

    def save_model_for_user(self, user_id: str, model_id: str, is_favourite: bool = False) -> dict[str, Any]:
        with self.connect() as conn:
            if not conn.execute("SELECT id FROM models WHERE id = ?", (model_id,)).fetchone():
                raise ValueError("Model not found.")
            conn.execute(
                """INSERT INTO saved_models (user_id, model_id, is_favourite, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, model_id) DO UPDATE SET is_favourite = excluded.is_favourite""",
                (user_id, model_id, int(bool(is_favourite)), _now_iso()),
            )
        return {"saved": True, "model_id": model_id, "is_favourite": is_favourite}

    def remove_saved_model(self, user_id: str, model_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM saved_models WHERE user_id = ? AND model_id = ?", (user_id, model_id))

    def save_comparison_for_user(self, user_id: str, title: str, model_ids: list[str]) -> dict[str, Any]:
        clean = [m.strip() for m in model_ids if m.strip()][:5]
        if len(clean) < 2:
            raise ValueError("Comparison requires 2 to 5 models.")
        cid = str(uuid.uuid4())
        now = _now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO saved_comparisons (id, user_id, title, model_ids, last_viewed_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (cid, user_id, title.strip() or "Untitled Comparison", json.dumps(clean), now, now),
            )
        return {"id": cid, "title": title, "model_ids": clean}

    def delete_comparison_for_user(self, user_id: str, comparison_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM saved_comparisons WHERE id = ? AND user_id = ?", (comparison_id, user_id))

    def toggle_watchlist(self, user_id: str, model_id: str, add: bool = True) -> dict[str, Any]:
        with self.connect() as conn:
            if add:
                conn.execute(
                    "INSERT OR IGNORE INTO watchlists (user_id, model_id, created_at) VALUES (?, ?, ?)",
                    (user_id, model_id, _now_iso()),
                )
            else:
                conn.execute("DELETE FROM watchlists WHERE user_id = ? AND model_id = ?", (user_id, model_id))
        return {"watching": add, "model_id": model_id}

    def mark_notifications_read(self, user_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user_id,))

    def get_admin_overview(self) -> dict[str, Any]:
        with self.connect() as conn:
            pending = [dict(r) for r in conn.execute("SELECT * FROM models WHERE review_status='pending' ORDER BY created_at DESC").fetchall()]
            sources = [dict(r) for r in conn.execute("SELECT * FROM data_sources ORDER BY slug").fetchall()]
            history = [dict(r) for r in conn.execute("SELECT * FROM update_history ORDER BY id DESC LIMIT 30").fetchall()]
            failures = [dict(r) for r in conn.execute("SELECT * FROM update_history WHERE status='failed' ORDER BY id DESC LIMIT 20").fetchall()]
            missing_desc = conn.execute("SELECT COUNT(*) FROM models WHERE description IS NULL OR description=''").fetchone()[0]
            missing_ctx = conn.execute("SELECT COUNT(*) FROM specifications WHERE context_window IS NULL").fetchone()[0]
            total_models = conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]
            no_bench = conn.execute("SELECT COUNT(*) FROM models m WHERE NOT EXISTS (SELECT 1 FROM benchmark_results br WHERE br.model_id = m.id)").fetchone()[0]
            quality_score = round(100.0 - min(40.0, ((missing_desc * 0.5 + missing_ctx * 1.0) / max(1, total_models)) * 100.0), 1)

        return {
            "kpis": {
                "total_models": total_models,
                "pending_reviews": len(pending),
                "active_sources": sum(1 for s in sources if s["status"] in ("healthy", "degraded")),
                "total_sources": len(sources),
                "failed_runs": len(failures),
                "data_quality_score": quality_score,
            },
            "pending_models": pending,
            "sources": sources,
            "update_history": history,
            "failures": failures,
            "quality_issues": [
                {"issue": "Models missing description", "count": missing_desc, "severity": "low"},
                {"issue": "Models missing context window", "count": missing_ctx, "severity": "medium"},
                {"issue": "Models without public SWE-bench score (shown as N/A)", "count": no_bench, "severity": "info"},
            ],
            "quota": evaluate_quota_status(sqlite_path=self.db_path),
        }

    def set_model_review_status(self, model_id: str, status: str) -> dict[str, Any]:
        if status not in ("approved", "pending", "rejected"):
            raise ValueError("Invalid review status.")
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE models SET review_status = ?, updated_at = ? WHERE id = ?",
                (status, _now_iso(), model_id),
            )
            if cur.rowcount == 0:
                raise ValueError("Model not found.")
        return {"id": model_id, "review_status": status}
