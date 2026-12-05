"""Dev runner: every agent in ONE process (a uAgents Bureau on port 8000).

Messages between the agents are routed in-process, so this needs no Agentverse,
no mailbox and no almanac lookups. For ASI:One use scripts/run_all.sh (mailbox mode).

    .venv/bin/python scripts/run_local.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from uagents import Agent, Bureau  # noqa: E402

from agents.care_finder.agent import build as build_care  # noqa: E402
from agents.concierge.agent import build as build_concierge  # noqa: E402
from agents.cost_estimator.agent import build as build_cost  # noqa: E402
from agents.plan_reader.agent import build as build_plan  # noqa: E402
from agents.triage_guard.agent import build as build_triage  # noqa: E402

PORT = 8000


def _build_call_verifier() -> Agent | None:
    """P1 agent: optional, so the P0 flow still runs if it's missing or misconfigured."""
    try:
        from agents.call_verifier.agent import build as build_verifier
    except Exception as e:  # noqa: BLE001
        print(f"  (call_verifier not loaded: {type(e).__name__}: {e})")
        return None
    try:
        return build_verifier(bureau=True)
    except Exception as e:  # noqa: BLE001
        print(f"  (call_verifier failed to build: {type(e).__name__}: {e})")
        return None


def build_all() -> dict[str, Agent]:
    agents = {
        "concierge": build_concierge(bureau=True),
        "triage_guard": build_triage(bureau=True),
        "plan_reader": build_plan(bureau=True),
        "care_finder": build_care(bureau=True),
        "cost_estimator": build_cost(bureau=True),
    }
    verifier = _build_call_verifier()
    if verifier is not None:
        agents["call_verifier"] = verifier
    return agents


def make_bureau(extra: list[Agent] | None = None) -> tuple[Bureau, dict[str, Agent]]:
    agents = build_all()
    bureau = Bureau(port=PORT, endpoint=[f"http://127.0.0.1:{PORT}/submit"])
    for a in list(agents.values()) + (extra or []):
        bureau.add(a)
    return bureau, agents


def main() -> None:
    bureau, agents = make_bureau()
    print("Coverage agents (local Bureau, port %d):" % PORT)
    for k, a in agents.items():
        print(f"  {k:15s} {a.address}")
    bureau.run()


if __name__ == "__main__":
    main()
