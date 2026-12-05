"""Call Verifier: phones a clinic (Twilio <Gather>) and asks whether it accepts a plan and takes walk-ins.

Payment Protocol merchant (Stripe TEST mode, authorize now / capture only if the call gets an
answer). Two kinds of buyers:
  * the Coverage Concierge (internal messages; it relays the payment protocol to the ASI:One user)
  * anyone hiring this agent directly (chat + payment protocol with this agent)

All lifecycle logic lives in service.py (VerifierService); this file is only uAgent wiring.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, so `common` imports work

import json  # noqa: E402
from typing import Optional  # noqa: E402
from uuid import UUID, uuid4  # noqa: E402

from uagents import Agent, Context, Model, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatMessage  # noqa: E402
from uagents_core.contrib.protocols.payment import (  # noqa: E402
    CancelPayment,
    CommitPayment,
    CompletePayment,
    Funds,
    RejectPayment,
    RequestPayment,
    payment_protocol_spec,
)

from common import cards  # noqa: E402
from common.agent_base import build_chat_protocol, make_agent  # noqa: E402
from common.clients import npi as npi_client  # noqa: E402
from common.config import address_for, env  # noqa: E402
from common.models import (  # noqa: E402
    PaymentAbandoned,
    PaymentCommitted,
    Provider,
    VerifyCallResult,
    VerifyCallUpdate,
    VerifyQuote,
    VerifyQuoteRequest,
)
from common.selection import SelectionContext, parse_selection  # noqa: E402

from agents.call_verifier.payments import StripeGateway  # noqa: E402
from agents.call_verifier.service import Buyer, VerifierService  # noqa: E402
from agents.call_verifier.telephony import TwilioDialer  # noqa: E402
from agents.call_verifier.webhook import build_app, start_server  # noqa: E402

DESCRIPTION = (
    "Phones a clinic and asks if it accepts your student health plan and takes walk-ins today. Says it's an AI, "
    "asks consent to record, never shares your details. $1.99 via Stripe (test mode), charged only if the call "
    "gets an answer."
)
TEST_CARD_HINT = (
    "Complete the checkout to approve the call. Stripe test mode: card 4242 4242 4242 4242, any future date, "
    "any CVC. It's only a hold: you're charged only if the call gets an answer."
)
HELP = (
    "I phone a clinic and ask whether it accepts your plan and takes walk-ins today. Tell me: "
    "'verify <10-digit NPI> for <plan name>', e.g. 'verify 1609901222 for University Student PPO (demo)'."
)
NPI_RE = re.compile(r"\b(\d{10})\b")


class _Disabled:
    """Stand-in when Stripe/Twilio aren't configured: quotes fail cleanly, nothing is called or charged."""

    def __init__(self, reason: str):
        self.reason = reason

    async def create_checkout(self, *_a, **_k):
        return {"error": self.reason}

    async def verify_authorized(self, *_a, **_k):
        raise RuntimeError(self.reason)

    async def capture(self, *_a, **_k):
        raise RuntimeError(self.reason)

    async def cancel(self, *_a, **_k):
        raise RuntimeError(self.reason)

    async def expire_checkout(self, *_a, **_k):
        return None

    async def dial(self, *_a, **_k):
        raise RuntimeError(self.reason)

    async def start_recording(self, *_a, **_k):
        return None


def _gateway_and_dialer() -> tuple[object, object, list[str]]:
    problems: list[str] = []
    try:
        payments: object = StripeGateway.from_env()
    except ValueError as e:
        problems.append(f"payments disabled: {e}")
        payments = _Disabled("payments are not configured")
    try:
        dialer: object = TwilioDialer.from_env()
    except ValueError as e:
        problems.append(f"calls disabled: {e}")
        dialer = _Disabled("calls are not configured")
    if isinstance(dialer, _Disabled) and not isinstance(payments, _Disabled):
        # never take a payment for a call we can't place
        payments = _Disabled("calls are not configured")
    return payments, dialer, problems


