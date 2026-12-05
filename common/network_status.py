"""Network status: seeded demo directory + short-lived cache of phone-verified results.

The demo directory is NOT real insurer network data; every badge built from it says so.
The verified cache stores only (plan_id, npi, status, timestamp): no personal data.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from common.config import DATA_DIR, REPO_ROOT

DIRECTORY_PATH = REPO_ROOT / "agents" / "care_finder" / "network_directory.json"
VERIFIED_PATH = DATA_DIR / "verified_cache.json"
VERIFIED_TTL = timedelta(hours=24)


def _read(path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def lookup(plan_id: str | None, npi: str) -> tuple[str, str, str | None]:
    """-> (status, source, verified_at). Status: verified_in | verified_out | listed | unverified."""
    if not plan_id:
        return "unverified", "", None
    v = _read(VERIFIED_PATH).get(plan_id, {}).get(npi)
    if v:
        at = datetime.fromisoformat(v["at"])
        if datetime.now(timezone.utc) - at < VERIFIED_TTL:
            return v["status"], "phone verification", v["at"]
    if npi in _read(DIRECTORY_PATH).get("plans", {}).get(plan_id, []):
        return "listed", "demo directory", None
    return "unverified", "", None


def record_verification(plan_id: str, npi: str, accepted: bool) -> str:
    data = _read(VERIFIED_PATH)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    data.setdefault(plan_id, {})[npi] = {"status": "verified_in" if accepted else "verified_out", "at": at}
    DATA_DIR.mkdir(exist_ok=True)
    VERIFIED_PATH.write_text(json.dumps(data, indent=1))
    return at
