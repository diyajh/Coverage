"""Deterministic triage rule engine (no LLM).

Used by the Triage Guard agent, and by the Concierge as a local fail-safe if the
Triage Guard doesn't answer in time: the emergency check is never skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from common.config import REPO_ROOT
from common.models import TriageResult

RULES_PATH = REPO_ROOT / "agents" / "triage_guard" / "rules.yaml"
_CLAUSE_SPLIT = re.compile(r"[.,;!?\n]|\bbut\b|\bhowever\b|\balthough\b")


@dataclass
class _Rule:
    id: str
    category: str
    patterns: list[re.Pattern]
    examples: list[str]


@dataclass
class Ruleset:
    version: str
    red_flags: list[_Rule]
    negations: list[str]
    care_hints: list[tuple[str, list[str], re.Pattern]]
    default_care: tuple[str, list[str]]


def _compile(p: str) -> re.Pattern:
    # word-start boundary so "end my" doesn't match inside "weekend my"
    return re.compile(r"(?<![a-z])(?:" + p + ")")


@lru_cache(maxsize=4)
def load_rules(path: Path = RULES_PATH) -> Ruleset:
    raw = yaml.safe_load(path.read_text())
    flags = [
        _Rule(r["id"], r["category"], [_compile(p) for p in r["patterns"]], r.get("examples", []))
        for r in raw["red_flags"]
    ]
    hints = [(h["care_type"], h["services"], _compile("|".join(h["patterns"]))) for h in raw["care_hints"]]
    d = raw["default_care"]
    return Ruleset(str(raw["version"]), flags, raw["negations"], hints, (d["care_type"], d["services"]))


def normalize(text: str) -> str:
    t = text.lower()
    t = t.replace("’", "'").replace("‘", "'").replace("`", "'")
    t = re.sub(r"\b(cannot|can not|cant)\b", "can't", t)
    t = re.sub(r"\b(wont)\b", "won't", t)
    t = re.sub(r"\b(dont)\b", "don't", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def _negated(text: str, start: int, negations: list[str]) -> bool:
    """True if a negation word appears within 3 words before `start`, in the same clause."""
    prefix = text[:start]
    cuts = [m.end() for m in _CLAUSE_SPLIT.finditer(prefix)]
    clause = prefix[cuts[-1] :] if cuts else prefix
    window = " ".join(clause.split()[-3:])
    return any(re.search(r"(?<![a-z'])" + re.escape(n) + r"(?![a-z'])", window) for n in negations)


def evaluate(text: str, rules: Ruleset | None = None) -> TriageResult:
    rules = rules or load_rules()
    t = normalize(text)
    for rule in rules.red_flags:
        for pat in rule.patterns:
            for m in pat.finditer(t):
                if not _negated(t, m.start(), rules.negations):
                    return TriageResult(
                        emergency=True,
                        category=rule.category,
                        rule_id=rule.id,
                        care_type="er",
                        likely_services=["er"],
                        ruleset_version=rules.version,
                    )
    for care_type, services, pat in rules.care_hints:
        if pat.search(t):
            return TriageResult(
                emergency=False, care_type=care_type, likely_services=services, ruleset_version=rules.version
            )
    ct, services = rules.default_care
    return TriageResult(emergency=False, care_type=ct, likely_services=services, ruleset_version=rules.version)
