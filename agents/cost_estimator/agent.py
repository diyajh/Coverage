"""Cost Estimator: service type x plan benefits -> 'You'll pay about $X'. Deterministic math, no LLM."""

from __future__ import annotations

import re

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, so `common` imports work

from uagents import Agent, Context, Protocol  # noqa: E402

from common.agent_base import build_chat_protocol, make_agent  # noqa: E402
from common.cards import text_message  # noqa: E402
from common.config import address_for  # noqa: E402
from common.models import CostEstimate, CostRequest, PlanRequest, PlanResponse  # noqa: E402

from agents.cost_estimator.estimator import estimate  # noqa: E402

DESCRIPTION = (
    "Estimates out-of-pocket cost for a visit (urgent care, ER, telehealth, X-ray, primary care, Rx) under a "
    "student health plan's benefits. Deterministic math; returns in-network and out-of-network ranges."
)

SERVICE_WORDS = [
    ("urgent_care", r"urgent"),
    ("er", r"\b(er|emergency)\b"),
    ("telehealth", r"tele|virtual|video"),
    ("xray", r"x-?ray"),
    ("pcp", r"primary|doctor|gp\b"),
    ("specialist", r"specialist"),
    ("generic_rx", r"prescription|rx|generic"),
]


def build(bureau: bool = False) -> Agent:
    agent = make_agent("cost_estimator", DESCRIPTION, bureau=bureau)
    cost = Protocol(name="CoverageCost", version="1.0.0")

    @cost.on_message(CostRequest, replies=CostEstimate)
    async def on_cost(ctx: Context, sender: str, req: CostRequest):
        await ctx.send(sender, estimate(req.services, req.benefits, req.deductible_met))

    async def on_chat(ctx: Context, sender: str, text: str):
        low = text.lower()
        services = [k for k, pat in SERVICE_WORDS if re.search(pat, low)] or ["urgent_care"]
        # Hire the Plan Reader to get the benefits: agent-to-agent, not a shared import.
        reply, _status = await ctx.send_and_receive(
            address_for("plan_reader"), PlanRequest(free_text=text), response_type=PlanResponse, timeout=15
        )
        if not isinstance(reply, PlanResponse) or not reply.ok or reply.benefits is None:
            return [text_message("Which student plan do you have? e.g. 'urgent care and x-ray on University Student PPO'.")]
        e = estimate(services, reply.benefits)
        lines = [f"{reply.benefits.plan_name}: {e.summary}"] + [f"• {i.explanation}" for i in e.in_network_items]
        return [text_message("\n".join(lines) + "\nEstimates use typical prices; your bill may differ.")]

    agent.include(cost, publish_manifest=True)
    agent.include(build_chat_protocol(on_chat), publish_manifest=True)
    return agent


if __name__ == "__main__":
    build().run()
