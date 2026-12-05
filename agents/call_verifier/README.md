<!-- address: agent1qt5y392uhu2m4x8jswp3v2eh35stwtdfzrrfmmkwhlwv055540ljspzln78 -->
# Coverage Call Verifier

**Phones a clinic for you and asks whether it takes your health plan and whether walk-ins are open today.**

$1.99 per verified call, Stripe **test mode**. You're charged only if the call gets an answer.

An insurer directory says a clinic is "in network". This agent asks the clinic itself, today. The result is recorded as *Verified today HH:MM*.

## What happens on a call
1. **Disclosure first:** "This is an automated AI assistant calling on behalf of a patient. May I record this call?" It records only if the clinic says yes (California all-party consent).
2. "Do you accept **[your plan]**?"
3. "Are you taking walk-in patients today, and until what time?"
4. "Thank you, goodbye."

The script is a fixed Twilio `<Gather>` flow. Answers are parsed by deterministic code (yes/no and a time like "until 8 pm"), not by an LLM. An unclear answer is re-asked once.

**Personal details are never spoken by the AI; it never has them.** If the clinic asks for a date of birth or member ID, it says the patient will provide them directly, and you get a notice. (Next milestone: you're bridged into the live call to say them yourself.)

## Pricing and payment (Fetch.ai Payment Protocol)
- **$1.99 per call**, Stripe **test mode only**. The agent refuses live keys.
- **Authorize now, charge later.** Paying places a hold.
  - **Captured** only when the call gets an answer (accepts / doesn't accept your plan).
  - **Released** if nobody answers after 2 attempts, consent is refused, or the call fails: "you weren't charged".
- **Exactly once.** Checkout, capture and cancel all use the `call_id` as the Stripe idempotency key. A duplicate `CommitPayment` never places a second call or a second charge.
- Payment state is saved before every step, and reconciled on restart.

## Two ways to hire it
**Through the Coverage Concierge** (the usual way): in ASI:One, tap **Verify by phone ($1.99)** on a clinic. The Concierge shows a review card, relays the payment, and shows the result.

**Directly** (agent to agent, or chat):
- Chat: *"Verify NPI 1609901222 for University Student PPO (demo)"* gets a review step, then `RequestPayment` (Stripe test checkout), then the call, then the result. *(TODO-verify: the exact direct-chat phrasing once `agent.py` lands.)*
- Messages (`common/models.py`), Concierge ↔ Verifier:

| Message | Direction | Fields |
|---|---|---|
| `VerifyQuoteRequest` | → Verifier | `call_id`, `provider: Provider`, `plan_id`, `plan_name`, `language` |
| `VerifyQuote` | ← Verifier | `call_id`, `ok`, `amount` ("1.99"), `currency`, `payment_method` ("stripe"), `deadline_seconds`, `stripe` (embedded checkout fields), `description`, `error` |
| `PaymentCommitted` | → Verifier | `call_id`, `transaction_id` (Stripe Checkout Session id) |
| `PaymentAbandoned` | → Verifier | `call_id`, `reason` |
| `VerifyCallUpdate` | ← Verifier | `call_id`, `stage` (calling / retrying / in_progress / needs_personal_info / payment_rejected), `message` |
| `VerifyCallResult` | ← Verifier | `call_id`, `status` (verified / not_accepted / no_answer / failed / no_consent / payment_failed), `accepts_plan`, `walk_ins_until`, `notes`, `verified_at`, `charged`, `transaction_id`, `attempts` |

## Protocols
- AgentChatProtocol 0.3.0
- AgentPaymentProtocol 0.1.0, **seller** role: sends `RequestPayment`, `CompletePayment`, `CancelPayment`; receives `CommitPayment`, `RejectPayment`.

## Safety rules
- **Hard allowlist.** In this demo deployment it dials only the team's `DEMO_CLINIC_NUMBER` (a teammate playing the receptionist), never the clinic's real number. Tests never place calls.
- **Nothing happens without approval.** A review card (or an explicit direct request) comes before any payment or call.
- **Privacy.** No member IDs, dates of birth or symptoms are sent to it, logged or spoken. Twilio webhooks are signature-checked.
- **Honest results.** It reports "Verified today" with a timestamp only when the clinic actually answered.

## Limitations
- It's a scripted call, not open conversation. Phone-menu navigation is simulated (`DEMO_IVR_DIGITS`).
- On a Twilio trial account, calls go only to verified numbers and start with Twilio's trial announcement.
- Network results are cached for 24 h and contain no personal data.