def build(bureau: bool = False) -> Agent:
    agent = make_agent("call_verifier", DESCRIPTION, bureau=bureau)
    protos: dict[str, Protocol] = {}
    runtime: dict[str, object] = {}

    # ------------------------------------------------------------ outbound sends
    async def send_proactive(address: str, msg: Model, session: Optional[str] = None) -> None:
        """Send from outside a handler (webhook callbacks, background capture/cancel)."""
        c = agent._build_context()  # noqa: SLF001: uagents 0.25.5 has no public proactive-send-in-session API
        if session:
            c._session = UUID(session)  # noqa: SLF001
        digest = None
        if isinstance(msg, ChatMessage) and "chat" in protos:
            digest = protos["chat"].digest
        elif isinstance(msg, (RequestPayment, CancelPayment, CompletePayment)) and "payment" in protos:
            digest = protos["payment"].digest
        await c.send_raw(
            destination=address,
            message_schema_digest=Model.build_schema_digest(msg),
            message_body=msg.model_dump_json(),
            protocol_digest=digest,
        )

    async def notify(buyer: Buyer, event: VerifyCallUpdate | VerifyCallResult) -> None:
        if buyer.kind == "concierge":
            await send_proactive(buyer.address, event)
            return
        # direct hire: talk to the buyer in chat + payment protocol, in their own session
        session = agent.storage.get(f"dsess:{buyer.address}")
        if isinstance(event, VerifyCallUpdate):
            text = event.message
            if event.stage == "needs_personal_info":
                text = "The clinic asked for personal details. I never share them; they'll ask the patient directly."
            await send_proactive(buyer.address, cards.text_message(text), session)
            return
        if event.transaction_id:
            pay: Model = (
                CompletePayment(transaction_id=event.transaction_id)
                if event.charged
                else CancelPayment(transaction_id=event.transaction_id, reason=f"Not charged: {event.status}.")
            )
            await send_proactive(buyer.address, pay, session)
        if event.status == "verified":
            until = f" Walk-ins until {event.walk_ins_until}." if event.walk_ins_until else ""
            text = f"Verified by phone: they accept the plan.{until}"
        elif event.status == "not_accepted":
            text = "Verified by phone: they do NOT accept the plan."
        else:
            text = f"Couldn't verify ({event.status.replace('_', ' ')}). You weren't charged."
        await send_proactive(buyer.address, cards.text_message(text), session)

    payments, dialer, problems = _gateway_and_dialer()
    service = VerifierService(
        agent.storage,
        payments,
        dialer,
        notify,
        clinic_number=env("DEMO_CLINIC_NUMBER"),
        price_cents=int(env("VERIFY_PRICE_CENTS", "199") or 199),
        ivr_digits=env("DEMO_IVR_DIGITS"),
    )

    # ------------------------------------------------------------ Concierge (internal messages)
    def from_concierge(sender: str) -> bool:
        return sender == address_for("concierge")

    @agent.on_message(VerifyQuoteRequest, replies=VerifyQuote)
    async def on_quote(ctx: Context, sender: str, req: VerifyQuoteRequest):
        if not from_concierge(sender):
            ctx.logger.warning("quote request from unknown sender ignored")
            return
        await ctx.send(sender, await service.quote(req, Buyer("concierge", sender)))

    @agent.on_message(PaymentCommitted)
    async def on_committed(ctx: Context, sender: str, msg: PaymentCommitted):
        if from_concierge(sender):
            await service.on_commit(msg.call_id, msg.transaction_id)

    @agent.on_message(PaymentAbandoned)
    async def on_abandoned(ctx: Context, sender: str, msg: PaymentAbandoned):
        if from_concierge(sender):
            await service.on_abandon(msg.call_id, msg.reason)

    # ------------------------------------------------------------ direct hire: chat
    async def on_chat(ctx: Context, sender: str, text: str):
        ctx.storage.set(f"dsess:{sender}", str(ctx.session))
        pending = ctx.storage.get(f"dpending:{sender}")
        sel = parse_selection(text, SelectionContext(expecting={"approve_call", "cancel_call"}))
        if sel and sel.action == "cancel_call":
            ctx.storage.set(f"dpending:{sender}", None)
            return [cards.text_message("Cancelled. No call was placed and you weren't charged.")]
        if sel and sel.action == "approve_call" and pending:
            call_id = uuid4().hex
            req = VerifyQuoteRequest(
                call_id=call_id,
                provider=Provider.parse_obj(pending["provider"]),
                plan_id=pending.get("plan_id", ""),
                plan_name=pending["plan_name"],
            )
            quote = await service.quote(req, Buyer("direct", sender))
            if not quote.ok:
                return [cards.text_message(f"Sorry: {quote.error} You weren't charged.")]
            ctx.storage.set(f"dcall:{sender}", call_id)
            ctx.storage.set(f"dpending:{sender}", None)
            await ctx.send(
                sender,
                RequestPayment(
                    accepted_funds=[Funds(amount=quote.amount, currency=quote.currency, payment_method=quote.payment_method)],
                    recipient=agent.address,
                    deadline_seconds=quote.deadline_seconds,
                    reference=call_id,
                    description=quote.description,
                    metadata={"stripe": dict(quote.stripe), "service": "verified_call"},
                ),
            )
            return [cards.text_message(TEST_CARD_HINT)]

        npi, plan_name = _parse_request(text)
        if not npi or not plan_name:
            return [cards.text_message(HELP)]
        org = await npi_client.lookup(npi)
        if org is None:
            return [cards.text_message(f"I couldn't find NPI {npi} in the NPI Registry.")]
        provider = Provider(
            npi=org.npi, name=org.name, address=org.address.title(), city=org.city.title(), zip=org.zip5, phone=org.phone
        )
        ctx.storage.set(f"dpending:{sender}", {"provider": provider.dict(), "plan_name": plan_name})
        return [cards.review_call(provider, plan_name)]

    chat = build_chat_protocol(on_chat)
    protos["chat"] = chat

    # ------------------------------------------------------------ direct hire: payment protocol (seller)
    payment = Protocol(spec=payment_protocol_spec, role="seller")
    protos["payment"] = payment

    @payment.on_message(CommitPayment)
    async def on_commit(ctx: Context, sender: str, msg: CommitPayment):
        call_id = service.call_for_transaction(msg.transaction_id) or msg.reference
        rec = service.record(call_id) if call_id else None
        buyer = (rec or {}).get("buyer") or {}
        if not rec or buyer.get("kind") != "direct" or buyer.get("address") != sender:
            await ctx.send(sender, CancelPayment(transaction_id=msg.transaction_id, reason="Unknown payment. Nothing was charged."))
            return
        ctx.storage.set(f"dsess:{sender}", str(ctx.session))
        await ctx.send(sender, cards.text_message("Payment authorized ✅ Calling the clinic now."))
        await service.on_commit(call_id, msg.transaction_id)

    @payment.on_message(RejectPayment)
    async def on_reject(ctx: Context, sender: str, msg: RejectPayment):
        call_id = ctx.storage.get(f"dcall:{sender}")
        if call_id:
            await service.on_abandon(call_id, msg.reason or "rejected")
            await ctx.send(sender, cards.text_message("Payment cancelled. No call was placed and you weren't charged."))

    agent.include(chat, publish_manifest=True)
    agent.include(payment, publish_manifest=True)

    # ------------------------------------------------------------ lifecycle
    @agent.on_event("startup")
    async def _startup(ctx: Context):
        for p in problems:
            ctx.logger.warning(p)  # config problems only; never keys or phone numbers
        base, token = env("PUBLIC_BASE_URL"), env("TWILIO_AUTH_TOKEN")
        if base.startswith("https://") and token:
            app = build_app(service, auth_token=token, public_base_url=base)
            runtime["runner"] = await start_server(app, int(env("CALL_WEBHOOK_PORT", "8010") or 8010))
        else:
            ctx.logger.warning("call webhook not started: PUBLIC_BASE_URL (https) and TWILIO_AUTH_TOKEN are required")
        await service.reconcile()
        ctx.logger.info(f"Call Verifier ready. Address: {agent.address}")

    @agent.on_event("shutdown")
    async def _shutdown(ctx: Context):
        runner = runtime.get("runner")
        if runner is not None:
            await runner.cleanup()

    return agent


def _parse_request(text: str) -> tuple[str, str]:
    """'verify 1609901222 for University Student PPO (demo)' or JSON {"npi": ..., "plan_name": ...}."""
    try:
        obj = json.loads(text[text.find("{") : text.rfind("}") + 1]) if "{" in text else None
    except ValueError:
        obj = None
    if isinstance(obj, dict) and obj.get("npi"):
        return str(obj["npi"]), str(obj.get("plan_name") or obj.get("plan") or "")
    m = NPI_RE.search(text)
    plan = ""
    pm = re.search(r"\bfor\s+(.+)$", text.strip(), re.I)
    if pm:
        plan = pm.group(1).strip().rstrip(".?!")
    return (m.group(1) if m else ""), plan


if __name__ == "__main__":
    build().run()
