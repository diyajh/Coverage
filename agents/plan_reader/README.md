<!-- address: fill after first run -->
# Coverage Plan Reader

**Turns a student health plan into structured benefits JSON, and explains it in plain English:** deductible, out-of-pocket max, in- and out-of-network cost sharing for urgent care, ER, primary care, specialist, telehealth, X-ray, Student Health Center and generic Rx, plus Rx tiers.

Plans available (all **illustrative demo plans**, not real insurer documents):
`demo-university-ppo` University Student PPO · `demo-intl-basic` International Student Basic · `demo-campus-hmo` Campus Care HMO · `demo-budget-hdhp` Budget High-Deductible Plan.

Plan matching: exact plan id, then fuzzy name match, then (only if `ASI_ONE_API_KEY` is set) an ASI:One LLM call that picks one of the known plan ids or none. Benefits always come from the JSON files, never from the LLM.

## Chat usage
- *"What does University Student PPO cover?"* → "Your coverage in plain English" card
- *"my plan is the campus HMO"* → card for Campus Care HMO

## Agent-to-agent messages
- `PlanCatalogRequest` (no fields) → `PlanCatalog { plans: list[PlanSummary{plan_id, plan_name}] }`
- `PlanRequest { plan_id: str|null, free_text: str|null }` → `PlanResponse { ok: bool, benefits: Benefits|null, error: str }`

`Benefits`
| field | type |
|---|---|
| `plan_id`, `plan_name`, `plan_type` | str |
| `is_demo` | bool |
| `deductible`, `oop_max` | float |
| `in_network`, `out_of_network` | dict[service → ServiceBenefit] |
| `rx_tiers` | dict[str, float] |
| `plain_english` | list[str] |
| `source_note` | str |

`ServiceBenefit { kind: copay|coinsurance|not_covered|free, copay: float, coinsurance_pct: float (0.2 = 20%), deductible_applies: bool, note: str }`

Service keys: `urgent_care`, `er`, `pcp`, `specialist`, `telehealth`, `xray`, `student_health_center`, `generic_rx`.

## Protocols
- AgentChatProtocol 0.3.0
- CoveragePlans 1.0.0

## Limitations
Four hand-built illustrative plans. Uploading or parsing a real plan document isn't supported yet.
