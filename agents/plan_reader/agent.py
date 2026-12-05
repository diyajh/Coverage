"""Plan Reader: plan selection -> structured Benefits JSON (deductible, copays, telehealth, Rx tiers)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, so `common` imports work

from uagents import Agent, Context, Protocol  # noqa: E402

from common.agent_base import build_chat_protocol, make_agent  # noqa: E402
from common.cards import detail_coverage, text_message  # noqa: E402
from common.models import PlanCatalog, PlanCatalogRequest, PlanRequest, PlanResponse, PlanSummary  # noqa: E402

from agents.plan_reader.plans_lib import load_all, resolve  # noqa: E402

DESCRIPTION = (
    "Explains US student health insurance in plain English. Give a plan name; returns structured "
    "benefits (deductible, urgent care/ER/telehealth copays, Rx tiers) as JSON or a coverage card."
)


def build(bureau: bool = False) -> Agent:
    agent = make_agent("plan_reader", DESCRIPTION, bureau=bureau)
    plans = Protocol(name="CoveragePlans", version="1.0.0")

    @plans.on_message(PlanCatalogRequest, replies=PlanCatalog)
    async def on_catalog(ctx: Context, sender: str, _req: PlanCatalogRequest):
        await ctx.send(
            sender, PlanCatalog(plans=[PlanSummary(plan_id=k, plan_name=b.plan_name) for k, b in load_all().items()])
        )

    @plans.on_message(PlanRequest, replies=PlanResponse)
    async def on_plan(ctx: Context, sender: str, req: PlanRequest):
        b = await resolve(req.plan_id, req.free_text)
        if b is None:
            await ctx.send(sender, PlanResponse(ok=False, error="I couldn't match that to a plan I know."))
        else:
            ctx.logger.info(f"plan resolved: {b.plan_id}")
            await ctx.send(sender, PlanResponse(ok=True, benefits=b))

    async def on_chat(ctx: Context, sender: str, text: str):
        b = await resolve(None, text)
        if b is None:
            names = "; ".join(p.plan_name for p in load_all().values())
            return [text_message(f"Which plan do you have? I know: {names}.")]
        return [detail_coverage(b, "urgent_care", "you", standalone=True)]

    agent.include(plans, publish_manifest=True)
    agent.include(build_chat_protocol(on_chat), publish_manifest=True)
    return agent


if __name__ == "__main__":
    build().run()
