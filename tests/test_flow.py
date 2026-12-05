"""Drive the Concierge state machine end to end with fake specialists (no network)."""

from __future__ import annotations

import json

import pytest
from uagents_core.contrib.protocols.chat import MetadataContent, TextContent

from agents.concierge.flow import Flow, Services, new_session
from agents.cost_estimator.estimator import estimate
from common.models import (
    CareResults,
    CareSearchRequest,
    CostRequest,
    PlanCatalog,
    PlanRequest,
    PlanResponse,
    PlanSummary,
    Provider,
    TriageRequest,
)
from common.triage import evaluate
from tests.conftest import PLANS_DIR, load_plan

ANKLE = "I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen. Where should I go?"

PROVIDERS = [
    Provider(npi="1609901222", name="BAY AREA URGENT CARE, INC.", address="696 E Santa Clara St", city="San Jose",
             zip="95112", phone="408-555-0100", distance_mi=0.0, network_status="listed"),
    Provider(npi="1487048963", name="EVERGREEN URGENT CARE INC", address="2365 Quimby Road", city="San Jose",
             zip="95122", phone="408-555-0101", distance_mi=3.2, network_status="unverified"),
]


class Fakes:
    """Fake specialists that record calls. Set a field to 'down' to simulate a timeout."""

    def __init__(self):
        self.calls: list[str] = []
        self.down: set[str] = set()
        self.logs: list[str] = []

    async def triage(self, req: TriageRequest):
        self.calls.append("triage")
        return None if "triage" in self.down else evaluate(req.text)

    async def catalog(self):
        self.calls.append("catalog")
        if "catalog" in self.down:
            return None
        plans = [load_plan(p.stem) for p in sorted(PLANS_DIR.glob("*.json"))]
        return PlanCatalog(plans=[PlanSummary(plan_id=b.plan_id, plan_name=b.plan_name) for b in plans])

    async def plan(self, req: PlanRequest):
        self.calls.append("plan")
        if "plan" in self.down:
            return None
        if req.plan_id and (PLANS_DIR / f"{req.plan_id}.json").exists():
            return PlanResponse(ok=True, benefits=load_plan(req.plan_id))
        return PlanResponse(ok=False, error="I couldn't match that to a plan I know.")

    async def care(self, req: CareSearchRequest):
        self.calls.append(f"care:{req.care_type}")
        if "care" in self.down:
            return None
        return CareResults(ok=True, providers=PROVIDERS)

    async def cost(self, req: CostRequest):
        self.calls.append("cost:" + "+".join(req.services))
        return None if "cost" in self.down else estimate(req.services, req.benefits, req.deductible_met)

    def services(self, **kw) -> Services:
        return Services(triage=self.triage, catalog=self.catalog, plan=self.plan, care=self.care, cost=self.cost,
                        log=self.logs.append, **kw)


@pytest.fixture
def fakes():
    return Fakes()


@pytest.fixture
def flow(fakes):
    return Flow(fakes.services())


def card(turn, i=-1):
    """(kind, payload, metadata) of the i-th reply, or None for a text-only reply."""
    metas = [c for c in turn.replies[i].content if isinstance(c, MetadataContent)]
    if not metas:
        return None
    m = metas[0].metadata
    return m["card_kind"], json.loads(m["card_payload"]), m


def text(turn) -> str:
    return " ".join(c.text for r in turn.replies for c in r.content if isinstance(c, TextContent))


SUBMIT = json.dumps({"action": "submit_insurance", "plan_id": "demo-university-ppo", "zip": "95112",
                     "language": "en", "deductible_met": ""})


async def _to_clinics(flow):
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, SUBMIT)
    t = await flow.handle(t.session, json.dumps({"action": "find_care", "care_type": "urgent_care"}))
    return t


async def test_happy_path(flow, fakes):
    t = await flow.handle(None, ANKLE)
    kind, payload, _ = card(t)
    assert kind == "form" and t.session["state"] == "awaiting_form"
    assert t.session["care_type"] == "urgent_care" and "xray" in t.session["services"]
    assert fakes.calls[0] == "triage", "triage must run first"
    assert "ankle" not in json.dumps(t.session).lower(), "symptom text must not be stored"

    t = await flow.handle(t.session, SUBMIT)
    kind, payload, _ = card(t)
    assert kind == "detail" and payload["title"] == "Your coverage in plain English"
    assert t.session["state"] == "coverage_shown" and t.session["zip"] == "95112"
    assert payload["ctas"][0]["selection"] == {"action": "find_care", "care_type": "urgent_care"}

    t = await flow.handle(t.session, json.dumps(payload["ctas"][0]["selection"]))
    kind, payload, meta = card(t)
    assert kind == "carousel" and t.session["state"] == "clinics_shown"
    assert len(payload["items"]) == 2
    # PPO: visit = $25 copay (matches the coverage card); X-ray shown separately, "if needed"
    assert payload["items"][0]["secondary_text"].startswith("Est. visit $25 · X-ray if needed: +$100–$250")
    assert "cost:urgent_care+xray" in fakes.calls
    assert "is_terminal" not in meta


