"""Exactly-once payment + call lifecycle (VerifierService) and the Stripe/Twilio wrappers.

All fakes: no test touches Stripe or Twilio.
"""

from __future__ import annotations

import asyncio
import types

import pytest
import stripe

from agents.call_verifier.payments import AuthCheck, OpResult, StripeGateway
from agents.call_verifier.service import Buyer, CallEvent, VerifierService
from agents.call_verifier.telephony import DialResult, NotAllowlisted, TwilioDialer, normalize_number
from common.models import Provider, VerifyCallResult, VerifyCallUpdate, VerifyQuoteRequest

CLINIC = "+14085550100"
CS = "cs_test_abc"
PI = "pi_test_abc"


# ---------------------------------------------------------------- fakes


class FakeStore:
    def __init__(self):
        self.data: dict = {}
        self.writes: list[tuple[str, str]] = []  # (key, state) in write order

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value
        if isinstance(value, dict) and "state" in value:
            self.writes.append((key, value["state"]))


class FakePayments:
    def __init__(self, *, authorized=True, capture_ok=True, checkout_ok=True):
        self.authorized, self.capture_ok, self.checkout_ok = authorized, capture_ok, checkout_ok
        self.checkouts, self.verifies, self.captures, self.cancels, self.expires = [], [], [], [], []
        self.store_at_checkout = None

    async def create_checkout(self, call_id, amount_cents, description):
        self.checkouts.append(call_id)
        if self.store_hook:
            self.store_at_checkout = self.store_hook()
        if not self.checkout_ok:
            return {"error": "create_checkout: Stripe unavailable"}
        return {"client_secret": "secret", "id": CS, "checkout_session_id": CS, "publishable_key": "",
                "currency": "usd", "amount_cents": str(amount_cents), "ui_mode": "embedded"}

    store_hook = None

    async def verify_authorized(self, call_id, checkout_session_id, amount_cents=None):
        self.verifies.append(call_id)
        await asyncio.sleep(0)  # yield, so a concurrent duplicate commit can interleave
        return AuthCheck(True, PI) if self.authorized else AuthCheck(False, reason="checkout not completed yet")

    async def capture(self, call_id, payment_intent_id):
        self.captures.append((call_id, payment_intent_id))
        return OpResult(self.capture_ok, "succeeded" if self.capture_ok else "", "" if self.capture_ok else "boom")

    async def cancel(self, call_id, payment_intent_id):
        self.cancels.append((call_id, payment_intent_id))
        return OpResult(True, "canceled")

    async def expire_checkout(self, call_id, checkout_session_id):
        self.expires.append(call_id)
        return OpResult(True, "expired")


class FakeDialer:
    def __init__(self, fail=False):
        self.dials: list[tuple[str, str, int]] = []
        self.recordings: list[str] = []
        self.fail = fail

    async def dial(self, call_id, to, attempt):
        if normalize_number(to) != CLINIC:
            raise NotAllowlisted("not the demo line")
        self.dials.append((call_id, to, attempt))
        if self.fail:
            return DialResult(False, error="dial: Twilio unavailable")
        return DialResult(True, call_sid=f"CA{attempt}")

    async def start_recording(self, call_id, call_sid):
        self.recordings.append(call_sid)
        return types.SimpleNamespace(ok=True)


class Recorder:
    def __init__(self):
        self.events: list = []

    async def __call__(self, buyer, event):
        self.events.append((buyer, event))

    def results(self) -> list[VerifyCallResult]:
        return [e for _, e in self.events if isinstance(e, VerifyCallResult)]

    def stages(self) -> list[str]:
        return [e.stage for _, e in self.events if isinstance(e, VerifyCallUpdate)]


def make(payments=None, dialer=None, now=None):
    store, pay, dial, rec = FakeStore(), payments or FakePayments(), dialer or FakeDialer(), Recorder()
    writes = []
    svc = VerifierService(
        store, pay, dial, rec, clinic_number=CLINIC, max_attempts=2,
        record_verification=lambda plan, npi, ok: writes.append((plan, npi, ok)) or "t",
        **({"now": now} if now else {}),
    )
    svc._writes = writes
    return svc, store, pay, dial, rec


