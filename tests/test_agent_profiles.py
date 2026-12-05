"""Agentverse rejects profiles with a description over 300 chars (mailbox connect fails)."""

import importlib

import pytest

from common.agent_base import MAX_DESCRIPTION_CHARS

AGENTS = ["concierge", "triage_guard", "plan_reader", "care_finder", "cost_estimator", "call_verifier"]


@pytest.mark.parametrize("key", AGENTS)
def test_description_fits_agentverse_limit(key):
    mod = importlib.import_module(f"agents.{key}.agent")
    assert 0 < len(mod.DESCRIPTION) <= MAX_DESCRIPTION_CHARS
