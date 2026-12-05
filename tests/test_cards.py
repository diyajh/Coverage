"""Every card builder must produce a valid ASI:One card (or it silently degrades to text)."""

from __future__ import annotations

import json

import pytest
from uagents_core.contrib.protocols.chat import MetadataContent, TextContent

from common import cards
from common.cards import CardError, card_metadata, validate_payload
from common.models import CostEstimate, Provider
from tests.conftest import load_plan


def prov(npi="1609901222", status="listed", **kw) -> Provider:
    base = dict(
        npi=npi,
        name="BAY AREA URGENT CARE, INC.",
        address="696 E Santa Clara St Suite 101",
        city="San Jose",
        zip="95112",
        phone="408-555-0100",
        distance_mi=0.0,
        maps_url="https://www.google.com/maps/search/?api=1&query=x",
        network_status=status,
    )
    base.update(kw)
    return Provider(**base)


EST = CostEstimate(
    ok=True, in_network_low=125, in_network_high=275, out_of_network_low=290, out_of_network_high=470, summary="s"
)
PLANS = [("demo-university-ppo", "University Student PPO (demo)"), ("demo-campus-hmo", "Campus Care HMO (demo)")]


def _builders():
    b = load_plan("demo-university-ppo")
    p_in, p_out = prov(), prov("1487048963", "verified_out", distance_mi=3.2)
    p_unv = prov("1578029526", "unverified", open_now=True, hours="Today 8 AM–8 PM")
    p_ver = prov("1111111111", "verified_in", verified_at="2026-12-05T17:42:00+00:00")
    pharm = prov("1750491361", name="COSTCO WHOLESALE CORPORATION")
    return {
        "form_with_plans": cards.form_insurance(PLANS, zip_default="95112"),
        "form_no_plans": cards.form_insurance([]),
        "coverage": cards.detail_coverage(b, "urgent_care", "95112", 100),
        "coverage_telehealth": cards.detail_coverage(b, "telehealth", "95112"),
        "coverage_standalone": cards.detail_coverage(b, "urgent_care", "you", standalone=True),
        "emergency": cards.detail_emergency("cardiac"),
        "emergency_mh": cards.detail_emergency("mental_health"),
        "carousel_urgent": cards.carousel_clinics([p_in, p_unv, p_ver, p_out], EST, "urgent_care", "95112"),
        "carousel_pharmacy": cards.carousel_clinics([pharm], None, "pharmacy", "95112", degraded=["places_unavailable"]),
        "carousel_no_verify": cards.carousel_clinics([p_in], EST, "urgent_care", "95112", verify_enabled=False),
        "review": cards.review_call(p_in, b.plan_name),
        "verified": cards.detail_verified(p_ver, b.plan_name, "until 8 PM", "$25", pharm),
        "verified_no_pharmacy": cards.detail_verified(p_ver, b.plan_name, "", "$25", None),
        "verified_with_time": cards.detail_verified(p_ver, b.plan_name, "8:00 PM", "Est. visit $25", pharm, "2026-12-05T18:42:00+00:00"),
        "not_accepted": cards.detail_not_accepted(p_out, b.plan_name, "2026-12-05T18:42:00+00:00"),
        "review_not_demo": cards.review_call(p_in, b.plan_name, demo=False),
    }


BUILDERS = _builders()


def _parts(msg):
    texts = [c for c in msg.content if isinstance(c, TextContent)]
    metas = [c for c in msg.content if isinstance(c, MetadataContent)]
    return texts, metas


@pytest.mark.parametrize("name", list(BUILDERS))
def test_card_shape(name):
    msg = BUILDERS[name]
    texts, metas = _parts(msg)
    assert len(texts) == 1 and texts[0].text.strip()
    assert len(metas) == 1
    assert len(msg.content) == 2
    meta = metas[0].metadata
    assert meta["card_protocol_version"] == "1"
    assert meta["requires_card_interaction"] == "true"
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in meta.items())
    assert meta["card_kind"] in cards.CARD_KINDS
    raw = meta["card_payload"]
    assert len(raw.encode("utf-8")) <= cards.MAX_PAYLOAD_BYTES
    payload = json.loads(raw)
    assert isinstance(payload, dict)
    assert list(payload) != ["data"], "payload must not be wrapped in an envelope"
    validate_payload(meta["card_kind"], payload)
    assert 320 <= int(meta["preferred_drawer_width_px"]) <= 800