async def test_prose_form_submission(flow):
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, "Selected: University Student PPO (demo), ZIP 95112, English")
    assert t.session["state"] == "coverage_shown" and t.session["plan_id"] == "demo-university-ppo"


async def test_emergency_at_start(flow, fakes):
    t = await flow.handle(None, "chest pain and can't breathe")
    kind, payload, meta = card(t)
    assert kind == "detail" and meta.get("is_terminal") == "true"
    assert "911" in text(t)
    assert t.session["state"] == "emergency"
    assert fakes.calls == ["triage"], "nothing else may run after an emergency"


async def test_emergency_mid_flow(flow, fakes):
    t = await _to_clinics(flow)
    assert t.session["state"] == "clinics_shown"
    fakes.calls.clear()
    t = await flow.handle(t.session, "wait, now I have chest pain and can't breathe")
    assert card(t)[0] == "detail" and "911" in text(t)
    assert t.session["state"] == "emergency"
    assert fakes.calls == ["triage"]


async def test_triage_down_uses_local_rules(fakes):
    fakes.down.add("triage")
    flow = Flow(fakes.services())
    t = await flow.handle(None, "I can't breathe")
    assert t.session["state"] == "emergency" and "911" in text(t)
    assert any("local" in m for m in fakes.logs)
    # non-emergencies still route correctly through the local engine
    t = await flow.handle(None, ANKLE)
    assert card(t)[0] == "form"


async def test_plan_service_down(fakes):
    fakes.down.add("plan")
    flow = Flow(fakes.services())
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, SUBMIT)
    assert card(t) is None and "try again" in text(t).lower()
    assert t.session["state"] == "awaiting_form"


async def test_unknown_plan_reshows_form(flow):
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, json.dumps({"action": "submit_insurance", "plan_id": "nope", "zip": "95112"}))
    assert card(t)[0] == "form" and "couldn't" in text(t).lower()


async def test_care_service_down(fakes):
    fakes.down.add("care")
    flow = Flow(fakes.services())
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, SUBMIT)
    t = await flow.handle(t.session, json.dumps({"action": "find_care", "care_type": "urgent_care"}))
    # no dead end: a fallback card with Try again + telehealth + student health center
    kind, payload, _meta = card(t)
    assert kind == "detail" and "try again" in text(t).lower()
    labels = [c["label"] for c in payload["ctas"]]
    assert labels[0] == "Try again"
    rows = {r["label"] for r in payload["summary_rows"]}
    assert {"Telehealth", "Student health center", "Getting worse?"} <= rows
    assert t.session["state"] == "coverage_shown"
    # Try again works from the fallback card
    fakes.down.discard("care")
    t = await flow.handle(t.session, json.dumps({"action": "find_care", "care_type": "urgent_care"}))
    assert card(t)[0] == "carousel"


async def test_cost_service_down_still_shows_carousel(fakes):
    fakes.down.add("cost")
    flow = Flow(fakes.services())
    t = await _to_clinics(flow)
    kind, payload, _ = card(t)
    assert kind == "carousel" and "Est." not in payload["items"][0]["secondary_text"]


async def test_catalog_down_degrades_form(fakes):
    fakes.down.add("catalog")
    flow = Flow(fakes.services())
    t = await flow.handle(None, ANKLE)
    kind, payload, _ = card(t)
    assert kind == "form" and payload["fields"][0]["name"] == "plan_text"


async def test_reset(flow):
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "reset"}))
    assert t.session == new_session()
    assert "starting over" in text(t).lower()
    t = await flow.handle(t.session, "start over")
    assert t.session == new_session()


async def test_returning_user_skips_form(flow, fakes):
    t = await _to_clinics(flow)
    fakes.calls.clear()
    t = await flow.handle(t.session, "I also have a sore throat now")
    kind, payload, _ = card(t)
    assert kind == "detail" and t.session["state"] == "coverage_shown"
    assert "catalog" not in fakes.calls
    assert t.session["care_type"] == "telehealth"
    assert "earlier" in text(t)


async def test_bad_zip_reshows_form(flow):
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, json.dumps({"action": "submit_insurance", "plan_id": "demo-university-ppo",
                                                 "zip": "abc"}))
    assert card(t)[0] == "form" and "zip" in text(t).lower()
    assert t.session["state"] == "awaiting_form"