REQ = VerifyQuoteRequest(
    call_id="call-1",
    provider=Provider(npi="1609901222", name="BAY AREA URGENT CARE, INC.", address="696 E Santa Clara St", phone="408-555-0199"),
    plan_id="demo-university-ppo",
    plan_name="University Student PPO (demo)",
)
BUYER = Buyer("concierge", "agent1qconcierge")


async def paid_call(svc):
    q = await svc.quote(REQ, BUYER)
    assert q.ok
    await svc.on_commit("call-1", CS)
    return q


async def walk(svc, *answers, call_sid="CA1"):
    """Drive the script: start, then each (step, speech)."""
    xml = await svc.on_call_event("call-1", CallEvent("twiml", "start", call_sid=call_sid))
    out = [xml]
    for step, speech in answers:
        out.append(await svc.on_call_event("call-1", CallEvent("twiml", step, speech=speech, call_sid=call_sid)))
    await svc.drain()
    return out


# ---------------------------------------------------------------- quote


async def test_quote_stores_record_before_returning():
    svc, store, pay, *_ = make()
    pay.store_hook = lambda: dict(store.get("vcall:call-1") or {})
    q = await svc.quote(REQ, BUYER)
    assert pay.store_at_checkout and pay.store_at_checkout["state"] == "quoting"  # written before Stripe
    assert q.ok and q.amount == "1.99" and q.currency == "USD" and q.payment_method == "stripe"
    assert q.stripe["checkout_session_id"] == CS
    assert store.get("vcall:call-1")["state"] == "quoted"
    assert svc.call_for_transaction(CS) == "call-1"


async def test_quote_is_idempotent_per_call_id():
    svc, store, pay, *_ = make()
    a = await svc.quote(REQ, BUYER)
    b = await svc.quote(REQ, BUYER)
    assert pay.checkouts == ["call-1"] and a.stripe == b.stripe


async def test_quote_failure_is_typed_and_places_nothing():
    svc, store, pay, dial, rec = make(FakePayments(checkout_ok=False))
    q = await svc.quote(REQ, BUYER)
    assert not q.ok and "no call was placed" in q.error
    assert store.get("vcall:call-1")["state"] == "quote_failed" and not dial.dials


# ---------------------------------------------------------------- exactly once


async def test_duplicate_commit_dials_once_and_captures_once():
    svc, store, pay, dial, rec = make()
    await svc.quote(REQ, BUYER)
    await asyncio.gather(svc.on_commit("call-1", CS), svc.on_commit("call-1", CS))
    await svc.on_commit("call-1", CS)  # and a late third one
    assert len(dial.dials) == 1 and len(pay.verifies) == 1
    await walk(svc, ("consent", "yes"), ("plan", "yes we do"), ("walkins", "until 8 pm"))
    await svc.on_commit("call-1", CS)
    assert len(dial.dials) == 1 and pay.captures == [("call-1", PI)]
    assert len(rec.results()) == 1


async def test_verified_is_captured_and_charged():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    await walk(svc, ("consent", "yes"), ("plan", "Yes, we accept that plan."), ("walkins", "Walk-ins until 8 p.m."))
    (res,) = rec.results()
    assert res.status == "verified" and res.charged and res.accepts_plan is True
    assert res.walk_ins_until == "Walk-ins until 8:00 PM" and res.transaction_id == CS and res.verified_at
    assert store.get("vcall:call-1")["state"] == "captured" and not pay.cancels
    assert svc._writes == [("demo-university-ppo", "1609901222", True)]
    assert rec.stages()[:2] == ["calling", "in_progress"]


async def test_not_accepted_is_captured():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    await walk(svc, ("consent", "sure"), ("plan", "No, we don't take that one."))
    (res,) = rec.results()
    assert res.status == "not_accepted" and res.charged and res.accepts_plan is False
    assert pay.captures and not pay.cancels
    assert svc._writes == [("demo-university-ppo", "1609901222", False)]


