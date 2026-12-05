"""Call script for the Twilio <Gather> verification call: TwiML builders + deterministic parsers.

No LLM. No personal data: the script only ever says the plan name and fixed sentences.
Gather actions are RELATIVE URLs ("consent", "plan", "walkins"), which Twilio resolves
against the current webhook URL /twiml/<call_id>/<step>, so builders need no base URL.
"""

from __future__ import annotations

import re

from twilio.twiml.voice_response import Gather, VoiceResponse

LANG = "en-US"
GATHER_TIMEOUT = 6  # seconds of silence before Twilio gives up waiting

DISCLOSURE = (
    "Hi, this is an automated AI assistant calling on behalf of a patient. "
    "May I record this call? Please say yes or no."
)
NOT_RECORDING = "Understood, this call will not be recorded."
DEFER_PERSONAL = (
    "The patient will provide personal details directly. I'm not able to share them."
)
GOODBYE = "Thank you so much for your help. Goodbye."
SORRY_REPEAT = "Sorry, I didn't catch that."


def spoken_plan_name(plan_name: str) -> str:
    """'University Student PPO (demo)' -> 'University Student PPO' (no parentheticals read aloud)."""
    return re.sub(r"\s*\([^)]*\)", "", plan_name or "").strip() or "patient's"


def plan_question(plan_name: str) -> str:
    return f"Do you accept the {spoken_plan_name(plan_name)} student health plan?"


WALKIN_QUESTION = "Are you taking walk-in patients today, and until what time?"


# ---------------------------------------------------------------- TwiML


def _gather(action: str, prompt: str, *, prefix: str = "") -> str:
    vr = VoiceResponse()
    g = Gather(
        input="speech dtmf",
        action=action,
        method="POST",
        timeout=GATHER_TIMEOUT,
        speech_timeout="auto",
        language=LANG,
        action_on_empty_result=True,  # silence still posts to `action`, so retries are counted
    )
    if prefix:
        g.say(prefix, language=LANG)
    g.say(prompt, language=LANG)
    vr.append(g)
    # If the Gather ends without posting (e.g. older Twilio behaviour), go to the step anyway.
    vr.redirect(action, method="POST")
    return str(vr)


def twiml_consent(ivr_digits: str = "", *, retry: bool = False) -> str:
    """First TwiML of the call: optional simulated phone-menu digits, then the disclosure."""
    vr_prefix = SORRY_REPEAT if retry else ""
    xml = _gather("consent", DISCLOSURE, prefix=vr_prefix)
    if ivr_digits and not retry:
        digits = re.sub(r"[^0-9*#w]", "", ivr_digits)
        if digits:
            vr = VoiceResponse()
            vr.play(digits=digits)
            # splice: play digits, then the consent gather
            inner = xml.split("<Response>", 1)[1].rsplit("</Response>", 1)[0]
            xml = str(vr).replace("</Response>", inner + "</Response>")
    return xml


def twiml_plan(plan_name: str, *, prefix: str = "") -> str:
    return _gather("plan", plan_question(plan_name), prefix=prefix)


def twiml_walkins(*, prefix: str = "") -> str:
    return _gather("walkins", WALKIN_QUESTION, prefix=prefix)


def twiml_goodbye(prefix: str = "") -> str:
    vr = VoiceResponse()
    if prefix:
        vr.say(prefix, language=LANG)
    vr.say(GOODBYE, language=LANG)
    vr.hangup()
    return str(vr)


def twiml_hangup() -> str:
    vr = VoiceResponse()
    vr.hangup()
    return str(vr)


# ---------------------------------------------------------------- parsers


