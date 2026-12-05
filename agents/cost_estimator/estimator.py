"""Deterministic cost math: services x plan benefits -> what you'll pay. No LLM."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

from common.models import Benefits, CostEstimate, LineItem, ServiceBenefit

PRICES_PATH = Path(__file__).with_name("allowed_amounts.yaml")
LABELS = {
    "urgent_care": "Urgent care visit",
    "er": "ER visit",
    "pcp": "Primary care visit",
    "specialist": "Specialist visit",
    "telehealth": "Telehealth visit",
    "xray": "X-ray (if needed)",
    "student_health_center": "Student Health Center visit",
    "generic_rx": "Generic prescription",
}


@lru_cache(maxsize=1)
def prices() -> dict[str, dict[str, list[float]]]:
    return yaml.safe_load(PRICES_PATH.read_text())


def member_cost(allowed: float, b: ServiceBenefit, deductible_left: float) -> tuple[float, float]:
    """(you pay, deductible consumed) for one service at one allowed amount."""
    if b.kind == "free":
        return 0.0, 0.0
    if b.kind == "not_covered":
        return allowed, 0.0
    ded = min(allowed, deductible_left) if b.deductible_applies else 0.0
    rest = allowed - ded
    if b.kind == "copay":
        return ded + min(b.copay, rest), ded
    return ded + rest * b.coinsurance_pct, ded  # coinsurance


def _network(
    services: list[str], table: dict[str, ServiceBenefit], price_tbl: dict, deductible_left: float, oop_left: float
) -> tuple[float, float, list[LineItem]]:
    """Low and high totals for one network.

    The out-of-pocket max caps only covered cost-sharing. Charges for services that
    aren't covered are paid in full and never count toward the cap.
    """
    items: dict[str, LineItem] = {}
    totals = []
    for which in (0, 1):  # 0 = low price scenario, 1 = high
        ded_left, covered, uncovered = deductible_left, 0.0, 0.0
        for s in services:
            b = table.get(s)
            if b is None or s not in price_tbl:
                continue
            pay, used = member_cost(float(price_tbl[s][which]), b, ded_left)
            ded_left -= used
            if b.kind == "not_covered":
                uncovered += pay
            else:
                covered += pay
            it = items.setdefault(s, LineItem(service=s, low=0.0, high=0.0, explanation=_explain(s, b)))
            if which == 0:
                it.low = round(pay, 2)
            else:
                it.high = round(pay, 2)
        totals.append(round(min(covered, oop_left) + uncovered, 2))
    return totals[0], totals[1], list(items.values())


def _explain(service: str, b: ServiceBenefit) -> str:
    label = LABELS.get(service, service)
    if b.kind == "free":
        return f"{label}: $0"
    if b.kind == "not_covered":
        return f"{label}: not covered, you pay the full bill"
    if b.kind == "copay":
        return f"{label}: ${b.copay:.0f} copay" + (" after deductible" if b.deductible_applies else "")
    pct = f"{b.coinsurance_pct * 100:.0f}%"
    return f"{label}: {pct}" + (" after deductible" if b.deductible_applies else "")


def _article(noun: str) -> str:
    return ("an " if noun[:1].lower() in "aeiox" else "a ") + noun


def estimate(services: list[str], benefits: Benefits, deductible_met: float = 0.0) -> CostEstimate:
    if not services:
        return CostEstimate(ok=False, error="no services")
    ded_left = max(0.0, benefits.deductible - max(0.0, deductible_met))
    oop_left = max(0.0, benefits.oop_max - max(0.0, deductible_met))
    p = prices()
    in_lo, in_hi, in_items = _network(services, benefits.in_network, p["in_network"], ded_left, oop_left)
    out_lo, out_hi, out_items = _network(services, benefits.out_of_network, p["out_of_network"], ded_left, oop_left)

    def rng(lo: float, hi: float) -> str:
        return f"${lo:,.0f}" if round(lo) == round(hi) else f"${lo:,.0f}–${hi:,.0f}"

    # Lead with the visit itself (what the plan's copay/coinsurance says), then list
    # possible extras (e.g. an X-ray) separately and clearly marked "if needed".
    summary = ""
    if in_items:
        v = in_items[0]
        v_out = out_items[0] if out_items else None
        name, _, rule = v.explanation.partition(": ")
        summary = f"{name} ({rule}): about {rng(v.low, v.high)} in network"
        if v_out and "not covered" in v_out.explanation:
            summary += f"; not covered out of network (you'd pay the full {rng(v_out.low, v_out.high)})"
        elif v_out:
            summary += f", {rng(v_out.low, v_out.high)} out of network"
        summary += "."
        for extra in in_items[1:]:
            name = LABELS.get(extra.service, extra.service).replace(" (if needed)", "")
            rule = extra.explanation.split(": ", 1)[-1]
            summary += f" If you need {_article(name)}, add about {rng(extra.low, extra.high)} ({rule})."
    if ded_left > 0 and any(benefits.in_network.get(s) and benefits.in_network[s].deductible_applies for s in services):
        summary += f" Assumes ${ded_left:,.0f} of your deductible is left."
    return CostEstimate(
        ok=True,
        in_network_low=in_lo,
        in_network_high=in_hi,
        out_of_network_low=out_lo,
        out_of_network_high=out_hi,
        in_network_items=in_items,
        out_of_network_items=out_items,
        summary=summary,
    )
