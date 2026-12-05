"""Coverage Concierge: the ASI:One-facing orchestrator.

Runs the conversation, sends interactive cards, hires the specialist agents over uAgents
messages (ctx.send_and_receive), and keeps per-conversation session state in ctx.storage.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, so `common` imports work

from typing import Optional, TypeVar  # noqa: E402
from uuid import UUID  # noqa: E402

from uagents import Agent, Context, Model, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatMessage  # noqa: E402
from uagents_core.contrib.protocols.payment import (  # noqa: E402
    CancelPayment,
    CommitPayment,
    CompletePayment,
    RejectPayment,
    RequestPayment,
    payment_protocol_spec,
)

from common import cards  # noqa: E402
from common.agent_base import build_chat_protocol, make_agent  # noqa: E402
from common.config import address_for, env  # noqa: E402
from common.models import (  # noqa: E402
    CareResults,
    CareSearchRequest,
    CostEstimate,
    CostRequest,
    PlanCatalog,
    PlanCatalogRequest,
    PlanRequest,
    PlanResponse,
    TriageRequest,
    TriageResult,
    VerifyCallResult,
    VerifyCallUpdate,
)

from agents.concierge.flow import Flow, Services, new_session  # noqa: E402
from agents.concierge.payments_relay import PaymentsRelay  # noqa: E402

DESCRIPTION = (
    "Helps international students use their US health insurance in ASI:One. Describe your symptoms: it "
    "screens for emergencies, explains your student plan in plain English, finds nearby in-network urgent "
    "care, clinics and pharmacies, and estimates what you'll pay."
)

TIMEOUTS = {"triage_guard": 8, "plan_catalog": 10, "plan_reader": 15, "care_finder": 40, "cost_estimator": 10}
PAYMENT_MESSAGES = (RequestPayment, CancelPayment, CompletePayment)


def verify_enabled() -> bool:
    return env("VERIFY_ENABLED", "false").lower() in ("1", "true", "yes")

R = TypeVar("R", bound=Model)


def session_key(ctx: Context, sender: str) -> str:
    """SESSION_KEY=sender_session (default): one state per sender per ASI:One conversation.
    SESSION_KEY=sender: one state per sender, if ASI:One turns out to change the session id per message."""
    if env("SESSION_KEY", "sender_session").lower() == "sender":
        return f"session:{sender}"
    return f"session:{sender}:{ctx.session}"


async def ask_agent(ctx: Context, agent_key: str, msg: Model, rtype: type[R], timeout: int) -> Optional[R]:
    try:
        reply, status = await ctx.send_and_receive(address_for(agent_key), msg, response_type=rtype, timeout=timeout)
    except Exception as e:  # noqa: BLE001: a specialist failure must never crash the conversation
        ctx.logger.warning(f"{agent_key} call failed: {type(e).__name__}")
        return None
    if not isinstance(reply, rtype):
        ctx.logger.warning(f"{agent_key} no reply ({getattr(status, 'status', '?')})")
        return None
    return reply


def make_relay(agent: Agent, ctx: Context, protos: dict[str, Protocol]) -> PaymentsRelay:
    async def send(address: str, msg: Model, session: Optional[str]) -> None:
        if not session:
            await ctx.send(address, msg)
            return
        # Deliver into the user's original ASI:One conversation: same session id, and the
        # chat/payment protocol digest set explicitly (proactive sends otherwise leave it empty).
        uctx = agent._build_context()  # noqa: SLF001: uagents 0.25.5 has no public "send in session" API
        uctx._session = UUID(session)  # noqa: SLF001
        digest = None
        if isinstance(msg, ChatMessage):
            digest = protos["chat"].digest
        elif isinstance(msg, PAYMENT_MESSAGES):
            digest = protos["payment"].digest
        await uctx.send_raw(
            destination=address,
            message_schema_digest=Model.build_schema_digest(msg),
            message_body=msg.model_dump_json(),
            protocol_digest=digest,
        )

    async def ask(agent_key: str, msg: Model, rtype: type, timeout: int):
        return await ask_agent(ctx, agent_key, msg, rtype, timeout)

    return PaymentsRelay(
        ctx.storage,
        send,
        ask,
        self_address=agent.address,
        verifier_address=address_for("call_verifier"),
        log=ctx.logger.info,
    )


def make_services(ctx: Context, relay: PaymentsRelay | None = None, *, user: str = "", skey: str = "") -> Services:
    async def ask(agent_key: str, msg: Model, rtype: type[R], timeout: int) -> Optional[R]:
        return await ask_agent(ctx, agent_key, msg, rtype, timeout)

    async def triage(req: TriageRequest):
        return await ask("triage_guard", req, TriageResult, TIMEOUTS["triage_guard"])

    async def catalog():
        return await ask("plan_reader", PlanCatalogRequest(), PlanCatalog, TIMEOUTS["plan_catalog"])

    async def plan(req: PlanRequest):
        return await ask("plan_reader", req, PlanResponse, TIMEOUTS["plan_reader"])

    async def care(req: CareSearchRequest):
        return await ask("care_finder", req, CareResults, TIMEOUTS["care_finder"])

    async def cost(req: CostRequest):
        return await ask("cost_estimator", req, CostEstimate, TIMEOUTS["cost_estimator"])

    async def start_verification(s: dict, p):
        return [cards.review_call(p, s.get("plan_name", "your plan"))]

    async def approve_verification(s: dict, p):
        return await relay.approve(s, p, user=user, session_key=skey, user_session=str(ctx.session))

    enabled = verify_enabled() and relay is not None
    return Services(
        triage=triage,
        catalog=catalog,
        plan=plan,
        care=care,
        cost=cost,
        log=ctx.logger.info,
        verify_enabled=enabled,
        start_verification=start_verification if enabled else None,
        approve_verification=approve_verification if enabled else None,
    )


def build(bureau: bool = False) -> Agent:
    agent = make_agent("concierge", DESCRIPTION, bureau=bureau)
    protos: dict[str, Protocol] = {}

    async def on_chat(ctx: Context, sender: str, text: str):
        key = session_key(ctx, sender)
        session = ctx.storage.get(key) or new_session()
        before = session.get("state")
        relay = make_relay(agent, ctx, protos)
        turn = await Flow(make_services(ctx, relay, user=sender, skey=key)).handle(session, text)
        ctx.storage.set(key, turn.session)
        # state transitions only: never symptom text, ZIPs or plan details
        ctx.logger.info(f"state {before} -> {turn.session.get('state')} ({len(turn.replies)} replies)")
        return turn.replies

    async def on_end(ctx: Context, sender: str):
        ctx.storage.remove(session_key(ctx, sender))

    chat = build_chat_protocol(on_chat, on_end=on_end)
    protos["chat"] = chat

    # Payment protocol toward the ASI:One user. The Concierge is the user's counterparty
    # (seller role); the Call Verifier is the actual merchant behind it.
    payment = Protocol(spec=payment_protocol_spec, role="seller")
    protos["payment"] = payment

    @payment.on_message(CommitPayment)
    async def on_commit(ctx: Context, sender: str, msg: CommitPayment):
        await make_relay(agent, ctx, protos).on_commit(sender, msg, str(ctx.session))

    @payment.on_message(RejectPayment)
    async def on_reject(ctx: Context, sender: str, msg: RejectPayment):
        await make_relay(agent, ctx, protos).on_reject(sender, msg, str(ctx.session))

    # Async progress / results from the Call Verifier (ignored from anyone else).
    @agent.on_message(VerifyCallUpdate)
    async def on_update(ctx: Context, sender: str, msg: VerifyCallUpdate):
        await make_relay(agent, ctx, protos).on_update(sender, msg)

    @agent.on_message(VerifyCallResult)
    async def on_result(ctx: Context, sender: str, msg: VerifyCallResult):
        ctx.logger.info(f"verify result status={msg.status} charged={msg.charged}")
        await make_relay(agent, ctx, protos).on_result(sender, msg)

    agent.include(chat, publish_manifest=True)
    agent.include(payment, publish_manifest=True)

    @agent.on_event("startup")
    async def _startup(ctx: Context):
        ctx.logger.info(f"Coverage Concierge ready. Verification {'ON' if verify_enabled() else 'off'}. Address: {agent.address}")

    return agent


if __name__ == "__main__":
    build().run()
