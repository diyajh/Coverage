"""Twilio webhook server: signature validation, full script walk, status-callback redial.

Uses aiohttp.test_utils directly (pytest-aiohttp isn't installed). No real Twilio traffic:
requests are signed locally with RequestValidator, exactly as Twilio signs them.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest
from aiohttp.test_utils import TestClient, TestServer
from twilio.request_validator import RequestValidator

from agents.call_verifier.webhook import build_app
from tests.test_payments import BUYER, CS, REQ, make

TOKEN = "test_auth_token"
BASE = "https://demo.trycloudflare.com"


def sign(path: str, form: dict[str, str]) -> str:
    return RequestValidator(TOKEN).compute_signature(BASE + path, form)


async def _client(svc) -> TestClient:
    client = TestClient(TestServer(build_app(svc, auth_token=TOKEN, public_base_url=BASE)))
    await client.start_server()
    return client


async def post(client: TestClient, path: str, form: dict[str, str], *, valid: bool = True):
    sig = sign(path, form) if valid else "bogus"
    return await client.post(path, data=form, headers={"X-Twilio-Signature": sig})


async def _paid():
    svc, store, pay, dial, rec = make()
    await svc.quote(REQ, BUYER)
    await svc.on_commit("call-1", CS)
    return svc, store, pay, dial, rec


async def test_valid_signature_walks_full_script():
    svc, store, pay, dial, rec = await _paid()
    client = await _client(svc)
    try:
        steps = [
            ("start", {}),
            ("consent", {"SpeechResult": "Yes, that's fine."}),
            ("plan", {"SpeechResult": "Yes, we accept that plan."}),
            ("walkins", {"SpeechResult": "Walk-ins until 8 p.m."}),
        ]
        bodies = []
        for step, extra in steps:
            form = {"CallSid": "CA1", "AccountSid": "AC1", **extra}
            r = await post(client, f"/twiml/call-1/{step}", form)
            assert r.status == 200 and r.content_type == "text/xml"
            bodies.append(await r.text())
        await svc.drain()
        actions = [ET.fromstring(b).find("Gather").get("action") for b in bodies[:3]]
        assert actions == ["consent", "plan", "walkins"]
        assert ET.fromstring(bodies[-1]).find("Hangup") is not None
        (res,) = rec.results()
        assert res.status == "verified" and res.charged and res.walk_ins_until == "Walk-ins until 8:00 PM"
        assert dial.recordings == ["CA1"]
    finally:
        await client.close()


@pytest.mark.parametrize("path", ["/twiml/call-1/start", "/status/call-1"])
async def test_invalid_signature_is_403_and_changes_nothing(path):
    svc, store, pay, dial, rec = await _paid()
    client = await _client(svc)
    try:
        before = dict(store.get("vcall:call-1"))
        r = await post(client, path, {"CallSid": "CA1", "CallStatus": "no-answer"}, valid=False)
        assert r.status == 403
        r = await client.post(path, data={"CallSid": "CA1"})  # no signature header at all
        assert r.status == 403
        await svc.drain()
        assert store.get("vcall:call-1")["state"] == before["state"] and len(dial.dials) == 1
    finally:
        await client.close()


async def test_signature_over_wrong_url_is_rejected():
    svc, *_ = await _paid()
    client = await _client(svc)
    try:
        form = {"CallSid": "CA1"}
        sig = RequestValidator(TOKEN).compute_signature("https://attacker.example/twiml/call-1/start", form)
        r = await client.post("/twiml/call-1/start", data=form, headers={"X-Twilio-Signature": sig})
        assert r.status == 403
    finally:
        await client.close()


async def test_status_no_answer_triggers_redial_then_cancel():
    svc, store, pay, dial, rec = await _paid()
    client = await _client(svc)
    try:
        r = await post(client, "/status/call-1", {"CallSid": "CA1", "CallStatus": "no-answer"})
        assert r.status == 204
        await svc.drain()
        assert [d[2] for d in dial.dials] == [1, 2]
        r = await post(client, "/status/call-1", {"CallSid": "CA2", "CallStatus": "no-answer"})
        await svc.drain()
        (res,) = rec.results()
        assert res.status == "no_answer" and not res.charged and pay.cancels
    finally:
        await client.close()


async def test_unknown_step_and_bad_call_id_are_404():
    svc, *_ = await _paid()
    client = await _client(svc)
    try:
        assert (await post(client, "/twiml/call-1/evil", {})).status == 404
        assert (await client.post("/twiml/bad%20id!/start", data={})).status == 404
    finally:
        await client.close()


async def test_unknown_call_hangs_up():
    svc, *_ = await _paid()
    client = await _client(svc)
    try:
        r = await post(client, "/twiml/nope/start", {"CallSid": "CA9"})
        assert r.status == 200 and ET.fromstring(await r.text()).find("Hangup") is not None
    finally:
        await client.close()


async def test_healthz_and_paid_page():
    svc, *_ = await _paid()
    client = await _client(svc)
    try:
        assert await (await client.get("/healthz")).text() == "ok"
        r = await client.get("/paid?session_id=cs_test_x")
        assert r.status == 200 and "Return to ASI:One" in await r.text()
    finally:
        await client.close()


def test_build_app_requires_token_and_base_url():
    svc, *_ = make()
    with pytest.raises(ValueError):
        build_app(svc, auth_token="", public_base_url=BASE)
    with pytest.raises(ValueError):
        build_app(svc, auth_token=TOKEN, public_base_url="")
