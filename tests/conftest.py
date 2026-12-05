"""Shared fixtures. No test touches the live network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from common.models import Benefits

PLANS_DIR = Path(__file__).resolve().parents[1] / "agents" / "plan_reader" / "plans"


def load_plan(plan_id: str) -> Benefits:
    return Benefits.parse_obj(json.loads((PLANS_DIR / f"{plan_id}.json").read_text()))


@pytest.fixture
def ppo() -> Benefits:
    return load_plan("demo-university-ppo")


@pytest.fixture
def all_plan_ids() -> list[str]:
    return sorted(p.stem for p in PLANS_DIR.glob("*.json"))
