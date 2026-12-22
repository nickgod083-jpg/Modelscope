"""OpenRouter public catalog collector (no API key required for GET /api/v1/models)."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any

from backend.collectors.base import BaseCollector, CollectorResult
from backend.config import settings

PARAM_COUNT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*[Bb]\b")
ACTIVE_PARAM_RE = re.compile(r"\((\d+(?:\.\d+)?)\s*[Bb]\s*active\)", re.IGNORECASE)


def _to_price_per_1m(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
        if val < 0:
            return None
        return round(val * 1_000_000, 6)
    except (ValueError, TypeError):
        return None


def normalize_openrouter_model(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a single OpenRouter /api/v1/models record without inventing data."""
    model_id = str(raw.get("id", "")).strip()
    dev_slug = model_id.split("/", 1)[0].lstrip("~") if "/" in model_id else "unknown"
    pricing = raw.get("pricing") or {}
    arch = raw.get("architecture") or {}
    params = raw.get("supported_parameters") or []
    desc = str(raw.get("description") or "")

    created_ts = raw.get("created")
    release_date = None
    if isinstance(created_ts, (int, float)) and created_ts > 0:
        release_date = datetime.fromtimestamp(created_ts, tz=timezone.utc).strftime("%Y-%m-%d")

    total_params_b: float | None = None
    active_params_b: float | None = None
    m_active = ACTIVE_PARAM_RE.search(desc)
    if m_active:
        active_params_b = float(m_active.group(1))
    m_total = PARAM_COUNT_RE.search(f"{raw.get('name', '')} {desc[:240]}")
    if m_total:
        candidate = float(m_total.group(1))
        if 0.1 <= candidate <= 5000:
            total_params_b = candidate

    is_open = bool(raw.get("is_open_weight"))
    in_price = _to_price_per_1m(pricing.get("prompt"))
    out_price = _to_price_per_1m(pricing.get("completion"))
    cache_read = _to_price_per_1m(pricing.get("input_cache_read"))
    cache_write = _to_price_per_1m(pricing.get("input_cache_write"))
    reasoning_p = _to_price_per_1m(pricing.get("internal_reasoning"))
    image_p = float(pricing["image"]) if pricing.get("image") not in (None, "") else None
    audio_p = _to_price_per_1m(pricing.get("audio"))

    input_mods = arch.get("input_modalities") or ["text"]
    output_mods = arch.get("output_modalities") or ["text"]
    top_provider = raw.get("top_provider") or {}

    raw_details = str((raw.get("links") or {}).get("details") or "").strip()
    official_url = raw_details if raw_details.startswith(("http://", "https://")) else f"https://openrouter.ai/{model_id}"

    return {
        "id": model_id,
        "canonical_slug": str(raw.get("canonical_slug") or model_id),
        "name": str(raw.get("name") or model_id),
        "developer_slug": dev_slug,
        "hugging_face_id": raw.get("hugging_face_id") or None,
        "description": desc[:600],
        "model_type": "open_weight" if is_open else "proprietary",
        "license_name": "Open-Weight (verify repo)" if is_open else "Proprietary",
        "commercial_use": None,
        "weights_available": bool(raw.get("hugging_face_id")) or is_open,
        "api_available": True,
        "local_deploy_support": bool(raw.get("hugging_face_id")) or is_open,
        "gguf_available": False,
        "release_date": release_date,
        "knowledge_cutoff": raw.get("knowledge_cutoff") or None,
        "official_url": official_url,
        "source_slug": "openrouter",
        "architecture": arch.get("instruct_type") or arch.get("modality") or None,
        "tokenizer": arch.get("tokenizer") or None,
        "total_params_b": total_params_b,
        "active_params_b": active_params_b,
        "context_window": raw.get("context_length"),
        "max_output_tokens": top_provider.get("max_completion_tokens"),
        "input_modalities": input_mods,
        "output_modalities": output_mods,
        "tool_calling": "tools" in params or "tool_choice" in params,
        "structured_output": "structured_outputs" in params or "response_format" in params,
        "reasoning_mode": "reasoning" in params or bool(raw.get("reasoning")),
        "pricing": {
            "provider_slug": "openrouter",
            "pricing_unit": "usd_per_1m_tokens",
            "input_price_per_1m": in_price,
            "output_price_per_1m": out_price,
            "cached_input_per_1m": cache_read,
            "cache_write_per_1m": cache_write,
            "reasoning_per_1m": reasoning_p,
            "image_price": image_p,
            "audio_price_per_1m": audio_p,
            "is_free_tier": (in_price == 0 and out_price == 0) or model_id.endswith(":free"),
            "source_name": "OpenRouter API",
        },
    }


class OpenRouterCollector(BaseCollector):
    source_slug = "openrouter"
    source_name = "OpenRouter Public Models API"
    base_url = f"{settings.openrouter_api_base}/models"

    def collect(self, use_cache: bool = True) -> CollectorResult:
        t0 = time.time()
        try:
            payload, from_cache = self.fetch_json(self.base_url, use_cache=use_cache)
            raw_list = payload.get("data") if isinstance(payload, dict) else None
            if not raw_list:
                return CollectorResult(
                    source_slug=self.source_slug,
                    status="failed",
                    error_message="OpenRouter returned empty model list; existing records preserved.",
                    duration_ms=int((time.time() - t0) * 1000),
                )
            normalized = [normalize_openrouter_model(item) for item in raw_list if item.get("id")]
            unique, skipped = self.deduplicate_by_key(normalized, lambda r: r["id"].lower())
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
