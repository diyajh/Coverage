"""Cost math against hand-computed cases for every demo plan.

Allowed-amount table (agents/cost_estimator/allowed_amounts.yaml), as [low, high]:
  in network:     urgent_care 150/250, er 1500/3000, telehealth 50/80,  xray 100/250, generic_rx 10/40
  out of network: urgent_care 200/400, er 2000/4000, telehealth 75/120, xray 150/400
"""

from __future__ import annotations

import pytest

from agents.cost_estimator.estimator import estimate, member_cost, prices
from common.models import ServiceBenefit
from tests.conftest import load_plan


def rng(e, net="in"):
    if net == "in":
        return (e.in_network_low, e.in_network_high)
    return (e.out_of_network_low, e.out_of_network_high)


def test_price_table_matches_docstring():
    p = prices()
    assert p["in_network"]["urgent_care"] == [150, 250]
    assert p["in_network"]["xray"] == [100, 250]
    assert p["out_of_network"]["urgent_care"] == [200, 400]
    assert p["out_of_network"]["xray"] == [150, 400]


def test_every_plan_has_every_service(all_plan_ids):
    keys = set(prices()["in_network"])
    for pid in all_plan_ids:
        b = load_plan(pid)
        assert keys <= set(b.in_network), pid
        assert keys <= set(b.out_of_network), pid


# ------------------------------------------------------------ University PPO: ded 250, OOP max 3500


def test_ppo_urgent_care_plus_xray():
    e = estimate(["urgent_care", "xray"], load_plan("demo-university-ppo"))
    # in, low:  urgent $25 copay (no deductible) + xray 100 entirely to deductible = 125
    # in, high: 25 + xray 250 (all deductible; 250 left)                          = 275
    assert rng(e) == (125, 275)
    # out, low:  urgent 40% after ded: 200 -> 200 to deductible (50 left); xray 150 -> 50 + 40%*100 = 90 -> 290
    # out, high: urgent 400 -> 250 ded + 40%*150 = 310; xray 400 -> 40%*400 = 160 -> 470
    assert rng(e, "out") == (290, 470)
    assert [i.service for i in e.in_network_items] == ["urgent_care", "xray"]
    assert (e.in_network_items[1].low, e.in_network_items[1].high) == (100, 250)


def test_ppo_deductible_partly_met():
    e = estimate(["urgent_care", "xray"], load_plan("demo-university-ppo"), deductible_met=100)
    # 150 deductible left. low: 25 + xray 100 (deductible) = 125
    # high: 25 + xray 250 -> 150 ded + 20%*100 = 170 -> 195
    assert rng(e) == (125, 195)


def test_ppo_deductible_fully_met():
    e = estimate(["urgent_care", "xray"], load_plan("demo-university-ppo"), deductible_met=250)
    # low: 25 + 20%*100 = 45 ; high: 25 + 20%*250 = 75
    assert rng(e) == (45, 75)


def test_ppo_telehealth():
    e = estimate(["telehealth"], load_plan("demo-university-ppo"))
    # in: free -> 0 ; out: 40% after ded, 75 and 120 both fully inside the 250 deductible
    assert rng(e) == (0, 0)
    assert rng(e, "out") == (75, 120)


def test_ppo_er():
    e = estimate(["er"], load_plan("demo-university-ppo"))
    # $150 copay, no deductible, both networks (emergencies at in-network level)
    assert rng(e) == (150, 150)
    assert rng(e, "out") == (150, 150)


# ------------------------------------------------------------ International Basic: ded 500, OOP max 6000


def test_intl_basic_urgent_care_plus_xray():
    e = estimate(["urgent_care", "xray"], load_plan("demo-intl-basic"))
    # in: low 50 + 100 = 150 ; high 50 + 250 = 300
    assert rng(e) == (150, 300)
    # out low:  urgent 200 all deductible (300 left); xray 150 all deductible -> 350
    # out high: urgent 400 all deductible (100 left); xray 400 -> 100 + 50%*300 = 250 -> 650
    assert rng(e, "out") == (350, 650)


def test_intl_basic_telehealth():
    assert rng(estimate(["telehealth"], load_plan("demo-intl-basic"))) == (10, 10)


# ------------------------------------------------------------ Campus HMO: ded 0, OOP max 2500, no OON


def test_hmo_urgent_care_plus_xray():
    e = estimate(["urgent_care", "xray"], load_plan("demo-campus-hmo"))
    # in: 30 + 25 copays = 55 both scenarios
    assert rng(e) == (55, 55)
    # out: not covered -> full price: 200 + 150 = 350 ; 400 + 400 = 800
    assert rng(e, "out") == (350, 800)


