"""Triage Guard: deterministic emergency screening. Runs FIRST on every symptom message. No LLM."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, so `common` imports work

from uagents import Agent, Context, Protocol  # noqa: E402

from common.agent_base import build_chat_protocol, make_agent  # noqa: E402
from common.cards import CARE_LABEL, detail_emergency, text_message  # noqa: E402
from common.models import TriageRequest, TriageResult  # noqa: E402
from common.triage import evaluate, load_rules  # noqa: E402

DESCRIPTION = (
    "Rule-based medical emergency screener. Send symptoms in plain text; returns either a 911/ER "
    "emergency card (red-flag symptoms) or the type of care to seek. Deterministic, no LLM, never diagnoses."
)


def build(bureau: bool = False) -> Agent:
    agent = make_agent("triage_guard", DESCRIPTION, bureau=bureau)
    triage = Protocol(name="CoverageTriage", version="1.0.0")

    @triage.on_message(TriageRequest, replies=TriageResult)
    async def on_triage(ctx: Context, sender: str, req: TriageRequest):
        result = evaluate(req.text)
        # log the decision, never the symptom text
        ctx.logger.info(f"triage emergency={result.emergency} rule={result.rule_id} care={result.care_type}")
        await ctx.send(sender, result)

    async def on_chat(ctx: Context, sender: str, text: str):
        r = evaluate(text)
        if r.emergency:
            return [detail_emergency(r.category)]
        label = CARE_LABEL.get(r.care_type, "care")
        return [
            text_message(
                f"No emergency red flags in what you described. The usual place for this is {label}. "
                "This is not a diagnosis: if symptoms get worse or you feel unsafe, call 911."
            )
        ]

    agent.include(triage, publish_manifest=True)
    agent.include(build_chat_protocol(on_chat), publish_manifest=True)

    @agent.on_event("startup")
    async def _startup(ctx: Context):
        ctx.logger.info(f"Triage Guard ruleset {load_rules().version} loaded. Address: {agent.address}")

    return agent


if __name__ == "__main__":
    build().run()
