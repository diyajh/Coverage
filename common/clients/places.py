"""Google Places API (New) text search, used only to enrich NPI results with hours and location."""

from __future__ import annotations

from dataclasses import dataclass

from common.clients.http import request_json
from common.config import env

URL = "https://places.googleapis.com/v1/places:searchText"
FIELDS = ",".join(
    [
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.nationalPhoneNumber",
        "places.currentOpeningHours.openNow",
        "places.regularOpeningHours.weekdayDescriptions",
        "places.googleMapsUri",
    ]
)


@dataclass
class Place:
    name: str
    address: str
    lat: float | None
    lng: float | None
    phone: str
    open_now: bool | None
    weekday_hours: list[str]
    maps_url: str


def available() -> bool:
    return bool(env("GOOGLE_PLACES_KEY"))


async def text_search(query: str, max_results: int = 20) -> list[Place] | None:
    """None = no key or API unavailable (caller degrades to NPI-only)."""
    key = env("GOOGLE_PLACES_KEY")
    if not key:
        return None
    data = await request_json(
        "POST",
        URL,
        json={"textQuery": query, "maxResultCount": max_results},
        headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELDS},
        timeout=8.0,
    )
    if data is None:
        return None
    out = []
    for p in data.get("places", []):
        loc = p.get("location", {})
        out.append(
            Place(
                name=p.get("displayName", {}).get("text", ""),
                address=p.get("formattedAddress", ""),
                lat=loc.get("latitude"),
                lng=loc.get("longitude"),
                phone=p.get("nationalPhoneNumber", ""),
                open_now=p.get("currentOpeningHours", {}).get("openNow"),
                weekday_hours=p.get("regularOpeningHours", {}).get("weekdayDescriptions", []),
                maps_url=p.get("googleMapsUri", ""),
            )
        )
    return out
