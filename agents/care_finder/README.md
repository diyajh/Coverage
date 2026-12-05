<!-- address: fill after first run -->
# Coverage Care Finder

**Finds nearby urgent care, clinics and pharmacies for a US ZIP code**, using real providers from the public **NPPES NPI Registry**. Results are ranked by:
1. insurance network status (verified in network → listed → unverified → verified out of network)
2. distance
3. whether the place is open now

- Optional **Google Places** enrichment adds today's hours, "Open now", precise distance and a Maps link.
- Distance otherwise comes from ZIP centroids (zippopotam.us).
- Occupational and employer-only clinics are filtered out, and duplicate listings are merged.

## Chat usage
- *"urgent care near 95112"* → carousel of 5 providers
- *"pharmacy near 95112"* / *"clinic near 95112"*
- Tap an option → its address, phone and directions link

## Agent-to-agent messages
`CareSearchRequest { zip: str (5 digits), care_type: urgent_care|clinic|pharmacy (default urgent_care), plan_id: str|null, limit: int = 5 }`

`CareResults { ok: bool, providers: list[Provider], degraded: list[str], error: str }`. `degraded` may contain `places_unavailable` or `distance_unavailable`.

`Provider`
| field | type |
|---|---|
| `npi`, `name`, `address`, `city`, `zip`, `phone`, `taxonomy` | str |
| `distance_mi` | float \| null |
| `hours` | str |
| `open_now` | bool \| null |
| `maps_url` | str |
| `network_status` | `verified_in` \| `listed` \| `unverified` \| `verified_out` |
| `status_source` | str (`demo directory`, `phone verification`, or empty) |
| `verified_at` | ISO timestamp \| null |

## Protocols
- AgentChatProtocol 0.3.0
- CoverageCareFinder 1.0.0

## Limitations
- "Listed in network" comes from a **demo directory**, not a real insurer feed. Badges say so.
- Searches the 3-digit ZIP area (e.g. `951*`).
- Without Places, distance is ZIP-centroid based and no hours are shown (the card subtitle says to verify before you go).