def _norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[^a-z0-9:' ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_POS_OVERRIDES = re.compile(r"\b(no problem|not a problem|no worries|why not|not at all a problem)\b")
_NEG = re.compile(
    r"\b(no|nope|nah|not|don't|dont|do not|doesn't|does not|can't|cannot|won't|"
    r"we don't take|out of network|negative|unfortunately|sorry we)\b"
)
_POS = re.compile(
    r"\b(yes|yeah|yep|yup|sure|of course|absolutely|definitely|correct|right|okay|ok|"
    r"fine|go ahead|we do|we accept|we take|accept it|take it|in network|that's fine|"
    r"that is fine|certainly|affirmative|mhm|uh huh)\b"
)


# Uncertainty is never a yes: "not sure", "let me check" -> unclear (re-ask, never verify).
_UNSURE = re.compile(
    r"\b(not sure|unsure|no idea|don't know|dont know|do not know|not certain|i think so|maybe|"
    r"possibly|probably|let me check|have to check|need to check|i'd have to|would have to check|"
    r"depends|it depends|hold on|one moment|one sec|let me see)\b"
)
# "not in network", "not in-network with them", "no longer in network" -> one "no"
_NEGATED_NETWORK = re.compile(r"\b(not|no longer|isn't|aren't|not currently)\s+(\w+\s+){0,2}?in network\b")

# "we don't accept it" / "do not take" / "can't record": a negated verb is one "no"
_NEGATED_VERB = re.compile(
    r"\b(don't|dont|do not|doesn't|does not|not|can't|cannot|won't|never)\s+(\w+\s+){0,2}?"
    r"(accept|take|cover|record|do|have)\w*( (it|that|this|them|one|plan|insurance))?\b"
)


def parse_yes_no(text: str, digits: str = "") -> bool | None:
    """Yes/no from a Twilio SpeechResult (or keypad: 1 = yes, 2 = no). None = unclear."""
    if digits:
        if digits.startswith("1"):
            return True
        if digits.startswith("2"):
            return False
    t = _norm(text)
    if not t:
        return None
    if _UNSURE.search(t):
        return None
    t = _NEGATED_NETWORK.sub(" nope ", t.replace("in-network", "in network"))
    t = _NEGATED_VERB.sub(" nope ", t)
    if _POS_OVERRIDES.search(t):
        t = _POS_OVERRIDES.sub(" ", t)
        if not _NEG.search(t):
            return True
    neg, pos = bool(_NEG.search(t)), bool(_POS.search(t))
    if neg and not pos:
        return False
    if pos and not neg:
        return True
    if neg and pos:
        # mixed answers ("yeah, no, we don't" / "no wait, yes we do"): the last word wins
        last_neg = max(m.end() for m in _NEG.finditer(t))
        last_pos = max(m.end() for m in _POS.finditer(t))
        return last_pos > last_neg
    return None


_NUMWORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_TIME = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(a\s*m|p\s*m|am|pm|a m|p m)?\b"
)


def _fmt(h: int, m: int, ampm: str | None) -> str | None:
    if m > 59 or h > 23:
        return None
    if ampm is None:
        if h == 0:
            return "12:%02d AM" % m
        if h >= 13:
            return f"{h - 12}:{m:02d} PM"
        ampm = "pm"  # a clinic taking walk-ins "until 8" means the evening
    if h == 0 or h > 12:
        return None
    return f"{h}:{m:02d} {'PM' if ampm.startswith('p') else 'AM'}"


def parse_until_time(text: str) -> str:
    """'until 8 pm' / 'we close at eight thirty' / 'till 20:00' -> '8:00 PM'. '' if no time heard."""
    t = _norm(text)
    if not t:
        return ""
    if re.search(r"\bmidnight\b", t):
        return "12:00 AM"
    if re.search(r"\bnoon\b", t):
        return "12:00 PM"
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", r"\1:\2", t)
    for w, n in _NUMWORDS.items():
        t = re.sub(rf"\b{w}( thirty| fifteen| forty five)?\b", lambda m, n=n: f"{n}:{({' thirty': '30', ' fifteen': '15', ' forty five': '45'}.get(m.group(1) or '', '00'))}", t)
    t = t.replace("a m", "am").replace("p m", "pm")
    best = ""
    # prefer a time right after until/till/to/at/close
    anchor = re.search(r"\b(until|till|til|to|at|close|closes|closing|open till|open until)\b", t)
    search_from = anchor.end() if anchor else 0
    for m in _TIME.finditer(t, search_from):
        h, mm, ampm = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(" ", "") or None
        if not m.group(2) and not ampm and not anchor:
            continue  # a bare number with no "until"/am/pm is too ambiguous
        if h > 23:
            continue
        f = _fmt(h, mm, ampm)
        if f:
            best = f
            break
    return best


_PERSONAL = re.compile(
    r"\b(date of birth|birth ?date|birthday|d o b|dob|born|member (id|number|i d)|"
    r"(insurance|policy|subscriber|group) (id|number|i d)|id number|"
    r"social security|ssn|(patient'?s?|their|his|her|your) (full )?name|name of the patient|"
    r"who is the patient|spell (the|their|his|her) name|patient'?s? (address|phone))\b"
)


def asks_personal_info(text: str) -> bool:
    """True if the clinic is asking for the patient's identifying details."""
    return bool(_PERSONAL.search(_norm(text)))
