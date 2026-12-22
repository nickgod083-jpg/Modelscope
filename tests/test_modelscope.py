"""
Comprehensive test suite for ModelScope (compatible with both unittest and pytest).
Covers analytics, collectors, duplicate detection, auth, user data isolation,
historical pricing snapshots, watchlist alerts, quota guard, security,
and every REST API endpoint + static frontend page.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.analytics.engine import (
    blended_price_per_1m,
    comparable_price_change_pct,
    compute_value_ranking,
    estimate_local_vram_gb,
    transparent_composite_score,
)
from backend.collectors.base import BaseCollector
from backend.collectors.openrouter import normalize_openrouter_model
from backend.collectors.swebench import normalize_swebench_results
from backend.scheduler.jobs import bootstrap_store_from_catalog, export_static_catalog
from backend.scheduler.quota_guard import evaluate_quota_status
from backend.scheduler.supabase_sync import sync_to_supabase
from backend.services.sqlite_store import SQLiteStore
from backend.standalone_server import create_server


class TestAnalyticsEngine(unittest.TestCase):
    def test_blended_price_3_to_1(self):
        self.assertEqual(blended_price_per_1m(1.0, 5.0), 2.0)
        self.assertIsNone(blended_price_per_1m(None, 5.0))
        self.assertEqual(blended_price_per_1m(0.0, 0.0), 0.0)

    def test_comparable_price_change_strict(self):
        same = comparable_price_change_pct(2.0, 1.0, "usd_per_1m_tokens", "usd_per_1m_tokens")
        self.assertTrue(same["comparable"])
        self.assertEqual(same["pct_change"], -50.0)

        diff_unit = comparable_price_change_pct(2.0, 1.0, "usd_per_1m_tokens", "usd_per_image")
        self.assertFalse(diff_unit["comparable"])
        self.assertIsNone(diff_unit["pct_change"])

        from_free = comparable_price_change_pct(0.0, 1.0, "usd_per_1m_tokens", "usd_per_1m_tokens")
        self.assertFalse(from_free["comparable"])

    def test_composite_score_never_zeroes_missing(self):
        empty = transparent_composite_score({"coding": None, "reasoning": None})
        self.assertIsNone(empty["score"])
        self.assertEqual(empty["coverage_pct"], 0.0)

        partial = transparent_composite_score({"coding": 80.0, "reasoning": None, "math": None})
        self.assertEqual(partial["score"], 80.0)
        self.assertEqual(partial["used_categories"], ["coding"])
        self.assertIn("reasoning", partial["missing_categories"])

    def test_vram_estimator_honest_electricity(self):
        est = estimate_local_vram_gb(32.0, "Q4_K_M", 8192)
        self.assertGreater(est["estimated_vram_gb"], 18.0)
        self.assertIsNone(est["electricity_cost_usd"])
        self.assertTrue(est["is_estimate"])
        fit_2x_t4 = next(g for g in est["gpu_fit"] if g["slug"] == "dual-t4-32gb")
        self.assertTrue(fit_2x_t4["fits"])

        est_int4_b4 = estimate_local_vram_gb(32.0, "INT4", 8192, batch_size=4)
        est_int4_b1 = estimate_local_vram_gb(32.0, "INT4", 8192, batch_size=1)
        self.assertGreater(est_int4_b4["kv_cache_gb"], est_int4_b1["kv_cache_gb"])
        self.assertEqual(est_int4_b4["batch_size"], 4)
        self.assertLess(est_int4_b1["weights_gb"], est["weights_gb"])

    def test_value_ranking_handles_free_models(self):
        ranked = compute_value_ranking([
            {"id": "paid-a", "score": 80.0, "input_price_per_1m": 1.0, "output_price_per_1m": 1.0},
            {"id": "free-b", "score": 70.0, "input_price_per_1m": 0.0, "output_price_per_1m": 0.0},
            {"id": "nobench-c", "score": None, "input_price_per_1m": 0.5, "output_price_per_1m": 0.5},
        ])
        self.assertEqual(len(ranked), 2)
        self.assertEqual(ranked[0]["id"], "paid-a")
        self.assertIsNone(ranked[1]["value_index"])


class TestCollectorsAndQuota(unittest.TestCase):
    def test_deduplication(self):
        items, skipped = BaseCollector.deduplicate_by_key(
            [{"id": "a"}, {"id": "b"}, {"id": "a"}, {"id": ""}],
            lambda x: x["id"],
        )
        self.assertEqual(len(items), 2)
        self.assertEqual(skipped, 2)

    def test_openrouter_normalizer_no_fabrication(self):
        norm = normalize_openrouter_model({
            "id": "acme/model-7b",
            "name": "Acme Model 7B",
            "is_open_weight": True,
            "context_length": 32768,
            "pricing": {"prompt": "0.0000005", "completion": "0.000001"},
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "supported_parameters": ["tools"],
        })
        self.assertEqual(norm["pricing"]["input_price_per_1m"], 0.5)
        self.assertEqual(norm["pricing"]["output_price_per_1m"], 1.0)
        self.assertEqual(norm["total_params_b"], 7.0)
        self.assertTrue(norm["tool_calling"])
        self.assertEqual(norm["official_url"], "https://openrouter.ai/acme/model-7b")

        norm_rel = normalize_openrouter_model({
            "id": "acme/rel-model",
            "name": "Acme Rel",
            "links": {"details": "/api/v1/models/acme/rel-model/endpoints"},
        })
        self.assertEqual(norm_rel["official_url"], "https://openrouter.ai/acme/rel-model")

    def test_swebench_separates_splits_and_provenance(self):
        res = normalize_swebench_results({
            "leaderboards": [
                {"name": "Verified", "results": [{"name": "Run1", "model_display": "Model A", "resolved": 72.5, "checked": True, "date": "2026-01-01", "site": ["https://example.com"]}]},
                {"name": "Lite", "results": [{"name": "Run2", "model_display": "Model B", "resolved": 40.0, "checked": False, "date": "2026-01-02"}]},
            ]
        })
        self.assertEqual(res[0]["benchmark_id"], "swe-bench-verified")
        self.assertEqual(res[0]["provenance"], "independent")
        self.assertEqual(res[0]["source_url"], "https://example.com")
        self.assertEqual(res[1]["benchmark_id"], "swe-bench-lite")
        self.assertEqual(res[1]["provenance"], "community")

    def test_quota_guard_safe_stop(self):
        safe = evaluate_quota_status(db_size_mb=10.0)
        self.assertEqual(safe["overall_status"], "safe")
        self.assertTrue(safe["can_run_collectors"])

        warn = evaluate_quota_status(db_size_mb=450.0)
        self.assertEqual(warn["overall_status"], "warning")
        self.assertTrue(warn["can_run_collectors"])

        paused = evaluate_quota_status(db_size_mb=505.0)
        self.assertEqual(paused["overall_status"], "paused_quota")
        self.assertFalse(paused["can_run_collectors"])

    def test_supabase_sync_skips_when_unconfigured(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = SQLiteStore(Path(tmp) / "sync_test.db")
            res = sync_to_supabase(st, supabase_url="", service_role_key="", db_url="")
            self.assertEqual(res["status"], "skipped_unconfigured")

    def test_bootstrap_and_full_catalog_pagination(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = SQLiteStore(Path(tmp) / "pag_test.db")
            restored = bootstrap_store_from_catalog(st)
            self.assertGreater(restored, 100)
            p1 = st.list_models(page=1, page_size=100)
            self.assertEqual(p1["total"], restored)

    def test_hide_variants_and_tokenized_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = SQLiteStore(Path(tmp) / "search_test.db")
            with st.connect() as conn:
                st.upsert_model_record(conn, {"id": "openai/gpt-6.3-astra", "name": "OpenAI: GPT-6.3 Astra", "developer_slug": "openai", "model_type": "proprietary"})
                st.upsert_model_record(conn, {"id": "openai/gpt-6.3-astra:batch", "name": "OpenAI: GPT-6.3 Astra (batch)", "developer_slug": "openai", "model_type": "proprietary"})
                st.upsert_model_record(conn, {"id": "openai/gpt-6.3-astra:tee", "name": "OpenAI: GPT-6.3 Astra (TEE)", "developer_slug": "openai", "model_type": "proprietary"})
                st.upsert_model_record(conn, {"id": "anthropic/claude-fable-5.2", "name": "Anthropic: Claude Fable 5.2", "developer_slug": "anthropic", "model_type": "proprietary"})
            self.assertEqual(st.list_models(q="gpt 6.3 astra")["total"], 3)
            self.assertEqual(st.list_models(q="gpt 6.3 astra", hide_variants=True)["total"], 1)
            self.assertEqual(st.list_models(q="claude 5.2")["total"], 1)


class TestServerAPIIsolationAndFrontend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmpdir.name) / "test_modelscope.db"
        cls.store = SQLiteStore(cls.db_path)

        with cls.store.connect() as conn:
            conn.execute("INSERT INTO data_sources (slug, name, source_type, base_url, status, records_fetched) VALUES ('openrouter', 'OpenRouter', 'api', 'https://openrouter.ai', 'healthy', 2)")
            conn.execute("INSERT INTO benchmarks (id, name, version, category, unit, methodology, evaluation_provider) VALUES ('swe-bench-verified', 'SWE-bench Verified', 'v1', 'coding', '%', '500 subset', 'SWE-bench')")
            cls.store.upsert_model_record(conn, {
                "id": "lab/alpha-1", "name": "Alpha 1", "developer_slug": "lab",
                "model_type": "open_weight", "context_window": 128000, "total_params_b": 32.0,
                "weights_available": True, "gguf_available": True, "release_date": "2026-12-01",
                "pricing": {"input_price_per_1m": 1.0, "output_price_per_1m": 2.0, "source_name": "OpenRouter API"},
            })
            cls.store.upsert_model_record(conn, {
                "id": "corp/beta-2", "name": "Beta 2", "developer_slug": "corp",
                "model_type": "proprietary", "context_window": 200000,
                "release_date": "2026-12-10",
                "pricing": {"input_price_per_1m": 3.0, "output_price_per_1m": 15.0, "source_name": "OpenRouter API"},
            })
            conn.execute(
                "INSERT INTO benchmark_results (benchmark_id, model_id, model_name_raw, score, benchmark_version, provenance, evaluation_date, source_name, is_verified, is_open_weight, recorded_at) VALUES ('swe-bench-verified', 'lab/alpha-1', 'Alpha 1', 74.2, 'v1', 'independent', '2026-12-02', 'SWE-bench', 1, 1, '2026-12-02T00:00:00Z')"
            )

        cls.server = create_server("127.0.0.1", 0, store=cls.store)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmpdir.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None, token: str = ""):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, (json.loads(raw) if "application/json" in resp.headers.get("Content-Type", "") else raw)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, raw

    def test_all_public_endpoints(self):
        code, h = self._req("/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(h["tracked_models"], 2)

        for ep in ["/api/analytics/dashboard", "/api/models", "/api/models/lab/alpha-1", "/api/models/lab/alpha-1/history",
                   "/api/models/lab/alpha-1/benchmarks", "/api/models/lab/alpha-1/pricing",
                   "/api/compare?ids=lab/alpha-1,corp/beta-2", "/api/benchmarks", "/api/leaderboards?benchmark=swe-bench-verified",
                   "/api/pricing", "/api/efficiency?params_b=32&quant=Q4_K_M&context=8192", "/api/releases", "/api/updates"]:
            st, _ = self._req(ep)
            self.assertEqual(st, 200, f"Endpoint failed: {ep}")

    def test_all_12_frontend_pages_served(self):
        pages = [
            "/", "/pages/dashboard.html", "/pages/models.html", "/pages/compare.html",
            "/pages/model-detail.html", "/pages/benchmarks.html", "/pages/pricing.html",
            "/pages/efficiency.html", "/pages/login.html", "/pages/register.html",
            "/pages/account.html", "/pages/admin.html", "/css/styles.css", "/js/api.js", "/assets/logo.svg",
        ]
        for p in pages:
            st, body = self._req(p)
            self.assertEqual(st, 200, f"Page failed: {p}")
            self.assertTrue(len(body) > 100)

    def test_auth_password_hashing_and_isolation(self):
        st, u1 = self._req("/api/auth/register", "POST", {"email": "alice@example.com", "password": "StrongPassword1!", "display_name": "Alice"})
        self.assertEqual(st, 201)
        st, u2 = self._req("/api/auth/register", "POST", {"email": "bob@example.com", "password": "AnotherPassword2!", "display_name": "Bob"})
        self.assertEqual(st, 201)

        # Password is never stored plaintext
        with self.store.connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE email='alice@example.com'").fetchone()
            self.assertTrue(row["password_hash"].startswith("pbkdf2_sha256$"))
            self.assertNotIn("StrongPassword1!", row["password_hash"])

        # Alice saves model + watchlist + comparison
        self.assertEqual(self._req("/api/user/saved-models", "POST", {"model_id": "lab/alpha-1", "is_favourite": True}, u1["token"])[0], 201)
        self.assertEqual(self._req("/api/user/watchlist", "POST", {"model_id": "lab/alpha-1", "add": True}, u1["token"])[0], 200)
        st, cmp_obj = self._req("/api/user/comparisons", "POST", {"title": "Alice Compare", "model_ids": ["lab/alpha-1", "corp/beta-2"]}, u1["token"])
        self.assertEqual(st, 201)

        # Bob CANNOT see Alice's saved models or comparisons
        st, bob_ws = self._req("/api/user/workspace", token=u2["token"])
        self.assertEqual(st, 200)
        self.assertEqual(bob_ws["counts"]["saved_models"], 0)
        self.assertEqual(bob_ws["counts"]["saved_comparisons"], 0)

        # Price drop triggers snapshot + notification for Alice (watcher)
        with self.store.connect() as conn:
            changed = self.store.record_pricing_if_changed(conn, "lab/alpha-1", {"input_price_per_1m": 0.5, "output_price_per_1m": 2.0, "source_name": "OpenRouter API"})
            self.assertTrue(changed)
        st, alice_ws = self._req("/api/user/workspace", token=u1["token"])
        self.assertEqual(alice_ws["counts"]["unread_notifications"], 1)

        # Ordinary user blocked from admin
        self.assertEqual(self._req("/api/admin/overview", token=u1["token"])[0], 403)
        self.assertEqual(self._req("/api/admin/overview")[0], 401)

        # Admin user allowed
        st, adm = self._req("/api/auth/register", "POST", {"email": "admin@modelscope.local", "password": "AdminPassword99!", "display_name": "Admin"})
        self.assertEqual(st, 201)
        self.assertEqual(adm["user"]["role"], "admin")
        st, ov = self._req("/api/admin/overview", token=adm["token"])
        self.assertEqual(st, 200)
        self.assertIn("quota", ov)

        # Password recovery + reset
        st, rec = self._req("/api/auth/forgot-password", "POST", {"email": "alice@example.com"})
        self.assertEqual(st, 200)
        reset_tok = rec.get("dev_reset_token")
        self.assertTrue(reset_tok)
        self.assertEqual(self._req("/api/auth/reset-password", "POST", {"token": reset_tok, "new_password": "NewPassword123!"})[0], 200)
        self.assertEqual(self._req("/api/auth/login", "POST", {"email": "alice@example.com", "password": "StrongPassword1!"})[0], 401)
        self.assertEqual(self._req("/api/auth/login", "POST", {"email": "alice@example.com", "password": "NewPassword123!"})[0], 200)

    def test_security_path_traversal_and_invalid_token(self):
        st, _ = self._req("/../../etc/passwd")
        self.assertIn(st, (403, 404))
        st, _ = self._req("/api/user/workspace", token="forged.token")
        self.assertEqual(st, 401)


if __name__ == "__main__":
    unittest.main()
