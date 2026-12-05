r"""VerifierService: the exactly-once state machine behind a paid verification call.

No uagents imports: storage, Stripe, Twilio and the notifier are injected, so the whole
lifecycle is testable with fakes (tests/test_payments.py).

Per-call record `vcall:<call_id>` is written BEFORE each side effect:

  quoting -> quoted -> committed -> dialing(n) -> in_call -> answered -> capturing -> captured
                                                        \-> ending (no consent / unclear) -> cancelling
                 \-> abandoned          \-> (no-answer, n < max) -> dialing(n+1)
                                          \-> cancelling -> cancelled        (no answer / failed / no consent)
  committed -> payment_rejected (Stripe says not authorized: nothing to release, no call)

Guarantees:
  * one call_id -> at most one Checkout, one capture (idempotency keys) and one result notice
  * a duplicate CommitPayment never dials twice (state check under a per-call lock)
  * capture happens only after the clinic answered; every other ending cancels the hold
  * reconcile() finishes anything a restart interrupted
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal, Optional, Protocol

from common.models import VerifyCallResult, VerifyCallUpdate, VerifyQuote, VerifyQuoteRequest

from agents.call_verifier import call_script as script
from agents.call_verifier.payments import AuthCheck, OpResult
from agents.call_verifier.telephony import DialResult

log = logging.getLogger("coverage.verifier")

INDEX_KEY = "vcall:index"
STALE_S = 15 * 60
MAX_CONSENT_TRIES = 2
MAX_QUESTION_TRIES = 2
FINAL_STATES = {"captured", "cancelled", "payment_rejected", "abandoned", "quote_failed"}
ANSWERED_STATUSES = {"verified", "not_accepted"}


@dataclass
class Buyer:
    kind: Literal["concierge", "direct"]
    address: str


@dataclass
class CallEvent:
    """From the webhook. kind='twiml' (a Gather step) or 'status' (Twilio status callback)."""

    kind: Literal["twiml", "status"]
    step: str = ""  # start | consent | plan | walkins
    speech: str = ""
    digits: str = ""
    call_sid: str = ""
    status: str = ""  # completed | no-answer | busy | failed | canceled


Notify = Callable[[Buyer, "VerifyCallUpdate | VerifyCallResult"], Awaitable[None]]


class Store(Protocol):
    def get(self, key: str) -> Any: ...
    def set(self, key: str, value: Any) -> None: ...


class Payments(Protocol):
    async def create_checkout(self, call_id: str, amount_cents: int, description: str) -> dict[str, str]: ...
    async def verify_authorized(self, call_id: str, checkout_session_id: str, amount_cents: int | None = None) -> AuthCheck: ...
    async def capture(self, call_id: str, payment_intent_id: str) -> OpResult: ...
    async def cancel(self, call_id: str, payment_intent_id: str) -> OpResult: ...
    async def expire_checkout(self, call_id: str, checkout_session_id: str) -> OpResult: ...


class DialerLike(Protocol):
    async def dial(self, call_id: str, to: str, attempt: int) -> DialResult: ...
    async def start_recording(self, call_id: str, call_sid: str) -> Any: ...


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class VerifierService:
    def __init__(
        self,
        store: Store,
        payments: Payments,
        dialer: DialerLike,
        notify: Notify,
        *,
        clinic_number: str,
        price_cents: int = 199,
        max_attempts: int = 2,
        ivr_digits: str = "",
        record_verification: Optional[Callable[[str, str, bool], str]] = None,
        now: Callable[[], float] = time.time,
    ):
        self.store = store
        self.payments = payments
        self.dialer = dialer
        self.notify = notify
        self.clinic_number = clinic_number
        self.price_cents = int(price_cents)
        self.max_attempts = max_attempts
        self.ivr_digits = ivr_digits
        self.now = now
        if record_verification is None:
            from common.network_status import record_verification as rv

            record_verification = rv
        self._record_verification = record_verification
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ storage helpers

    def _lock(self, call_id: str) -> asyncio.Lock:
        return self._locks.setdefault(call_id, asyncio.Lock())

    def _get(self, call_id: str) -> dict | None:
        rec = self.store.get(f"vcall:{call_id}")
        return dict(rec) if rec else None

    def _put(self, rec: dict, state: str | None = None) -> dict:
        if state:
            rec["state"] = state
        rec["updated_at"] = self.now()
        self.store.set(f"vcall:{rec['call_id']}", rec)
        idx = list(self.store.get(INDEX_KEY) or [])
        if rec["call_id"] not in idx:
            idx.append(rec["call_id"])
            self.store.set(INDEX_KEY, idx)
        log.info("vcall call_id=%s state=%s", rec["call_id"], rec["state"])
        return rec

    def call_for_transaction(self, transaction_id: str) -> str | None:
        return self.store.get(f"vtx:{transaction_id}") or None

    def record(self, call_id: str) -> dict | None:
        """Read-only view (for agent.py / tests)."""
        return self._get(call_id)

    async def _notify(self, rec: dict, event: VerifyCallUpdate | VerifyCallResult) -> None:
        b = rec.get("buyer") or {}
        try:
            await self.notify(Buyer(b.get("kind", "concierge"), b.get("address", "")), event)
        except Exception as e:  # noqa: BLE001: a notify failure must not break the call lifecycle
            log.error("notify failed call_id=%s %s", rec.get("call_id"), type(e).__name__)

    async def _update(self, rec: dict, stage: str, message: str) -> None:
        await self._notify(rec, VerifyCallUpdate(call_id=rec["call_id"], stage=stage, message=message))

    def _spawn(self, coro: Awaitable[Any]) -> None:
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Await background work (capture/cancel/redial). For tests and graceful shutdown."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # ------------------------------------------------------------ quote

    async def quote(self, req: VerifyQuoteRequest, buyer: Buyer) -> VerifyQuote:
        async with self._lock(req.call_id):
            rec = self._get(req.call_id)
            if rec and rec.get("stripe"):  # idempotent: same call_id -> same checkout
                return self._quote_from(rec)
            if rec and rec["state"] not in ("quoting", "quote_failed"):
                return VerifyQuote(call_id=req.call_id, ok=False, error="This call was already started.")
            rec = rec or {
                "call_id": req.call_id,
                "created_at": self.now(),
                "buyer": {"kind": buyer.kind, "address": buyer.address},
                "provider": req.provider.dict(),
                "plan_id": req.plan_id,
                "plan_name": req.plan_name,
                "language": req.language,
                "attempts": 0,
                "notified": False,
            }
            self._put(rec, "quoting")  # stored BEFORE talking to Stripe
            desc = f"Verify by phone that {req.provider.name.title()} accepts {req.plan_name}"
            stripe_meta = await self.payments.create_checkout(req.call_id, self.price_cents, desc)
            if not stripe_meta or "error" in stripe_meta:
                rec["error"] = (stripe_meta or {}).get("error", "checkout failed")
                self._put(rec, "quote_failed")
                return VerifyQuote(
                    call_id=req.call_id, ok=False, error="Payments are unavailable right now, so no call was placed."
                )
            rec["stripe"] = stripe_meta
            rec["checkout_session_id"] = stripe_meta.get("checkout_session_id", "")
            self.store.set(f"vtx:{rec['checkout_session_id']}", req.call_id)
            self._put(rec, "quoted")
            return self._quote_from(rec)

    def _quote_from(self, rec: dict) -> VerifyQuote:
        return VerifyQuote(
            call_id=rec["call_id"],
            ok=True,
            amount=f"{self.price_cents / 100:.2f}",
            currency="USD",
            payment_method="stripe",
            deadline_seconds=1800,
            stripe=dict(rec["stripe"]),
            description=f"${self.price_cents / 100:.2f} to phone {rec['provider']['name'].title()} and verify they accept "
            f"{rec['plan_name']}. Charged only if the call gets an answer.",
        )

    # ------------------------------------------------------------ payment committed / abandoned

    async def on_commit(self, call_id: str, transaction_id: str) -> None:
        async with self._lock(call_id):
            rec = self._get(call_id)
            if rec is None:
                log.warning("commit for unknown call_id=%s", call_id)
                return
            if rec["state"] != "quoted":
                log.info("duplicate/late commit ignored call_id=%s state=%s", call_id, rec["state"])
                return
            rec["transaction_id"] = transaction_id
            self._put(rec, "committed")  # from here on, a second commit is a no-op

            check = await self.payments.verify_authorized(
                call_id, rec.get("checkout_session_id") or transaction_id, self.price_cents
            )
            if transaction_id != rec.get("checkout_session_id") or not check.ok:
                reason = check.reason if transaction_id == rec.get("checkout_session_id") else "transaction does not match"
                rec["error"] = reason
                self._put(rec, "payment_rejected")
                if rec.get("checkout_session_id"):
                    await self.payments.expire_checkout(call_id, rec["checkout_session_id"])
                await self._update(rec, "payment_rejected", "I couldn't confirm your payment, so I didn't place the call.")
                await self._final(rec, "payment_failed", charged=False, notes=reason)
                return
            rec["payment_intent_id"] = check.payment_intent_id
            self._put(rec)
        await self._dial(call_id)

    async def on_abandon(self, call_id: str, reason: str) -> None:
        async with self._lock(call_id):
            rec = self._get(call_id)
            if rec is None or rec["state"] not in ("quoting", "quoted", "quote_failed"):
                return  # already paid/in progress/finished: the call lifecycle decides
            rec["error"] = reason
            self._put(rec, "abandoned")
            if rec.get("checkout_session_id"):
                await self.payments.expire_checkout(call_id, rec["checkout_session_id"])

    # ------------------------------------------------------------ dialing

    async def _dial(self, call_id: str) -> None:
        async with self._lock(call_id):
            rec = self._get(call_id)
            if rec is None or rec["state"] not in ("committed", "dialing"):
                return
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
            rec["call_sid"] = ""
            for k in ("consent", "consent_tries", "accepts_plan", "plan_tries", "walk_tries", "outcome"):
                rec.pop(k, None)
            self._put(rec, "dialing")  # stored BEFORE the call is placed
            attempt = rec["attempts"]
        name = rec["provider"]["name"].title()
        if attempt == 1:
            await self._update(rec, "calling", f"📞 Calling {name} now to check they take {rec['plan_name']}…")
        else:
            await self._update(rec, "retrying", f"No answer on the first try. Calling {name} again (attempt {attempt}).")
        res = await self.dialer.dial(call_id, self.clinic_number, attempt)
        async with self._lock(call_id):
            rec = self._get(call_id)
            if res.ok:
                rec["call_sid"] = res.call_sid
                self._put(rec)
                return
            rec["error"] = res.error
            self._put(rec)
            retry = rec["attempts"] < self.max_attempts
        if retry:
            await self._dial(call_id)
        else:
            await self._finish(call_id, "failed", notes="The call couldn't be placed.")

    # ------------------------------------------------------------ webhook events

    async def on_call_event(self, call_id: str, event: CallEvent) -> str | None:
        if event.kind == "status":
            await self._on_status(call_id, event)
            return None
        async with self._lock(call_id):
            rec = self._get(call_id)
            if rec is None or rec["state"] not in ("dialing", "in_call"):
                return script.twiml_hangup()
            if event.call_sid and not rec.get("call_sid"):
                rec["call_sid"] = event.call_sid
            twiml, finish = await self._step(rec, event)
            if finish:
                # lock in the outcome so a racing status callback can't overwrite it
                rec["state"] = "answered" if finish[0] in ANSWERED_STATUSES else "ending"
            self._put(rec)
        if finish:
            status, notes = finish
            self._spawn(self._finish(call_id, status, notes=notes))
        return twiml

    async def _step(self, rec: dict, ev: CallEvent) -> tuple[str, tuple[str, str] | None]:
        """Advance the script. Returns (TwiML, (final_status, notes) | None). Caller holds the lock."""
        step = ev.step
        if step == "start":
            if rec["state"] != "in_call":
                rec["state"] = "in_call"
                self._spawn(self._update(rec, "in_progress", "The clinic picked up. Asking about your plan now…"))
            return script.twiml_consent(self.ivr_digits), None

        if script.asks_personal_info(ev.speech):
            rec["needs_personal_info"] = True
            phone = rec["provider"].get("phone") or "the clinic"
            self._spawn(
                self._update(
                    rec,
                    "needs_personal_info",
                    "The clinic asked for personal details (like your date of birth). I didn't share anything. "
                    f"You can give them directly when you arrive or call {phone}.",
                )
            )
            reprompt = {
                "consent": lambda: script.twiml_consent(retry=True),
                "plan": lambda: script.twiml_plan(rec["plan_name"], prefix=script.DEFER_PERSONAL),
                "walkins": lambda: script.twiml_walkins(prefix=script.DEFER_PERSONAL),
            }.get(step)
            if reprompt:
                return reprompt(), None

        if step == "consent":
            yn = script.parse_yes_no(ev.speech, ev.digits)
            if yn is None:
                rec["consent_tries"] = rec.get("consent_tries", 0) + 1
                if rec["consent_tries"] < MAX_CONSENT_TRIES:
                    return script.twiml_consent(retry=True), None
                rec["outcome"] = "no_consent"
                return script.twiml_goodbye(), ("no_consent", "The clinic didn't respond to the AI disclosure.")
            rec["consent"] = yn
            prefix = ""
            if yn:
                # recording starts ONLY here, after a spoken yes
                self._spawn(self.dialer.start_recording(rec["call_id"], rec.get("call_sid", "")))
            else:
                prefix = script.NOT_RECORDING
            return script.twiml_plan(rec["plan_name"], prefix=prefix), None

        if step == "plan":
            yn = script.parse_yes_no(ev.speech, ev.digits)
            if yn is None:
                rec["plan_tries"] = rec.get("plan_tries", 0) + 1
                if rec["plan_tries"] < MAX_QUESTION_TRIES:
                    return script.twiml_plan(rec["plan_name"], prefix=script.SORRY_REPEAT), None
                rec["outcome"] = "failed"
                return script.twiml_goodbye(), ("failed", "I couldn't get a clear answer about your plan.")
            rec["accepts_plan"] = yn
            if not yn:
                rec["outcome"] = "not_accepted"
                return script.twiml_goodbye(), ("not_accepted", "The clinic said they don't accept this plan.")
            return script.twiml_walkins(), None

        if step == "walkins":
            until = script.parse_until_time(ev.speech)
            yn = script.parse_yes_no(ev.speech, ev.digits)
            if not until and yn is None:
                rec["walk_tries"] = rec.get("walk_tries", 0) + 1
                if rec["walk_tries"] < MAX_QUESTION_TRIES:
                    return script.twiml_walkins(prefix=script.SORRY_REPEAT), None
            if until:
                rec["walk_ins_until"] = f"Walk-ins until {until}"
            elif yn is False:
                rec["walk_ins_until"] = "No walk-ins today (call for an appointment)"
            elif yn is True:
                rec["walk_ins_until"] = "Walk-ins accepted today (closing time not given)"
            else:
                rec["walk_ins_until"] = "Walk-in hours not confirmed"
            rec["outcome"] = "verified"
            return script.twiml_goodbye(), ("verified", "")

        return script.twiml_hangup(), None

    async def _on_status(self, call_id: str, ev: CallEvent) -> None:
        status = (ev.status or "").lower()
        async with self._lock(call_id):
            rec = self._get(call_id)
            if rec is None:
                return
            state = rec["state"]
            handled = list(rec.get("handled_sids", []))
            if ev.call_sid and (ev.call_sid in handled or (rec.get("call_sid") and ev.call_sid != rec["call_sid"])):
                return  # duplicate callback, or a status for an earlier attempt
            if state == "dialing" and status in ("no-answer", "busy", "failed", "canceled", "completed"):
                # never reached our TwiML: nobody answered
                retry = rec["attempts"] < self.max_attempts
                rec["last_status"] = status
            elif state == "in_call" and status == "completed":
                retry = None  # hung up before we got answers
            else:
                return
            if ev.call_sid:
                rec["handled_sids"] = handled + [ev.call_sid]
            if retry is False or retry is None:
                rec["state"] = "ending"  # lock the outcome before the async finish
            self._put(rec)
        # Twilio wants a fast 2xx: redial / settle in the background.
        if retry is None:
            self._spawn(self._finish(call_id, "failed", notes="The call ended before the clinic answered our questions."))
        elif retry:
            self._spawn(self._dial(call_id))
        else:
            self._spawn(
                self._finish(
                    call_id,
                    "no_answer" if status in ("no-answer", "busy", "completed") else "failed",
                    notes=f"No answer after {self.max_attempts} tries.",
                )
            )

    # ------------------------------------------------------------ finishing (capture / cancel)

    async def _finish(self, call_id: str, status: str, *, notes: str = "") -> None:
        async with self._lock(call_id):
            rec = self._get(call_id)
            if rec is None or rec["state"] in FINAL_STATES or rec.get("finishing"):
                return
            rec["finishing"] = True
            rec["outcome"] = status
            rec["notes"] = notes
            if status in ANSWERED_STATUSES:
                rec["verified_at"] = _iso(self.now())
                self._put(rec, "capturing")
            else:
                self._put(rec, "cancelling")
        try:
            await self._settle(call_id)
        finally:
            async with self._lock(call_id):
                rec = self._get(call_id)
                if rec:
                    rec.pop("finishing", None)
                    self._put(rec)

    async def _settle(self, call_id: str) -> None:
        """Capture or cancel according to the stored state, then notify once."""
        rec = self._get(call_id)
        if rec is None:
            return
        pi = rec.get("payment_intent_id", "")
        charged = False
        if rec["state"] == "capturing":
            res = await self.payments.capture(call_id, pi) if pi else OpResult(False, error="no payment intent")
            if res.ok:
                charged = True
                self._put(rec, "captured")
            else:
                # couldn't take the money: release it rather than leave the user unsure
                rec["error"] = res.error
                self._put(rec, "cancelling")
                await self._cancel(rec)
            if rec.get("outcome") in ANSWERED_STATUSES and rec.get("plan_id"):
                try:
                    self._record_verification(rec["plan_id"], rec["provider"]["npi"], rec.get("outcome") == "verified")
                except Exception as e:  # noqa: BLE001
                    log.warning("network write-back failed call_id=%s %s", call_id, type(e).__name__)
        elif rec["state"] == "cancelling":
            await self._cancel(rec)
        await self._final(rec, rec.get("outcome", "failed"), charged=charged, notes=rec.get("notes", ""))

    async def _cancel(self, rec: dict) -> None:
        pi = rec.get("payment_intent_id", "")
        if not pi:
            self._put(rec, "cancelled")
            return
        res = await self.payments.cancel(rec["call_id"], pi)
        if res.ok:
            self._put(rec, "cancelled")
        else:
            rec["error"] = res.error  # stays "cancelling": reconcile() retries; uncaptured holds also expire
            self._put(rec)

    async def _final(self, rec: dict, status: str, *, charged: bool, notes: str) -> None:
        rec = self._get(rec["call_id"]) or rec
        if rec.get("notified"):
            return
        rec["notified"] = True
        self._put(rec)
        await self._notify(
            rec,
            VerifyCallResult(
                call_id=rec["call_id"],
                status=status,
                accepts_plan=rec.get("accepts_plan"),
                walk_ins_until=rec.get("walk_ins_until", ""),
                notes=notes,
                verified_at=rec.get("verified_at"),
                charged=charged,
                transaction_id=rec.get("transaction_id", ""),
                attempts=int(rec.get("attempts", 0)),
            ),
        )

    # ------------------------------------------------------------ restart recovery

    async def reconcile(self) -> None:
        now = self.now()
        for call_id in list(self.store.get(INDEX_KEY) or []):
            rec = self._get(call_id)
            if rec is None or rec["state"] in FINAL_STATES:
                continue
            rec.pop("finishing", None)
            state = rec["state"]
            if state in ("answered", "capturing"):
                if state == "answered":
                    rec["verified_at"] = rec.get("verified_at") or _iso(now)
                    self._put(rec, "capturing")
                else:
                    self._put(rec)
                log.info("reconcile capture call_id=%s", call_id)
                await self._settle(call_id)
            elif state in ("cancelling", "ending"):
                rec["outcome"] = rec.get("outcome") or "failed"
                self._put(rec, "cancelling")
                await self._settle(call_id)
            elif state in ("committed", "dialing", "in_call") and now - float(rec.get("updated_at", 0)) > STALE_S:
                rec["outcome"] = rec.get("outcome") or "failed"
                rec["notes"] = "The call was interrupted, so it didn't complete."
                self._put(rec, "cancelling")
                log.info("reconcile cancel stale call_id=%s", call_id)
                await self._settle(call_id)
