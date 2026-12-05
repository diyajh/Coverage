"""Twilio webhook server for the Call Verifier (aiohttp, runs inside the agent process).

Routes:
  POST /twiml/{call_id}/{step}   step in start|consent|plan|walkins  -> TwiML
  POST /status/{call_id}         Twilio status callback (no-answer, busy, completed, ...)
  GET  /healthz                  liveness
  GET  /paid                     tiny "return to ASI:One" page for Stripe Checkout's return_url

Every Twilio POST must carry a valid X-Twilio-Signature (computed over PUBLIC_BASE_URL + path),
otherwise 403. Speech text is never logged.
"""

from __future__ import annotations

import logging
import re

from aiohttp import web
from twilio.request_validator import RequestValidator

from agents.call_verifier import call_script as script
from agents.call_verifier.service import CallEvent, VerifierService

log = logging.getLogger("coverage.webhook")

STEPS = {"start", "consent", "plan", "walkins"}
_CALL_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
XML = "text/xml"

PAID_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Coverage</title></head>
<body style="font-family:system-ui;max-width:32rem;margin:4rem auto;text-align:center">
<h1>Payment received</h1><p>Return to ASI:One. Coverage is placing your call now.
You're only charged if the clinic answers.</p></body></html>"""


def build_app(service: VerifierService, *, auth_token: str, public_base_url: str) -> web.Application:
    if not auth_token:
        raise ValueError("TWILIO_AUTH_TOKEN is required: webhook signature validation is mandatory")
    base = (public_base_url or "").rstrip("/")
    if not base:
        raise ValueError("PUBLIC_BASE_URL is required to validate Twilio signatures")
    validator = RequestValidator(auth_token)

    async def _validated_form(request: web.Request) -> dict[str, str]:
        form = {k: str(v) for k, v in (await request.post()).items()}
        url = base + request.path_qs
        sig = request.headers.get("X-Twilio-Signature", "")
        if not sig or not validator.validate(url, form, sig):
            log.warning("rejected webhook with invalid signature path=%s", request.path)
            raise web.HTTPForbidden(text="invalid signature")
        return form

    def _call_id(request: web.Request) -> str:
        cid = request.match_info["call_id"]
        if not _CALL_ID.match(cid):
            raise web.HTTPNotFound()
        return cid

    async def twiml(request: web.Request) -> web.Response:
        cid = _call_id(request)
        step = request.match_info["step"]
        if step not in STEPS:
            raise web.HTTPNotFound()
        form = await _validated_form(request)
        event = CallEvent(
            kind="twiml",
            step=step,
            speech=form.get("SpeechResult", ""),
            digits=form.get("Digits", ""),
            call_sid=form.get("CallSid", ""),
        )
        try:
            xml = await service.on_call_event(cid, event)
        except Exception as e:  # noqa: BLE001: never leave the caller in silence
            log.error("twiml step failed call_id=%s step=%s %s", cid, step, type(e).__name__)
            xml = script.twiml_goodbye()
        return web.Response(text=xml or script.twiml_hangup(), content_type=XML)

    async def status(request: web.Request) -> web.Response:
        cid = _call_id(request)
        form = await _validated_form(request)
        event = CallEvent(kind="status", status=form.get("CallStatus", ""), call_sid=form.get("CallSid", ""))
        log.info("status call_id=%s status=%s", cid, event.status)
        try:
            await service.on_call_event(cid, event)
        except Exception as e:  # noqa: BLE001
            log.error("status handling failed call_id=%s %s", cid, type(e).__name__)
        return web.Response(status=204)

    async def healthz(_request: web.Request) -> web.Response:
        return web.Response(text="ok")

    async def paid(_request: web.Request) -> web.Response:
        return web.Response(text=PAID_PAGE, content_type="text/html")

    app = web.Application(client_max_size=64 * 1024)
    app.add_routes(
        [
            web.post("/twiml/{call_id}/{step}", twiml),
            web.post("/status/{call_id}", status),
            web.get("/healthz", healthz),
            web.get("/paid", paid),
        ]
    )
    return app


async def start_server(app: web.Application, port: int, host: str = "127.0.0.1") -> web.AppRunner:
    """Start the webhook server in the running event loop (call from the agent's startup event)."""
    runner = web.AppRunner(app, access_log=None)  # access logs would include call ids only, but keep quiet
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("call webhook listening on %s:%d", host, port)
    return runner
