"""Care Finder ranking, dedup, filters and Places matching. NPI, geo and Places are monkeypatched."""

from __future__ import annotations

import json

import pytest

from agents.care_finder import finder
from common import geo, network_status, npi_snapshot
from common.clients import npi, places
from common.clients.npi import NpiOrg
from common.models import CareSearchRequest, Provider

CENTROIDS = {"95112": (37.35, -121.88), "95122": (37.33, -121.83), "95110": (37.34, -121.91), "95118": (37.25, -121.89)}

ORGS = [
    NpiOrg("1000000001", "FAR URGENT CARE", "1 Far Rd", "SAN JOSE", "95118", "4085550001", "Urgent Care"),
    NpiOrg("1000000002", "NEAR URGENT CARE", "2 Near St", "SAN JOSE", "95112", "4085550002", "Urgent Care"),
    NpiOrg("1000000003", "NEAR URGENT CARE", "2 Near St", "SAN JOSE", "95112", "4085550002", "Urgent Care"),  # dup
    NpiOrg("1000000004", "BAY AREA OCCUPATIONAL MEDICAL GROUP, PC", "3 Work Ave", "SAN JOSE", "95112", "", "Urgent Care"),
    NpiOrg("1000000005", "U.S. HEALTHWORKS MEDICAL GROUP, PC", "4 Work Ave", "SAN JOSE", "95112", "", "Urgent Care"),
    NpiOrg("1000000006", "MID URGENT CARE", "6 Mid St", "SAN JOSE", "95122", "4085550006", "Urgent Care"),
    NpiOrg("1000000007", "LISTED FAR CARE", "7 Far Rd", "SAN JOSE", "95118", "4085550007", "Urgent Care"),
]


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """No network, isolated network-status files."""
    state = {"orgs": list(ORGS), "places": None}

    async def fake_search(zip_code, care_type, limit=200):
        return state["orgs"]

    async def fake_centroids(zips):
        return {z: CENTROIDS.get(z) for z in zips}

    async def fake_places(query, max_results=20):
        return state["places"]

    monkeypatch.setattr(npi, "search", fake_search)
    monkeypatch.setattr(geo, "zip_centroids", fake_centroids)
    monkeypatch.setattr(places, "text_search", fake_places)
    monkeypatch.setattr(places, "available", lambda: state["places"] is not None)
    directory = tmp_path / "dir.json"
    directory.write_text(json.dumps({"plans": {"demo-plan": ["1000000007"]}}))
    monkeypatch.setattr(network_status, "DIRECTORY_PATH", directory)
    monkeypatch.setattr(network_status, "VERIFIED_PATH", tmp_path / "verified.json")
    monkeypatch.setattr(network_status, "DATA_DIR", tmp_path)
    monkeypatch.setattr(npi_snapshot, "SNAPSHOT_DIR", tmp_path / "npi_snapshot")
    return state


async def test_rank_dedup_and_filter(offline):
    res = await finder.find_care(CareSearchRequest(zip="95112", care_type="urgent_care", plan_id="demo-plan", limit=10))
    assert res.ok
    names = [p.name for p in res.providers]
    # listed-in-network first, then unverified by distance
    assert names == ["LISTED FAR CARE", "NEAR URGENT CARE", "MID URGENT CARE", "FAR URGENT CARE"]
    assert res.providers[0].network_status == "listed" and res.providers[0].status_source == "demo directory"
    assert all("OCCUPATIONAL" not in n and "HEALTHWORKS" not in n for n in names)
    assert names.count("NEAR URGENT CARE") == 1
    assert res.providers[1].distance_mi == 0.0
    assert "places_unavailable" in res.degraded
    assert all(p.maps_url.startswith("https://www.google.com/maps/") for p in res.providers)


async def test_limit(offline):
    res = await finder.find_care(CareSearchRequest(zip="95112", plan_id="demo-plan", limit=2))
    assert len(res.providers) == 2


async def test_verified_beats_listed(offline):
    network_status.record_verification("demo-plan", "1000000006", accepted=True)
    network_status.record_verification("demo-plan", "1000000002", accepted=False)
    res = await finder.find_care(CareSearchRequest(zip="95112", plan_id="demo-plan", limit=10))
    order = [(p.name, p.network_status) for p in res.providers]
    assert order[0] == ("MID URGENT CARE", "verified_in")
    assert order[-1] == ("NEAR URGENT CARE", "verified_out")
    assert res.providers[0].verified_at


