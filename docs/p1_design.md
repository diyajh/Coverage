# P1 design: Call Verifier + Payment Protocol (Stripe test mode)

Decisions (made by the team, 2026-12-05):
- **Relay.** The ASI:One user only talks to the Concierge. The Concierge speaks AgentPaymentProtocol to the user in the `seller` role and relays to the Call Verifier over internal messages (`common/models.py`). The Call Verifier is the merchant: it holds the Stripe key and creates, verifies, captures and cancels. When the Verifier is hired directly, it also speaks the payment protocol to its own users.
- **Authorize now, capture later.** Checkout uses `payment_intent_data.capture_method = "manual"`. The Verifier captures only after a call that produced an answer; otherwise it cancels the PaymentIntent, so the authorization is released and the user was never charged. `call_id` is the idempotency key for checkout, capture and cancel.
- **Twilio `<Gather>`** scripted call. Speech parsing is deterministic code (no LLM).
- **cloudflared quick tunnel** for Twilio webhooks. The start script detects the URL and exports `PUBLIC_BASE_URL`.
- **Personal info mid-call (P1).** The AI says "the patient will give those details directly", finishes its questions, and the Concierge shows a notice in ASI:One. The real conference bridge-in is P2.

## Messages

### User ↔ Concierge (AgentPaymentProtocol, Concierge role = seller)
1. **`RequestPayment`**
   - `accepted_funds=[Funds(amount="1.99", currency="USD", payment_method="stripe")]`
   - `recipient=<concierge address>`, `reference=<call_id>`, `deadline_seconds=1800`
   - `description`
   - `metadata={"stripe": quote.stripe, "service": "verified_call"}`
2. **`CommitPayment`** comes from the user. `transaction_id` is the Checkout Session id (`cs_…`). The Concierge maps it to the call through the stored `checkout_session_id → call_id` mapping, or else through `reference`, then forwards `PaymentCommitted`.
3. **`RejectPayment`** from the user: the Concierge forwards `PaymentAbandoned`.
4. **`CompletePayment(transaction_id)`** when the result has `charged=True`. **`CancelPayment(transaction_id, reason)`** otherwise.

### Concierge ↔ Call Verifier (internal)
- `VerifyQuoteRequest` → `VerifyQuote` (send_and_receive, 20s)
- `PaymentCommitted`, `PaymentAbandoned` are one-way.
- `VerifyCallUpdate`, `VerifyCallResult` are one-way and asynchronous. A call can take minutes.

## Concierge state
- Flow states: `clinics_shown → awaiting_review → paying → calling → done`. A failure goes back to `clinics_shown`.
- `ctx.storage` keys:
  - `call:<call_id>`: `{user_address, session_key, npi, checkout_session_id, transaction_id, status}`
  - `cs:<checkout_session_id>`: `call_id`
- Every step is written to storage before the message goes out.
- `VERIFY_ENABLED=true` in the env turns the "Verify by phone" CTA on. While it's false, the P0 behaviour stays.
- The review card must be honest about demo mode: "Demo: calls your team's test line, standing in for <clinic>".

## Call Verifier package (`agents/call_verifier/`)

| File | Contents |
|---|---|
| `payments.py` | `StripeGateway`: `create_checkout(call_id, amount_cents, description) -> dict[str,str]`, `verify_authorized(call_id, checkout_session_id) -> AuthCheck`, `capture(call_id, payment_intent_id)`, `cancel(call_id, payment_intent_id)`, `expire_checkout(call_id, checkout_session_id)`. Uses the Stripe SDK in a thread with a timeout. Refuses to run unless the key starts with `sk_test_`. Idempotency keys `checkout-<call_id>`, `capture-<call_id>`, `cancel-<call_id>`. |
| `telephony.py` | `TwilioDialer.dial(call_id, to, attempt) -> call_sid`. The **allowlist** means `to` must equal the normalized `DEMO_CLINIC_NUMBER`, or it raises. URLs: `{PUBLIC_BASE_URL}/twiml/{call_id}/start`, status callback `{PUBLIC_BASE_URL}/status/{call_id}`. `timeout=20`. Also starts and stops recording, but only after consent. |
| `call_script.py` | Pure functions: TwiML builders for each step, plus deterministic parsers `parse_yes_no`, `parse_until_time` and `asks_personal_info`. |
| `webhook.py` | aiohttp app on `CALL_WEBHOOK_PORT` (default 8010). Validates `X-Twilio-Signature` (RequestValidator), drives the script, and calls `service.on_call_event(...)`. `GET /healthz`. `GET /paid` is a tiny "return to ASI:One" page for Checkout's `return_url`. |
| `service.py` | `VerifierService`: the exactly-once state machine (interface below). No uagents imports. |
| `agent.py` | uAgent wiring: the internal message handlers, the chat and payment protocols for direct hires, the webhook server started on the startup event, and `reconcile()` on startup. |

