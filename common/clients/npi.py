"""NPPES NPI Registry client (public, no key). https://npiregistry.cms.hhs.gov/api-page"""

from __future__ import annotations

from dataclasses import dataclass

from common.clients.http import request_json

NPI_URL = "https://npiregistry.cms.hhs.gov/api/"

# care_type -> (taxonomy_description query, accepted primary taxonomy codes)
TAXONOMIES: dict[str, tuple[str, set[str]]] = {
    "urgent_care": ("Urgent Care", {"261QU0200X"}),
    "pharmacy": ("Community/Retail Pharmacy", {"3336C0003X"}),
    "clinic": ("Primary Care", {"261QP2300X", "261QF0400X", "261Q00000X", "261QC1500X"}),
}


@dataclass
class NpiOrg:
    npi: str
    name: str
    address: str
    city: str
    zip5: str
    phone: str
    taxonomy: str


def _parse(r: dict, codes: set[str]) -> NpiOrg | None:
    tax = next((t for t in r.get("taxonomies", []) if t.get("primary")), None)
    if not tax or tax.get("code") not in codes:
        return None
    loc = next((a for a in r.get("addresses", []) if a.get("address_purpose") == "LOCATION"), None)
    if not loc:
        return None
    basic = r.get("basic", {})
    name = basic.get("organization_name") or " ".join(
        x for x in [basic.get("first_name"), basic.get("last_name")] if x
    )
    addr = loc.get("address_1", "")
    if loc.get("address_2"):
        addr += " " + loc["address_2"]
    return NpiOrg(
        npi=str(r.get("number")),
        name=name or "Unknown provider",
        address=addr,
        city=loc.get("city", ""),
        zip5=str(loc.get("postal_code", ""))[:5],
        phone=loc.get("telephone_number", ""),
        taxonomy=tax.get("desc", ""),
    )


async def search(zip_code: str, care_type: str, limit: int = 200) -> list[NpiOrg] | None:
    """Organizations of a care type in the user's 3-digit ZIP area. None = registry unreachable."""
    desc, codes = TAXONOMIES.get(care_type, TAXONOMIES["urgent_care"])
    params = {
        "version": "2.1",
        "postal_code": f"{zip_code[:3]}*",
        "taxonomy_description": desc,
        "enumeration_type": "NPI-2",
        "limit": str(min(limit, 200)),
    }
    data = await request_json("GET", NPI_URL, params=params, timeout=12.0)
    if data is None or "Errors" in data:
        return None
    out = []
    for r in data.get("results", []):
        org = _parse(r, codes)
        if org:
            out.append(org)
    return out


async def lookup(npi_number: str) -> NpiOrg | None:
    """One organization by NPI (any taxonomy). None = not found or registry unreachable."""
    if not npi_number.isdigit() or len(npi_number) != 10:
        return None
    data = await request_json("GET", NPI_URL, params={"version": "2.1", "number": npi_number}, timeout=12.0)
    if not data or "Errors" in data or not data.get("results"):
        return None
    r = data["results"][0]
    tax = next((t for t in r.get("taxonomies", []) if t.get("primary")), None)
    return _parse(r, {tax.get("code")} if tax else set())
