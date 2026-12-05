"""Twilio dialer for the Call Verifier.

SAFETY: the allowlist makes it impossible to dial anything except DEMO_CLINIC_NUMBER (a
team member's phone standing in for the clinic). Real clinic numbers are never dialled.
Recording is started only by the service after spoken consent.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from common.config import env

log = logging.getLogger("coverage.telephony")

RING_TIMEOUT_S = 20  # seconds Twilio lets the phone ring before "no-answer"
API_TIMEOUT_S = 10.0


class NotAllowlisted(ValueError):
    """Raised when anything tries to dial a number other than the demo clinic line."""


@dataclass
class DialResult:
    ok: bool
    call_sid: str = ""
    error: str = ""


@dataclass
class OpResult:
    ok: bool
    error: str = ""


class Dialer(Protocol):
    async def dial(self, call_id: str, to: str, attempt: int) -> DialResult: ...
    async def start_recording(self, call_id: str, call_sid: str) -> OpResult: ...


def normalize_number(raw: str) -> str:
    """'(408) 555-0100' / '408-555-0100' / '+14085550100' -> '+14085550100'. '' if unusable."""
    raw = (raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ""


class TwilioDialer:
    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        from_number: str,
        clinic_number: str,
        public_base_url: str,
        *,
        client: Any | None = None,
        api_timeout_s: float = API_TIMEOUT_S,
        backoff_s: float = 0.6,
    ):
        self._allowed = normalize_number(clinic_number)
        if not self._allowed:
            raise ValueError("DEMO_CLINIC_NUMBER is missing or invalid; refusing to create a dialer")
        self._from = normalize_number(from_number)
        if not self._from:
            raise ValueError("TWILIO_FROM_NUMBER is missing or invalid")
        base = (public_base_url or "").rstrip("/")
        if not base.startswith("https://"):
            raise ValueError("PUBLIC_BASE_URL must be an https URL reachable by Twilio")
        self._base = base
        if client is None:
            from twilio.http.http_client import TwilioHttpClient
            from twilio.rest import Client

            client = Client(account_sid, auth_token, http_client=TwilioHttpClient(timeout=api_timeout_s))
        self._client = client
        self._timeout = api_timeout_s + 2
        self._backoff = backoff_s

    @classmethod
    def from_env(cls) -> "TwilioDialer":
        return cls(
            env("TWILIO_ACCOUNT_SID"),
            env("TWILIO_AUTH_TOKEN"),
            env("TWILIO_FROM_NUMBER"),
            env("DEMO_CLINIC_NUMBER"),
            env("PUBLIC_BASE_URL"),
        )

    def check_allowed(self, to: str) -> str:
        n = normalize_number(to)
        if not n or n != self._allowed:
            # never log the number itself
            raise NotAllowlisted("refusing to dial a number that is not the demo clinic line")
        return n

    async def _run(self, op: str, call_id: str, fn: Callable[[], Any]) -> tuple[Any | None, str]:
        from twilio.base.exceptions import TwilioRestException

        for attempt in (1, 2):
            try:
                return await asyncio.wait_for(asyncio.to_thread(fn), timeout=self._timeout), ""
            except TwilioRestException as e:
                transient = (e.status or 0) >= 500 or e.status == 429
                log.warning("twilio %s call_id=%s attempt=%d status=%s", op, call_id, attempt, e.status)
                if transient and attempt == 1:
                    await asyncio.sleep(self._backoff)
                    continue
                return None, f"{op}: Twilio error {e.status}"
            except Exception as e:  # noqa: BLE001: connection errors, timeouts -> typed failure
                log.warning("twilio %s call_id=%s attempt=%d %s", op, call_id, attempt, type(e).__name__)
                if attempt == 1:
                    await asyncio.sleep(self._backoff)
                    continue
                return None, f"{op}: Twilio unavailable ({type(e).__name__})"
        return None, f"{op}: failed"

    async def dial(self, call_id: str, to: str, attempt: int) -> DialResult:
        to_n = self.check_allowed(to)  # raises NotAllowlisted: never caught here on purpose

        def fn():
            return self._client.calls.create(
                to=to_n,
                from_=self._from,
                url=f"{self._base}/twiml/{call_id}/start",
                method="POST",
                status_callback=f"{self._base}/status/{call_id}",
                status_callback_method="POST",
                status_callback_event=["completed"],
                timeout=RING_TIMEOUT_S,
            )

        call, err = await self._run("dial", call_id, fn)
        if call is None:
            return DialResult(False, error=err)
        log.info("twilio dial call_id=%s attempt=%d placed", call_id, attempt)
        return DialResult(True, call_sid=str(getattr(call, "sid", "")))

    async def start_recording(self, call_id: str, call_sid: str) -> OpResult:
        """Only called after the other party said yes to recording."""
        if not call_sid:
            return OpResult(False, "no call sid")

        def fn():
            return self._client.calls(call_sid).recordings.create()

        rec, err = await self._run("start_recording", call_id, fn)
        return OpResult(rec is not None, err)
