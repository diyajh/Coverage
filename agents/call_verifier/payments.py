"""Stripe gateway for the Call Verifier (TEST MODE ONLY).

Authorize-now, capture-later: Checkout creates a PaymentIntent with capture_method=manual.
We capture only after a call that produced an answer; otherwise we cancel, which releases
the authorization, so the user is never charged.

call_id is the idempotency key for every Stripe write (checkout-/capture-/cancel-<call_id>),
so a retry or a duplicate message can never create a second charge.

Every operation: blocking SDK call in a thread, timeout, 1 retry with backoff on transient
errors, and a typed result. Nothing here raises to the caller (except the constructor,
which refuses a non-test key).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

import stripe

from common.config import env

log = logging.getLogger("coverage.payments")

TIMEOUT_S = 12.0
PRODUCT_NAME = "Coverage: verified clinic call"
# Stripe renamed ui_mode "embedded" -> "embedded_page". The metadata we hand to ASI:One keeps
# ui_mode="embedded", which is what the Fetch.ai Stripe example passes to the ASI:One payment UI.
STRIPE_UI_MODE = "embedded_page"
ASI_UI_MODE = "embedded"


@dataclass
class AuthCheck:
    ok: bool
    payment_intent_id: str = ""
    reason: str = ""


@dataclass
class OpResult:
    ok: bool
    status: str = ""
    error: str = ""


_TRANSIENT = (stripe.APIConnectionError, stripe.RateLimitError, stripe.APIError, asyncio.TimeoutError)


class StripeGateway:
    def __init__(
        self,
        secret_key: str,
        *,
        publishable_key: str = "",
        public_base_url: str = "",
        sdk: Any = stripe,
        timeout_s: float = TIMEOUT_S,
        backoff_s: float = 0.6,
        now: Callable[[], float] = time.time,
    ):
        if not (secret_key or "").startswith("sk_test_"):
            raise ValueError("StripeGateway refuses to run without a Stripe TEST key (sk_test_...)")
        self._key = secret_key
        self._pk = publishable_key or ""
        self._base = (public_base_url or "").rstrip("/")
        self._sdk = sdk
        self._timeout = timeout_s
        self._backoff = backoff_s
        self._now = now

    @classmethod
    def from_env(cls) -> "StripeGateway":
        return cls(
            env("STRIPE_SECRET_KEY"),
            publishable_key=env("STRIPE_PUBLISHABLE_KEY"),
            public_base_url=env("PUBLIC_BASE_URL"),
        )

    async def _call(self, op: str, call_id: str, fn: Callable[[], Any]) -> tuple[Any | None, str]:
        """Run fn in a thread with timeout + 1 retry on transient errors. -> (result, error)."""
        for attempt in (1, 2):
            try:
                return await asyncio.wait_for(asyncio.to_thread(fn), timeout=self._timeout), ""
            except _TRANSIENT as e:
                log.warning("stripe %s call_id=%s attempt=%d transient %s", op, call_id, attempt, type(e).__name__)
                if attempt == 1:
                    await asyncio.sleep(self._backoff)
                    continue
                return None, f"{op}: Stripe unavailable ({type(e).__name__})"
            except stripe.StripeError as e:
                log.warning("stripe %s call_id=%s failed %s", op, call_id, type(e).__name__)
                return None, f"{op}: {getattr(e, 'user_message', None) or type(e).__name__}"
            except Exception as e:  # noqa: BLE001: typed failure, never raise to the service
                log.error("stripe %s call_id=%s unexpected %s", op, call_id, type(e).__name__)
                return None, f"{op}: unexpected {type(e).__name__}"
        return None, f"{op}: failed"

    # ------------------------------------------------------------ operations

    async def create_checkout(self, call_id: str, amount_cents: int, description: str) -> dict[str, str]:
        """Embedded Checkout (manual capture). Returns the dict for RequestPayment.metadata['stripe'],
        or {"error": "..."} on failure."""
        return_url = f"{self._base or 'https://asi1.ai'}/paid?session_id={{CHECKOUT_SESSION_ID}}"

        def fn():
            return self._sdk.checkout.Session.create(
                api_key=self._key,
                idempotency_key=f"checkout-{call_id}",
                ui_mode=STRIPE_UI_MODE,
                mode="payment",
                allowed_payment_method_types=["card"],  # payment_method_types was removed (Stripe 2026-09-30)
                line_items=[
                    {
                        "price_data": {
                            "currency": "usd",
                            "unit_amount": int(amount_cents),
                            "product_data": {"name": PRODUCT_NAME, "description": description[:200] or PRODUCT_NAME},
                        },
                        "quantity": 1,
                    }
                ],
                payment_intent_data={"capture_method": "manual", "metadata": {"call_id": call_id}},
                metadata={"call_id": call_id, "service": "verified_call"},
                redirect_on_completion="if_required",
                return_url=return_url,
                # NO time-based params (e.g. expires_at): a retry with the same idempotency key must
                # send identical params or Stripe raises IdempotencyError. Stripe's default expiry
                # applies; abandoned/rejected checkouts are expired explicitly (expire_checkout).
            )

        session, err = await self._call("create_checkout", call_id, fn)
        if session is None:
            return {"error": err}
        log.info("stripe checkout created call_id=%s", call_id)
        return {
            "client_secret": str(_get(session, "client_secret") or ""),
            "id": str(_get(session, "id")),
            "checkout_session_id": str(_get(session, "id")),
            "publishable_key": self._pk,
            "currency": "usd",
            "amount_cents": str(int(amount_cents)),
            "ui_mode": ASI_UI_MODE,
        }

    async def verify_authorized(
        self, call_id: str, checkout_session_id: str, amount_cents: int | None = None
    ) -> AuthCheck:
        """Paid-and-held: session complete, PaymentIntent requires_capture, call_id and amount match."""
        if not checkout_session_id.startswith("cs_"):
            return AuthCheck(False, reason="not a Stripe Checkout Session id")

        def fn():
            return self._sdk.checkout.Session.retrieve(
                checkout_session_id, api_key=self._key, expand=["payment_intent"]
            )

        session, err = await self._call("verify", call_id, fn)
        if session is None:
            return AuthCheck(False, reason=err)
        meta = _get(session, "metadata") or {}
        if _get(meta, "call_id") != call_id:
            return AuthCheck(False, reason="checkout belongs to a different call")
        if amount_cents is not None and int(_get(session, "amount_total") or -1) != int(amount_cents):
            return AuthCheck(False, reason="amount mismatch")
        if _get(session, "status") != "complete":
            return AuthCheck(False, reason="checkout not completed yet")
        pi = _get(session, "payment_intent")
        pi_id = pi if isinstance(pi, str) else _get(pi, "id")
        pi_status = None if isinstance(pi, str) else _get(pi, "status")
        if not pi_id:
            return AuthCheck(False, reason="no payment intent")
        if pi_status not in ("requires_capture", "succeeded"):
            return AuthCheck(False, payment_intent_id=pi_id, reason=f"payment not authorized ({pi_status})")
        return AuthCheck(True, payment_intent_id=pi_id)

    async def capture(self, call_id: str, payment_intent_id: str) -> OpResult:
        def fn():
            return self._sdk.PaymentIntent.capture(
                payment_intent_id, api_key=self._key, idempotency_key=f"capture-{call_id}"
            )

        pi, err = await self._call("capture", call_id, fn)
        if pi is None:
            return OpResult(False, error=err)
        return OpResult(_get(pi, "status") == "succeeded", status=str(_get(pi, "status")))

    async def cancel(self, call_id: str, payment_intent_id: str) -> OpResult:
        """Release the authorization. Already-canceled counts as success."""

        def fn():
            return self._sdk.PaymentIntent.cancel(
                payment_intent_id, api_key=self._key, idempotency_key=f"cancel-{call_id}"
            )

        pi, err = await self._call("cancel", call_id, fn)
        if pi is None:
            return OpResult(False, error=err)
        return OpResult(_get(pi, "status") == "canceled", status=str(_get(pi, "status")))

    async def expire_checkout(self, call_id: str, checkout_session_id: str) -> OpResult:
        """Stop an unpaid checkout from being paid later (user abandoned / payment rejected)."""

        def fn():
            return self._sdk.checkout.Session.expire(checkout_session_id, api_key=self._key)

        s, err = await self._call("expire_checkout", call_id, fn)
        if s is None:
            return OpResult(False, error=err)
        return OpResult(_get(s, "status") == "expired", status=str(_get(s, "status")))


def _get(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    try:
        return obj[key]
    except (KeyError, TypeError, IndexError):
        return getattr(obj, key, None)
