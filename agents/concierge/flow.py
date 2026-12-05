"""Concierge conversation flow: a deterministic state machine over a session dict.

Pure logic with injected Services, so tests can drive the whole conversation without a
network. agent.py supplies real Services that hire the specialist agents.

States: start -> awaiting_form -> coverage_shown -> clinics_shown
        (P1) -> awaiting_review -> paying -> calling -> done | clinics_shown ;  any -> emergency (stop)
paying/calling are advanced by the payment relay (payments_relay.py), not by chat text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from uagents_core.contrib.protocols.chat import ChatMessage

from common import cards
from common.cards import display_name
from common.models import (
    Benefits,
    CareResults,
    CareSearchRequest,
    CostEstimate,
    CostRequest,
    PlanCatalog,
    PlanRequest,
    PlanResponse,
    Provider,
    TriageRequest,
    TriageResult,
)
from common.selection import Selection, SelectionContext, parse_selection
from common.triage import evaluate as local_triage

EXPECTING: dict[str, set[str]] = {
    "start": set(),
    "awaiting_form": {"submit_insurance"},
    "coverage_shown": {"find_care"},
    "clinics_shown": {"verify", "select_provider", "find_care"},
    # tapping a different clinic on the carousel while the review card is open switches clinics
    "awaiting_review": {"approve_call", "cancel_call", "verify", "select_provider"},
    "paying": set(),  # waiting for the user's CommitPayment (payment protocol, not chat)
    "calling": set(),  # waiting for the Call Verifier's result
    "done": {"find_care", "verify", "select_provider"},
}
IN_PROGRESS = {"paying", "calling"}
CALL_IN_PROGRESS = (
    "Your verification call is in progress. I'll post the result here as soon as it's done. "
    "Type 'start over' if you want to begin a new search."
)
ALWAYS = {"reset", "edit_insurance"}
# a (re)submitted insurance form is always welcome, except mid-payment/call
ANYTIME_OUTSIDE_CALL = {"submit_insurance"}
STALE_NOTE = "That button is from an earlier card, so I didn't act on it. Here's where we are now."
GREETING = re.compile(r"^\s*(hi|hello|hey|yo|help|start|what can you do\??|who are you\??)\s*[.!]?\s*$", re.I)
INTRO = (
    "Hi! I'm Coverage. I help international students use their US health insurance. "
    "Tell me what's going on (for example: 'I twisted my ankle and it's swollen') and I'll find the right "
    "type of care, explain what your plan covers, show nearby in-network options with estimated costs, "
    "and, if you want, phone the clinic to confirm they take your plan. "
    "If this is an emergency, call 911 now."
)


@dataclass
class Services:
    """Async calls to the specialists. Each returns None on timeout / unreachable."""

    triage: Callable[[TriageRequest], Awaitable[Optional[TriageResult]]]
    catalog: Callable[[], Awaitable[Optional[PlanCatalog]]]
    plan: Callable[[PlanRequest], Awaitable[Optional[PlanResponse]]]
    care: Callable[[CareSearchRequest], Awaitable[Optional[CareResults]]]
    cost: Callable[[CostRequest], Awaitable[Optional[CostEstimate]]]
    log: Callable[[str], None] = lambda _m: None
    verify_enabled: bool = False
    start_verification: Optional[Callable[[dict, Provider], Awaitable[list[ChatMessage]]]] = None
    approve_verification: Optional[Callable[[dict, Provider], Awaitable[list[ChatMessage]]]] = None


@dataclass
class Turn:
    session: dict[str, Any]
    replies: list[ChatMessage] = field(default_factory=list)


def new_session() -> dict[str, Any]:
    return {"state": "start", "care_type": "urgent_care", "services": ["urgent_care"]}


class Flow:
    def __init__(self, svc: Services):
        self.svc = svc

    # ------------------------------------------------------------ entry
    async def handle(self, session: dict[str, Any] | None, text: str) -> Turn:
        s = dict(session or new_session())

        # 1) Safety first: deterministic triage on EVERY message, before anything else.
        tri = await self.svc.triage(TriageRequest(text=text))
        if tri is None:
            self.svc.log("triage guard unreachable; using local rule engine")
            tri = local_triage(text)
        if tri.emergency:
            s["state"] = "emergency"
            self.svc.log(f"emergency card sent rule={tri.rule_id}")
            return Turn(s, [cards.detail_emergency(tri.category)])

        # 2) Card selection?
        expecting = EXPECTING.get(s.get("state", "start"), set()) | ALWAYS
        ctx = SelectionContext(
            plans=[(p["plan_id"], p["plan_name"]) for p in s.get("plans", [])],
            providers=[(p["npi"], p["name"]) for p in s.get("providers", [])],
            expecting=expecting,
        )
        sel = parse_selection(text, ctx)
        state = s.get("state", "start")
        if sel and state not in IN_PROGRESS:
            expecting = expecting | ANYTIME_OUTSIDE_CALL
        if sel and sel.action in expecting and self._fresh(s, sel):
            return await self._dispatch(s, sel)
        if sel and state in IN_PROGRESS:
            # a stale card click while paying/calling: don't start anything new
            return Turn(s, [cards.text_message(CALL_IN_PROGRESS)])
        if sel and self._is_card_click(sel):
            # a button from an earlier card: don't replay the flow, re-send where we are
            self.svc.log(f"stale selection action={sel.action} state={state}")
            return await self._resend_current(s)

        # 3) Free text: greeting, or a new care request.
        if GREETING.match(text) and s.get("state") in ("start", "emergency", None):
            return Turn(s, [cards.text_message(INTRO)])
        s["care_type"] = tri.care_type
        s["services"] = tri.likely_services or [tri.care_type]
        if s.get("plan_id") and s.get("zip"):
            return await self._show_coverage(s, note="Using the plan and ZIP you gave earlier. ")
        return await self._show_form(s)

    # ------------------------------------------------------------ stale clicks
    @staticmethod
    def _is_card_click(sel: Selection) -> bool:
        """JSON is always a card click; prose counts only when it names an on-card item (npi / plan)."""
        return sel.source == "json" or bool(sel.get("npi") or sel.get("plan_id"))

    @staticmethod
    def _fresh(s: dict, sel: Selection) -> bool:
        """A clinic button is fresh only if that clinic is on the CURRENT carousel."""
        if sel.action in ("verify", "select_provider") and sel.get("npi"):
            return any(str(p["npi"]) == str(sel.get("npi")) for p in s.get("providers", []))
        return True

    async def _resend_current(self, s: dict) -> Turn:
        note = cards.text_message(STALE_NOTE)
        state = s.get("state", "start")
        if state == "awaiting_form":
            t = await self._show_form(s)
        elif state == "coverage_shown":
            t = await self._show_coverage(s)
        elif state in ("clinics_shown", "done") and s.get("providers"):
            t = await self._find_care(s, s.get("last_care_type") or s.get("care_type", "urgent_care"))
        elif state == "awaiting_review" and self.svc.start_verification is not None:
            p = self._provider(s, s.get("pending_npi"))
            if p is None:
                s["state"] = "clinics_shown"
                return await self._resend_current(s)
            t = Turn(s, await self.svc.start_verification(s, p))
        else:  # start / emergency: nothing to resume
            return Turn(s, [note, cards.text_message(INTRO)])
        t.replies.insert(0, note)
        return t

    # ------------------------------------------------------------ actions
    async def _dispatch(self, s: dict, sel: Selection) -> Turn:
        a = sel.action
        if a == "reset":
            return Turn(new_session(), [cards.text_message("Okay, starting over. What's going on?")])
        if a == "edit_insurance":
            return await self._show_form(s)
        if a == "submit_insurance":
            return await self._submit_insurance(s, sel)
        if a == "find_care":
            return await self._find_care(s, sel.get("care_type") or s.get("care_type", "urgent_care"))
        if a in ("verify", "select_provider", "approve_call"):
            npi = sel.get("npi") or (s.get("pending_npi") if a == "approve_call" else None)
            p = self._provider(s, npi)
            if p is None:
                return Turn(s, [cards.text_message("Which clinic? Tap one of the options on the card.")])
            if a == "select_provider" or not self.svc.verify_enabled or self.svc.start_verification is None:
                msg = f"{display_name(p.name)}: {p.address}, {p.city}. Phone {p.phone or 'n/a'}. Directions: {p.maps_url}"
                if a == "verify":
                    msg = "Phone verification isn't switched on yet. You can call them yourself: " + msg
                return Turn(s, [cards.text_message(msg)])
            if a == "verify":
                s["state"] = "awaiting_review"
                s["pending_npi"] = p.npi  # replaces any earlier pending clinic
                return Turn(s, await self.svc.start_verification(s, p))
            if self.svc.approve_verification is None or s.get("pending_npi") != p.npi:
                return Turn(s, [cards.text_message("Please confirm the call from the review card first.")])
            s["state"] = "paying"
            return Turn(s, await self.svc.approve_verification(s, p))
        if a == "cancel_call":
            s["state"] = "clinics_shown"
            s.pop("pending_npi", None)
            return Turn(s, [cards.text_message("Cancelled. No call was placed and you weren't charged.")])
        return Turn(s, [cards.text_message("Sorry, I didn't catch that. Type 'start over' to begin again.")])

    async def _show_form(self, s: dict) -> Turn:
        cat = await self.svc.catalog()
        if cat is not None:
            s["plans"] = [p.dict() for p in cat.plans]
        plans = [(p["plan_id"], p["plan_name"]) for p in s.get("plans", [])]
        s["state"] = "awaiting_form"
        return Turn(s, [cards.form_insurance(plans, zip_default=s.get("zip", ""))])

    async def _submit_insurance(self, s: dict, sel: Selection) -> Turn:
        z = str(sel.get("zip") or "").strip()
        if not re.fullmatch(r"\d{5}", z):
            t = await self._show_form(s)
            t.replies.insert(0, cards.text_message("I need a 5-digit US ZIP code to find care near you."))
            return t
        req = PlanRequest(plan_id=sel.get("plan_id"), free_text=sel.get("plan_text") or sel.get("plan"))
        resp = await self.svc.plan(req)
        if resp is None:
            return Turn(s, [cards.text_message("The plan service isn't responding right now. Please try again in a moment.")])
        if not resp.ok or resp.benefits is None:
            t = await self._show_form(s)
            t.replies.insert(0, cards.text_message(resp.error or "I couldn't find that plan."))
            return t
        s.update(
            plan_id=resp.benefits.plan_id,
            plan_name=resp.benefits.plan_name,
            benefits=resp.benefits.dict(),
            zip=z,
            language=sel.get("language") or "en",
            deductible_met=float(sel.get("deductible_met") or 0.0),
        )
        return await self._show_coverage(s)

    async def _benefits(self, s: dict) -> Benefits | None:
        if s.get("benefits"):
            return Benefits.parse_obj(s["benefits"])
        resp = await self.svc.plan(PlanRequest(plan_id=s.get("plan_id")))
        if resp and resp.ok and resp.benefits:
            s["benefits"] = resp.benefits.dict()
            return resp.benefits
        return None

    async def _show_coverage(self, s: dict, note: str = "") -> Turn:
        b = await self._benefits(s)
        if b is None:
            return await self._show_form(s)
        s["state"] = "coverage_shown"
        msg = cards.detail_coverage(b, s.get("care_type", "urgent_care"), s["zip"], s.get("deductible_met", 0.0))
        replies = [cards.text_message(note.strip())] if note else []
        return Turn(s, replies + [msg])

    async def _find_care(self, s: dict, care_type: str) -> Turn:
        if not s.get("zip") or not s.get("plan_id"):
            return await self._show_form(s)
        if care_type == "telehealth":
            care_type = "urgent_care"  # telehealth has no location; offer in-person options too
        res = await self.svc.care(CareSearchRequest(zip=s["zip"], care_type=care_type, plan_id=s["plan_id"]))
        if res is None or not res.ok or not res.providers:
            # No dead ends: offer telehealth / student health center / retry instead of plain text.
            reason = "The care finder isn't responding right now." if res is None else (
                res.error or "I couldn't find providers nearby."
            )
            self.svc.log("care search failed; fallback card")
            s["state"] = "coverage_shown"  # Try again / Find a pharmacy are find_care selections
            return Turn(s, [cards.detail_care_unavailable(await self._benefits(s), care_type, s["zip"], reason)])
        est = None
        if care_type != "pharmacy":
            b = await self._benefits(s)
            services = s.get("services") if care_type == s.get("care_type") else [care_type]
            if b is not None:
                est = await self.svc.cost(
                    CostRequest(services=services or [care_type], benefits=b, deductible_met=s.get("deductible_met", 0.0))
                )
                if est is None:
                    self.svc.log("cost estimator unreachable; carousel without costs")
        s["providers"] = [p.dict() for p in res.providers]
        s["last_care_type"] = care_type
        s["visit_cost"] = cards.cost_lines(res.providers, est, care_type)  # repeated on the verified card
        s["state"] = "clinics_shown"
        msg = cards.carousel_clinics(
            res.providers, est, care_type, s["zip"], degraded=res.degraded, verify_enabled=self.svc.verify_enabled
        )
        return Turn(s, [msg])

    @staticmethod
    def _provider(s: dict, npi: Any) -> Provider | None:
        for p in s.get("providers", []):
            if str(p["npi"]) == str(npi):
                return Provider.parse_obj(p)
        return None