async def test_greeting_gets_intro(flow):
    t = await flow.handle(None, "hi")
    assert card(t) is None and "Coverage" in text(t)


async def test_pharmacy_has_no_cost(flow, fakes):
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, SUBMIT)
    t = await flow.handle(t.session, json.dumps({"action": "find_care", "care_type": "pharmacy"}))
    assert "care:pharmacy" in fakes.calls and not any(c.startswith("cost") for c in fakes.calls)
    assert card(t)[1]["items"][0]["primary_cta"]["selection"]["action"] == "select_provider"


async def test_verify_disabled_gives_phone_number(flow):
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    assert card(t) is None and "408-555-0100" in text(t)


async def test_verify_enabled_goes_to_review(fakes):
    seen = {}

    async def start(s, p):
        seen["start"] = p.npi
        from common.cards import review_call
        return [review_call(p, s["plan_name"])]

    async def approve(s, p):
        seen["approve"] = p.npi
        from common.cards import text_message
        return [text_message("paying")]

    flow = Flow(fakes.services(verify_enabled=True, start_verification=start, approve_verification=approve))
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    assert card(t)[0] == "review" and t.session["state"] == "awaiting_review"
    t = await flow.handle(t.session, json.dumps({"action": "approve_call", "npi": "1609901222"}))
    assert seen == {"start": "1609901222", "approve": "1609901222"} and t.session["state"] == "paying"


async def test_prose_approval_uses_pending_clinic(fakes):
    # planner prose "Approve & pay $1.99" carries no NPI: fall back to the clinic under review
    seen = {}

    async def start(s, p):
        from common.cards import review_call
        return [review_call(p, s["plan_name"])]

    async def approve(s, p):
        seen["approve"] = p.npi
        from common.cards import text_message
        return [text_message("paying")]

    flow = Flow(fakes.services(verify_enabled=True, start_verification=start, approve_verification=approve))
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    t = await flow.handle(t.session, "Approve & pay $1.99")
    assert seen == {"approve": "1609901222"} and t.session["state"] == "paying"


async def test_cancel_call(fakes):
    async def start(s, p):
        from common.cards import review_call
        return [review_call(p, s["plan_name"])]

    flow = Flow(fakes.services(verify_enabled=True, start_verification=start))
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    t = await flow.handle(t.session, json.dumps({"action": "cancel_call"}))
    assert t.session["state"] == "clinics_shown" and "weren't charged" in text(t)


async def test_selection_not_expected_in_state_is_ignored(flow):
    # a stale "verify" click while the form is open must not act on anything
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    assert t.session["state"] == "awaiting_form" and card(t)[0] == "form"


# ---------------------------------------------------------------- P1 states (paying / calling / done)


def _p1_flow(fakes, *, fail_quote=False):
    async def start(s, p):
        from common.cards import review_call
        return [review_call(p, s["plan_name"])]

    async def approve(s, p):
        # stands in for PaymentsRelay.approve, which mutates the session like this
        from common.cards import text_message
        if fail_quote:
            s["state"] = "clinics_shown"
            s.pop("pending_npi", None)
            return [text_message("Sorry, I couldn't set up the call right now. You weren't charged.")]
        s["call_id"] = "c1"
        s["state"] = "paying"
        return [text_message("Complete the checkout")]

    return Flow(fakes.services(verify_enabled=True, start_verification=start, approve_verification=approve))


async def _to_paying(flow):
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    return await flow.handle(t.session, json.dumps({"action": "approve_call", "npi": "1609901222"}))


async def test_carousel_stores_visit_cost_lines(flow):
    t = await _to_clinics(flow)
    vc = t.session["visit_cost"]
    assert vc["1609901222"].startswith("Est. visit $25")
    assert "if in network" in vc["1487048963"]


async def test_review_card_is_honest_about_demo_line_and_charging(fakes):
    flow = _p1_flow(fakes)
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    kind, payload, meta = card(t)
    rows = {r["label"]: r["value"] for r in payload["summary_rows"]}
    assert kind == "review" and "is_terminal" not in meta
    assert "test line" in rows["Calling"] and "Bay Area Urgent Care" in rows["Calling"]
    assert "AI assistant" in rows["Disclosure"] and "consent" in rows["Disclosure"]
    assert "Never spoken" in rows["Your details"]
    assert "$1.99" in rows["Price"]
    assert "only if the call gets an answer" in rows["If it fails"] and "pay $0" in rows["If it fails"]


async def test_approve_moves_to_paying(fakes):
    t = await _to_paying(_p1_flow(fakes))
    assert t.session["state"] == "paying" and t.session["call_id"] == "c1"


async def test_quote_failure_returns_to_clinics(fakes):
    t = await _to_paying(_p1_flow(fakes, fail_quote=True))
    assert t.session["state"] == "clinics_shown" and "weren't charged" in text(t)


