"""Shared HTTP helper: timeout + 1 retry with backoff. Callers turn None into a typed fallback."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

log = logging.getLogger("coverage.http")


async def request_json(
    method: str,
    url: str,
    *,
    timeout: float = 8.0,
    retries: int = 1,
    backoff: float = 0.6,
    **kwargs: Any,
) -> Any | None:
    """Return parsed JSON, or None after retries are exhausted. Never raises."""
    for attempt in range(retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.request(method, url, **kwargs)
            if r.status_code >= 500 or r.status_code == 429:
                raise httpx.HTTPStatusError("retryable", request=r.request, response=r)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            # log the host only: URLs/params may contain user ZIPs or keys
            log.warning("http %s %s failed (attempt %d): %s", method, httpx.URL(url).host, attempt + 1, type(e).__name__)
            if attempt < retries:
                await asyncio.sleep(backoff * (2**attempt))
    return None
