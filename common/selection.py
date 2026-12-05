"""Card selection parsing.

Selections come back as a follow-up TextContent message, in one of two forms:
  * JSON (when the user @mentions the agent): the CTA's `selection` merged with field values
  * natural-language prose (when routed through ASI:One's planner)
parse_selection() tries JSON first, then falls back to prose heuristics using the
session context (which plans / providers were on screen). Both forms must parse to the
same Selection; tests/test_selection.py enforces that.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

ACTIONS = {
    "submit_insurance",
    "find_care",
    "edit_insurance",
    "reset",
    "verify",
    "select_provider",
    "approve_call",
    "cancel_call",
}


@dataclass
class SelectionContext:
    plans: list[tuple[str, str]] = field(default_factory=list)  # (plan_id, plan_name)
    providers: list[tuple[str, str]] = field(default_factory=list)  # (npi, name)
    expecting: set[str] = field(default_factory=set)  # actions valid in current state


@dataclass
class Selection:
    action: str
    data: dict[str, Any] = field(default_factory=dict)
    source: str = "json"  # json | prose

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


LANG_NAMES = {
    "english": "en",
    "hindi": "hi",
    "mandarin": "zh",
    "chinese": "zh",
    "spanish": "es",
    "espanol": "es",
    "español": "es",
}
LANG_CODES = {"en", "hi", "zh", "es"}

_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_KV = re.compile(r"\b([a-z_]+)\s*[:=]\s*[\"']?([A-Za-z0-9_.\-]+)")


def _extract_json(text: str) -> dict | None:
    t = text.strip()
    start = t.find("{")
    end = t.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(t[start : end + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(obj, dict):
        # tolerate a {"selection": {...}} wrapper
        if "action" not in obj and isinstance(obj.get("selection"), dict):
            obj = {**obj, **obj.pop("selection")}
        return obj
    return None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", s.lower()).strip()


def _find_named(text: str, options: list[tuple[str, str]]) -> str | None:
    """Return the id whose id or name best matches the text."""
    low = text.lower()
    for oid, _ in options:
        if oid.lower() in low:
            return oid
    nt = set(_norm(text).split())
    best, best_score = None, 0.0
    for oid, name in options:
        words = [w for w in _norm(name).split() if len(w) > 2 and w not in {"the", "and", "inc", "demo", "plan"}]
        if not words:
            continue
        score = sum(w in nt for w in words) / len(words)
        if score > best_score:
            best, best_score = oid, score
    return best if best_score >= 0.6 else None


def _coerce(data: dict) -> dict:
    out = dict(data)
    if "deductible_met" in out:
        try:
            out["deductible_met"] = float(str(out["deductible_met"]).replace("$", "").replace(",", "") or 0)
        except ValueError:
            out["deductible_met"] = 0.0
    if "zip" in out and out["zip"] is not None:
        m = _ZIP.search(str(out["zip"]))
        out["zip"] = m.group(1) if m else str(out["zip"]).strip()
    if "npi" in out:
        out["npi"] = str(out["npi"])
    if "language" in out:
        lang = str(out["language"] or "").strip().lower()
        out["language"] = lang if lang in LANG_CODES else LANG_NAMES.get(lang, "en")
    return out


def _prose(text: str, ctx: SelectionContext) -> Selection | None:
    low = text.lower()
    kv = {k: v for k, v in _KV.findall(low)}
    data: dict[str, Any] = {}

    if kv.get("action") in ACTIONS:
        action = kv["action"]
    elif re.search(r"\b(start over|reset|restart|new search)\b", low):
        action = "reset"
    elif re.search(r"\b(cancel|don'?t call|do not call|never ?mind)\b", low):
        action = "cancel_call" if "cancel_call" in ctx.expecting or not ctx.expecting else "reset"
    elif re.search(r"\b(approve|confirm|go ahead|pay)\b", low) and "approve_call" in ctx.expecting:
        action = "approve_call"
    elif re.search(r"\bchange (my )?plan\b|\bedit (my )?insurance\b|\bdifferent plan\b", low):
        action = "edit_insurance"
    elif re.search(r"\bverif(y|ied|ication)\b|\bcall (them|the clinic)\b|\bby phone\b", low):
        action = "verify"
    elif re.search(r"\bpharmac", low) and "find_care" in ctx.expecting:
        action, data["care_type"] = "find_care", "pharmacy"
    elif re.search(r"\b(find|show|search)\b.*\b(care|clinic|urgent|doctor|near|tele-?health|er|emergency)\b", low):
        action = "find_care"
    elif re.search(r"\b(select(ed)?|choose|chose|pick(ed)?)\b", low) and "select_provider" in ctx.expecting:
        action = "select_provider"
    elif _find_named(text, ctx.plans) and _ZIP.search(text):
        action = "submit_insurance"
    elif "select_provider" in ctx.expecting and _find_named(text, ctx.providers):
        action = "select_provider"  # bare provider name, e.g. the planner echoing a card item title
    else:
        return None

    if action == "submit_insurance":
        pid = kv.get("plan_id") or _find_named(text, ctx.plans)
        if pid:
            data["plan_id"] = pid
        m = _ZIP.search(text)
        if m:
            data["zip"] = m.group(1)
        lang = kv.get("language")
        if not lang:
            lang = next((code for name, code in LANG_NAMES.items() if re.search(rf"\b{name}\b", low)), None)
        data["language"] = lang or "en"
        dm = re.search(r"deductible[^0-9$]*\$?\s*([\d,]+(?:\.\d+)?)", low)
        if dm:
            data["deductible_met"] = dm.group(1)
    if action in {"verify", "select_provider", "approve_call"}:
        known = {pid for pid, _ in ctx.providers}
        npi = kv.get("npi")
        if not npi:
            # a bare 10-digit number counts only if it's an NPI on screen (not a phone number)
            npi = next((n for n in re.findall(r"\b(\d{10})\b", text) if not known or n in known), None)
        if not npi:
            npi = _find_named(text, ctx.providers)
        if npi:
            data["npi"] = npi
    if action == "find_care" and "care_type" not in data:
        ct = kv.get("care_type")
        if ct:
            data["care_type"] = ct
    return Selection(action=action, data=_coerce(data), source="prose")


def parse_selection(text: str, ctx: SelectionContext | None = None) -> Selection | None:
    """JSON first, then prose. Returns None if the text isn't a card selection."""
    ctx = ctx or SelectionContext()
    obj = _extract_json(text)
    if obj is not None and obj.get("action") in ACTIONS:
        data = {k: v for k, v in obj.items() if k != "action"}
        return Selection(action=obj["action"], data=_coerce(data), source="json")
    return _prose(text, ctx)
