"""Concierge payment relay (agents/concierge/payments_relay.py), driven with fakes: no network,
no Stripe, no Twilio, no uAgent."""

from __future__ import annotations

import json

import pytest
from uagents_core.contrib.protocols.chat import ChatMessage, MetadataContent, TextContent
from uagents_core.contrib.protocols.payment import (
    CancelPayment,
    CommitPayment,
    CompletePayment,
    Funds,
    RejectPayment,
    RequestPayment,
)

from agents.concierge.payments_relay import PaymentsRelay
from common.models import (
    CareResults,
    PaymentAbandoned,
    PaymentCommitted,
    Provider,
    VerifyCallResult,
    VerifyCallUpdate,
    VerifyQuote,
    VerifyQuoteRequest,
)

USER = "agent1quser"
ME = "agent1qconcierge"
VERIFIER = "agent1qverifier"
SKEY = f"session:{USER}"
USER_SESSION = "8b7c4e7e-0000-4000-8000-000000000001"
CS = "cs_test_abc123"

CLINIC = Provider(
    npi="1609901222",
    name="BAY AREA URGENT CARE, INC.",
    address="696 E Santa Clara St",
    city="San Jose",
    zip="95112",
    phone="408-288-5128",
    network_status="listed",
)
PHARMACY = Provider(npi="1902388697", name="DOWNTOWN PHARMACY INC", address="60 N 13th St", city="San Jose", zip="95112")


class Store(dict):
    def get(self, key, default=None):  # mimic uagents KeyValueStore.get
        return super().get(key, default)

    def set(self, key, value):
        self[key] = json.loads(json.dumps(value))  # same JSON round-trip as real storage


class Harness:
    def __init__(self, quote: VerifyQuote | None = "default", pharmacy: bool = True):
        self.store = Store()
        self.sent: list[tuple[str, object, str | None]] = []
        self.asks: list[tuple[str, object]] = []
        if quote == "default":
            quote = VerifyQuote(
                call_id="",  # filled per request
                ok=True,
                stripe={"checkout_session_id": CS, "client_secret": "cs_secret", "publishable_key": "pk_test_x", "ui_mode": "embedded"},
                description="Verified call",
            )
        self.quote = quote
        self.pharmacy = pharmacy
        self.relay = PaymentsRelay(self.store, self.send, self.ask, self_address=ME, verifier_address=VERIFIER)

    async def send(self, address, msg, session):
        self.sent.append((address, msg, session))

    async def ask(self, agent_key, msg, rtype, timeout):
        self.asks.append((agent_key, msg))
        if agent_key == "call_verifier":
            if self.quote is None:
                return None  # timeout
            return self.quote.copy(update={"call_id": msg.call_id})
        if agent_key == "care_finder":
            return CareResults(ok=True, providers=[PHARMACY]) if self.pharmacy else None
        raise AssertionError(agent_key)

    def of(self, typ, to=None):
        return [m for a, m, _ in self.sent if isinstance(m, typ) and (to is None or a == to)]

    def texts(self):
        out = []
        for _, m, _ in self.sent:
            if isinstance(m, ChatMessage):
                out += [c.text for c in m.content if isinstance(c, TextContent)]
        return " ".join(out)

    def cards(self):
        out = []
        for _, m, _ in self.sent:
            if isinstance(m, ChatMessage):
                for c in m.content:
                    if isinstance(c, MetadataContent):
                        out.append((c.metadata["card_kind"], json.loads(c.metadata["card_payload"])))
        return out


def session() -> dict:
    return {
        "state": "paying",
        "plan_id": "demo-university-ppo",
        "plan_name": "University Student PPO (demo)",
        "zip": "95112",
        "providers": [CLINIC.dict()],
        "pending_npi": CLINIC.npi,
        "visit_cost": {CLINIC.npi: "Est. visit $25 · X-ray if needed: +$100–$250"},
    }


async def approve(h: Harness) -> tuple[dict, str, list]:
    s = session()
    replies = await h.relay.approve(s, CLINIC, user=USER, session_key=SKEY, user_session=USER_SESSION)
    h.store.set(SKEY, s)  # the chat handler persists the session after the flow returns
    return s, s.get("call_id", ""), replies


def commit(tx=CS, method="stripe", reference=""):
    return CommitPayment(
        funds=Funds(amount="1.99", currency="USD", payment_method=method),
        recipient=ME,
        transaction_id=tx,
        reference=reference,
        description="",
        metadata={},
    )


# ---------------------------------------------------------------- approve -> RequestPayment


