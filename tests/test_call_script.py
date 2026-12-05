"""Deterministic call-script parsers and TwiML shape. No LLM, no network."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pytest

from agents.call_verifier import call_script as cs

# realistic Twilio SpeechResult strings (Twilio capitalizes and punctuates)
YES = [
    "Yes.", "Yeah, we do.", "Yep", "Sure.", "Of course.", "Yes, we accept that plan.",
    "We do take that one.", "Absolutely, yes.", "Yeah, that's fine.", "Okay.", "Mhm.",
    "Yes, that's fine, you can record.", "No problem.", "Not a problem, go ahead.",
    "No, wait, yes we do.", "Correct, we're in network for that.",
]
NO = [
    "No.", "Nope.", "No, we don't take that plan.", "We don't accept it.", "Unfortunately not.",
    "We are out of network for that one.", "Yeah, no, we don't.", "Sorry, we can't.",
    "Please don't record.", "We do not accept that insurance.",
]
UNCLEAR = ["", "Hmm, let me check.", "One moment please.", "Hello?", "Can you repeat that?"]


@pytest.mark.parametrize("text", YES)
def test_yes(text):
    assert cs.parse_yes_no(text) is True


@pytest.mark.parametrize("text", NO)
def test_no(text):
    assert cs.parse_yes_no(text) is False


@pytest.mark.parametrize("text", UNCLEAR)
def test_unclear(text):
    assert cs.parse_yes_no(text) is None


def test_keypad_answers():
    assert cs.parse_yes_no("", "1") is True and cs.parse_yes_no("", "2") is False


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Yes, until 8 p.m.", "8:00 PM"),
        ("Walk-ins until 8 PM today.", "8:00 PM"),
        ("We close at eight thirty.", "8:30 PM"),
        ("Till 20:00.", "8:00 PM"),
        ("Until 7:30 p.m.", "7:30 PM"),
        ("Yeah we're open till nine.", "9:00 PM"),
        ("Until noon.", "12:00 PM"),
        ("Until midnight.", "12:00 AM"),
        ("Until 11 a.m. today", "11:00 AM"),
        ("We're open until 6", "6:00 PM"),
        ("No walk-ins today.", ""),
        ("Yes we take walk-ins.", ""),
        ("Our address is 696 Santa Clara Street.", ""),
    ],
)
def test_until_time(text, expected):
    assert cs.parse_until_time(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "What's the patient's date of birth?", "Can I get their DOB?", "And the member ID?",
        "What's the member number on the card?", "What's their name?", "Can you spell the name?",
        "I need the patient's name and birthday.", "What's the policy number?", "Insurance ID please.",
        "What is the name of the patient?",
    ],
)
def test_asks_personal_info(text):
    assert cs.asks_personal_info(text)


@pytest.mark.parametrize("text", ["Yes we accept it.", "Until 8 pm.", "We're at 696 Santa Clara.", "No.", ""])
def test_not_personal_info(text):
    assert not cs.asks_personal_info(text)


# ---------------------------------------------------------------- TwiML


def _parse(xml: str) -> ET.Element:
    return ET.fromstring(xml)


def test_consent_twiml_has_disclosure_and_relative_gather():
    root = _parse(cs.twiml_consent())
    g = root.find("Gather")
    assert g is not None and g.get("action") == "consent" and g.get("method") == "POST"
    assert "speech" in g.get("input")
    said = " ".join(s.text for s in g.iter("Say"))
    assert "AI assistant" in said and "on behalf of a patient" in said and "record" in said
    assert root.find("Redirect").text == "consent"  # silence still advances the script


def test_consent_twiml_can_play_ivr_digits_first():
    root = _parse(cs.twiml_consent("1w2"))
    assert list(root)[0].tag == "Play" and root.find("Play").get("digits") == "1w2"
    assert root.find("Gather").get("action") == "consent"


def test_plan_and_walkin_twiml():
    plan = _parse(cs.twiml_plan("University Student PPO (demo)"))
    assert plan.find("Gather").get("action") == "plan"
    said = " ".join(s.text for s in plan.iter("Say"))
    assert "University Student PPO" in said and "(demo)" not in said
    walk = _parse(cs.twiml_walkins(prefix=cs.DEFER_PERSONAL))
    assert walk.find("Gather").get("action") == "walkins"
    assert "personal details directly" in " ".join(s.text for s in walk.iter("Say"))


def test_goodbye_hangs_up():
    root = _parse(cs.twiml_goodbye())
    assert root.find("Hangup") is not None and "Goodbye" in root.find("Say").text


def test_script_never_contains_pii_shapes():
    every = [cs.twiml_consent(), cs.twiml_plan("Campus Care HMO (demo)"), cs.twiml_walkins(), cs.twiml_goodbye()]
    text = " ".join(every)
    assert not re.search(r"\b\d{3}[-. ]?\d{3}[-. ]?\d{4}\b", text)  # no phone numbers
    assert not re.search(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", text)  # no dates
    assert "member" not in text.lower()


# Regression: a negated "in network" or an unsure answer must never read as "yes"
# (a false yes would mark the clinic verified and capture the user's payment).
@pytest.mark.parametrize(
    "speech,expected",
    [
        ("we are not in network with them", False),
        ("We're not in-network with that plan", False),
        ("no longer in network", False),
        ("I'm not sure", None),
        ("let me check", None),
        ("I think so", None),
        ("I'd have to check with billing", None),
        ("yes we are in network", True),
    ],
)
def test_negated_network_and_uncertainty(speech, expected):
    assert cs.parse_yes_no(speech) is expected
