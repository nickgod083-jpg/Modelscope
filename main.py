"""
ModelScope FastAPI Application (for environments with requirements.txt installed).
For zero-dependency local execution, run: python -m backend.standalone_server
"""

from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.analytics.engine import estimate_local_vram_gb
from backend.config import FRONTEND_DIR
from backend.scheduler.jobs import run_job
from backend.services.sqlite_store import SQLiteStore, verify_session_token

app = FastAPI(
    title="ModelScope API",
    description="Free AI Model Intelligence & Comparison Platform API (Zero-Cost ₹0 Architecture)",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

store = SQLiteStore()


def _current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    payload = verify_session_token(authorization.split(" ", 1)[1].strip())
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired session token.")
    return payload


def _admin_user(user: dict = Depends(_current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required.")
    return user


@app.get("/api/health")
def health():
    summary = store.get_dashboard_summary()
    return {
        "status": "ok",
        "service": "ModelScope",
        "version": "1.0.0",
        "mode": "fastapi-sqlite",
        "zero_cost_policy": True,
        "tracked_models": summary["kpis"]["total_models"],
        "data_sources": summary["kpis"]["data_sources_count"],
        "quota_status": summary["quota"]["overall_status"],
    }


@app.get("/api/analytics/dashboard")
def dashboard():
    return store.get_dashboard_summary()


@app.get("/api/models")
def list_models(
    q: str = "",
    model_type: str = "",
    developer: str = "",
    modality: str = "",
    min_context: int = 0,
    gguf_only: bool = False,
    free_only: bool = False,
    tool_calling_only: bool = False,
    reasoning_only: bool = False,
    sort: str = "newest",
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
):
    return store.list_models(q, model_type, developer, modality, min_context, gguf_only, free_only, tool_calling_only, reasoning_only, sort, page, page_size)


@app.get("/api/models/{model_id:path}/history")
def model_history(model_id: str):
    return store.get_model_history(model_id)


@app.get("/api/models/{model_id:path}/benchmarks")
def model_benchmarks(model_id: str):
    m = store.get_model(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="Model not found.")
    return {"model_id": model_id, "results": m.get("benchmark_results", [])}


@app.get("/api/models/{model_id:path}/pricing")
def model_pricing(model_id: str):
    hist = store.get_model_history(model_id)
    return {"model_id": model_id, "pricing_history": hist["pricing_history"]}


@app.get("/api/models/{model_id:path}")
def model_detail(model_id: str):
    m = store.get_model(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="Model not found.")
    return m


@app.get("/api/compare")
def compare(ids: str = Query(..., description="Comma-separated model IDs (2 to 5)")):
    try:
        return store.compare_models(ids.split(","))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/benchmarks")
def benchmarks():
    return {"items": store.get_benchmarks()}


@app.get("/api/leaderboards")
def leaderboards(benchmark: str = "swe-bench-verified", provenance: str = "", model_type: str = "", q: str = "", limit: int = 100):
    return store.get_leaderboard(benchmark, provenance, model_type, q, limit)


@app.get("/api/pricing")
def pricing(model_type: str = ""):
    return store.get_pricing_overview(model_type)


@app.get("/api/efficiency")
def efficiency(params_b: float = 32.0, quant: str = "Q4_K_M", context: int = 8192):
    try:
        return {"estimate": estimate_local_vram_gb(params_b, quant, context)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/releases")
def releases(page_size: int = 25):
    return store.list_models(sort="newest", page=1, page_size=page_size)


@app.get("/api/updates")
def updates():
    return {"updates": store.get_dashboard_summary()["recent_updates"]}


@app.post("/api/auth/register")
def register(payload: dict):
    try:
        return store.register_user(payload.get("email", ""), payload.get("password", ""), payload.get("display_name", ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/login")
def login(payload: dict):
    try:
        return store.login_user(payload.get("email", ""), payload.get("password", ""))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


@app.get("/api/user/workspace")
def workspace(user: dict = Depends(_current_user)):
    return store.get_user_workspace(user["sub"])


@app.get("/api/admin/overview")
def admin_overview(_: dict = Depends(_admin_user)):
    return store.get_admin_overview()


@app.post("/api/admin/trigger")
def admin_trigger(payload: dict, _: dict = Depends(_admin_user)):
    return run_job(payload.get("job_name", "data_quality_check"), store=store)


if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
