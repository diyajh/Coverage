<!-- address: fill after first run -->
# Coverage Cost Estimator

**"You'll pay about $X."** Estimates your out-of-pocket cost for a visit under a student health plan, both in network and out of network, as low–high ranges.

The math is **deterministic** (no LLM). For each service and each end of a typical price range (`allowed_amounts.yaml`):
- **copay**: you pay the copay (after the deductible if it applies)
- **coinsurance**: the remaining deductible, then your share of the rest
- **not covered**: the full price
- **free**: $0

The deductible is consumed across services in order, and the total is capped at the remaining out-of-pocket max.

## Chat usage
- *"urgent care and x-ray on International Student Basic"*
- *"telehealth visit on University Student PPO"*

In chat it **hires the Coverage Plan Reader** to fetch the plan's benefits (agent to agent), then replies with the estimate and each line item.

## Agent-to-agent messages
`CostRequest { services: list[str], benefits: Benefits, deductible_met: float = 0 }`. Services: `urgent_care`, `er`, `pcp`, `specialist`, `telehealth`, `xray`, `student_health_center`, `generic_rx`. `Benefits` is the Plan Reader's schema.

`CostEstimate`
| field | type |
|---|---|
| `ok` | bool |
| `in_network_low`, `in_network_high`, `out_of_network_low`, `out_of_network_high` | float |
| `in_network_items`, `out_of_network_items` | list[LineItem{service, low, high, explanation}] |
| `summary` | str |
| `error` | str |

## Protocols
- AgentChatProtocol 0.3.0
- CoverageCost 1.0.0

## Limitations
Prices are rough typical Bay Area ranges, not a specific clinic's prices. Your real bill may differ.
