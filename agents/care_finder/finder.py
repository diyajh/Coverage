"""Care Finder core: NPI Registry providers, enriched by Places, ranked by network/distance/hours."""

from __future__ import annotations

import re
from urllib.parse import quote_plus

from common import geo, network_status, npi_snapshot
from common.clients import npi, places
from common.models import CareResults, CareSearchRequest, Provider

STATUS_RANK = {"verified_in": 0, "listed": 1, "unverified": 2, "verified_out": 3}
# employer-only / occupational sites aren't useful to a student walking in
_EXCLUDE = re.compile(r"occupational|employer health|healthworks|workers'? comp|concentra", re.I)
_STOP = {"inc", "llc", "the", "of", "medical", "group", "center", "corp", "corporation", "pc", "a", "md"}


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)[-10:]


def _tokens(s: str) -> set[str]:
    return {w for w in re.sub(r"[^a-z0-9 ]", " ", s.lower()).split() if w not in _STOP and len(w) > 1}


def _match(p: Provider, cands: list[places.Place]) -> places.Place | None:
    for c in cands:
        if c.phone and p.phone and _digits(c.phone) == _digits(p.phone):
            return c
    pt = _tokens(p.name)
    best, score = None, 0.0
    for c in cands:
        ct = _tokens(c.name)
        if not pt or not ct:
            continue
        s = len(pt & ct) / len(pt | ct)
        # same street number is a strong signal
        num = p.address.split(" ")[0]
        if num.isdigit() and c.address.startswith(num + " "):
            s += 0.3
        if s > score:
            best, score = c, s
    return best if score >= 0.5 else None


def _today_hours(weekday_hours: list[str]) -> str:
    from datetime import datetime

    if not weekday_hours:
        return ""
    day = datetime.now().strftime("%A")
    for line in weekday_hours:
        if line.startswith(day):
            return "Today " + line.split(":", 1)[1].strip()
    return ""


async def find_care(req: CareSearchRequest) -> CareResults:
    zip5 = (req.zip or "").strip()[:5]
    if not re.fullmatch(r"\d{5}", zip5):
        return CareResults(ok=False, error="Please enter a 5-digit US ZIP code.")
    care_type = req.care_type if req.care_type in npi.TAXONOMIES else "urgent_care"

    degraded: list[str] = []
    snap_cents: dict[str, tuple[float, float]] = {}
    orgs = await npi.search(zip5, care_type)
    live = orgs is not None
    if orgs is None:
        # Registry unreachable (venue wifi, outage): fall back to the last saved results.
        snap = npi_snapshot.load(zip5, care_type)
        if snap is None:
            return CareResults(
                ok=False,
                error="The NPI provider registry isn't responding right now.",
                degraded=["npi_unavailable"],
            )
        orgs, snap_cents, fetched_at = snap
        degraded.append("npi_snapshot")
        if fetched_at:
            degraded.append(f"npi_snapshot_at:{fetched_at}")
    if not orgs:
        return CareResults(ok=False, error=f"No {care_type.replace('_', ' ')} providers found near {zip5}.")

    cents = await geo.zip_centroids({zip5} | {o.zip5 for o in orgs})
    # zippopotam.us may be down too: fill gaps from the snapshot's saved centroids
    if not snap_cents and any(v is None for v in cents.values()):
        saved = npi_snapshot.load(zip5, care_type)
        snap_cents = saved[1] if saved else {}
    for z, c in snap_cents.items():
        if cents.get(z) is None:
            cents[z] = c
    if live:
        npi_snapshot.save(zip5, care_type, orgs, cents)
    origin = cents.get(zip5)
    if origin is None:
        degraded.append("distance_unavailable")

    provs: list[Provider] = []
    seen: set[tuple[str, str]] = set()
    for o in orgs:
        key = (o.name.lower(), o.address.lower())
        if key in seen or _EXCLUDE.search(o.name):  # registries often list the same site twice
            continue
        seen.add(key)
        status, source, at = network_status.lookup(req.plan_id, o.npi)
        dist = None
        c = cents.get(o.zip5)
        if origin and c:
            dist = round(geo.haversine_mi(origin, c), 1)
        provs.append(
            Provider(
                npi=o.npi,
                name=o.name,
                address=o.address.title(),
                city=o.city.title(),
                zip=o.zip5,
                phone=o.phone,
                taxonomy=o.taxonomy,
                distance_mi=dist,
                maps_url="https://www.google.com/maps/search/?api=1&query="
                + quote_plus(f"{o.name} {o.address} {o.city} {o.zip5}"),
                network_status=status,
                status_source=source,
                verified_at=at,
            )
        )

    # narrow to the nearest few before (paid) enrichment
    provs.sort(key=lambda p: (STATUS_RANK[p.network_status], p.distance_mi if p.distance_mi is not None else 999))
    shortlist = provs[: max(req.limit * 3, 10)]

    if places.available():
        query = {"urgent_care": "urgent care", "pharmacy": "pharmacy", "clinic": "medical clinic"}[care_type]
        cands = await places.text_search(f"{query} near {zip5}")
        if cands is None:
            degraded.append("places_unavailable")
        else:
            for p in shortlist:
                m = _match(p, cands)
                if not m:
                    continue
                p.open_now = m.open_now
                p.hours = _today_hours(m.weekday_hours)
                p.maps_url = m.maps_url or p.maps_url
                if origin and m.lat is not None and m.lng is not None:
                    p.distance_mi = round(geo.haversine_mi(origin, (m.lat, m.lng)), 1)
    else:
        degraded.append("places_unavailable")

    shortlist.sort(
        key=lambda p: (
            STATUS_RANK[p.network_status],
            p.distance_mi if p.distance_mi is not None else 999,
            0 if p.open_now else 1,
        )
    )
    picked: list[Provider] = []
    orgs_seen: set[str] = set()
    for p in shortlist:  # already sorted, so the best site of each organization is kept
        org = " ".join(sorted(_tokens(p.name)))
        if org in orgs_seen:
            continue
        orgs_seen.add(org)
        picked.append(p)
    return CareResults(ok=True, providers=picked[: req.limit], degraded=degraded)
