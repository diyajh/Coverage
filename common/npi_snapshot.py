"""Offline fallback for the NPI Registry: a saved copy of provider results per 3-digit ZIP area.

Why: the demo runs on venue wifi. If the registry (or zippopotam.us) is unreachable, the Care
Finder serves the last good results instead of a dead end, and the card says they're saved.

- Every successful live search refreshes the snapshot (best effort, never raises).
- `python scripts/snapshot_npi.py 95112` pre-fills it before demo day; commit data/npi_snapshot/.
- Snapshots also carry ZIP centroids, so distances still work when zippopotam.us is down.

Files: data/npi_snapshot/<zip3>_<care_type>.json  (public registry data only, no user data)
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from common.clients.npi import NpiOrg
from common.config import DATA_DIR

log = logging.getLogger("coverage.npi_snapshot")

SNAPSHOT_DIR: Path = DATA_DIR / "npi_snapshot"
FORMAT_VERSION = 1


def _path(zip5: str, care_type: str) -> Path:
    return SNAPSHOT_DIR / f"{zip5[:3]}_{care_type}.json"


def save(
    zip5: str,
    care_type: str,
    orgs: list[NpiOrg],
    centroids: dict[str, tuple[float, float] | None] | None = None,
    *,
    now: datetime | None = None,
) -> None:
    """Write (or merge centroids into) the snapshot for this ZIP area. Never raises."""
    if not orgs:
        return
    try:
        path = _path(zip5, care_type)
        old_cents: dict = {}
        if path.exists():
            try:
                old_cents = json.loads(path.read_text()).get("centroids", {}) or {}
            except (OSError, ValueError):
                old_cents = {}
        cents = dict(old_cents)
        for z, c in (centroids or {}).items():
            if c:
                cents[z] = [c[0], c[1]]
        data = {
            "version": FORMAT_VERSION,
            "zip3": zip5[:3],
            "care_type": care_type,
            "fetched_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
            "orgs": [asdict(o) for o in orgs],
            "centroids": cents,
        }
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        tmp.replace(path)  # atomic: a crash never leaves a half-written snapshot
    except OSError as e:
        log.warning("npi snapshot save failed: %s", type(e).__name__)


def load(zip5: str, care_type: str) -> tuple[list[NpiOrg], dict[str, tuple[float, float]], str] | None:
    """(orgs, centroids, fetched_at ISO string) or None if there's no usable snapshot."""
    try:
        data = json.loads(_path(zip5, care_type).read_text())
    except (OSError, ValueError):
        return None
    try:
        orgs = [NpiOrg(**o) for o in data.get("orgs", [])]
    except TypeError:
        return None
    if not orgs:
        return None
    cents = {z: (float(c[0]), float(c[1])) for z, c in (data.get("centroids") or {}).items() if c}
    return orgs, cents, str(data.get("fetched_at", ""))
