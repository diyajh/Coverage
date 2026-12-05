# CLAUDE.md — Coverage (SJSU Fetch-a-thon 2026)

## What this project is
Coverage is a multi-agent system that helps international students use their US health insurance. A student talks to it inside ASI:One; it explains their coverage, finds in-network care nearby, estimates cost, and can phone a clinic to verify coverage, bringing the student into the call when personal details are needed.

Hackathon: SJSU Fetch-a-thon 2026, "Build an AI Agent That Gets Hired". The whole primary workflow MUST complete inside an ASI:One conversation. No custom frontend.

## Hard requirements (prize eligibility — never break these)
- Every agent is registered on Agentverse and reachable (mailbox for local agents).
- Every user-facing agent implements the Agent Chat Protocol (AgentChatProtocol 0.3.0).
- The Concierge is discoverable and usable from ASI:One.
- Public GitHub repo with a README that lets a judge run and test it.
- Demonstrate real tool execution, not a chatbot or a thin API wrapper.

## Architecture
| Agent | Dir | Role |
|---|---|---|
| Coverage Concierge | agents/concierge/ | ASI:One-facing orchestrator. Chat Protocol, interactive cards, routing, session state |
| Triage Guard | agents/triage_guard/ | Deterministic emergency rules. Runs FIRST on every symptom message |
| Plan Reader | agents/plan_reader/ | Plan selection → structured benefits JSON |
| Care Finder | agents/care_finder/ | Nearby urgent care / clinics / pharmacies, ranked |
| Cost Estimator | agents/cost_estimator/ | Service type × benefits → estimated out-of-pocket cost |
| Call Verifier | agents/call_verifier/ | Outbound call (Twilio + voice model), human bridge-in, Payment Protocol seller |

Flow: user message → Concierge → Triage Guard → (emergency? → 911/ER card, stop) → Plan Reader → Care Finder + Cost Estimator → carousel card → review card → payment → Call Verifier → verified detail card → CompletePayment (or CancelPayment on failure).

Shared code lives in `common/` (message models, card builders, logging). Agents talk to each other over uAgents messages defined in `common/models.py`; never import another agent's internals.

## Safety rules (non-negotiable)
- Triage Guard runs before any LLM call on a symptom message. Its decision is rule-based (`agents/triage_guard/rules.yaml`), never an LLM judgment. Red-flag symptoms → emergency card telling the user to call 911 / go to the nearest ER. No further routing, no payment, no calls.
- Never diagnose. Recommend a type of care only (telehealth, urgent care, clinic, specialist, ER).
- No real personal health data in code, fixtures, logs, prompts or the demo. Use fake members.
- The AI never speaks the user's personal details (name, DOB, member ID) on a call. The user is bridged in and says them.
- Every call opens with disclosure: the caller is an AI assistant calling for a patient, and asks consent to record (California all-party consent). No consent → don't record.
- Demo calls go only to team members' phones. Never call real clinics from tests.
- Nothing that costs money or places a call happens without an approved review card.
- Label every network result honestly: Listed in network vs Verified today <time> vs Unverified.

## Fetch.ai specifics
- Pin versions: `uagents==0.25.5`, `uagents-core==0.4.9` (Innovation Lab tested combo). Python 3.11+ (use 3.12; 3.14 is untested).
- Chat Protocol imports: `from uagents_core.contrib.protocols.chat import ChatMessage, ChatAcknowledgement, TextContent, EndSessionContent, chat_protocol_spec`. Always send a ChatAcknowledgement for every received ChatMessage.
- Payment Protocol imports: `from uagents_core.contrib.protocols.payment import Funds, RequestPayment, CommitPayment, RejectPayment, CancelPayment, CompletePayment, payment_protocol_spec`. Seller = Call Verifier. Stripe test mode only.
- Verify installed specs: `python -c "from uagents_core.contrib.protocols.chat import chat_protocol_spec as s; print(s.name, s.version)"`

## Interactive cards (build ONLY via common/cards.py)
A card message = one or more TextContent blocks (narration) + ONE MetadataContent block. Metadata is `dict[str, str]`:
```python
{
  "card_protocol_version": "1",          # REQUIRED — missing = card silently dropped
  "requires_card_interaction": "true",
  "card_kind": "form",                   # carousel | detail | form | review | custom
  "card_payload": json.dumps(payload),   # MUST be a JSON string, ≤ 64 KB, no extra envelope
  "preferred_drawer_width_px": "540",    # optional, 320–800
}
```
- Never set `is_terminal: "true"` on a card that needs input.
- Custom cards: max 8 nesting levels.
- Invalid payloads fall back silently to plain text — every builder has a schema test.
- Selections come back as a follow-up text message: JSON when the user @mentions the agent, natural-language prose when routed via ASI:One's planner. Parse with `common/selection.py`: try `json.loads()` first, then fall back to prose parsing.

