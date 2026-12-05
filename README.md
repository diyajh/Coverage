# Coverage: health insurance help for international students, inside ASI:One

> *"I'm an international student, I'm sick, and I don't know where to go or what I'll pay."*

More than 1 million international students in the US are required to carry US health insurance, and most have never used a deductible, a copay or an in-network list before. **Coverage** answers the question above in one ASI:One conversation:

1. **Is this an emergency?** A deterministic rule engine screens every message first, in English, Spanish, Mandarin, Hindi/Hinglish and Korean. Red flags produce an immediate 911/ER card (988 for a mental-health crisis, Poison Control for an overdose, the RAINN hotline after a sexual assault), and nothing else runs.
2. **What does my plan cover?** It shows a plain-English coverage card: deductible left, urgent care, ER, telehealth and X-ray costs.
3. **Where should I go?** It lists real nearby providers from the US government NPI Registry, ranked by network status, distance and hours.
4. **What will I pay?** It shows an estimated out-of-pocket range, in network and out of network, on every option.
5. *(P1)* **Are they really in network?** An AI agent phones the clinic to confirm, for $1.99 through the Fetch.ai Payment Protocol, with an automatic refund if the call fails.

It has no custom frontend. Every step is an ASI:One interactive card.

Built for the **SJSU Fetch-a-thon 2026, "Build an AI Agent That Gets Hired"**.

---

## Architecture: six agents, each with its own Agentverse profile

| Agent | Dir | Job | Tools | Status |
|---|---|---|---|---|
| **Coverage Concierge** | `agents/concierge/` | ASI:One-facing orchestrator: runs the conversation, sends cards, hires specialists, keeps session state | Chat Protocol, interactive cards, `ctx.storage`, `ctx.send_and_receive` | P0 ✅ |
| **Triage Guard** | `agents/triage_guard/` | Fixed emergency rules. Runs first on every message | YAML rule engine (no LLM) | P0 ✅ |
| **Plan Reader** | `agents/plan_reader/` | Plan name → structured benefits JSON | 4 illustrative plan summaries; ASI:One LLM only to match free-text plan names | P0 ✅ |
| **Care Finder** | `agents/care_finder/` | Nearby urgent care, clinics and pharmacies, ranked | NPPES NPI Registry, zippopotam.us, Google Places (optional) | P0 ✅ |
| **Cost Estimator** | `agents/cost_estimator/` | Services × benefits → "you'll pay about $X" | Deterministic math over the benefits JSON | P0 ✅ |
| **Call Verifier** | `agents/call_verifier/` | Phones the clinic, asks about the plan and walk-ins, brings the user into the call | Twilio, realtime voice, Payment Protocol (seller) | P1 ✅ |

Every agent speaks **AgentChatProtocol 0.3.0**, so each specialist can be hired directly by people or by other agents (for example, a travel agent could hire the Care Finder). The agents talk to each other with typed uAgents messages defined in [`common/models.py`](common/models.py).

```mermaid
flowchart LR
    U([Student in ASI:One]) <-->|Chat Protocol + cards| C[Coverage Concierge]
    C -->|TriageRequest| T[Triage Guard<br/>rules.yaml, no LLM]
    T -->|emergency| E[[911 / ER card<br/>STOP]]
    C -->|PlanCatalogRequest / PlanRequest| P[Plan Reader]
    C -->|CareSearchRequest| F[Care Finder]
    C -->|CostRequest| X[Cost Estimator]
    C -.->|P1: VerifyCallRequest + Payment Protocol| V[Call Verifier]
    F --> NPI[(NPI Registry)]
    F --> ZIP[(zippopotam.us)]
    F -.-> G[(Google Places)]
    X -.->|standalone chat: hires| P
```

There's more in [docs/architecture.md](docs/architecture.md).

---

## Try it in ASI:One

| Agent | Address | Agentverse profile |
|---|---|---|
| Coverage Concierge | `agent1qv7rnpxj7rx6yyxpy94ye0fnr96xjxn9fx0quttu6refjzvvfpmjgw9yjwr` | TODO link |
| Triage Guard | `agent1qgmnzesc4hypkpdqmr6tlgwvmty0hsjz08hakvmtat79g6vk60qhyp0mr6j` | TODO link |
| Plan Reader | `agent1qw8crfzlnnv9y0kvss0qqf4z3mm03rzfflrth97sdsxl2vx0qr2lv4ur3xv` | TODO link |
| Care Finder | `agent1qgqz088jlgt63f909ef376phg6x23vplenda8h04qwapageh7ulc5laegka` | TODO link |
| Cost Estimator | `agent1qt2hyr4zv3m5l2c3cm5tvte3hy4znq02rxs8c4ww2rfvqlg7m57vq8shgqg` | TODO link |
| Call Verifier | `agent1qt5y392uhu2m4x8jswp3v2eh35stwtdfzrrfmmkwhlwv055540ljspzln78` | TODO link |