def _takes_input(kind: str, payload: dict) -> bool:
    return bool(
        payload.get("ctas")
        or payload.get("fields")
        or payload.get("items")
        or payload.get("sub_options")
        or kind in ("review", "form", "carousel")
    )


@pytest.mark.parametrize("name", list(BUILDERS))
def test_is_terminal_only_without_input(name):
    meta = _parts(BUILDERS[name])[1][0].metadata
    payload = json.loads(meta["card_payload"])
    if _takes_input(meta["card_kind"], payload):
        assert "is_terminal" not in meta, f"{name} takes input but is terminal"


def test_emergency_cards_are_terminal_and_urgent():
    for name in ("emergency", "emergency_mh"):
        texts, metas = _parts(BUILDERS[name])
        assert metas[0].metadata.get("is_terminal") == "true"
        assert "911" in texts[0].text or "988" in texts[0].text  # survives a text-only fallback
    assert "988" in _parts(BUILDERS["emergency_mh"])[0][0].text


def test_expected_kinds():
    kinds = {n: _parts(m)[1][0].metadata["card_kind"] for n, m in BUILDERS.items()}
    assert kinds["form_with_plans"] == "form"
    assert kinds["coverage"] == "detail"
    assert kinds["emergency"] == "detail"
    assert kinds["carousel_urgent"] == "carousel"
    assert kinds["review"] == "review"
    assert kinds["verified"] == "detail"
    assert kinds["not_accepted"] == "detail"


def test_carousel_badges_and_ctas():
    payload = json.loads(_parts(BUILDERS["carousel_urgent"])[1][0].metadata["card_payload"])
    items = {i["id"]: i for i in payload["items"]}
    assert items["1609901222"]["badges"][0]["label"].startswith("Listed in network")
    assert items["1578029526"]["badges"][0]["label"] == "Unverified network"
    assert items["1111111111"]["badges"][0]["label"].startswith("Verified today 17:42")
    assert items["1487048963"]["badges"][0]["variant"] == "danger"
    assert all(i["primary_cta"]["selection"]["action"] == "verify" for i in items.values())
    assert "$125–$275" in items["1609901222"]["secondary_text"]
    assert "out of network" in items["1487048963"]["secondary_text"]
    assert "if in network" in items["1578029526"]["secondary_text"]
    ph = json.loads(_parts(BUILDERS["carousel_pharmacy"])[1][0].metadata["card_payload"])
    assert ph["items"][0]["primary_cta"]["selection"]["action"] == "select_provider"
    nv = json.loads(_parts(BUILDERS["carousel_no_verify"])[1][0].metadata["card_payload"])
    assert nv["items"][0]["primary_cta"]["selection"]["action"] == "select_provider"


def test_form_select_fields_have_options():
    payload = json.loads(_parts(BUILDERS["form_with_plans"])[1][0].metadata["card_payload"])
    plan = next(f for f in payload["fields"] if f["name"] == "plan_id")
    assert [o["value"] for o in plan["options"]] == [p[0] for p in PLANS]
    nop = json.loads(_parts(BUILDERS["form_no_plans"])[1][0].metadata["card_payload"])
    assert any(f["name"] == "plan_text" and f["kind"] == "text" for f in nop["fields"])


# ---------------------------------------------------------------- negative cases

GOOD_CAROUSEL = {
    "title": "t",
    "items": [{"id": "1", "title": "x", "primary_cta": {"label": "go", "selection": {"action": "verify"}}}],
}


def test_rejects_missing_title():
    with pytest.raises(CardError):
        validate_payload("carousel", {"items": GOOD_CAROUSEL["items"]})
    with pytest.raises(CardError):
        validate_payload("detail", {"summary_rows": []})


def test_rejects_bad_badge_variant():
    bad = json.loads(json.dumps(GOOD_CAROUSEL))
    bad["items"][0]["badges"] = [{"label": "x", "variant": "rainbow"}]
    with pytest.raises(CardError):
        validate_payload("carousel", bad)


