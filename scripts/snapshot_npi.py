"""Pre-fill the offline NPI fallback before demo day (run on good wifi, then commit data/npi_snapshot/).

    python scripts/snapshot_npi.py              # ZIP 95112 (the demo ZIP)
    python scripts/snapshot_npi.py 95112 94103  # several ZIP areas

For each ZIP and care type it runs a live Care Finder search, which saves the snapshot
(providers + ZIP centroids) to data/npi_snapshot/<zip3>_<care_type>.json. If the registry
is unreachable later, the Care Finder serves these, labeled "saved listing from <date>".
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.care_finder.finder import find_care  # noqa: E402
from common import npi_snapshot  # noqa: E402
from common.clients.npi import TAXONOMIES  # noqa: E402
from common.models import CareSearchRequest  # noqa: E402


async def main(zips: list[str]) -> int:
    failed = 0
    for z in zips:
        for care_type in TAXONOMIES:
            res = await find_care(CareSearchRequest(zip=z, care_type=care_type, limit=10))
            if res.ok and "npi_snapshot" not in res.degraded:
                print(f"OK    {z} {care_type:12} {len(res.providers)} providers -> {npi_snapshot.SNAPSHOT_DIR.name}/{z[:3]}_{care_type}.json")
            else:
                failed += 1
                why = "registry unreachable (served old snapshot)" if res.ok else (res.error or "failed")
                print(f"FAIL  {z} {care_type:12} {why}")
    print("\nCommit data/npi_snapshot/ so the demo works offline." if not failed else "\nSome snapshots failed: retry on better wifi.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:] or ["95112"])))
