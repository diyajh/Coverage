# Architecture

![Coverage architecture](architecture.png)

## Agents and messages

```mermaid
flowchart LR
    U([Student in ASI:One]) <-->|AgentChatProtocol 0.3.0<br/>+ interactive cards| C[Coverage Concierge<br/>session state in ctx.storage]
    C -->|TriageRequest / TriageResult| T[Triage Guard<br/>rules.yaml · no LLM]
    T -->|emergency| E[[911 / ER card · 988 card<br/>STOP]]
    C -->|PlanCatalogRequest / PlanCatalog<br/>PlanRequest / PlanResponse| P[Plan Reader<br/>plans/*.json]
    C -->|CareSearchRequest / CareResults| F[Care Finder]
    C -->|CostRequest / CostEstimate| X[Cost Estimator<br/>deterministic math]
    C -.->|P1: review card → Payment Protocol<br/>VerifyCallRequest / VerifyCallResult| V[Call Verifier<br/>Twilio + voice]
    F --> NPI[(NPPES NPI Registry)]
    F --> ZIP[(zippopotam.us)]
    F -.->|optional| G[(Google Places)]
    P -.->|optional, plan-name matching only| L[(ASI:One LLM)]
    X -.->|standalone chat hires| P
```

All inter-agent messages are typed uAgents `Model`s in [`common/models.py`](../common/models.py). The Concierge calls specialists with `ctx.send_and_receive` and a per-agent timeout:

| Specialist | Timeout | Fallback |
|---|---|---|
| Triage Guard | 8 s | Run the same rules locally (`common/triage.py`) |
| Plan Reader (catalog) | 10 s | Free-text plan field in the form |
| Plan Reader (benefits) | 15 s | "Plan service isn't responding" message |
| Care Finder | 40 s | "Care finder isn't responding" message |
| Cost Estimator | 10 s | Carousel without costs |

## Concierge state machine (`agents/concierge/flow.py`)

```mermaid
stateDiagram-v2
    [*] --> start
    start --> awaiting_form: symptom text (triage OK)
    awaiting_form --> coverage_shown: submit_insurance
    coverage_shown --> clinics_shown: find_care
    clinics_shown --> clinics_shown: find_care (pharmacy) / select_provider
    clinics_shown --> awaiting_review: verify (P1)
    awaiting_review --> paying: approve_call (P1)
    awaiting_review --> clinics_shown: cancel_call
    paying --> calling: CommitPayment (P1)
    calling --> done: CompletePayment / CancelPayment (P1)
    state "any state" as any
    any --> emergency: red flag (every message is triaged)
    any --> start: reset ("start over")
    any --> awaiting_form: edit_insurance
```

## Per-message pipeline
1. Acknowledge (`ChatAcknowledgement`) every `ChatMessage`.
2. **Triage every message** (Triage Guard → local fallback). Emergency → emergency card, stop.
3. Parse a card selection (`common/selection.py`): JSON first (when the user @mentions the agent), then prose (when routed through the ASI:One planner). Accept it only if valid in the current state.
4. Otherwise it's a greeting (intro) or a new care request (form, or the coverage card if the plan and ZIP are already known).
5. Save the session to `ctx.storage` under `session:<sender>:<session>`.

## Cards (`common/cards.py`)
| Step | Kind | Notes |
|---|---|---|
| Insurance details | `form` | plan select, ZIP, language, deductible paid |
| Coverage explained | `detail` | CTAs: find care, find pharmacy, change plan, start over |
| Emergency | `detail` | `is_terminal: "true"` (no input) |
| Clinic options | `carousel` | badge per network status; CTA "Verify by phone" (P1) |
| Confirm call + price | `review` | P1 |
| Verified result | `detail` | P1 |

Every builder validates its payload, JSON-encodes it, checks the 64 KB limit and sets `card_protocol_version: "1"`.