def test_rejects_select_without_options():
    form = {
        "title": "f",
        "fields": [{"name": "plan", "kind": "select", "label": "Plan", "options": []}],
        "submit_cta": {"label": "go", "selection": {"action": "submit"}},
    }
    with pytest.raises(CardError):
        validate_payload("form", form)


def test_rejects_envelope():
    with pytest.raises(CardError):
        validate_payload("carousel", {"data": GOOD_CAROUSEL})


def test_rejects_unknown_kind():
    with pytest.raises(CardError):
        validate_payload("banner", GOOD_CAROUSEL)


def test_rejects_oversize_payload():
    big = json.loads(json.dumps(GOOD_CAROUSEL))
    big["items"][0]["secondary_text"] = "x" * (cards.MAX_PAYLOAD_BYTES + 1)
    with pytest.raises(CardError):
        card_metadata("carousel", big)


def test_custom_depth_limit():
    def tree(levels: int) -> dict:
        el: dict = {"type": "text", "value": "leaf"}
        for _ in range(levels - 1):
            el = {"type": "group", "direction": "column", "children": [el]}
        return el

    validate_payload("custom", {"root": tree(8)})
    with pytest.raises(CardError):
        validate_payload("custom", {"root": tree(9)})
    # accordion items count as a level through their children
    acc = {"type": "accordion", "items": [{"label": "a", "children": [tree(7)]}]}
    validate_payload("custom", {"root": acc})
    with pytest.raises(CardError):
        validate_payload("custom", {"root": {"type": "section", "children": [acc]}})


def test_terminal_flag_written_only_when_asked():
    assert "is_terminal" not in card_metadata("carousel", GOOD_CAROUSEL)
    assert card_metadata("detail", {"title": "x", "summary_rows": []}, terminal=True)["is_terminal"] == "true"


def _carousel_texts(est, *provs, care_type="urgent_care"):
    msg = cards.carousel_clinics(list(provs), est, care_type, "95112")
    return [i["secondary_text"] for i in json.loads(msg.content[1].metadata["card_payload"])["items"]]


def test_carousel_visit_cost_matches_plan_copay_and_xray_is_separate():
    from agents.cost_estimator.estimator import estimate

    est = estimate(["urgent_care", "xray"], load_plan("demo-university-ppo"), deductible_met=50)
    listed, unverified = _carousel_texts(est, prov(), prov("1487048963", "unverified"))
    # visit = the plan's $25 copay, never the visit+X-ray total
    assert listed.startswith("Est. visit $25 · X-ray if needed: +$100–$210")
    assert "$125" not in listed
    assert unverified.startswith("Est. visit $25 if in network, ")
    assert "X-ray if needed: +" in unverified


def test_carousel_without_xray_has_no_extras():
    from agents.cost_estimator.estimator import estimate

    est = estimate(["urgent_care"], load_plan("demo-university-ppo"))
    (listed,) = _carousel_texts(est, prov())
    assert listed.startswith("Est. visit $25 ·") and "X-ray" not in listed


def test_carousel_hmo_out_of_network_says_not_covered():
    from agents.cost_estimator.estimator import estimate

    est = estimate(["urgent_care"], load_plan("demo-campus-hmo"))
    (unverified,) = _carousel_texts(est, prov("1487048963", "unverified"))
    assert "(not covered)" in unverified


def test_cost_lines_match_carousel_text():
    from agents.cost_estimator.estimator import estimate

    est = estimate(["urgent_care", "xray"], load_plan("demo-university-ppo"))
    provs = [prov(), prov("1487048963", "unverified")]
    lines = cards.cost_lines(provs, est, "urgent_care")
    shown = _carousel_texts(est, *provs)
    assert all(t.startswith(lines[p.npi]) for p, t in zip(provs, shown))
    assert cards.cost_lines(provs, est, "pharmacy") == {}


def test_not_accepted_card_offers_other_clinics():
    p = json.loads(BUILDERS["not_accepted"].content[1].metadata["card_payload"])
    assert {c["selection"]["action"] for c in p["ctas"]} == {"find_care", "reset"}
    assert "is_terminal" not in BUILDERS["not_accepted"].content[1].metadata