@pytest.mark.parametrize("state", ["paying", "calling"])
async def test_stale_card_click_while_call_in_progress(fakes, state):
    flow = _p1_flow(fakes)
    t = await _to_paying(flow)
    t.session["state"] = state
    for click in ({"action": "verify", "npi": "1487048963"}, {"action": "find_care"}, {"action": "approve_call", "npi": "1609901222"}):
        t2 = await flow.handle(t.session, json.dumps(click))
        assert t2.session["state"] == state and "in progress" in text(t2)


@pytest.mark.parametrize("state", ["paying", "calling", "done"])
async def test_reset_allowed_in_every_new_state(fakes, state):
    flow = _p1_flow(fakes)
    t = await _to_paying(flow)
    t.session["state"] = state
    t2 = await flow.handle(t.session, json.dumps({"action": "reset"}))
    assert t2.session == new_session()


async def test_emergency_still_wins_while_calling(fakes):
    flow = _p1_flow(fakes)
    t = await _to_paying(flow)
    t.session["state"] = "calling"
    t2 = await flow.handle(t.session, "now I have chest pain and can't breathe")
    assert t2.session["state"] == "emergency" and card(t2)[0] == "detail"


async def test_done_state_can_pick_another_clinic(fakes):
    flow = _p1_flow(fakes)
    t = await _to_paying(flow)
    t.session["state"] = "done"
    t2 = await flow.handle(t.session, json.dumps({"action": "find_care"}))
    assert t2.session["state"] == "clinics_shown" and card(t2)[0] == "carousel"


# --- Stale card clicks (review, 2026-12-05) -----------------------------------------------


async def test_old_verify_click_before_clinics_does_not_replay_the_flow(flow, fakes):
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, SUBMIT)  # coverage_shown
    before = list(fakes.calls)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    assert "earlier card" in text(t)
    assert t.session["state"] == "coverage_shown"
    assert card(t)[1]["title"] == "Your coverage in plain English"  # current card re-sent
    assert "Using the plan and ZIP you gave earlier" not in text(t)  # not treated as a new symptom
    assert [c for c in fakes.calls[len(before):] if c.startswith("care")] == [], "no search was started"


async def test_click_on_a_clinic_from_an_old_carousel_is_stale(flow):
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "select_provider", "npi": "9999999999"}))
    assert "earlier card" in text(t)
    assert card(t)[0] == "carousel" and t.session["state"] == "clinics_shown"


async def test_old_find_care_click_while_filling_the_form_resends_the_form(flow):
    t = await flow.handle(None, ANKLE)  # awaiting_form, no plan yet
    t = await flow.handle(t.session, json.dumps({"action": "find_care", "care_type": "urgent_care"}))
    assert "earlier card" in text(t)
    assert card(t)[0] == "form" and t.session["state"] == "awaiting_form"


async def test_old_click_after_emergency_does_not_resume_routing(flow, fakes):
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, "chest pain and can't breathe")
    assert t.session["state"] == "emergency"
    n = len(fakes.calls)
    t = await flow.handle(t.session, json.dumps({"action": "select_provider", "npi": "1609901222"}))
    assert "earlier card" in text(t) and "911" in text(t)
    assert fakes.calls[n:] == ["triage"], "nothing but triage may run"


async def test_resubmitting_the_insurance_form_later_still_works(flow):
    t = await _to_clinics(flow)
    other = json.dumps({"action": "submit_insurance", "plan_id": "demo-campus-hmo", "zip": "95112", "language": "en"})
    t = await flow.handle(t.session, other)
    assert t.session["plan_id"] == "demo-campus-hmo" and t.session["state"] == "coverage_shown"


async def test_free_text_is_never_treated_as_stale(flow):
    t = await flow.handle(None, ANKLE)
    t = await flow.handle(t.session, SUBMIT)
    t = await flow.handle(t.session, "actually I also have a sore throat")
    assert "earlier card" not in text(t)


async def test_switching_clinics_while_review_card_is_open(fakes):
    flow = _p1_flow(fakes)
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    assert t.session["state"] == "awaiting_review"
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1487048963"}))
    assert card(t)[0] == "review" and t.session["pending_npi"] == "1487048963"
    assert "earlier card" not in text(t)


async def test_stale_click_during_review_resends_the_review_card(fakes):
    flow = _p1_flow(fakes)
    t = await _to_clinics(flow)
    t = await flow.handle(t.session, json.dumps({"action": "verify", "npi": "1609901222"}))
    t = await flow.handle(t.session, json.dumps({"action": "find_care", "care_type": "urgent_care"}))
    assert "earlier card" in text(t)
    assert card(t)[0] == "review" and t.session["state"] == "awaiting_review"