async def test_approve_requests_payment_with_quote_fields():
    h = Harness()
    s, call_id, replies = await approve(h)
    assert call_id and s["state"] == "paying"
    (q_key, q_req) = h.asks[0]
    assert q_key == "call_verifier" and isinstance(q_req, VerifyQuoteRequest)
    assert q_req.call_id == call_id and q_req.plan_id == "demo-university-ppo" and q_req.provider.npi == CLINIC.npi

    (req,) = h.of(RequestPayment, to=USER)
    assert req.recipient == ME and req.reference == call_id and req.deadline_seconds == 1800
    f = req.accepted_funds[0]
    assert (f.amount, f.currency, f.payment_method) == ("1.99", "USD", "stripe")
    assert req.metadata["service"] == "verified_call"
    assert req.metadata["stripe"]["checkout_session_id"] == CS
    # delivered into the user's ASI:One conversation
    assert [sess for _, m, sess in h.sent if isinstance(m, RequestPayment)] == [USER_SESSION]
    assert "4242 4242 4242 4242" in replies[0].content[0].text


async def test_records_persisted_before_payment_request():
    h = Harness()
    order = []

    async def send(address, msg, sess):
        order.append(("send", type(msg).__name__, bool(h.store.get(f"call:{msg.reference}")) if isinstance(msg, RequestPayment) else None))

    h.relay.send = send
    _, call_id, _ = await approve(h)
    assert order == [("send", "RequestPayment", True)]
    rec = h.store.get(f"call:{call_id}")
    assert rec["status"] == "quoted" and rec["user"] == USER and rec["checkout_session_id"] == CS
    assert h.store.get(f"cs:{CS}") == call_id


async def test_quote_timeout_is_friendly_and_free():
    h = Harness(quote=None)
    s, call_id, replies = await approve(h)
    assert not call_id and s["state"] == "clinics_shown" and "pending_npi" not in s
    assert not h.of(RequestPayment)
    assert "weren't charged" in replies[0].content[0].text


async def test_quote_error_is_shown():
    h = Harness(quote=VerifyQuote(call_id="", ok=False, error="payments are not configured"))
    s, _, replies = await approve(h)
    assert s["state"] == "clinics_shown" and "payments are not configured" in replies[0].content[0].text


# ---------------------------------------------------------------- commit -> forward


async def test_commit_forwards_once_and_moves_to_calling():
    h = Harness()
    _, call_id, _ = await approve(h)
    await h.relay.on_commit(USER, commit(), USER_SESSION)
    await h.relay.on_commit(USER, commit(), USER_SESSION)  # duplicate (retry / double click)
    fwd = h.of(PaymentCommitted, to=VERIFIER)
    assert len(fwd) == 1 and fwd[0].call_id == call_id and fwd[0].transaction_id == CS
    assert h.store.get(SKEY)["state"] == "calling"
    assert h.store.get(f"call:{call_id}")["status"] == "committed"
    assert "calling the clinic now" in h.texts().lower()


async def test_commit_maps_by_reference_when_session_id_differs():
    h = Harness()
    _, call_id, _ = await approve(h)
    await h.relay.on_commit(USER, commit(tx="cs_other", reference=call_id))
    assert h.of(PaymentCommitted)[0].transaction_id == "cs_other"


async def test_commit_from_stranger_or_unknown_is_cancelled_not_forwarded():
    h = Harness()
    await approve(h)
    await h.relay.on_commit("agent1qstranger", commit())
    await h.relay.on_commit(USER, commit(tx="cs_unknown"))
    assert not h.of(PaymentCommitted)
    assert len(h.of(CancelPayment)) == 2


async def test_commit_with_non_stripe_method_is_refused():
    h = Harness()
    await approve(h)
    await h.relay.on_commit(USER, commit(method="fet"))
    assert not h.of(PaymentCommitted) and h.of(CancelPayment)


async def test_reject_abandons_and_frees():
    h = Harness()
    _, call_id, _ = await approve(h)
    await h.relay.on_reject(USER, RejectPayment(reason="changed my mind"))
    (ab,) = h.of(PaymentAbandoned, to=VERIFIER)
    assert ab.call_id == call_id
    assert h.store.get(SKEY)["state"] == "clinics_shown"
    assert "weren't charged" in h.texts()
    # a late commit after rejecting does nothing
    await h.relay.on_commit(USER, commit())
    assert not h.of(PaymentCommitted)


# ---------------------------------------------------------------- results


async def paid(h: Harness) -> str:
    _, call_id, _ = await approve(h)
    await h.relay.on_commit(USER, commit(), USER_SESSION)
    h.sent.clear()
    return call_id