async def test_no_answer_twice_redials_then_cancels():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    await svc.on_call_event("call-1", CallEvent("status", status="no-answer", call_sid="CA1"))
    await svc.drain()
    assert [d[2] for d in dial.dials] == [1, 2] and "retrying" in rec.stages()
    await svc.on_call_event("call-1", CallEvent("status", status="no-answer", call_sid="CA2"))
    await svc.drain()
    assert len(dial.dials) == 2
    (res,) = rec.results()
    assert res.status == "no_answer" and not res.charged and res.attempts == 2
    assert pay.cancels == [("call-1", PI)] and not pay.captures
    assert store.get("vcall:call-1")["state"] == "cancelled"


async def test_duplicate_status_callback_does_not_double_redial():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    ev = CallEvent("status", status="no-answer", call_sid="CA1")
    await svc.on_call_event("call-1", ev)
    await svc.on_call_event("call-1", ev)
    await svc.drain()
    assert [d[2] for d in dial.dials] == [1, 2]


async def test_no_consent_cancels():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    out = await walk(svc, ("consent", ""), ("consent", "uh what"))
    assert "Goodbye" in out[-1] and "<Hangup" in out[-1]
    (res,) = rec.results()
    assert res.status == "no_consent" and not res.charged and pay.cancels and not pay.captures


async def test_no_to_recording_continues_without_recording():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    out = await walk(svc, ("consent", "no"), ("plan", "yes"), ("walkins", "until seven"))
    assert "will not be recorded" in out[1] and dial.recordings == []
    assert rec.results()[0].status == "verified"


async def test_recording_starts_only_after_spoken_yes():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    await svc.on_call_event("call-1", CallEvent("twiml", "start", call_sid="CA1"))
    await svc.drain()
    assert dial.recordings == []
    await svc.on_call_event("call-1", CallEvent("twiml", "consent", speech="yes that's fine", call_sid="CA1"))
    await svc.drain()
    assert dial.recordings == ["CA1"]


async def test_hangup_mid_call_cancels():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    await walk(svc, ("consent", "yes"))
    await svc.on_call_event("call-1", CallEvent("status", status="completed", call_sid="CA1"))
    await svc.drain()
    (res,) = rec.results()
    assert res.status == "failed" and not res.charged and pay.cancels


async def test_status_after_answer_does_not_override_outcome():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    await walk(svc, ("consent", "yes"), ("plan", "yes"), ("walkins", "until 9"))
    await svc.on_call_event("call-1", CallEvent("status", status="completed", call_sid="CA1"))
    await svc.drain()
    assert [r.status for r in rec.results()] == ["verified"]


async def test_personal_info_request_is_deferred_and_notified():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    out = await walk(
        svc, ("consent", "yes"), ("plan", "Sure, what's the patient's date of birth?"), ("plan", "yes"),
        ("walkins", "until 8"),
    )
    assert "provide personal details directly" in out[2]
    assert "needs_personal_info" in rec.stages()
    assert rec.results()[0].status == "verified"
    # the AI never speaks personal details or even repeats the question about them
    spoken = " ".join(out).lower()
    assert "birth" not in spoken and "member id" not in spoken and "408-555-0199" not in spoken


async def test_stripe_verify_failure_rejects_without_dialing():
    svc, store, pay, dial, rec = make(FakePayments(authorized=False))
    await paid_call(svc)
    assert dial.dials == [] and "payment_rejected" in rec.stages()
    (res,) = rec.results()
    assert res.status == "payment_failed" and not res.charged
    assert store.get("vcall:call-1")["state"] == "payment_rejected" and pay.expires == ["call-1"]


async def test_commit_with_wrong_transaction_is_rejected():
    svc, store, pay, dial, rec = make()
    await svc.quote(REQ, BUYER)
    await svc.on_commit("call-1", "cs_test_someone_else")
    assert dial.dials == [] and rec.results()[0].status == "payment_failed"


async def test_capture_failure_releases_hold_and_reports_not_charged():
    svc, store, pay, dial, rec = make(FakePayments(capture_ok=False))
    await paid_call(svc)
    await walk(svc, ("consent", "yes"), ("plan", "yes"), ("walkins", "until 8 pm"))
    (res,) = rec.results()
    assert res.status == "verified" and not res.charged and pay.cancels


