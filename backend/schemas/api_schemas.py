"""Pydantic schemas for ModelScope FastAPI endpoints."""

from __future__ import annotations

from typing import Any

try:
    from pydantic import BaseModel, Field

    HAS_PYDANTIC = True
except ImportError:
    HAS_PYDANTIC = False
    BaseModel = object  # type: ignore[misc,assignment]

if HAS_PYDANTIC:

    class ModelSummarySchema(BaseModel):
        id: str
        name: str
        developer_slug: str
        model_type: str
        context_window: int | None = None
        input_price_per_1m: float | None = None
        output_price_per_1m: float | None = None
        blended_price_per_1m: float | None = None
        license_name: str | None = None
        gguf_available: bool = False
        weights_available: bool = False
        input_modalities: list[str] = Field(default_factory=lambda: ["text"])
        release_date: str | None = None
        best_swebench_verified: float | None = None

    class PaginatedModelsResponse(BaseModel):
        total: int
        page: int
        page_size: int
        items: list[dict[str, Any]]

    class CompareRequest(BaseModel):
        model_ids: list[str] = Field(..., min_length=2, max_length=5)

    class AuthRegisterRequest(BaseModel):
        email: str
        password: str = Field(..., min_length=8)
        display_name: str = ""

    class AuthLoginRequest(BaseModel):
        email: str
        password: str

    class SaveComparisonRequest(BaseModel):
        title: str
        model_ids: list[str] = Field(..., min_length=2, max_length=5)

    class HealthResponse(BaseModel):
        status: str
        service: str
        version: str
        mode: str
        zero_cost_policy: bool = True
        tracked_models: int
        data_sources: int
        quota_status: str