Card map:
| Step | Card kind |
|---|---|
| Insurance details | form |
| Coverage explained | detail |
| Emergency | detail (informational, may be terminal) |
| Clinic options | carousel (each item: "Verify by phone" CTA) |
| Confirm call + price | review |
| Verified result | detail |

## Payments
- Free: coverage explainer, care finder, cost estimate. Paid: verified call, $1.99 (test mode).
- Exactly-once: idempotency key = call_id. A retry never creates a second charge.
- Call fails / no answer after 2 attempts → CancelPayment + tell the user they weren't charged.
- Persist payment state in ctx.storage before acting, so a restart can reconcile.

## Data sources
- Plans: `agents/plan_reader/plans/*.json` — 3–5 hand-built benefit summaries of common student plans. Schema in `common/models.py::Benefits`. Don't scrape insurer sites at runtime.
- Providers: NPPES NPI Registry API (public, no key) + Google Places API (`GOOGLE_PLACES_KEY`).
- Network status: seeded demo table + results written back by the Call Verifier (short cache, no personal data).

## Repo layout
```
agents/<agent>/agent.py      # one uAgent per dir, registered separately
agents/<agent>/README.md     # agent address, what it does, protocols spoken
common/models.py             # inter-agent message models + Benefits schema
common/cards.py              # card builders (the ONLY place card JSON is made)
common/selection.py          # card selection parsing (JSON + prose)
tests/                       # pytest
scripts/run_all.sh           # start every agent locally with mailboxes
docs/architecture.png
.env.example
```

## Commands
```bash
/usr/local/bin/python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # fill in keys
pytest -q                       # must pass before any commit
./scripts/run_all.sh            # run all agents locally (mailbox mode)
python scripts/run_local.py     # all agents in one Bureau, no Agentverse (dev)
python agents/concierge/agent.py  # run one agent
```
Env vars (never commit .env): ASI_ONE_API_KEY, AGENTVERSE_API_KEY, GOOGLE_PLACES_KEY, TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER, DEMO_CLINIC_NUMBER, DEMO_USER_NUMBER, STRIPE_SECRET_KEY (test), plus one seed per agent (`<AGENT>_SEED`).

## Coding conventions
- Python 3.11+, type hints everywhere, ruff + black.
- Pydantic models (uagents `Model`) for every inter-agent message; no free-form dicts across agents.
- External calls (Places, NPI, Twilio, Stripe, LLM): wrapped in a client with timeout, 1 retry with backoff, and a typed fallback result. A failed tool call must produce a user-facing message, never a stack trace or silence.
- LLMs only for language tasks (extraction, explanation, translation). Routing, triage, cost math and payment logic are deterministic code.
- Log with ctx.logger; never log member IDs, DOBs, phone numbers or symptom text.
- Small commits; message format: `<agent>: <what changed>`.

## Testing
- `tests/test_triage.py`: every red-flag phrase in rules.yaml → emergency. 100% must pass.
- `tests/test_cards.py`: every builder output validates against its card schema and size limit.
- `tests/test_selection.py`: JSON and prose selections parse to the same result.
- `tests/test_cost.py`: cost math against hand-computed cases per plan.
- `tests/test_payments.py`: retry with same call_id → one charge; failed call → cancel.

## Definition of done (submission checklist)
- [ ] All agents registered on Agentverse, Concierge discoverable in ASI:One
- [ ] Full flow works in ASI:One: symptom → plan → coverage → clinics → approve → pay → call → verified
- [ ] Emergency path shows 911/ER card
- [ ] Failure path: no answer → refund + fallback
- [ ] pytest green, README with agent addresses, setup and demo steps
- [ ] Demo video (~3 min) recorded inside ASI:One
- [ ] Submitted through the ASI:One submission agent

## Priorities when time is short
P0: Concierge + Triage + Plan Reader + Care Finder + Cost Estimator + cards + repo. P1: Call Verifier, review card, Payment Protocol with refund. P2: user bridge-in mid-call, multilingual answers, bill explainer. Never sacrifice a working P0 flow for a P2 feature.