async def test_no_plan_means_unverified(offline):
    res = await finder.find_care(CareSearchRequest(zip="95112", limit=10))
    assert {p.network_status for p in res.providers} == {"unverified"}


async def test_bad_zip(offline):
    res = await finder.find_care(CareSearchRequest(zip="95A12"))
    assert not res.ok and "ZIP" in res.error


async def test_registry_down_without_snapshot(offline):
    offline["orgs"] = None
    res = await finder.find_care(CareSearchRequest(zip="95112"))
    assert not res.ok and "registry" in res.error.lower()
    assert "npi_unavailable" in res.degraded


async def test_live_search_saves_snapshot_then_serves_it_when_registry_is_down(offline):
    live = await finder.find_care(CareSearchRequest(zip="95112", limit=10))
    assert live.ok and "npi_snapshot" not in live.degraded
    assert (npi_snapshot.SNAPSHOT_DIR / "951_urgent_care.json").exists()

    offline["orgs"] = None  # registry goes down
    res = await finder.find_care(CareSearchRequest(zip="95112", limit=10))
    assert res.ok and res.providers
    assert "npi_snapshot" in res.degraded
    assert any(d.startswith("npi_snapshot_at:") for d in res.degraded)
    assert [p.npi for p in res.providers] == [p.npi for p in live.providers]


async def test_snapshot_centroids_cover_a_zippopotam_outage(offline, monkeypatch):
    await finder.find_care(CareSearchRequest(zip="95112", limit=10))  # saves orgs + centroids

    async def no_centroids(zips):
        return {z: None for z in zips}

    monkeypatch.setattr(geo, "zip_centroids", no_centroids)
    offline["orgs"] = None
    res = await finder.find_care(CareSearchRequest(zip="95112", limit=10))
    assert res.ok and "distance_unavailable" not in res.degraded
    assert any(p.distance_mi is not None for p in res.providers)


def test_snapshot_load_ignores_corrupt_files(offline):
    npi_snapshot.SNAPSHOT_DIR.mkdir(parents=True)
    (npi_snapshot.SNAPSHOT_DIR / "951_urgent_care.json").write_text("{not json")
    assert npi_snapshot.load("95112", "urgent_care") is None


async def test_no_results(offline):
    offline["orgs"] = []
    res = await finder.find_care(CareSearchRequest(zip="95112"))
    assert not res.ok and res.error


async def test_places_enrichment(offline):
    offline["places"] = [
        places.Place("Near Urgent Care", "2 Near St, San Jose, CA", 37.351, -121.881, "(408) 555-0002", True,
                     [f"{d}: 8:00 AM – 8:00 PM" for d in
                      ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]],
                     "https://maps.google.com/?cid=1"),
    ]
    res = await finder.find_care(CareSearchRequest(zip="95112", limit=10))
    near = next(p for p in res.providers if p.name == "NEAR URGENT CARE")
    assert near.open_now is True and near.hours.startswith("Today 8:00 AM")
    assert near.maps_url == "https://maps.google.com/?cid=1"
    assert "places_unavailable" not in res.degraded
    # nearest after precise Places geocoding
    assert res.providers[0].name == "NEAR URGENT CARE"


async def test_places_down_degrades(offline, monkeypatch):
    monkeypatch.setattr(places, "available", lambda: True)
    offline["places"] = None
    res = await finder.find_care(CareSearchRequest(zip="95112", limit=10))
    assert res.ok and "places_unavailable" in res.degraded


def _p(name, address="2 Near St", phone=""):
    return Provider(npi="1", name=name, address=address, phone=phone)


def _pl(name, address="2 Near St, San Jose", phone=""):
    return places.Place(name, address, None, None, phone, None, [], "")


def test_match_by_phone():
    m = finder._match(_p("TOTALLY DIFFERENT NAME LLC", phone="408-555-0002"), [_pl("x", phone="(408) 555-0002")])
    assert m is not None


def test_match_by_name():
    assert finder._match(_p("BAY AREA URGENT CARE, INC."), [_pl("Bay Area Urgent Care")]) is not None


def test_match_street_number_helps():
    m = finder._match(_p("EVERGREEN URGENT CARE INC", "2365 Quimby Road"),
                      [_pl("Evergreen Walk-In Care", "2365 Quimby Rd, San Jose")])
    assert m is not None


def test_no_false_match():
    assert finder._match(_p("BAY AREA URGENT CARE, INC."), [_pl("Costco Pharmacy", "2201 Senter Rd")]) is None
