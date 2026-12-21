"""
Base collector with zero-cost caching, polite rate limiting, retries,
empty-response protection, and safe duplicate detection.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.config import DATA_DIR, settings


@dataclass
class CollectorResult:
    source_slug: str
    status: str  # success | partial | failed | skipped_quota
    records: list[dict[str, Any]] = field(default_factory=list)
    error_message: str | None = None
    from_cache: bool = False
    duration_ms: int = 0
    duplicates_skipped: int = 0


class BaseCollector:
    source_slug: str = "base"
    source_name: str = "Base Collector"
    base_url: str = ""

    def __init__(self, cache_dir: Path | None = None) -> None:
        self.cache_dir = cache_dir or (DATA_DIR / "cache")
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        return self.cache_dir / f"{self.source_slug}_{digest}.json"

    def fetch_json(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        use_cache: bool = True,
        ttl_seconds: int | None = None,
    ) -> tuple[Any, bool]:
        """Fetch JSON with disk cache, polite delay, and exponential backoff retries."""
        cache_path = self._cache_path(url)
        ttl = ttl_seconds if ttl_seconds is not None else settings.collector_cache_ttl_seconds

        if use_cache and cache_path.exists():
            age = time.time() - cache_path.stat().st_mtime
            if age <= ttl:
                return json.loads(cache_path.read_text(encoding="utf-8")), True

        req_headers = {
            "User-Agent": "ModelScope/1.0 (+free-open-model-intelligence-tracker)",
            "Accept": "application/json",
        }
        if headers:
            req_headers.update(headers)

        last_err: Exception | None = None
        for attempt in range(1, settings.collector_max_retries + 1):
            try:
                if attempt > 1:
                    time.sleep(min(8.0, 2.0 ** (attempt - 1)))
                else:
                    time.sleep(settings.collector_rate_limit_delay)
                req = urllib.request.Request(url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=settings.collector_timeout_seconds) as resp:
                    body = resp.read().decode("utf-8")
                    if not body.strip():
                        raise ValueError("Empty response body — refusing to overwrite existing data")
                    data = json.loads(body)
                    cache_path.write_text(json.dumps(data), encoding="utf-8")
                    return data, False
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
                last_err = exc
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                    # Respect rate limits immediately with a longer pause or cache fallback
                    break

        if cache_path.exists():
            # Preserve existing cached data when live source is unavailable
            return json.loads(cache_path.read_text(encoding="utf-8")), True
        raise RuntimeError(f"{self.source_name} failed after retries: {last_err}")

    @staticmethod
    def deduplicate_by_key(records: list[dict[str, Any]], key_fn) -> tuple[list[dict[str, Any]], int]:
        """Deduplicate records preserving first occurrence."""
        seen = set()
        unique: list[dict[str, Any]] = []
        skipped = 0
        for rec in records:
            key = key_fn(rec)
            if not key or key in seen:
                skipped += 1
                continue
            seen.add(key)
            unique.append(rec)
        return unique, skipped