Open the Concierge's Agentverse profile → **Chat with Agent** (this opens ASI:One), then try:

- *"I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen. Where should I go?"*
- *"chest pain and can't breathe"* (the emergency path)

### Demo flow

1. **Symptom message.** The Triage Guard runs first. Not an emergency, so the flow continues.
2. **Form card, "Your insurance"**: a plan dropdown (the preloaded demo plans), ZIP code, preferred language, and optionally how much of the deductible is already paid.
3. **Detail card, "Your coverage in plain English"**: deductible left; urgent care, ER, telehealth, Student Health Center and X-ray costs; out-of-pocket max; plain-English tips. Buttons: *Find urgent care near ZIP* · *Find a pharmacy* · *Change plan* · *Start over*.
4. **Carousel card, "Recommended: urgent care"**: real NPI-registered providers. Each shows a network badge (*Verified today* / *Listed in network (demo directory)* / *Unverified network*), distance, hours (when Places is configured) and an estimated cost. The cost leads with the visit itself, matching the plan's copay, and lists possible extras separately, e.g. *"Est. visit $25 · X-ray if needed: +$100–$250"*.
5. **"Verify by phone ($1.99)"** (P1, when `VERIFY_ENABLED=true`): review card → Payment Protocol (Stripe test checkout) → an AI phone call → a *Verified ✅* card, or "couldn't verify, you weren't charged". See [P1: verified calls and payments](#p1-verified-calls-and-payments). With verification off, it replies with the clinic's phone number and a directions link.

Type **"start over"** at any time. If you return in the same conversation with a new symptom, Coverage reuses your plan and ZIP.

### Hire a specialist on its own

Each specialist answers plain chat messages too:

| Agent | Example message | Reply |
|---|---|---|
| Triage Guard | *"sore throat and a cough"* / *"my throat is closing"* | Suggested care type, or an emergency card |
| Plan Reader | *"What does University Student PPO cover?"* | Coverage detail card (informational) |
| Care Finder | *"urgent care near 95112"* / *"pharmacy near 95112"* | Provider carousel. Tap one for its address, phone and directions |
| Cost Estimator | *"urgent care and x-ray on International Student Basic"* | In- and out-of-network estimate. It hires the Plan Reader for the benefits |

Agents can also send the typed messages in `common/models.py` directly. See each agent's README.

---

## Run it locally

Requires **Python 3.12**. Python 3.11+ should work, but 3.14 is untested with `uagents==0.25.5`.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # fill in seeds and keys (below)
pytest -q                       # must be green
```

Then either:

```bash
./scripts/run_all.sh            # every agent as its own process, Agentverse mailbox mode (for ASI:One)
python scripts/run_local.py     # all agents in one Bureau, no Agentverse (dev)
python scripts/test_client.py   # scripted end-to-end check of the P0 flow (local Bureau, live NPI data)
python scripts/p1_smoke.py      # P1 preflight: Twilio, Stripe test mode, numbers, tunnel (read-only)
python scripts/snapshot_npi.py  # save the offline provider fallback for ZIP 95112 (run on good wifi, commit data/npi_snapshot/)
python agents/concierge/agent.py  # one agent
```

`run_all.sh` writes logs to `logs/<agent>.log`. With `VERIFY_ENABLED=true` it also starts a cloudflared quick tunnel for the Call Verifier's Twilio webhooks (`logs/cloudflared.log`) and exports its URL as `PUBLIC_BASE_URL`. Ctrl+C stops everything.

### `.env` keys

| Key | Needed for | Notes |
|---|---|---|
| `AGENT_MODE` | all | `mailbox` (default, Agentverse/ASI:One) or `local` (127.0.0.1 endpoints) |
| `CONCIERGE_SEED`, `TRIAGE_GUARD_SEED`, `PLAN_READER_SEED`, `CARE_FINDER_SEED`, `COST_ESTIMATOR_SEED`, `CALL_VERIFIER_SEED` | all | A unique secret phrase per agent; it determines the agent's address. If unset, an **insecure** dev seed is used. |
| `<AGENT>_ADDRESS` | optional | Point the Concierge at a different agent, e.g. someone else's Care Finder |
| `SESSION_KEY` | optional | `sender` (the `.env.example` value, tested in ASI:One) or `sender_session` (code default): how the Concierge keys conversation state |
| `ASI_ONE_API_KEY`, `ASI_ONE_MODEL` | optional | Free-text plan matching only (default model `asi1-mini`) |
| `GOOGLE_PLACES_KEY` | optional | Live hours, "Open now" and precise distance. Without it: NPI-only results |
| `AGENTVERSE_API_KEY` | optional | Not needed for mailbox via the Inspector |
| `VERIFY_ENABLED` | P1 | `true` turns on "Verify by phone" and the tunnel. Default `false` (P0 behaviour) |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | P1 | `TWILIO_FROM_NUMBER` must be a voice number **owned by** that Twilio account |
| `DEMO_CLINIC_NUMBER` | P1 | The **only** number the Verifier will ever dial: a teammate playing the receptionist |
| `DEMO_USER_NUMBER` | P1 (P2 bridge-in) | The demo patient's phone |
| `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY` | P1 | **Test mode only** (`sk_test_…`, `pk_test_…`). The Verifier refuses live keys |
| `VERIFY_PRICE_CENTS` | P1 | Default `199` |
| `CALL_WEBHOOK_PORT` | P1 | Twilio webhook server, default `8010` |
| `PUBLIC_BASE_URL` | P1 | Leave empty: `run_all.sh` sets it from the tunnel |
| `DEMO_IVR_DIGITS` | P1, optional | DTMF digits played first to simulate a phone menu |

Ports: Concierge 8000, Triage Guard 8001, Plan Reader 8002, Care Finder 8003, Cost Estimator 8004, Call Verifier 8005, Call Verifier webhooks 8010.

### Register on Agentverse (mailbox)

For each agent:
1. Start it with `AGENT_MODE=mailbox`.
2. Open the **Agent inspector** link printed in the terminal (`https://agentverse.ai/inspect/?uri=http%3A//127.0.0.1%3A<port>&address=agent1q…`).
3. Click **Connect** → **Mailbox**. The terminal should print *"Successfully registered as mailbox agent in Agentverse"*.

Each agent publishes its `agents/<name>/README.md` as its Agentverse profile. [docs/agentverse_setup.md](docs/agentverse_setup.md) covers the full steps, making the Concierge discoverable in ASI:One, and validating cards in the Card Playground.

---

## P1: verified calls and payments

Design contract: [docs/p1_design.md](docs/p1_design.md).

**Flow in ASI:One**
1. On the clinic carousel, tap **Verify by phone ($1.99)**.
2. A **review card** shows who will be called, exactly what the AI will ask, the AI disclosure and recording-consent step, and the price. Nothing happens until you approve.
3. **Payment Protocol.** The Concierge sends `RequestPayment` with an embedded Stripe **test** checkout. Pay with card `4242 4242 4242 4242`, any future expiry, any CVC. Your `CommitPayment` goes to the Concierge, which relays it to the Call Verifier, the merchant. The Verifier checks the payment with Stripe itself.
4. **The call** (Twilio `<Gather>`):
   1. "This is an automated AI assistant calling on behalf of a patient. May I record this call?"
   2. "Do you accept *[plan]*?"
   3. "Are you taking walk-ins today, and until what time?"

   If the receptionist asks for a date of birth or member ID, the AI says the patient will provide it directly, and ASI:One shows you a notice.
5. **Result.**
   - Success: a *Verified ✅* card (accepts your plan, walk-ins until…, estimated cost, directions), `CompletePayment`, and the clinic's badge becomes *Verified today HH:MM* for 24 h.
   - Otherwise: "Couldn't verify; here's the number. You weren't charged." and `CancelPayment`.

**How charging works: authorize, then capture or cancel**
- Stripe Checkout runs with `capture_method=manual`, so paying only places a $1.99 **hold**.
- The Verifier **captures** only after a call that got an answer.
- If nobody answers after 2 attempts, consent is refused, or the call fails, it **cancels** the PaymentIntent. The hold is released and nothing is charged.
- `call_id` is the idempotency key for checkout, capture and cancel. A repeated `CommitPayment` never places a second call or a second charge.
- Payment state is saved before every side effect, and on restart the Verifier reconciles: it captures answered calls and releases stale holds.

**Demo-mode honesty.** The Verifier dials **only** `DEMO_CLINIC_NUMBER` (a hard allowlist): a teammate playing the receptionist. It never calls the real clinic. The review card says so.

**Run it**
1. In `.env`, set `VERIFY_ENABLED=true`, the `TWILIO_*` values, `DEMO_CLINIC_NUMBER`, `DEMO_USER_NUMBER`, `STRIPE_SECRET_KEY` (`sk_test_…`) and `STRIPE_PUBLISHABLE_KEY` (`pk_test_…`).
2. Run `python scripts/p1_smoke.py`. It is read-only. It checks the keys are test-mode, the Twilio credentials, that `TWILIO_FROM_NUMBER` is owned by the account, and on a trial account that both demo numbers are verified caller IDs. It also checks the webhook and the tunnel.
3. Run `./scripts/run_all.sh`. It starts the cloudflared tunnel, exports `PUBLIC_BASE_URL`, then starts all six agents. Connect the Call Verifier's mailbox once via its inspector link (`logs/call_verifier.log`).
4. Optional: `python scripts/p1_smoke.py --place-test-call` places one test call to `DEMO_CLINIC_NUMBER`, after a y/N prompt.

**Twilio trial accounts:** calls only go to verified caller IDs, and each call starts with Twilio's trial message; the person answering presses any key, then the AI speaks.

## Safety and reliability

- **Emergency override first.** Every incoming message goes to the Triage Guard's fixed rules (`agents/triage_guard/rules.yaml`) **before** any LLM or routing. If the Triage Guard doesn't answer within 8 s, the Concierge runs the same rule engine locally (`common/triage.py`), so the check is never skipped. Red flags lead to a 911/ER card, with no further routing, payment or calls. Category-specific cards: 988 for a mental-health crisis, 911 + Poison Control (1-800-222-1222) for an overdose or poisoning, and a support card (911, RAINN 800-656-4673, free forensic exam) after a sexual assault.
- **Multilingual red flags.** Users are international students, so the rules also match common red flags in Spanish, Mandarin, Hindi/Hinglish and Korean (chest pain, can't breathe, unconscious, severe bleeding, overdose, suicidal thoughts, throat swelling). They deliberately over-trigger.
- **Honest about cost.** Emergency cards never promise a specific plan pays. Many international student plans aren't ACA-compliant, so they say most plans must cover emergency care at in-network rates.
- **Never diagnoses.** It recommends only a *type* of care (telehealth, urgent care, clinic, pharmacy, ER).
- **LLMs only for language.** Triage, routing, cost math and (P1) payment logic are deterministic code. The only LLM call maps a free-text plan name onto a known plan id.
- **Honest labels.** Network badges say *Verified today* (P1 phone verification, kept 24 h), *Listed in network (demo directory)*, or *Unverified network*. Every plan is marked as an illustrative demo plan.
- **Privacy.** Demo data only; never enter a real member ID. Logs record state transitions and rule ids, never symptom text, ZIP codes, phone numbers or member details. HTTP client logging is silenced, because request URLs contain ZIPs. On calls the AI never speaks the user's personal details; it doesn't have them. If the clinic asks, it says the patient will provide them directly (P2: the user is bridged into the call to say them).
- **No dead ends.** Every tool call has a timeout, one retry and a fallback. If Places is down you get NPI-only results; if the Cost Estimator is down you get the carousel without costs. If the NPI Registry is down, the Care Finder serves the last saved listing (`data/npi_snapshot/`, labeled "saved listing from <date>"); if there's no saved listing, a fallback card offers **Try again**, telehealth and the student health center instead of a dead end.
- **Old buttons are safe.** Tapping a button on an earlier card never replays the flow: Coverage says the card is out of date and re-sends the current one. Tapping a different clinic while the review card is open switches to that clinic. Coverage cards have *Change plan* and *Start over*, and "start over" works anywhere.
- **Resumable.** Session state lives in the Concierge's `ctx.storage`.
- **Approval before money or calls** (P1): a review card, then Payment Protocol, then the call. Payment is an authorization that is captured only after a successful call.

## Data sources

| Source | Used for | Key |
|---|---|---|
| [NPPES NPI Registry API](https://npiregistry.cms.hhs.gov/api-page) | Real provider names, addresses, phones, taxonomy (urgent care `261QU0200X`, retail pharmacy `3336C0003X`, primary-care clinics) | none |
| [zippopotam.us](https://api.zippopotam.us) | ZIP centroid coordinates for distance (cached in `data/zip_centroids.json`) | none |
| [Google Places API (New)](https://developers.google.com/maps/documentation/places/web-service/text-search) | Today's hours, open now, precise location, Maps link | `GOOGLE_PLACES_KEY` (optional) |
| `agents/plan_reader/plans/*.json` | 4 **illustrative** student plans (PPO, international basic, HMO, high-deductible) | n/a |
| `agents/cost_estimator/allowed_amounts.yaml` | Typical negotiated prices per service (rough Bay Area ranges) | n/a |
| `agents/care_finder/network_directory.json` | **Demo** network directory (which NPIs are "listed" per plan) | n/a |
| `data/npi_snapshot/*.json` | Saved NPI results + ZIP centroids per 3-digit ZIP area, used only when the registry is unreachable. Refreshed by every live search; pre-fill with `scripts/snapshot_npi.py` | n/a |

## Honest limitations

- **The plans are invented**, modeled on the general shape of university student plans. They do not describe any real insurer's plan.
- **Network status is demo data** until the Call Verifier (P1) verifies a clinic by phone. Badges say so.
- **Distance is approximate.** Without `GOOGLE_PLACES_KEY` it is ZIP-centroid to ZIP-centroid, so everything in your own ZIP shows as "In your ZIP area".
- **The NPI search covers the 3-digit ZIP area**, e.g. `951*`, and the registry can list a site under a billing address.
- **Cost estimates** use typical price ranges, not your clinic's real prices.
- **Session keying.** The Concierge keys state by sender plus ASI:One session id. If ASI:One changes the session id per message, set `SESSION_KEY=sender`.
- **Twilio trial accounts** can only call verified caller IDs, and every call starts with Twilio's trial announcement (the person answering presses a key before the AI speaks). Run `scripts/p1_smoke.py` to check.
- **Call script, not conversation.** The P1 call is a fixed `<Gather>` script with deterministic yes/no and time parsing. An unexpected answer is re-asked once, then recorded as unclear.
- **Card schema.** Payloads are validated against the documented schema in `common/cards.py`, and we check them in the ASI:One Card Playground. Optional fields like `image` are omitted.

## Testing

```bash
pytest -q
```

| Test | Checks |
|---|---|
| `tests/test_triage.py` | Every red-flag example in `rules.yaml` → emergency (incl. overdose, meningitis signs, sexual assault, and es/zh/hi/ko phrases); negation ("no chest pain") and non-emergency cases ("food poisoning", "I took two advil") |
| `tests/test_cards.py` | Every card builder validates against its schema and the 64 KB limit; carousel visit cost matches the plan copay |
| `tests/test_selection.py` | JSON and prose card selections parse to the same result |
| `tests/test_cost.py` | Cost math against hand-computed cases per plan |
| `tests/test_flow.py` | The Concierge conversation with fake services: happy path, emergencies mid-flow, every service down, stale card clicks |
| `tests/test_finder.py` | Care Finder ranking, dedup, Places matching, and the offline NPI snapshot fallback (no network) |
| `tests/test_agent_profiles.py` | Agent descriptions fit Agentverse's 300-character profile limit |
| `tests/test_payments.py` | P1: same `call_id` → one call and one capture; failed or unanswered call → cancel |

## Roadmap

**P1 (built; see below)**: Call Verifier, review card, Payment Protocol with authorize-then-capture, *Verified today* write-back.

**P2**
- Bring the user into the call (Twilio conference) when the clinic asks for a date of birth.
- Answers in Hindi, Mandarin and Spanish. The form already collects the preferred language.
- Transcript replay on the result card.
- A post-visit bill explainer agent.

**Business model:** explaining coverage, finding care and estimating cost are free; verified calls are $1.99. Universities license Coverage so calls are free for their students.

## Repo layout

```
agents/<agent>/agent.py      one uAgent per dir, registered separately
agents/<agent>/README.md     Agentverse profile: what it does, messages, protocols
common/models.py             inter-agent message models + Benefits schema
common/cards.py              card builders (the only place card JSON is made)
common/selection.py          card selection parsing (JSON + prose)
common/triage.py             deterministic triage rule engine
common/clients/              NPI, Places, ASI:One LLM, HTTP retry helper
tests/                       pytest
scripts/                     run_all.sh, run_local.py
docs/                        architecture, Agentverse setup, demo script
```
