"""JSON (@mention) and prose (ASI:One planner) selections must parse to the same result."""

from __future__ import annotations

import json

import pytest

from common.selection import ACTIONS, SelectionContext, parse_selection

PLANS = [
    ("demo-university-ppo", "University Student PPO (demo)"),
    ("demo-intl-basic", "International Student Basic (demo)"),
    ("demo-campus-hmo", "Campus Care HMO (demo)"),
    ("demo-budget-hdhp", "Budget High-Deductible Plan (demo)"),
]
PROVIDERS = [
    ("1609901222", "BAY AREA URGENT CARE, INC."),
    ("1487048963", "EVERGREEN URGENT CARE INC"),
    ("1578029526", "AMERICAN CURRENT CARE OF CALIFORNIA, A MEDICAL CORPORATION"),
    ("1750491361", "COSTCO WHOLESALE CORPORATION"),
]
FORM = SelectionContext(plans=PLANS, expecting={"submit_insurance", "reset", "edit_insurance"})
COVERAGE = SelectionContext(plans=PLANS, expecting={"find_care", "reset", "edit_insurance"})
CLINICS = SelectionContext(
    plans=PLANS, providers=PROVIDERS, expecting={"verify", "select_provider", "find_care", "reset", "edit_insurance"}
)
REVIEW = SelectionContext(plans=PLANS, providers=PROVIDERS, expecting={"approve_call", "cancel_call", "reset", "edit_insurance"})

# (case id, context, JSON selection, [prose variants], key fields to compare)
CASES = [
    (
        "submit_ppo",
        FORM,
        {"action": "submit_insurance", "plan_id": "demo-university-ppo", "zip": "95112", "language": "en", "deductible_met": ""},
        [
            "Selected: University Student PPO (demo), ZIP 95112, English",
            "I have the University Student PPO plan, my zip code is 95112 and I prefer English.",
            "action: submit_insurance, plan_id: demo-university-ppo, zip: 95112, language: en",
        ],
        ["plan_id", "zip", "language"],
    ),
    (
        "submit_hmo_hindi",
        FORM,
        {"action": "submit_insurance", "plan_id": "demo-campus-hmo", "zip": "95192", "language": "hi"},
        [
            "The user submitted the insurance form: plan Campus Care HMO, zip 95192, language Hindi.",
            "Selected: Campus Care HMO (demo) · 95192 · Hindi",
        ],
        ["plan_id", "zip", "language"],
    ),
    (
        "find_care",
        COVERAGE,
        {"action": "find_care", "care_type": "urgent_care"},
        [
            "Find urgent care near 95112",
            "Find urgent care",
            "Find telehealth",
            "Find a clinic",
            "Find an ER",
            "Selected: Find urgent care",
            "action=find_care care_type=urgent_care",
        ],
        ["action"],
    ),
    (
        "find_pharmacy",
        COVERAGE,
        {"action": "find_care", "care_type": "pharmacy"},
        ["Find a pharmacy", "Selected: Find a pharmacy", "The user clicked 'Find a pharmacy'."],
        ["care_type"],
    ),
    (
        "edit_insurance",
        COVERAGE,
        {"action": "edit_insurance"},
        ["Change plan", "Selected: Change plan", "I want to use a different plan"],
        [],
    ),
    ("reset", COVERAGE, {"action": "reset"}, ["Start over", "Selected: Start over", "let's restart"], []),
    (
        "verify_bay_area",
        CLINICS,
        {"action": "verify", "npi": "1609901222"},
        [
            "Verify by phone ($1.99) for Bay Area Urgent Care",
            "Selected: Verify by phone: Bay Area Urgent Care, Inc.",
            "The user wants to verify Bay Area Urgent Care by phone.",
            "verify npi 1609901222",
        ],
        ["npi"],
    ),
    (
        "verify_evergreen",
        CLINICS,
        {"action": "verify", "npi": 1487048963},
        ["Please verify Evergreen Urgent Care", "Selected: Verify by phone (Evergreen Urgent Care Inc)"],
        ["npi"],
    ),
    (
        "select_costco",
        CLINICS,
        {"action": "select_provider", "npi": "1750491361"},
        ["Selected: Costco Wholesale Corporation", "I'll pick Costco Wholesale"],
        ["npi"],
    ),
    (
        "approve",
        REVIEW,
        {"action": "approve_call", "npi": "1609901222"},
        ["Approve & pay $1.99 for Bay Area Urgent Care", "Selected: Approve & pay $1.99 (Bay Area Urgent Care)"],
        ["npi"],
    ),
    ("cancel", REVIEW, {"action": "cancel_call"}, ["Cancel", "Selected: Cancel", "never mind, don't call"], []),
]


def test_every_action_has_a_case():
    assert {c[2]["action"] for c in CASES} == ACTIONS


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_json_and_prose_agree(case):
    _id, ctx, obj, proses, keys = case
    j = parse_selection(json.dumps(obj), ctx)
    assert j is not None and j.source == "json" and j.action == obj["action"]
    for prose in proses:
        p = parse_selection(prose, ctx)
        assert p is not None, prose
        assert p.source == "prose"
        assert p.action == j.action, prose
        for k in keys:
            if k == "action":
                continue
            assert p.get(k) == j.get(k), f"{prose!r}: {k} {p.get(k)!r} != {j.get(k)!r}"


def test_json_embedded_in_mention_text():
    s = parse_selection('@coverage-concierge {"action": "verify", "npi": "1609901222"}', CLINICS)
    assert s and s.action == "verify" and s.get("npi") == "1609901222" and s.source == "json"


def test_json_selection_wrapper_and_coercion():
    s = parse_selection('{"selection": {"action": "submit_insurance"}, "zip": "95112-1234", "deductible_met": "$1,200"}')
    assert s and s.action == "submit_insurance"
    assert s.get("zip") == "95112"
    assert s.get("deductible_met") == 1200.0


def test_json_language_name_normalized():
    s = parse_selection('{"action": "submit_insurance", "plan_id": "demo-intl-basic", "zip": "95112", "language": "Spanish"}')
    assert s and s.get("language") == "es"


def test_phone_number_is_not_an_npi():
    s = parse_selection("Verify Bay Area Urgent Care, phone 4085550100", CLINICS)
    assert s and s.action == "verify" and s.get("npi") == "1609901222"


def test_symptom_text_is_not_a_form_submission():
    for text in [
        "I twisted my ankle, where should I go?",
        "I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen. Where should I go?",
        "I have a sore throat",
    ]:
        s = parse_selection(text, FORM)
        assert s is None or s.action not in FORM.expecting, (text, s)


def test_unrelated_json_is_not_a_selection():
    assert parse_selection('{"foo": 1}') is None
    assert parse_selection("hello there") is None


def test_approve_requires_review_state():
    # "pay" outside the review step must not turn into an approval
    s = parse_selection("how much will I pay?", CLINICS)
    assert s is None or s.action != "approve_call"
