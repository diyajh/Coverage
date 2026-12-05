"""Care Finder: nearby urgent care / clinics / pharmacies from the NPI Registry (+ Google Places), ranked."""

from __future__ import annotations

import re

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, so `common` imports work

from uagents import Agent, Context, Protocol  # noqa: E402

from common.agent_base import build_chat_protocol, make_agent  # noqa: E402
from common.cards import carousel_clinics, display_name, text_message  # noqa: E402
from common.models import CareResults, CareSearchRequest, Provider  # noqa: E402
from common.selection import SelectionContext, parse_selection  # noqa: E402

from agents.care_finder.finder import find_care  # noqa: E402

DESCRIPTION = (
    "Finds nearby urgent care, clinics and pharmacies for a US ZIP code using the public NPI Registry "
    "(and Google Places for hours). Ranks by insurance network status, distance and opening hours."
)


def _care_type(text: str) -> str:
    low = text.lower()
    if "pharm" in low:
        return "pharmacy"
    if "clinic" in low or "primary" in low or "doctor" in low:
        return "clinic"
    return "urgent_care"


def build(bureau: bool = False) -> Agent:
    agent = make_agent("care_finder", DESCRIPTION, bureau=bureau)
    care = Protocol(name="CoverageCareFinder", version="1.0.0")

    @care.on_message(CareSearchRequest, replies=CareResults)
    async def on_search(ctx: Context, sender: str, req: CareSearchRequest):
        res = await find_care(req)
        ctx.logger.info(f"care search type={req.care_type} ok={res.ok} n={len(res.providers)} degraded={res.degraded}")
        await ctx.send(sender, res)

    async def on_chat(ctx: Context, sender: str, text: str):
        key = f"last:{sender}"
        last = [Provider.parse_obj(p) for p in (ctx.storage.get(key) or [])]
        sel = parse_selection(text, SelectionContext(providers=[(p.npi, p.name) for p in last], expecting={"select_provider"}))
        if sel and sel.action == "select_provider" and last:
            p = next((x for x in last if x.npi == sel.get("npi")), None)
            if p:
                return [text_message(f"{display_name(p.name)}: {p.address}, {p.city} {p.zip}. Phone {p.phone or 'n/a'}. Directions: {p.maps_url}")]
        m = re.search(r"\b(\d{5})\b", text)
        if not m:
            return [text_message("Tell me a 5-digit US ZIP code, e.g. 'urgent care near 95112' or 'pharmacy near 95112'.")]
        ct = _care_type(text)
        res = await find_care(CareSearchRequest(zip=m.group(1), care_type=ct, limit=5))
        if not res.ok:
            return [text_message(res.error)]
        ctx.storage.set(key, [p.dict() for p in res.providers])
        return [carousel_clinics(res.providers, None, ct, m.group(1), degraded=res.degraded, verify_enabled=False)]

    agent.include(care, publish_manifest=True)
    agent.include(build_chat_protocol(on_chat), publish_manifest=True)
    return agent


if __name__ == "__main__":
    build().run()
