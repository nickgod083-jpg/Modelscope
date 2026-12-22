"""
Zero-dependency ModelScope HTTP server (Python stdlib + SQLiteStore).
Serves the complete frontend AND every /api/* endpoint with zero pip installs.

Run:
  python -m backend.standalone_server
"""

from __future__ import annotations

import json
import mimetypes
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from backend.analytics.engine import estimate_local_vram_gb
from backend.config import FRONTEND_DIR, settings
from backend.scheduler.jobs import run_job
from backend.services.sqlite_store import SQLiteStore, verify_session_token

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("text/markdown; charset=utf-8", ".md")


MAX_BODY_BYTES = 64 * 1024  # 64 KB hard limit for JSON POST payloads
AUTH_RATE_LIMIT = 15  # max attempts per IP per window
AUTH_RATE_WINDOW = 60  # seconds


def make_handler(store: SQLiteStore, frontend_dir: Path):
    frontend_root = frontend_dir.resolve()
    rate_lock = threading.Lock()
    auth_hits: dict[str, deque[float]] = defaultdict(deque)

    def _is_rate_limited(client_ip: str) -> bool:
        now = time.monotonic()
        with rate_lock:
            dq = auth_hits[client_ip]
            while dq and (now - dq[0]) > AUTH_RATE_WINDOW:
                dq.popleft()
            if len(dq) >= AUTH_RATE_LIMIT:
                return True
            dq.append(now)
            return False

    class ModelScopeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            pass  # clean quiet logs

        def _common_security_headers(self, no_store: bool = False) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            if no_store:
                self.send_header("Cache-Control", "no-store")

        def _send_json(self, data: Any, status: int = 200, no_store: bool = False) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._common_security_headers(no_store=no_store)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length > MAX_BODY_BYTES:
                raise ValueError("Request body too large.")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _auth_user(self) -> dict[str, Any] | None:
            auth = self.headers.get("Authorization") or ""
            if not auth.lower().startswith("bearer "):
                return None
            return verify_session_token(auth.split(" ", 1)[1].strip())

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._common_security_headers(no_store=True)
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            qs = parse_qs(parsed.query)

            def qval(name: str, default: str = "") -> str:
                return qs.get(name, [default])[0]

            try:
                if path == "/api/health":
                    summary = store.get_dashboard_summary()
                    return self._send_json({
                        "status": "ok",
                        "service": "ModelScope",
                        "version": "1.0.0",
                        "mode": "stdlib-sqlite",
                        "zero_cost_policy": True,
                        "tracked_models": summary["kpis"]["total_models"],
                        "data_sources": summary["kpis"]["data_sources_count"],
                        "quota_status": summary["quota"]["overall_status"],
                    })

                if path == "/api/analytics/dashboard":
                    return self._send_json(store.get_dashboard_summary())

                if path == "/api/models":
                    return self._send_json(
                        store.list_models(
                            q=qval("q"),
                            model_type=qval("model_type"),
                            developer=qval("developer"),
                            modality=qval("modality"),
                            min_context=int(qval("min_context", "0") or "0"),
                            gguf_only=qval("gguf_only") in ("1", "true"),
                            free_only=qval("free_only") in ("1", "true"),
                            tool_calling_only=qval("tool_calling_only") in ("1", "true"),
                            reasoning_only=qval("reasoning_only") in ("1", "true"),
                            hide_variants=qval("hide_variants") in ("1", "true"),
                            sort=qval("sort", "newest"),
                            page=int(qval("page", "1") or "1"),
                            page_size=int(qval("page_size", "25") or "25"),
                        )
                    )

                if path.startswith("/api/models/"):
                    rest = path[len("/api/models/"):]
                    if rest.endswith("/history"):
                        return self._send_json(store.get_model_history(rest[: -len("/history")]))
                    if rest.endswith("/benchmarks"):
                        m = store.get_model(rest[: -len("/benchmarks")])
                        if not m:
                            return self._send_json({"detail": "Model not found."}, 404)
                        return self._send_json({"model_id": m["id"], "results": m.get("benchmark_results", [])})
                    if rest.endswith("/pricing"):
                        return self._send_json({"model_id": rest[: -len("/pricing")], "pricing_history": store.get_model_history(rest[: -len("/pricing")])["pricing_history"]})
                    m = store.get_model(rest)
                    if not m:
                        return self._send_json({"detail": "Model not found."}, 404)
                    return self._send_json(m)

                if path == "/api/compare":
                    ids = qval("ids").split(",")
                    return self._send_json(store.compare_models(ids))

                if path == "/api/benchmarks":
                    return self._send_json({"items": store.get_benchmarks()})

                if path == "/api/leaderboards":
                    return self._send_json(
                        store.get_leaderboard(
                            benchmark_id=qval("benchmark", "swe-bench-verified"),
                            provenance=qval("provenance"),
                            model_type=qval("model_type"),
                            q=qval("q"),
                            limit=int(qval("limit", "100") or "100"),
                        )
                    )

                if path == "/api/pricing":
                    return self._send_json(store.get_pricing_overview(qval("model_type")))

                if path == "/api/efficiency":
                    params_b = float(qval("params_b", "32") or "32")
                    quant = qval("quant", "Q4_K_M")
                    context = int(qval("context", "8192") or "8192")
                    batch_size = int(qval("batch_size", "1") or "1")
                    return self._send_json({"estimate": estimate_local_vram_gb(params_b, quant, context, batch_size=batch_size)})

                if path == "/api/releases":
                    return self._send_json(store.list_models(sort="newest", page=1, page_size=int(qval("page_size", "25") or "25")))

                if path == "/api/updates":
                    return self._send_json({"updates": store.get_dashboard_summary()["recent_updates"]})

                if path == "/api/user/workspace":
                    user = self._auth_user()
                    if not user:
                        return self._send_json({"detail": "Authentication required."}, 401)
                    return self._send_json(store.get_user_workspace(user["sub"]))

                if path == "/api/admin/overview":
                    user = self._auth_user()
                    if not user:
                        return self._send_json({"detail": "Authentication required."}, 401)
                    if user.get("role") != "admin":
                        return self._send_json({"detail": "Administrator role required."}, 403)
                    return self._send_json(store.get_admin_overview())

                # Serve static frontend files safely (strict relative_to + dotfile guard)
                rel = "index.html" if path in ("", "/") else path.lstrip("/")
                rel_parts = Path(rel).parts
                if any(part.startswith(".") and part != ".well-known" for part in rel_parts):
                    return self._send_json({"detail": "Forbidden"}, 403, no_store=True)
                target = (frontend_root / rel).resolve()
                try:
                    target.relative_to(frontend_root)
                except ValueError:
                    return self._send_json({"detail": "Forbidden"}, 403, no_store=True)
                if target.is_dir():
                    target = target / "index.html"
                if not target.exists():
                    return self._send_json({"detail": "Not found"}, 404)
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                if target.name in ("llms.txt", "llms-full.txt"):
                    ctype = "text/markdown; charset=utf-8"
                elif target.name == "security.txt":
                    ctype = "text/plain; charset=utf-8"
                elif target.suffix == ".json":
                    ctype = "application/json; charset=utf-8"
                elif target.suffix == ".xml":
                    ctype = "application/xml; charset=utf-8"
                content = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(content)))
                self._common_security_headers(no_store=False)
                self.end_headers()
                self.wfile.write(content)
            except ValueError as exc:
                return self._send_json({"detail": str(exc)}, 400, no_store=True)
            except Exception:
                return self._send_json({"detail": "Internal server error."}, 500, no_store=True)

        def do_POST(self) -> None:
            path = unquote(urlparse(self.path).path)
            try:
                if path in ("/api/auth/login", "/api/auth/register", "/api/auth/forgot-password", "/api/auth/reset-password"):
                    client_ip = self.client_address[0] if self.client_address else "unknown"
                    if _is_rate_limited(client_ip):
                        return self._send_json({"detail": "Too many attempts. Please wait a minute and try again."}, 429, no_store=True)
                body = self._read_json()
                if path == "/api/auth/register":
                    res = store.register_user(body.get("email", ""), body.get("password", ""), body.get("display_name", ""))
                    return self._send_json(res, 201, no_store=True)
                if path == "/api/auth/login":
                    try:
                        return self._send_json(store.login_user(body.get("email", ""), body.get("password", "")), no_store=True)
                    except ValueError as exc:
                        return self._send_json({"detail": str(exc)}, 401, no_store=True)
                if path == "/api/auth/forgot-password":
                    return self._send_json(store.request_password_reset(body.get("email", "")), no_store=True)
                if path == "/api/auth/reset-password":
                    return self._send_json(store.reset_password(body.get("token", ""), body.get("new_password", "")), no_store=True)

                user = self._auth_user()
                if not user:
                    return self._send_json({"detail": "Authentication required."}, 401, no_store=True)

                if path == "/api/user/saved-models":
                    return self._send_json(store.save_model_for_user(user["sub"], body.get("model_id", ""), bool(body.get("is_favourite"))), 201, no_store=True)
                if path == "/api/user/comparisons":
                    return self._send_json(store.save_comparison_for_user(user["sub"], body.get("title", ""), body.get("model_ids", [])), 201, no_store=True)
                if path == "/api/user/watchlist":
                    return self._send_json(store.toggle_watchlist(user["sub"], body.get("model_id", ""), bool(body.get("add", True))), no_store=True)
                if path == "/api/user/notifications/read":
                    store.mark_notifications_read(user["sub"])
                    return self._send_json({"ok": True}, no_store=True)

                if path.startswith("/api/admin/"):
                    if user.get("role") != "admin":
                        return self._send_json({"detail": "Administrator role required."}, 403, no_store=True)
                    if path == "/api/admin/trigger":
                        return self._send_json(run_job(body.get("job_name", "data_quality_check"), store=store, allow_live_fetch=bool(body.get("allow_live_fetch", False))), no_store=True)
                    if path == "/api/admin/review":
                        return self._send_json(store.set_model_review_status(body.get("model_id", ""), body.get("status", "approved")), no_store=True)

                return self._send_json({"detail": "Endpoint not found."}, 404, no_store=True)
            except ValueError as exc:
                return self._send_json({"detail": str(exc)}, 400, no_store=True)
            except Exception:
                return self._send_json({"detail": "Internal server error."}, 500, no_store=True)

        def do_DELETE(self) -> None:
            path = unquote(urlparse(self.path).path)
            user = self._auth_user()
            if not user:
                return self._send_json({"detail": "Authentication required."}, 401)
            if path.startswith("/api/user/saved-models/"):
                store.remove_saved_model(user["sub"], path[len("/api/user/saved-models/"):])
                return self._send_json({"ok": True})
            if path.startswith("/api/user/comparisons/"):
                store.delete_comparison_for_user(user["sub"], path[len("/api/user/comparisons/"):])
                return self._send_json({"ok": True})
            return self._send_json({"detail": "Not found"}, 404)

    return ModelScopeHandler


def create_server(host: str | None = None, port: int | None = None, store: SQLiteStore | None = None) -> ThreadingHTTPServer:
    st = store or SQLiteStore()
    return ThreadingHTTPServer((host or settings.host, port if port is not None else settings.port), make_handler(st, FRONTEND_DIR))


if __name__ == "__main__":
    srv = create_server()
    host, port = srv.server_address
    print(f"ModelScope running at http://{host}:{port} (Zero-Cost Stdlib + SQLite Mode)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()
