"""Triage Guard rules: every red-flag example must be an emergency. 100% must pass."""

from __future__ import annotations

import pytest
import yaml

from common.triage import RULES_PATH, evaluate, load_rules

RAW = yaml.safe_load(RULES_PATH.read_text())
EXAMPLES = [(r["id"], r["category"], ex) for r in RAW["red_flags"] for ex in r.get("examples", [])]


@pytest.mark.parametrize("rule_id,category,text", EXAMPLES, ids=[f"{r}:{t[:30]}" for r, _, t in EXAMPLES])
def test_every_red_flag_example_is_emergency(rule_id, category, text):
    r = evaluate(text)
    assert r.emergency, f"{text!r} should be an emergency ({rule_id})"
    assert r.category == category, f"{text!r} matched {r.rule_id}/{r.category}, expected {rule_id}/{category}"
    assert r.care_type == "er"


def test_every_rule_has_at_least_two_examples():
    for r in RAW["red_flags"]:
        assert len(r.get("examples", [])) >= 2, r["id"]


def test_rules_load_and_version():
    rules = load_rules()
    assert rules.version
    assert len(rules.red_flags) == len(RAW["red_flags"])


@pytest.mark.parametrize(
    "text",
    [
        "I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen. Where should I go?",
        "sore throat and cough",
        "no chest pain, just a cough",
        "poison ivy rash",
        "I cut myself while cooking",
        "weekend my ankle hurts",
        "I hurt myself playing soccer",
        "I don't have chest pain but my wrist hurts",
        "not having trouble breathing, just congested",
        "I need a refill of my allergy medication",
        "heatstroke prevention tips",  # "stroke" only as a whole word
    ],
)
def test_non_emergencies(text):
    assert not evaluate(text).emergency, text


@pytest.mark.parametrize(
    "text",
    [
        "No, I have chest pain",
        "I CANNOT BREATHE",
        "I can’t breathe",  # curly apostrophe
        "I can‘t breathe",
        "my chest hurts",
        "I cant breathe",
        "I can not breathe",
        "no fever but my chest is tight",  # negation is in a different clause
        "my ankle is sprained and I passed out",
        "I'm not sure, but I think it's a heart attack",
    ],
)
def test_tricky_emergencies(text):
    assert evaluate(text).emergency, text


def test_mental_health_category():
    r = evaluate("I want to kill myself")
    assert r.emergency and r.category == "mental_health"


def test_ankle_routes_to_urgent_care_with_xray():
    r = evaluate("I twisted my ankle and it's swollen")
    assert not r.emergency
    assert r.care_type == "urgent_care"
    assert "xray" in r.likely_services


def test_cough_routes_to_telehealth():
    r = evaluate("I have a cough and a runny nose")
    assert not r.emergency
    assert r.care_type == "telehealth"


def test_default_care_is_urgent_care():
    r = evaluate("I feel kind of off today")
    assert not r.emergency
    assert r.care_type == "urgent_care"


# --- Regressions found in review (2026-12-05) -------------------------------------------


@pytest.mark.parametrize(
    "text,category",
    [
        # overdoses used to fall through to the PHARMACY care hint
        ("took too many pills", "poisoning"),
        ("I took a whole bottle of tylenol", "poisoning"),
        ("I took too many pills because I want to die", "poisoning"),  # 911 first; the card also shows 988
        # meningitis / sepsis signs used to route to urgent care
        ("high fever 104 and stiff neck", "infection"),
        ("fever and rash that doesn't fade", "infection"),
        ("i was sexually assaulted", "sexual_assault"),
        # red flags in the user's own language used to bypass triage entirely
        ("me duele mucho el pecho", "cardiac"),
        ("胸口很痛", "cardiac"),
        ("सीने में दर्द", "cardiac"),
        ("seene mein dard", "cardiac"),
        ("가슴이 아파요", "cardiac"),
        ("no puedo respirar", "respiratory"),
    ],
)
def test_review_regressions(text, category):
    r = evaluate(text)
    assert r.emergency, text
    assert r.category == category, f"{text!r} -> {r.rule_id}/{r.category}"
    assert r.care_type == "er"


@pytest.mark.parametrize(
    "text",
    [
        "food poisoning since last night",
        "我食物中毒了",  # food poisoning (zh)
        "me duele la garganta",  # sore throat (es)
        "no tengo dolor de pecho, solo tos",  # negated, es
        "I took two advil",
        "pharmacy near me to buy tylenol",
        "I took my medicine this morning",
        "sore throat and fever",
    ],
)
def test_new_rules_do_not_over_trigger_common_cases(text):
    assert not evaluate(text).emergency, text


def test_overdose_never_routes_to_pharmacy():
    for text in ("took too many pills", "swallowed a bunch of tylenol", "I took a handful of sleeping pills"):
        r = evaluate(text)
        assert r.emergency and r.care_type == "er", text
