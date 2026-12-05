"""ASI:One interactive card builders. The ONLY place card JSON is made.

Schema reference: https://docs.agentverse.ai/documentation/advanced-usages/predefined-card-schemas
Every builder returns a ChatMessage = TextContent narration + exactly one MetadataContent.
Payloads are validated here (validate_payload) so a schema slip fails a test instead of
silently degrading to plain text in ASI:One.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Iterable
from uuid import uuid4
from zoneinfo import ZoneInfo

from uagents_core.contrib.protocols.chat import ChatMessage, MetadataContent, TextContent

from common.models import Benefits, CostEstimate, Provider

MAX_PAYLOAD_BYTES = 64 * 1024
MAX_DEPTH = 8
CARD_KINDS = {"carousel", "detail", "form", "review", "custom"}
FIELD_KINDS = {"text", "number", "email", "select", "checkbox"}
BADGE_VARIANTS = {"info", "success", "warning", "danger"}

LANGUAGES = [("en", "English"), ("hi", "Hindi"), ("zh", "Mandarin"), ("es", "Spanish")]

STATUS_BADGE = {
    "verified_in": ("Verified today", "success"),
    "listed": ("Listed in network (demo directory)", "info"),
    "unverified": ("Unverified network", "warning"),
    "verified_out": ("Out of network (verified)", "danger"),
}

CARE_LABEL = {
    "urgent_care": "urgent care",
    "clinic": "clinic",
    "pharmacy": "pharmacy",
    "telehealth": "telehealth",
    "er": "emergency room",
}


class CardError(ValueError):
    pass


# ---------------------------------------------------------------- validation


def _element_depth(el: Any) -> int:
    """Element levels in a custom card tree. A leaf element is 1 level.

    Children live in `children`, or in `items[*].children` (accordion and list).
    """
    if not isinstance(el, dict):
        return 0
    kids: list = list(el.get("children") or [])
    for it in el.get("items") or []:
        if isinstance(it, dict):
            kids.extend(it.get("children") or [])
    return 1 + max((_element_depth(k) for k in kids), default=0)


def _req(obj: dict, key: str, typ: type | tuple, where: str) -> Any:
    if key not in obj:
        raise CardError(f"{where}: missing '{key}'")
    if not isinstance(obj[key], typ):
        raise CardError(f"{where}: '{key}' has wrong type {type(obj[key]).__name__}")
    return obj[key]


def _cta(c: Any, where: str) -> None:
    if not isinstance(c, dict):
        raise CardError(f"{where}: cta must be an object")
    if not _req(c, "label", str, where):
        raise CardError(f"{where}: empty label")
    _req(c, "selection", dict, where)
    if "primary" in c and not isinstance(c["primary"], bool):
        raise CardError(f"{where}: primary must be bool")


def _rows(rows: Any, where: str) -> None:
    if not isinstance(rows, list):
        raise CardError(f"{where}: summary_rows must be a list")
    for i, r in enumerate(rows):
        _req(r, "label", str, f"{where}[{i}]")
        _req(r, "value", str, f"{where}[{i}]")


def validate_payload(kind: str, p: dict) -> None:
    if kind not in CARD_KINDS:
        raise CardError(f"unknown card_kind {kind}")
    if not isinstance(p, dict):
        raise CardError("payload must be an object")
    if "data" in p and len(p) == 1:
        raise CardError("payload wrapped in an extra envelope")
    if kind == "carousel":
        _req(p, "title", str, "carousel")
        items = _req(p, "items", list, "carousel")
        if not items:
            raise CardError("carousel: no items")
        ids = set()
        for i, it in enumerate(items):
            w = f"carousel.items[{i}]"
            ids.add(_req(it, "id", str, w))
            _req(it, "title", str, w)
            for b in it.get("badges", []):
                _req(b, "label", str, w + ".badge")
                if b.get("variant") not in BADGE_VARIANTS:
                    raise CardError(f"{w}: bad badge variant {b.get('variant')}")
            _cta(_req(it, "primary_cta", dict, w), w + ".primary_cta")
        if len(ids) != len(items):
            raise CardError("carousel: duplicate item ids")
    elif kind == "detail":
        _req(p, "title", str, "detail")
        _rows(_req(p, "summary_rows", list, "detail"), "detail.summary_rows")
        for i, c in enumerate(p.get("ctas", [])):
            _cta(c, f"detail.ctas[{i}]")
        if "sub_options" in p:
            so = p["sub_options"]
            _req(so, "name", str, "detail.sub_options")
            if so.get("kind") != "radio" or not so.get("choices"):
                raise CardError("detail.sub_options: needs kind=radio and choices")
    elif kind == "form":
        _req(p, "title", str, "form")
        fields = _req(p, "fields", list, "form")
        names = set()
        for i, f in enumerate(fields):
            w = f"form.fields[{i}]"
            names.add(_req(f, "name", str, w))
            _req(f, "label", str, w)
            if _req(f, "kind", str, w) not in FIELD_KINDS:
                raise CardError(f"{w}: bad kind {f['kind']}")
            if f["kind"] == "select":
                opts = _req(f, "options", list, w)
                if not opts:
                    raise CardError(f"{w}: select needs non-empty options")
                for o in opts:
                    _req(o, "value", str, w + ".option")
                    _req(o, "label", str, w + ".option")
        if len(names) != len(fields):
            raise CardError("form: duplicate field names")
        _cta(_req(p, "submit_cta", dict, "form"), "form.submit_cta")
    elif kind == "review":
        _req(p, "title", str, "review")
        _rows(_req(p, "summary_rows", list, "review"), "review.summary_rows")
        _cta(_req(p, "approve_cta", dict, "review"), "review.approve_cta")
        _cta(_req(p, "reject_cta", dict, "review"), "review.reject_cta")
    elif kind == "custom":
        _req(p, "root", dict, "custom")
    if kind == "custom" and _element_depth(p["root"]) > MAX_DEPTH:
        raise CardError(f"custom tree exceeds {MAX_DEPTH} element levels")


def card_metadata(kind: str, payload: dict, *, terminal: bool = False, width: int = 540) -> dict[str, str]:
    validate_payload(kind, payload)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise CardError("card_payload exceeds 64 KB")
    meta = {
        "card_protocol_version": "1",
        "requires_card_interaction": "true",
        "card_kind": kind,
        "card_payload": encoded,
        "preferred_drawer_width_px": str(max(320, min(800, width))),
    }
    if terminal:
        meta["is_terminal"] = "true"
    return meta


def text_message(text: str) -> ChatMessage:
    return ChatMessage(
        timestamp=datetime.now(timezone.utc),
        msg_id=uuid4(),
        content=[TextContent(type="text", text=text)],
    )


def card_message(narration: str, kind: str, payload: dict, *, terminal: bool = False) -> ChatMessage:
    return ChatMessage(
        timestamp=datetime.now(timezone.utc),
        msg_id=uuid4(),
        content=[
            TextContent(type="text", text=narration),
            MetadataContent(type="metadata", metadata=card_metadata(kind, payload, terminal=terminal)),
        ],
    )


# Students are shown times in the demo's home timezone, never raw UTC ("17:42" means nothing to them).
DISPLAY_TZ = "America/Los_Angeles"


def local_time(iso: str | None) -> str:
    """'2026-12-05T17:42:00+00:00' -> '9:42 AM PST'. Falls back to labeled UTC if tz data is missing."""
    if not iso:
        return ""
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    try:
        t = t.astimezone(ZoneInfo(DISPLAY_TZ))
    except Exception:  # noqa: BLE001  (no tzdata on this machine)
        return f"{t.astimezone(timezone.utc):%H:%M} UTC"
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} {t.tzname()}"


def _money(x: float) -> str:
    return f"${x:,.0f}" if float(x).is_integer() else f"${x:,.2f}"


def money_range(lo: float, hi: float) -> str:
    return _money(lo) if round(lo) == round(hi) else f"{_money(lo)}–{_money(hi)}"


_SMALL = {"of", "and", "the", "at", "for", "in", "on", "a"}
_KEEP_UPPER = {"llc", "pc", "md", "do", "np", "us", "usa", "cvs", "ii", "iii", "inc."}


def display_name(name: str) -> str:
    """'BAY AREA URGENT CARE, INC.' -> 'Bay Area Urgent Care, Inc.' (registry names are ALL CAPS)."""
    out = []
    for i, w in enumerate(name.split()):
        core = w.lower()
        bare = core.strip(",.")
        if i and bare in _SMALL:
            out.append(core)
        elif bare in _KEEP_UPPER and bare not in {"inc."}:
            out.append(w.upper())
        else:
            out.append(core[:1].upper() + core[1:])
    return " ".join(out)


# ---------------------------------------------------------------- builders


def form_insurance(plans: Iterable[tuple[str, str]], *, zip_default: str = "") -> ChatMessage:
    plans = list(plans)
    plan_field: dict[str, Any]
    if plans:
        plan_field = {
            "name": "plan_id",
            "kind": "select",
            "label": "Your student health plan",
            "required": True,
            "options": [{"value": pid, "label": name} for pid, name in plans],
        }
    else:  # Plan Reader unreachable: degrade to free text
        plan_field = {"name": "plan_text", "kind": "text", "label": "Your plan name", "required": True}
    payload = {
        "title": "Your insurance",
        "fields": [
            plan_field,
            {"name": "zip", "kind": "text", "label": "Your current ZIP code (5 digits)", "required": True},
            {
                "name": "language",
                "kind": "select",
                "label": "Preferred language",
                "options": [{"value": v, "label": lbl} for v, lbl in LANGUAGES],
            },
            {
                "name": "deductible_met",
                "kind": "number",
                "label": "Deductible paid so far this year, in $ (optional: leave blank if unsure)",
            },
        ],
        "submit_cta": {"label": "Show my coverage", "selection": {"action": "submit_insurance"}},
    }
    narration = (
        "This doesn't sound like an emergency, so let's find you the right care. "
        "Pick your student plan and enter your ZIP code. Use demo data only: never enter a real member ID."
    )
    if zip_default:
        narration += f" (Last time you used ZIP {zip_default}.)"
    return card_message(narration, "form", payload)


def describe_benefit(b: Benefits, key: str) -> str:
    """In-network cost of one service in plain words, e.g. '$25 copay', '20% after deductible'."""
    s = b.in_network.get(key)
    if s is None:
        return "Not listed"
    if s.kind == "free":
        return "$0"
    if s.kind == "not_covered":
        return "Not covered"
    if s.kind == "copay":
        return _money(s.copay) + (" after deductible" if s.deductible_applies else " copay")
    pct = f"{s.coinsurance_pct * 100:.0f}%"
    return pct + (" after deductible" if s.deductible_applies else " coinsurance")


# Button text must stay short: ASI:One puts all of a card's buttons in one row, so a long label is
# clipped (a 28-char "Find telehealth near 95112" was cut off on both sides). Keep each label <= 16 chars.
FIND_LABEL = {
    "urgent_care": "Find urgent care",
    "clinic": "Find a clinic",
    "telehealth": "Find telehealth",
    "er": "Find an ER",
}
MAX_BUTTON_CHARS = 16

# Which benefit line answers "what will this recommended kind of care cost me?"
BENEFIT_FOR_CARE = {
    "urgent_care": "urgent_care",
    "clinic": "pcp",
    "telehealth": "telehealth",
    "er": "er",
    "pharmacy": "generic_rx",
}
BENEFIT_LABEL = {
    "urgent_care": "Urgent care",
    "pcp": "Clinic / primary care",
    "telehealth": "Telehealth",
    "er": "Emergency room",
    "generic_rx": "Pharmacy (generic prescription)",
}


def detail_coverage(
    b: Benefits, care_type: str, zip_code: str, deductible_met: float = 0.0, *, standalone: bool = False
) -> ChatMessage:
    """standalone=True: hired directly (e.g. Plan Reader alone), so informational only, no flow CTAs."""
    def describe(key: str) -> str:
        return describe_benefit(b, key)

    left = max(0.0, b.deductible - deductible_met)
    deductible = (
        f"{_money(left)} still to pay (of {_money(b.deductible)})"
        if left > 0
        else f"None left: you've met your {_money(b.deductible)} deductible"
    )
    rows = [{"label": "Your plan", "value": b.plan_name}]
    best_key = BENEFIT_FOR_CARE.get(care_type)
    if best_key and best_key in b.in_network:
        rows.append({"label": "Best fit for you", "value": f"{BENEFIT_LABEL[best_key]} ({describe(best_key)})"})
    rows += [
        {"label": "Deductible left", "value": deductible},
        {"label": "How to read this", "value": "The prices below assume an in-network provider."},
        {"label": "Student health center", "value": describe("student_health_center")},
        {"label": "Telehealth", "value": describe("telehealth")},
        {"label": "Urgent care", "value": describe("urgent_care")},
        {"label": "Emergency room", "value": describe("er")},
        {"label": "X-rays (extra, if needed)", "value": describe("xray")},
        {"label": "Out-of-pocket max", "value": f"{_money(b.oop_max)}, the most you'd pay in a year for covered care"},
    ]
    for line in b.plain_english[:3]:
        rows.append({"label": "Good to know", "value": line})
    if b.is_demo:
        rows.append({"label": "Demo plan", "value": "Illustrative summary, not a real insurer document."})
    label = CARE_LABEL.get(care_type, "care")
    if standalone:
        payload = {"title": "Your coverage in plain English", "summary_rows": rows}
        return card_message(f"Here's what {b.plan_name} covers.", "detail", payload, terminal=True)
    ctas = [
        {
            "label": FIND_LABEL.get(care_type, "Find care"),
            "selection": {"action": "find_care", "care_type": care_type},
            "primary": True,
        }
    ]
    if care_type != "pharmacy":
        ctas.append({"label": "Find a pharmacy", "selection": {"action": "find_care", "care_type": "pharmacy"}})
    ctas += [
        {"label": "Change plan", "selection": {"action": "edit_insurance"}},
        {"label": "Start over", "selection": {"action": "reset"}},
    ]
    payload = {"title": "Your coverage in plain English", "summary_rows": rows, "ctas": ctas}
    narration = f"Here's what your plan covers. I recommend {label} for what you described. I'll search near ZIP {zip_code}."
    if care_type == "telehealth":
        narration += " A telehealth visit is usually the cheapest and fastest option for this."
    return card_message(narration, "detail", payload)


# Accurate, not reassuring: many plans sold to international students are not ACA-compliant,
# so we never promise that a specific plan covers the visit.
EMERGENCY_COST_NOTE = (
    "Don't let cost stop you. Most plans must cover emergency care at in-network rates, "
    "even at an out-of-network ER. Sort out insurance later."
)
POISON_CONTROL = "1-800-222-1222"
RAINN_HOTLINE = "800-656-4673 (800-656-HOPE)"


def detail_emergency(category: str | None) -> ChatMessage:
    if category == "mental_health":
        rows = [
            {"label": "Right now", "value": "Call or text 988 (Suicide & Crisis Lifeline), 24/7, free."},
            {"label": "In danger?", "value": "Call 911 or go to the nearest emergency room."},
            {"label": "Cost", "value": "Don't let cost stop you. 988 is free, and emergency care comes first."},
        ]
        text = (
            "What you're describing sounds serious, and you deserve help right now. "
            "Please call or text 988 (Suicide & Crisis Lifeline), or call 911 if you're in immediate danger."
        )
        title = "Get help now: call or text 988"
    elif category == "poisoning":
        rows = [
            {"label": "Do this now", "value": "Call 911 if they're very drowsy, confused, having trouble breathing or not waking up."},
            {"label": "Poison Control", "value": f"Call {POISON_CONTROL}: free, 24/7, they'll tell you exactly what to do."},
            {"label": "Bring", "value": "The bottle or package, so they know what was taken and how much."},
            {"label": "If it was on purpose", "value": "Call or text 988 (Suicide & Crisis Lifeline) too. You deserve support."},
            {"label": "Cost", "value": EMERGENCY_COST_NOTE},
        ]
        text = (
            "⚠️ This could be a poisoning or overdose, which can be serious even if you feel okay right now. "
            f"Call 911, or Poison Control at {POISON_CONTROL} (free, 24/7). Don't wait for symptoms."
        )
        title = "🚨 Call 911 or Poison Control now"
    elif category == "sexual_assault":
        rows = [
            {"label": "In danger now?", "value": "Call 911."},
            {"label": "Talk to someone", "value": f"RAINN National Sexual Assault Hotline: {RAINN_HOTLINE}, free, confidential, 24/7."},
            {"label": "Medical care", "value": "An emergency room can treat injuries, prevent pregnancy and STIs, and do a forensic exam."},
            {"label": "Forensic exam", "value": "Free in the US, and you don't have to report to police to get one. Best within 5 days."},
            {"label": "It's your choice", "value": "You decide what happens next. None of this is your fault."},
        ]
        text = (
            "I'm so sorry this happened. You're not alone, and it's not your fault. "
            f"If you're in danger, call 911. You can talk to a trained advocate any time at {RAINN_HOTLINE}."
        )
        title = "You're not alone: help is available now"
    else:
        rows = [
            {"label": "Do this now", "value": "Call 911 or go to the nearest emergency room."},
            {"label": "Don't drive yourself", "value": "If symptoms are severe, ask someone to call 911 for you."},
            {"label": "Cost", "value": EMERGENCY_COST_NOTE},
        ]
        text = (
            "⚠️ This could be a medical emergency. Call 911 now or go to the nearest emergency room. "
            "I can't help with this in chat, and you shouldn't wait."
        )
        title = "🚨 Call 911 now"
    payload = {"title": title, "summary_rows": rows}
    return card_message(text, "detail", payload, terminal=True)


SERVICE_SHORT = {
    "urgent_care": "visit",
    "pcp": "visit",
    "specialist": "visit",
    "telehealth": "visit",
    "er": "ER visit",
    "xray": "X-ray",
    "generic_rx": "prescription",
}


def _cost_line(est: CostEstimate | None, status: str, care_type: str) -> str:
    """Visit cost first (matches the plan's copay); extras like X-rays labeled 'if needed'."""
    if not est or not est.ok:
        return ""
    if not est.in_network_items:  # no per-service breakdown: fall back to totals
        tin = money_range(est.in_network_low, est.in_network_high)
        tout = money_range(est.out_of_network_low, est.out_of_network_high)
        if status in ("verified_in", "listed"):
            return f"Est. {tin}"
        if status == "verified_out":
            return f"Est. {tout} (out of network)"
        return f"Est. {tin} if in network, {tout} if not"

    def pick(items):
        visit = next((i for i in items if i.service == care_type), items[0])
        return visit, [i for i in items if i is not visit]

    v_in, extras_in = pick(est.in_network_items)
    v_out, extras_out = pick(est.out_of_network_items) if est.out_of_network_items else (None, [])
    if status in ("verified_in", "listed"):
        line, extras = f"Est. visit {money_range(v_in.low, v_in.high)}", extras_in
    elif status == "verified_out" and v_out:
        oon = "not covered out of network" if "not covered" in v_out.explanation else "out of network"
        line, extras = f"Est. visit {money_range(v_out.low, v_out.high)} ({oon})", extras_out
    else:
        line = f"Est. visit {money_range(v_in.low, v_in.high)} if in network"
        if v_out:
            nc = " (not covered)" if "not covered" in v_out.explanation else ""
            line += f", {money_range(v_out.low, v_out.high)} if not{nc}"
        extras = extras_in
    for e in extras:
        line += f" · {SERVICE_SHORT.get(e.service, e.service)} if needed: +{money_range(e.low, e.high)}"
    return line


def carousel_clinics(
    providers: list[Provider],
    estimate: CostEstimate | None,
    care_type: str,
    zip_code: str,
    *,
    degraded: list[str] | None = None,
    verify_enabled: bool = True,
) -> ChatMessage:
    items = []
    for p in providers:
        label, variant = STATUS_BADGE.get(p.network_status, STATUS_BADGE["unverified"])
        if p.network_status == "verified_in" and p.verified_at and local_time(p.verified_at):
            label = f"Verified today {local_time(p.verified_at)}"
        badges = [{"label": label, "variant": variant}]
        if p.open_now is True:
            badges.append({"label": "Open now", "variant": "success"})
        # Subtitle = where it is (distance, address, hours). Secondary line = what you'd pay.
        sub = []
        if p.distance_mi is not None:
            sub.append("In your ZIP area" if p.distance_mi < 0.5 else f"~{p.distance_mi:.1f} mi")
        addr = f"{p.address}, {p.city}".strip(", ")
        if addr:
            sub.append(addr)
        if p.hours:
            sub.append(p.hours)
        cost = _cost_line(estimate, p.network_status, care_type) if care_type != "pharmacy" else ""
        if care_type == "pharmacy" or not verify_enabled:
            cta = {"label": "Get phone & directions", "selection": {"action": "select_provider", "npi": p.npi}}
        else:
            cta = {"label": "Verify by phone ($1.99)", "selection": {"action": "verify", "npi": p.npi}}
        item = {
            "id": p.npi,
            "title": display_name(p.name),
            "subtitle": " · ".join(sub) or "Call to confirm the address and hours",
            "badges": badges,
            "primary_cta": cta,
        }
        if cost:
            item["secondary_text"] = cost
        elif care_type != "pharmacy":
            item["secondary_text"] = "Cost estimate unavailable right now"
        items.append(item)
    label = CARE_LABEL.get(care_type, "care")
    degraded = degraded or []
    from_snapshot = "npi_snapshot" in degraded
    snap_at = next((d.split(":", 1)[1] for d in degraded if d.startswith("npi_snapshot_at:")), "")
    snap_when = f" from {_snapshot_day(snap_at)}" if _snapshot_day(snap_at) else ""
    source = f"a saved NPI Registry listing{snap_when}" if from_snapshot else "the NPI Registry"
    subtitle = (
        f"Near {zip_code} · Providers from {source}. "
        "\"Listed\" comes from a demo directory and \"Unverified\" means we don't know yet, so verify before you go."
    )
    payload = {"title": f"Recommended: {label}", "subtitle": subtitle, "items": items}
    narration = f"Here are {len(items)} {label} options near {zip_code}, ranked by network status, distance and hours."
    if estimate and estimate.ok and estimate.summary and care_type != "pharmacy":
        narration += " " + estimate.summary
    if from_snapshot:
        narration += (
            f" (The provider registry is offline right now, so these come from a saved listing{snap_when}. "
            "Call ahead to confirm before you go.)"
        )
    elif "places_unavailable" in degraded:
        narration += " (Live hours are unavailable right now, so call ahead before you go.)"
    narration += " Type 'start over' at any time."
    return card_message(narration, "carousel", payload)


def _snapshot_day(iso: str) -> str:
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    return f"{d:%b} {d.day}"


def detail_care_unavailable(b: Benefits | None, care_type: str, zip_code: str, reason: str) -> ChatMessage:
    """No dead ends: the care search failed, so offer the options that don't need a clinic list."""
    label = CARE_LABEL.get(care_type, "care")
    rows = [{"label": "What happened", "value": reason or "I couldn't load providers near you right now."}]
    if b is not None:
        rows.append(
            {"label": "Telehealth", "value": f"{describe_benefit(b, 'telehealth')}: see a doctor by video, often within the hour."}
        )
        rows.append(
            {
                "label": "Student health center",
                "value": f"{describe_benefit(b, 'student_health_center')}: often the cheapest place for students to start.",
            }
        )
    rows.append({"label": "Getting worse?", "value": "Call 911 or go to the nearest ER. Don't wait for a list."})
    ctas = [
        {"label": "Try again", "selection": {"action": "find_care", "care_type": care_type}, "primary": True},
    ]
    if care_type != "pharmacy":
        ctas.append({"label": "Find a pharmacy", "selection": {"action": "find_care", "care_type": "pharmacy"}})
    ctas.append({"label": "Start over", "selection": {"action": "reset"}})
    payload = {"title": f"Couldn't load {label} options right now", "summary_rows": rows, "ctas": ctas}
    narration = (
        f"I couldn't load {label} options near {zip_code} right now. You still have options: "
        "telehealth or your student health center, or tap Try again in a moment."
    )
    return card_message(narration, "detail", payload)


def cost_lines(providers: list[Provider], estimate: CostEstimate | None, care_type: str) -> dict[str, str]:
    """npi -> the exact cost line shown on the carousel (stored so later cards repeat it, not recompute it)."""
    if care_type == "pharmacy":
        return {}
    return {p.npi: line for p in providers if (line := _cost_line(estimate, p.network_status, care_type))}


def review_call(provider: Provider, plan_name: str, price: str = "$1.99", *, demo: bool = True) -> ChatMessage:
    name = display_name(provider.name)
    where = f"{name} ({provider.phone or 'number on file'})"
    calling = f"Demo: a teammate's test line, standing in for {where}" if demo else where
    payload = {
        "title": "Confirm call",
        "summary_rows": [
            {"label": "Calling", "value": calling},
            {"label": "Will ask", "value": f"1) Do you accept {plan_name}? 2) Are walk-ins available today, and until when?"},
            {"label": "Disclosure", "value": "It starts by saying it's an AI assistant calling for a patient, and asks consent before recording."},
            {"label": "Your details", "value": "Never spoken by the AI. If the clinic needs them, they'll ask you directly."},
            {"label": "Price", "value": f"{price} (Stripe test mode)"},
            {
                "label": "If it fails",
                "value": "You're charged only if the call gets an answer. Otherwise the hold is released and you pay $0.",
            },
        ],
        "approve_cta": {"label": f"Approve & pay {price}", "selection": {"action": "approve_call", "npi": provider.npi}, "primary": True},
        "reject_cta": {"label": "Cancel", "selection": {"action": "cancel_call"}},
    }
    return card_message("Here's exactly what the AI will do. Nothing happens until you approve.", "review", payload)


def _verified_time(verified_at: str | None) -> str:
    t = local_time(verified_at)
    return f"today at {t}" if t else "today"


def detail_verified(
    provider: Provider,
    plan_name: str,
    walk_ins_until: str,
    est: str,
    pharmacy: Provider | None,
    verified_at: str | None = None,
) -> ChatMessage:
    rows = [
        {"label": "Clinic", "value": display_name(provider.name)},
        {"label": "Accepts", "value": f"{plan_name} ✅"},
        {"label": "Walk-ins", "value": f"Until {walk_ins_until}" if walk_ins_until else "Yes, today (closing time not given)"},
        {"label": "Estimated cost", "value": est or "See the estimate on the clinic card"},
        {"label": "Address", "value": f"{provider.address}, {provider.city}".strip(", ")},
    ]
    if provider.maps_url:
        rows.append({"label": "Directions", "value": provider.maps_url})
    if pharmacy:
        rows.append({"label": "Pharmacy nearby", "value": f"{display_name(pharmacy.name)}, {pharmacy.address}"})
    rows.append({"label": "Verified", "value": f"By phone, {_verified_time(verified_at)}"})
    payload = {
        "title": "Verified ✅",
        "summary_rows": rows,
        "ctas": [
            {"label": "See other clinics", "selection": {"action": "find_care"}},
            {"label": "Start over", "selection": {"action": "reset"}},
        ],
    }
    return card_message(f"Verified by phone: {display_name(provider.name)} accepts your plan.", "detail", payload)


def detail_not_accepted(provider: Provider, plan_name: str, verified_at: str | None = None) -> ChatMessage:
    rows = [
        {"label": "Clinic", "value": display_name(provider.name)},
        {"label": "Accepts", "value": f"No, doesn't accept {plan_name} ❌"},
        {"label": "Verified", "value": f"By phone, {_verified_time(verified_at)}"},
        {"label": "What now", "value": "Pick another clinic from the list, or use telehealth / your Student Health Center."},
    ]
    payload = {
        "title": "Doesn't accept your plan",
        "summary_rows": rows,
        "ctas": [
            {"label": "See other clinics", "selection": {"action": "find_care"}, "primary": True},
            {"label": "Start over", "selection": {"action": "reset"}},
        ],
    }
    return card_message(
        f"{display_name(provider.name)} said they don't accept {plan_name}. Your other options are still available.",
        "detail",
        payload,
    )
