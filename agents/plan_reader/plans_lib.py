"""Plan library: load the preloaded benefit summaries and resolve a plan from an id or free text."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from common.clients import asi_llm
from common.models import Benefits

PLANS_DIR = Path(__file__).with_name("plans")


@lru_cache(maxsize=1)
def load_all() -> dict[str, Benefits]:
    out = {}
    for f in sorted(PLANS_DIR.glob("*.json")):
        b = Benefits.parse_obj(json.loads(f.read_text()))
        out[b.plan_id] = b
    return out


def _tokens(s: str) -> set[str]:
    return {w for w in re.sub(r"[^a-z0-9 ]", " ", s.lower()).split() if w not in {"demo", "plan", "the", "my", "student"}}


def fuzzy_match(text: str) -> str | None:
    plans = load_all()
    low = text.lower()
    for pid in plans:
        if pid in low:
            return pid
    t = _tokens(text)
    best, score = None, 0.0
    for pid, b in plans.items():
        pt = _tokens(b.plan_name) | {b.plan_type.lower()}
        s = len(t & pt) / max(1, len(pt))
        if s > score:
            best, score = pid, s
    return best if score >= 0.5 else None


async def llm_match(text: str) -> str | None:
    """Language task only: map a free-text plan description to one of OUR plan ids (or none)."""
    plans = load_all()
    menu = "\n".join(f"{pid}: {b.plan_name} ({b.plan_type})" for pid, b in plans.items())
    out = await asi_llm.complete(
        "You map a student's description of their health plan to exactly one id from a list. "
        "Reply with only the id, or NONE if nothing fits.",
        f"Plans:\n{menu}\n\nStudent wrote: {text[:300]}",
        max_tokens=20,
    )
    if not out:
        return None
    pid = out.strip().split()[0].strip("`'\".")
    return pid if pid in plans else None


async def resolve(plan_id: str | None, free_text: str | None) -> Benefits | None:
    plans = load_all()
    if plan_id and plan_id in plans:
        return plans[plan_id]
    if free_text:
        pid = fuzzy_match(free_text) or await llm_match(free_text)
        if pid:
            return plans[pid]
    return None
