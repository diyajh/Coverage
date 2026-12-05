"""Concierge side of P1: relay the AgentPaymentProtocol between the ASI:One user and the Call Verifier.

The Concierge plays the payment *seller* toward the user (it's the agent the user is chatting
with), but the Call Verifier is the merchant: it creates the Stripe checkout, verifies the
authorization, captures or cancels. The Concierge never touches Stripe; it only forwards.

Message sequence (see docs/p1_design.md):
  approve card -> VerifyQuoteRequest -> VerifyQuote -> RequestPayment (to user)
  CommitPayment (from user) -> PaymentCommitted -> VerifyCallUpdate* -> VerifyCallResult
  -> CompletePayment (charged) | CancelPayment (not charged) + result card/text
  RejectPayment (from user) -> PaymentAbandoned

Everything is persisted in the store BEFORE the corresponding message is sent, so a
restart never loses track of who paid for which call. Pure logic: no uagents Context here.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Optional, Protocol, TypeVar
from uuid import uuid4

from uagents import Model
from uagents_core.contrib.protocols.payment import (
    CancelPayment,
    CommitPayment,
    CompletePayment,
    Funds,
    RejectPayment,
    RequestPayment,
)

from common import cards
from common.cards import display_name
from common.models import (
    CareResults,
    CareSearchRequest,
    PaymentAbandoned,
    PaymentCommitted,
    Provider,
    VerifyCallResult,
    VerifyCallUpdate,
    VerifyQuote,
    VerifyQuoteRequest,
)

R = TypeVar("R", bound=Model)

QUOTE_TIMEOUT = 20
PHARMACY_TIMEOUT = 15
TEST_CARD_HINT = (
    "Complete the checkout to approve the call. Stripe test mode: card 4242 4242 4242 4242, "
    "any future expiry date and any CVC. This only places a hold: you're charged only if the call gets an answer."
)
FAIL_REASONS = {
    "no_answer": "the clinic didn't answer after 2 tries",
    "no_consent": "the clinic didn't agree to talk with an AI assistant",
    "payment_failed": "the payment couldn't be confirmed",
    "failed": "the call didn't go through",
}


class Store(Protocol):
    def get(self, key: str) -> Any: ...
    def set(self, key: str, value: Any) -> None: ...


# send(address, message, session_id): session_id pins delivery to the user's ASI:One conversation
Send = Callable[[str, Model, Optional[str]], Awaitable[None]]
# ask(agent_key, message, response_type, timeout) -> reply or None
Ask = Callable[[str, Model, type, int], Awaitable[Optional[Model]]]


class PaymentsRelay:
    def __init__(
        self,
        store: Store,
        send: Send,
        ask: Ask,
        *,
        self_address: str,
        verifier_address: str,
        log: Callable[[str], None] = lambda _m: None,
    ):
        self.store = store
        self.send = send
        self.ask = ask
        self.self_address = self_address
        self.verifier_address = verifier_address
        self.log = log

    # ------------------------------------------------------------ records
    def _rec(self, call_id: str) -> dict | None:
        return self.store.get(f"call:{call_id}") if call_id else None

    def _save(self, call_id: str, rec: dict) -> None:
        self.store.set(f"call:{call_id}", rec)

    def _update_session(self, rec: dict, call_id: str, **changes: Any) -> None:
        """Advance the conversation state, but only if the user hasn't moved on to a new search."""
        session = self.store.get(rec["session_key"])
        if not session or session.get("call_id") != call_id:
            return
        session.update(changes)
        if changes.get("state") == "clinics_shown":
            session.pop("pending_npi", None)
        self.store.set(rec["session_key"], session)

    async def _tell(self, rec: dict, msg: Model) -> None:
        await self.send(rec["user"], msg, rec.get("user_session"))

    # ------------------------------------------------------------ approve (chat handler)
    async def approve(self, s: dict, p: Provider, *, user: str, session_key: str, user_session: str | None):
        """Called by the flow when the user approves the review card. Mutates the session dict s."""
        call_id = uuid4().hex
        req = VerifyQuoteRequest(
            call_id=call_id,
            provider=p,
            plan_id=s.get("plan_id", ""),
            plan_name=s.get("plan_name", "your plan"),
            language=s.get("language", "en"),
        )
        quote = await self.ask("call_verifier", req, VerifyQuote, QUOTE_TIMEOUT)
        if not isinstance(quote, VerifyQuote) or not quote.ok or not quote.stripe.get("checkout_session_id"):
            self.log("verify quote failed")
            s["state"] = "clinics_shown"
            s.pop("pending_npi", None)
            why = quote.error if isinstance(quote, VerifyQuote) and quote.error else "the call service isn't responding"
            return [cards.text_message(f"Sorry, I couldn't set up the call right now ({why}). No call was placed and you weren't charged.")]

        cs_id = quote.stripe["checkout_session_id"]
        rec = {
            "user": user,
            "session_key": session_key,
            "user_session": user_session,
            "npi": p.npi,
            "provider": p.dict(),
            "plan_id": s.get("plan_id", ""),
            "plan_name": s.get("plan_name", ""),
            "checkout_session_id": cs_id,
            "transaction_id": "",
            "status": "quoted",
        }
        # persist BEFORE sending anything out
        self._save(call_id, rec)
        self.store.set(f"cs:{cs_id}", call_id)
        self.store.set(f"pending:{user}", call_id)
        s["call_id"] = call_id
        s["state"] = "paying"

        await self.send(
            user,
            RequestPayment(
                accepted_funds=[Funds(amount=quote.amount, currency=quote.currency, payment_method=quote.payment_method)],
                recipient=self.self_address,
                deadline_seconds=quote.deadline_seconds,
                reference=call_id,
                description=quote.description or f"Verified call to {display_name(p.name)}",
                metadata={"stripe": dict(quote.stripe), "service": "verified_call"},
            ),
            user_session,
        )
        self.log("payment requested")
        return [cards.text_message(TEST_CARD_HINT)]

    # ------------------------------------------------------------ user -> concierge (payment protocol)
    async def on_commit(self, user: str, msg: CommitPayment, user_session: str | None = None) -> None:
        call_id = self.store.get(f"cs:{msg.transaction_id}") if msg.transaction_id else None
        if not call_id and msg.reference and self._rec(msg.reference):
            call_id = msg.reference
        rec = self._rec(call_id) if call_id else None
        if rec is None or rec["user"] != user:
            self.log("commit for unknown call")
            await self.send(
                user,
                CancelPayment(transaction_id=msg.transaction_id, reason="Unknown payment reference. Nothing was charged."),
                user_session,
            )
            return
        if rec["status"] != "quoted":
            self.log("duplicate commit ignored")  # exactly once: one forward, one call
            return
        if msg.funds.payment_method != "stripe" or not msg.transaction_id:
            await self._tell(rec, CancelPayment(transaction_id=msg.transaction_id, reason="Only Stripe checkout is accepted."))
            return

        rec.update(status="committed", transaction_id=msg.transaction_id)
        if user_session:
            rec["user_session"] = user_session
        self._save(call_id, rec)
        self._update_session(rec, call_id, state="calling")
        await self.send(self.verifier_address, PaymentCommitted(call_id=call_id, transaction_id=msg.transaction_id), None)
        await self._tell(rec, cards.text_message("Payment authorized ✅ Calling the clinic now. I'll post updates here."))

    async def on_reject(self, user: str, msg: RejectPayment, user_session: str | None = None) -> None:
        call_id = self.store.get(f"pending:{user}")
        rec = self._rec(call_id) if call_id else None
        if rec is None or rec["status"] != "quoted":
            return
        rec["status"] = "abandoned"
        self._save(call_id, rec)
        self._update_session(rec, call_id, state="clinics_shown")
        await self.send(self.verifier_address, PaymentAbandoned(call_id=call_id, reason=msg.reason or "user rejected"), None)
        await self._tell(rec, cards.text_message("No problem: payment cancelled. No call was placed and you weren't charged."))

    # ------------------------------------------------------------ verifier -> concierge
    async def on_update(self, sender: str, msg: VerifyCallUpdate) -> None:
        if sender != self.verifier_address:
            return
        rec = self._rec(msg.call_id)
        if rec is None or rec["status"] == "done":
            return
        if msg.stage == "needs_personal_info":
            p = Provider.parse_obj(rec["provider"])
            text = (
                "The clinic asked for your date of birth/member ID. Coverage never shares it; they'll ask you "
                f"directly when you arrive, or call them at {p.phone or 'the number on their listing'}."
            )
        else:
            text = msg.message
        await self._tell(rec, cards.text_message(text))

    async def on_result(self, sender: str, msg: VerifyCallResult) -> None:
        if sender != self.verifier_address:
            return
        rec = self._rec(msg.call_id)
        if rec is None or rec["status"] == "done":
            return  # unknown or duplicate result
        tx = msg.transaction_id or rec.get("transaction_id", "")
        rec.update(status="done", result=msg.status, charged=msg.charged)
        self._save(msg.call_id, rec)  # persist before any side effect

        p = Provider.parse_obj(rec["provider"])
        plan_name = rec.get("plan_name") or "your plan"
        session = self.store.get(rec["session_key"]) or {}

        if tx:
            if msg.charged:
                await self._tell(rec, CompletePayment(transaction_id=tx))
            else:
                reason = FAIL_REASONS.get(msg.status, "the call didn't produce an answer")
                await self._tell(rec, CancelPayment(transaction_id=tx, reason=f"Not charged: {reason}."))

        if msg.status == "verified":
            pharmacy = await self._nearby_pharmacy(p, rec, session)
            est = (session.get("visit_cost") or {}).get(p.npi, "")
            card = cards.detail_verified(p, plan_name, msg.walk_ins_until, est, pharmacy, msg.verified_at)
            self._update_session(rec, msg.call_id, state="done")
            await self._tell(rec, card)
        elif msg.status == "not_accepted":
            self._update_session(rec, msg.call_id, state="clinics_shown")
            await self._tell(rec, cards.detail_not_accepted(p, plan_name, msg.verified_at))
        else:
            reason = FAIL_REASONS.get(msg.status, "the call didn't produce an answer")
            charged = "" if msg.charged else " You weren't charged."
            self._update_session(rec, msg.call_id, state="clinics_shown")
            await self._tell(
                rec,
                cards.text_message(
                    f"Couldn't verify {display_name(p.name)}: {reason}. Here's their number: "
                    f"{p.phone or 'not listed'}.{charged} You can pick another clinic from the list."
                ),
            )

    async def _nearby_pharmacy(self, p: Provider, rec: dict, session: dict) -> Provider | None:
        z = p.zip or session.get("zip")
        if not z:
            return None
        req = CareSearchRequest(zip=z, care_type="pharmacy", plan_id=rec.get("plan_id") or None, limit=1)
        res = await self.ask("care_finder", req, CareResults, PHARMACY_TIMEOUT)
        if isinstance(res, CareResults) and res.ok and res.providers:
            return res.providers[0]
        return None