### `VerifierService` interface (`service.py`)
```python
@dataclass
class Buyer:
    kind: Literal["concierge", "direct"]
    address: str

Notify = Callable[[Buyer, VerifyCallUpdate | VerifyCallResult], Awaitable[None]]

class VerifierService:
    def __init__(self, store, payments, dialer, notify: Notify, *, clinic_number: str,
                 price_cents: int = 199, max_attempts: int = 2): ...
    async def quote(self, req: VerifyQuoteRequest, buyer: Buyer) -> VerifyQuote
    async def on_commit(self, call_id: str, transaction_id: str) -> None      # idempotent
    async def on_abandon(self, call_id: str, reason: str) -> None
    async def on_call_event(self, call_id: str, event: CallEvent) -> str | None  # returns TwiML for gather steps
    async def reconcile(self) -> None                                         # on startup
    def call_for_transaction(self, transaction_id: str) -> str | None
```
`store` has the `get(key)` and `set(key, value)` interface of uagents `ctx.storage` / `agent.storage`. JSON-serializable values only.

Per-call record `vcall:<call_id>`, written **before** each side effect:
```
quoted -> committed -> dialing(attempt n) -> in_call -> answered -> capturing -> captured
                                     \-> no_answer (retry while attempt < max) -> cancelling -> cancelled
```
- **`on_commit`**
  - Ignore if the state is already past `quoted`. This is the duplicate-commit guarantee: one call, one capture.
  - Verify with Stripe: session `complete`, PaymentIntent `requires_capture`, `metadata.call_id` matches, amount matches. If not, notify `payment_rejected` and stop.
  - Otherwise dial.
- **Outcomes**
  - `verified` / `not_accepted` (the clinic answered the question) → capture → `charged=True`.
  - `no_answer` / `busy` / `failed` after 2 attempts, `no_consent`, or a call that hangs up before the answers → cancel → `charged=False`.
- **`reconcile()`**
  - `answered`/`capturing` → capture.
  - `committed`/`dialing`/`in_call` older than 15 min, or `cancelling` → cancel.
  - Then notify the result.
- Network status write-back: `common.network_status.record_verification(plan_id, npi, accepted)` on verified or not_accepted.

### Call script (TwiML, `<Say>` en-US)
1. **Disclosure and consent:** "Hi, this is an automated AI assistant calling on behalf of a patient. May I record this call? Please say yes or no." If yes, start recording. If no, continue without recording. If there's no response twice, the outcome is `no_consent`. *Optional:* if `DEMO_IVR_DIGITS` is set, `<Play digits>` first, to simulate getting through a phone menu.
2. "Do you accept **{plan_name}**?" → `parse_yes_no`. Unclear → re-ask once.
3. "Are you taking walk-in patients today, and until what time?" → `parse_until_time` ("8 pm", "until eight", "20:00").
4. At any step, if `asks_personal_info` (date of birth, DOB, member ID, name, insurance ID, birthday): say "The patient will provide personal details directly, I'm not able to share them." Emit a `needs_personal_info` update, then continue the script.
5. "Thank you, goodbye." Hang up. The AI never speaks any personal data; it has none.

## Env (`.env.example` additions)
`VERIFY_ENABLED`, `STRIPE_PUBLISHABLE_KEY` (pk_test_), `CALL_WEBHOOK_PORT=8010`, `PUBLIC_BASE_URL` (set by the script), `VERIFY_PRICE_CENTS=199`, `DEMO_IVR_DIGITS` (optional).

## Running P1
1. `.env`: `VERIFY_ENABLED=true`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` (a voice number **owned by** that account), `DEMO_CLINIC_NUMBER`, `DEMO_USER_NUMBER`, `STRIPE_SECRET_KEY` (`sk_test_`), `STRIPE_PUBLISHABLE_KEY` (`pk_test_`).
2. Run `.venv/bin/python scripts/p1_smoke.py`. It's read-only and masks secrets. It checks test-mode keys, the Twilio credentials, number ownership, the verified caller IDs on a trial account, the webhook `/healthz`, and the tunnel.
3. `./scripts/run_all.sh` starts `cloudflared tunnel --url http://localhost:$CALL_WEBHOOK_PORT`, retrying on 429. It parses the `*.trycloudflare.com` URL, exports `PUBLIC_BASE_URL`, then starts all six agents (call_verifier before concierge). Ctrl+C stops the tunnel too.
4. One real call to `DEMO_CLINIC_NUMBER` (asks y/N first): `.venv/bin/python scripts/p1_smoke.py --place-test-call`.
5. Twilio trial: only verified caller IDs can be called, and each call starts with the trial announcement (press any key).