def test_hmo_er_out_of_network_still_covered():
    e = estimate(["er"], load_plan("demo-campus-hmo"))
    assert rng(e, "out") == (200, 200)


def test_not_covered_is_not_capped_by_oop_max():
    # OOP left = 2500 - 2400 = 100. Not-covered charges don't count toward the cap.
    e = estimate(["urgent_care", "xray"], load_plan("demo-campus-hmo"), deductible_met=2400)
    assert rng(e, "out") == (350, 800)
    # covered cost-sharing IS capped: ER copay 200 -> min(200, 100) = 100
    assert rng(estimate(["er"], load_plan("demo-campus-hmo"), deductible_met=2400)) == (100, 100)


# ------------------------------------------------------------ Budget HDHP: ded 2000, OOP max 7500


def test_hdhp_urgent_care_plus_xray():
    e = estimate(["urgent_care", "xray"], load_plan("demo-budget-hdhp"))
    # everything is inside the 2000 deductible: low 150 + 100 = 250 ; high 250 + 250 = 500
    assert rng(e) == (250, 500)


def test_hdhp_er():
    e = estimate(["er"], load_plan("demo-budget-hdhp"))
    # low: 1500 all deductible ; high: 3000 -> 2000 ded + 20%*1000 = 2200
    assert rng(e) == (1500, 2200)


def test_hdhp_er_deductible_met():
    e = estimate(["er"], load_plan("demo-budget-hdhp"), deductible_met=2000)
    # 20% of 1500 = 300 ; 20% of 3000 = 600
    assert rng(e) == (300, 600)


def test_hdhp_oop_cap():
    e = estimate(["er"], load_plan("demo-budget-hdhp"), deductible_met=7000)
    # deductible met, OOP left = 7500 - 7000 = 500: low 300 ; high min(600, 500) = 500
    assert rng(e) == (300, 500)


def test_hdhp_telehealth_and_rx():
    assert rng(estimate(["telehealth"], load_plan("demo-budget-hdhp"))) == (25, 25)
    # generic Rx: $15 copay after deductible. low: 10 allowed -> all deductible = 10 ; high: 40 -> 40
    assert rng(estimate(["generic_rx"], load_plan("demo-budget-hdhp"))) == (10, 40)


# ------------------------------------------------------------ unit + edge cases


@pytest.mark.parametrize(
    "benefit,allowed,ded_left,expected",
    [
        (ServiceBenefit(kind="free"), 200, 500, (0, 0)),
        (ServiceBenefit(kind="not_covered"), 200, 500, (200, 0)),
        (ServiceBenefit(kind="copay", copay=25), 200, 500, (25, 0)),
        (ServiceBenefit(kind="copay", copay=25), 10, 0, (10, 0)),  # copay never exceeds the price
        (ServiceBenefit(kind="copay", copay=25, deductible_applies=True), 200, 100, (125, 100)),
        (ServiceBenefit(kind="coinsurance", coinsurance_pct=0.2, deductible_applies=True), 200, 100, (120, 100)),
        (ServiceBenefit(kind="coinsurance", coinsurance_pct=0.2, deductible_applies=False), 200, 100, (40, 0)),
    ],
)
def test_member_cost(benefit, allowed, ded_left, expected):
    assert member_cost(allowed, benefit, ded_left) == pytest.approx(expected)


def test_no_services_is_not_ok():
    assert not estimate([], load_plan("demo-university-ppo")).ok


def test_unknown_service_is_ignored():
    e = estimate(["acupuncture", "telehealth"], load_plan("demo-intl-basic"))
    assert e.ok and rng(e) == (10, 10)


def test_summary_leads_with_visit_and_labels_xray_if_needed():
    # PPO: urgent care $25 copay, no deductible -> visit is $25, matching the coverage card.
    # X-ray: 20% after the $250 deductible; allowed $100-$250, all under the deductible -> $100-$250.
    e = estimate(["urgent_care", "xray"], load_plan("demo-university-ppo"))
    assert e.summary.startswith("Urgent care visit ($25 copay): about $25 in network")
    assert "If you need an X-ray, add about $100–$250 (20% after deductible)" in e.summary
    # totals still include the X-ray, for callers that want the worst case
    assert rng(e) == (125, 275)


def test_summary_says_not_covered_out_of_network():
    e = estimate(["urgent_care"], load_plan("demo-campus-hmo"))
    assert "not covered out of network" in e.summary
