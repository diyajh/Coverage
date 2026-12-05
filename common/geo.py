"""ZIP centroid lookup (zippopotam.us, public, no key) + haversine distance, with a disk cache."""

from __future__ import annotations

import asyncio
import json
import math

from common.clients.http import request_json
from common.config import DATA_DIR

_CACHE_FILE = DATA_DIR / "zip_centroids.json"
_cache: dict[str, list[float] | None] | None = None


def _load() -> dict[str, list[float] | None]:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_CACHE_FILE.read_text())
        except (OSError, ValueError):
            _cache = {}
    return _cache


def _save() -> None:
    try:
        DATA_DIR.mkdir(exist_ok=True)
        _CACHE_FILE.write_text(json.dumps(_load()))
    except OSError:
        pass


async def zip_centroid(zip5: str) -> tuple[float, float] | None:
    cache = _load()
    if zip5 in cache:
        v = cache[zip5]
        return (v[0], v[1]) if v else None
    data = await request_json("GET", f"https://api.zippopotam.us/us/{zip5}", timeout=6.0, retries=1)
    coords = None
    if data and data.get("places"):
        p = data["places"][0]
        coords = (float(p["latitude"]), float(p["longitude"]))
    if data is not None:  # cache real answers (incl. unknown ZIPs), not network failures
        cache[zip5] = list(coords) if coords else None
    return coords


async def zip_centroids(zips: set[str]) -> dict[str, tuple[float, float] | None]:
    keys = sorted(zips)
    sem = asyncio.Semaphore(8)

    async def one(z: str):
        async with sem:
            return await zip_centroid(z)

    vals = await asyncio.gather(*(one(z) for z in keys))
    _save()
    return dict(zip(keys, vals))


def haversine_mi(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))
