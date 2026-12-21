"""Hugging Face public model catalog collector (₹0 anonymous or optional free HF_TOKEN)."""

from __future__ import annotations

import time
from typing import Any

from backend.collectors.base import BaseCollector, CollectorResult
from backend.config import settings


def _extract_license(tags: list[str]) -> str | None:
    for tag in tags:
        if tag.startswith("license:"):
            return tag.split(":", 1)[1].upper()
    return None


def normalize_hf_model(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Hugging Face /api/models entry without inventing missing metadata."""
    repo_id = str(raw.get("id") or "").strip()
    dev_slug = repo_id.split("/", 1)[0].lower() if "/" in repo_id else "community"
    tags = [str(t) for t in (raw.get("tags") or [])]
    tags_lower = {t.lower() for t in tags}

    return {
        "hugging_face_id": repo_id,
        "developer_slug": dev_slug,
        "name": repo_id.split("/", 1)[-1],
        "model_type": "open_weight",
        "license_name": _extract_license(tags),
        "weights_available": not bool(raw.get("private", False)),
        "local_deploy_support": True,
        "gguf_available": "gguf" in tags_lower or "gguf" in repo_id.lower(),
        "pipeline_tag": raw.get("pipeline_tag"),
        "popularity_downloads": raw.get("downloads"),
        "popularity_likes": raw.get("likes"),
        "created_at": str(raw.get("createdAt") or "")[:10] or None,
        "last_modified": str(raw.get("lastModified") or "")[:10] or None,
        "official_url": f"https://huggingface.co/{repo_id}",
        "source_slug": "huggingface",
    }


class HuggingFaceCollector(BaseCollector):
    source_slug = "huggingface"
    source_name = "Hugging Face Hub Public API"
    base_url = f"{settings.huggingface_api_base}/models"

    def collect(self, limit: int = 50, sort: str = "downloads", use_cache: bool = True) -> CollectorResult:
        t0 = time.time()
        url = f"{self.base_url}?sort={sort}&direction=-1&limit={limit}&filter=text-generation"
        headers = {"Authorization": f"Bearer {settings.hf_token}"} if settings.hf_token else None
        try:
            raw_list, from_cache = self.fetch_json(url, headers=headers, use_cache=use_cache)
            if not isinstance(raw_list, list) or not raw_list:
                return CollectorResult(
                    source_slug=self.source_slug,
                    status="failed",
                    error_message="Hugging Face returned empty list; existing records preserved.",
                    duration_ms=int((time.time() - t0) * 1000),
                )
            normalized = [normalize_hf_model(item) for item in raw_list if item.get("id")]
            unique, skipped = self.deduplicate_by_key(normalized, lambda r: r["hugging_face_id"].lower())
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