async def test_dial_api_failure_retries_then_cancels():
    svc, store, pay, dial, rec = make(dialer=FakeDialer(fail=True))
    await paid_call(svc)
    await svc.drain()
    assert len(dial.dials) == 2
    (res,) = rec.results()
    assert res.status == "failed" and not res.charged and pay.cancels


async def test_abandon_expires_checkout_and_blocks_commit():
    svc, store, pay, dial, rec = make()
    await svc.quote(REQ, BUYER)
    await svc.on_abandon("call-1", "user rejected")
    await svc.on_commit("call-1", CS)
    assert pay.expires == ["call-1"] and dial.dials == []


# ---------------------------------------------------------------- reconcile


async def test_reconcile_captures_answered_and_cancels_stale_dialing():
    clock = [1_000_000.0]
    svc, store, pay, dial, rec = make(now=lambda: clock[0])
    base = {"buyer": {"kind": "concierge", "address": "a"}, "provider": REQ.provider.dict(), "plan_id": "p",
            "plan_name": "P", "payment_intent_id": PI, "transaction_id": CS, "attempts": 1, "notified": False}
    store.set("vcall:ans", {**base, "call_id": "ans", "state": "answered", "outcome": "verified", "updated_at": clock[0]})
    store.set("vcall:stale", {**base, "call_id": "stale", "state": "dialing", "updated_at": clock[0] - 3600})
    store.set("vcall:fresh", {**base, "call_id": "fresh", "state": "dialing", "updated_at": clock[0] - 10})
    store.set("vcall:index", ["ans", "stale", "fresh"])
    await svc.reconcile()
    assert pay.captures == [("ans", PI)]
    assert pay.cancels == [("stale", PI)]
    assert store.get("vcall:ans")["state"] == "captured"
    assert store.get("vcall:stale")["state"] == "cancelled"
    assert store.get("vcall:fresh")["state"] == "dialing"  # still within its window
    st = {r.call_id: (r.status, r.charged) for r in rec.results()}
    assert st == {"ans": ("verified", True), "stale": ("failed", False)}
    await svc.reconcile()  # idempotent
    assert len(pay.captures) == 1 and len(rec.results()) == 2


async def test_state_is_persisted_before_side_effects():
    svc, store, pay, dial, rec = make()
    await paid_call(svc)
    states = [s for k, s in store.writes if k == "vcall:call-1"]
    for a, b in [("quoting", "quoted"), ("quoted", "committed"), ("committed", "dialing")]:
        assert states.index(a) < states.index(b)


# ---------------------------------------------------------------- telephony allowlist


class _FakeCalls:
    def __init__(self):
        self.created = []

    def create(self, **kw):
        self.created.append(kw)
        return types.SimpleNamespace(sid="CA123")


def _dialer(**kw):
    client = types.SimpleNamespace(calls=_FakeCalls())
    d = TwilioDialer("AC1", "tok", "+14155550000", "(408) 555-0100", "https://demo.trycloudflare.com", client=client, **kw)
    return d, client


async def test_allowlist_rejects_any_other_number():
    d, client = _dialer()
    for other in ["+14085550199", "408-555-0199", "911", "", "+1408555010"]:
        with pytest.raises(NotAllowlisted):
            await d.dial("call-1", other, 1)
    assert client.calls.created == []


async def test_allowlist_accepts_demo_line_in_any_format_and_builds_urls():
    d, client = _dialer()
    r = await d.dial("call-1", "408.555.0100", 1)
    assert r.ok and r.call_sid == "CA123"
    kw = client.calls.created[0]
    assert kw["to"] == CLINIC and kw["url"] == "https://demo.trycloudflare.com/twiml/call-1/start"
    assert kw["status_callback"] == "https://demo.trycloudflare.com/status/call-1"
    assert kw["timeout"] == 20


def test_dialer_refuses_bad_config():
    with pytest.raises(ValueError):
        TwilioDialer("AC", "t", "+14155550000", "", "https://x.example")
    with pytest.raises(ValueError):
        TwilioDialer("AC", "t", "+14155550000", "+14085550100", "http://insecure.example")


# ---------------------------------------------------------------- Stripe gateway


