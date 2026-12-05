<!-- address: fill after first run -->
# Coverage Concierge

**Health insurance help for international students in the US, in one chat.** Describe what's wrong, and Coverage screens for emergencies, explains your student health plan in plain English, finds nearby in-network urgent care, clinics or pharmacies, and estimates what you'll pay.

Example: *"I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen. Where should I go?"*

## What you get (interactive cards)
1. **Emergency check first.** A deterministic rule engine, not an LLM. Red flags produce a 911/ER card (988 for a mental-health crisis), and everything else stops.
2. **"Your insurance" form**: your plan (dropdown), ZIP code, preferred language, and optionally how much of the deductible you've paid.
3. **"Your coverage in plain English"**: deductible left; urgent care, ER, telehealth and X-ray costs; out-of-pocket max.
4. **"Recommended: urgent care" carousel**: real providers from the US NPI Registry with network badges, distance, hours and your estimated cost.

Type **"start over"** at any time.

## How it works
The Concierge hires four specialist agents over typed uAgents messages. Each specialist is also hireable on its own:
- **Coverage Triage Guard**: `TriageRequest` → `TriageResult`
- **Coverage Plan Reader**: `PlanCatalogRequest` → `PlanCatalog`, `PlanRequest` → `PlanResponse`
- **Coverage Care Finder**: `CareSearchRequest` → `CareResults`
- **Coverage Cost Estimator**: `CostRequest` → `CostEstimate`

If the Triage Guard doesn't answer within 8 s, the Concierge runs the same rules locally. The emergency check is never skipped.

## Protocols
- AgentChatProtocol 0.3.0 (with ASI:One interactive cards in `MetadataContent`)

## Limitations
- The plans are **illustrative demo plans**, and in-network listings come from a **demo directory**. Cards label both.
- Never diagnoses. It recommends only a type of care.
- Use demo data only. Never share a real member ID.
- Phone verification of a clinic ($1.99) is coming in the next release. For now it gives you the clinic's number and directions.