async def test_verified_completes_payment_and_shows_verified_card():
    h = Harness()
    call_id = await paid(h)
    await h.relay.on_result(
        VERIFIER,
        VerifyCallResult(
            call_id=call_id, status="verified", accepts_plan=True, walk_ins_until="8:00 PM",
            verified_at="2026-12-05T18:42:00+00:00", charged=True, transaction_id=CS, attempts=1,
        ),
    )
    (done,) = h.of(CompletePayment, to=USER)
    assert done.transaction_id == CS and not h.of(CancelPayment)
    ((kind, payload),) = h.cards()
    rows = {r["label"]: r["value"] for r in payload["summary_rows"]}
    assert kind == "detail" and payload["title"] == "Verified ✅"
    assert rows["Walk-ins"] == "Until 8:00 PM"
    assert rows["Estimated cost"].startswith("Est. visit $25")  # repeated from the carousel, not recomputed
    assert rows["Pharmacy nearby"].startswith("Downtown Pharmacy")
    assert rows["Verified"] == "By phone, today at 10:42 AM PST"  # Pacific, not raw UTC
    assert h.store.get(SKEY)["state"] == "done"
    assert all(sess == USER_SESSION for _, _, sess in h.sent)


async def test_verified_without_pharmacy_still_shows_card():
    h = Harness(pharmacy=False)
    call_id = await paid(h)
    await h.relay.on_result(VERIFIER, VerifyCallResult(call_id=call_id, status="verified", charged=True, transaction_id=CS))
    ((_, payload),) = h.cards()
    assert "Pharmacy nearby" not in {r["label"] for r in payload["summary_rows"]}


async def test_not_accepted_is_charged_and_keeps_other_clinics():
    h = Harness()
    call_id = await paid(h)
    await h.relay.on_result(VERIFIER, VerifyCallResult(call_id=call_id, status="not_accepted", accepts_plan=False, charged=True, transaction_id=CS))
    assert h.of(CompletePayment)
    ((kind, payload),) = h.cards()
    assert kind == "detail" and payload["title"] == "Doesn't accept your plan"
    assert any(c["selection"]["action"] == "find_care" for c in payload["ctas"])
    assert h.store.get(SKEY)["state"] == "clinics_shown"


@pytest.mark.parametrize("status", ["no_answer", "failed", "no_consent", "payment_failed"])
async def test_failure_cancels_payment_and_says_not_charged(status):
    h = Harness()
    call_id = await paid(h)
    await h.relay.on_result(VERIFIER, VerifyCallResult(call_id=call_id, status=status, charged=False, transaction_id=CS, attempts=2))
    (cancel,) = h.of(CancelPayment, to=USER)
    assert cancel.transaction_id == CS and not h.of(CompletePayment)
    t = h.texts()
    assert "Couldn't verify" in t and "408-288-5128" in t and "weren't charged" in t
    assert h.store.get(SKEY)["state"] == "clinics_shown"


async def test_duplicate_result_is_ignored():
    h = Harness()
    call_id = await paid(h)
    r = VerifyCallResult(call_id=call_id, status="verified", charged=True, transaction_id=CS)
    await h.relay.on_result(VERIFIER, r)
    await h.relay.on_result(VERIFIER, r)
    assert len(h.of(CompletePayment)) == 1 and len(h.cards()) == 1


async def test_results_and_updates_from_other_senders_are_ignored():
    h = Harness()
    call_id = await paid(h)
    await h.relay.on_result("agent1qimpostor", VerifyCallResult(call_id=call_id, status="verified", charged=True))
    await h.relay.on_update("agent1qimpostor", VerifyCallUpdate(call_id=call_id, stage="calling", message="hi"))
    assert h.sent == []


async def test_result_after_user_started_over_still_delivered_but_session_untouched():
    h = Harness()
    call_id = await paid(h)
    h.store.set(SKEY, {"state": "awaiting_form"})  # user typed "start over" mid-call
    await h.relay.on_result(VERIFIER, VerifyCallResult(call_id=call_id, status="no_answer", charged=False, transaction_id=CS))
    assert h.of(CancelPayment) and h.store.get(SKEY) == {"state": "awaiting_form"}


async def test_updates_become_chat_lines_and_personal_info_notice():
    h = Harness()
    call_id = await paid(h)
    await h.relay.on_update(VERIFIER, VerifyCallUpdate(call_id=call_id, stage="calling", message="📞 Calling now (attempt 1 of 2)…"))
    await h.relay.on_update(VERIFIER, VerifyCallUpdate(call_id=call_id, stage="needs_personal_info", message="x"))
    t = h.texts()
    assert "Calling now" in t
    assert "date of birth/member ID" in t and "never shares" in t and "408-288-5128" in t