class _Flaky:
    """A fake stripe SDK whose PaymentIntent.capture fails once (connection) then succeeds."""

    def __init__(self, fail_times=1):
        self.capture_calls: list[dict] = []
        self.fail_times = fail_times
        outer = self

        class PaymentIntent:
            @staticmethod
            def capture(pi, **kw):
                outer.capture_calls.append(kw)
                if len(outer.capture_calls) <= outer.fail_times:
                    raise stripe.APIConnectionError("network")
                return {"id": pi, "status": "succeeded"}

            @staticmethod
            def cancel(pi, **kw):
                return {"id": pi, "status": "canceled"}

        class Session:
            created: list = []

            @staticmethod
            def create(**kw):
                Session.created.append(kw)
                return {"id": "cs_test_1", "client_secret": "cs_secret"}

            @staticmethod
            def retrieve(cs, **kw):
                return {"id": cs, "status": "complete", "amount_total": 199, "metadata": {"call_id": "call-1"},
                        "payment_intent": {"id": "pi_1", "status": "requires_capture"}}

            @staticmethod
            def expire(cs, **kw):
                return {"id": cs, "status": "expired"}

        self.PaymentIntent = PaymentIntent
        self.checkout = types.SimpleNamespace(Session=Session)


def _gw(sdk):
    return StripeGateway("sk_test_x", publishable_key="", sdk=sdk, backoff_s=0, public_base_url="https://b.example")


def test_gateway_refuses_live_or_missing_keys():
    for key in ["sk_live_abc", "", "rk_test_abc", "pk_test_abc"]:
        with pytest.raises(ValueError):
            StripeGateway(key)


async def test_capture_retries_once_with_same_idempotency_key():
    sdk = _Flaky(fail_times=1)
    r = await _gw(sdk).capture("call-1", "pi_1")
    assert r.ok and r.status == "succeeded"
    keys = [c["idempotency_key"] for c in sdk.capture_calls]
    assert keys == ["capture-call-1", "capture-call-1"]


async def test_capture_gives_typed_failure_after_retry():
    sdk = _Flaky(fail_times=5)
    r = await _gw(sdk).capture("call-1", "pi_1")
    assert not r.ok and "unavailable" in r.error and len(sdk.capture_calls) == 2


async def test_checkout_is_manual_capture_and_idempotent_and_test_only():
    sdk = _Flaky()
    meta = await _gw(sdk).create_checkout("call-1", 199, "Verify")
    kw = sdk.checkout.Session.created[-1]
    assert kw["payment_intent_data"]["capture_method"] == "manual"
    assert kw["idempotency_key"] == "checkout-call-1" and kw["ui_mode"] == "embedded_page"
    assert meta["ui_mode"] == "embedded"  # what ASI:One's payment UI expects (Fetch.ai example)
    assert kw["metadata"]["call_id"] == "call-1" and kw["line_items"][0]["price_data"]["unit_amount"] == 199
    assert kw["return_url"].startswith("https://b.example/paid")
    assert kw["allowed_payment_method_types"] == ["card"] and "payment_method_types" not in kw
    assert meta["checkout_session_id"] == "cs_test_1" and meta["publishable_key"] == ""  # missing pk -> empty
    assert all(isinstance(v, str) for v in meta.values())


async def test_verify_authorized_checks_call_id_amount_and_hold():
    gw = _gw(_Flaky())
    ok = await gw.verify_authorized("call-1", "cs_test_1", 199)
    assert ok.ok and ok.payment_intent_id == "pi_1"
    assert not (await gw.verify_authorized("call-2", "cs_test_1", 199)).ok
    assert not (await gw.verify_authorized("call-1", "cs_test_1", 500)).ok
    assert not (await gw.verify_authorized("call-1", "not-a-session", 199)).ok


async def test_checkout_retry_sends_identical_params_for_idempotency():
    # Stripe rejects a reused idempotency key with different params (found in the live smoke test)
    clock = [1000.0]
    sdk = _Flaky()
    gw = StripeGateway("sk_test_x", sdk=sdk, backoff_s=0, public_base_url="https://b.example", now=lambda: clock[0])
    await gw.create_checkout("call-1", 199, "Verify")
    clock[0] += 120
    await gw.create_checkout("call-1", 199, "Verify")
    a, b = sdk.checkout.Session.created[-2:]
    assert a == b and "expires_at" not in a
