"""Inter-agent message models and the Benefits schema.

Every message that crosses an agent boundary is defined here. No free-form dicts.
"""

from __future__ import annotations

from typing import Literal, Optional

from uagents import Model

CareType = Literal["telehealth", "urgent_care", "clinic", "pharmacy", "er"]
NetworkStatus = Literal["verified_in", "listed", "unverified", "verified_out"]
ServiceKey = Literal[
    "urgent_care",
    "er",
    "pcp",
    "specialist",
    "telehealth",
    "xray",
    "student_health_center",
    "generic_rx",
]

# ---------------------------------------------------------------- triage


class TriageRequest(Model):
    text: str


class TriageResult(Model):
    emergency: bool
    category: Optional[str] = None  # e.g. "cardiac", "mental_health"
    rule_id: Optional[str] = None
    care_type: CareType = "urgent_care"  # suggested care type when not an emergency
    likely_services: list[str] = []  # e.g. ["urgent_care", "xray"]
    ruleset_version: str = ""


# ---------------------------------------------------------------- plans


class ServiceBenefit(Model):
    kind: Literal["copay", "coinsurance", "not_covered", "free"]
    copay: float = 0.0
    coinsurance_pct: float = 0.0  # 0.2 = 20%
    deductible_applies: bool = False
    note: str = ""


class Benefits(Model):
    plan_id: str
    plan_name: str
    plan_type: str  # PPO / HMO / EPO
    is_demo: bool = True
    deductible: float
    oop_max: float
    in_network: dict[str, ServiceBenefit]
    out_of_network: dict[str, ServiceBenefit]
    rx_tiers: dict[str, float] = {}
    plain_english: list[str] = []
    source_note: str = ""


class PlanSummary(Model):
    plan_id: str
    plan_name: str


class PlanCatalogRequest(Model):
    pass


class PlanCatalog(Model):
    plans: list[PlanSummary]


class PlanRequest(Model):
    plan_id: Optional[str] = None
    free_text: Optional[str] = None  # used only when no plan_id: fuzzy/LLM match


class PlanResponse(Model):
    ok: bool
    benefits: Optional[Benefits] = None
    error: str = ""


# ---------------------------------------------------------------- care finder


class Provider(Model):
    npi: str
    name: str
    address: str
    city: str = ""
    zip: str = ""
    phone: str = ""
    taxonomy: str = ""
    distance_mi: Optional[float] = None
    hours: str = ""
    open_now: Optional[bool] = None
    maps_url: str = ""
    network_status: NetworkStatus = "unverified"
    status_source: str = ""
    verified_at: Optional[str] = None  # ISO timestamp when verified by phone


class CareSearchRequest(Model):
    zip: str
    care_type: CareType = "urgent_care"
    plan_id: Optional[str] = None
    limit: int = 5


class CareResults(Model):
    ok: bool
    providers: list[Provider] = []
    degraded: list[str] = []  # e.g. ["places_unavailable"]
    error: str = ""


# ---------------------------------------------------------------- cost


class CostRequest(Model):
    services: list[str]  # ServiceKey values
    benefits: Benefits
    deductible_met: float = 0.0


class LineItem(Model):
    service: str
    low: float
    high: float
    explanation: str


class CostEstimate(Model):
    ok: bool
    in_network_low: float = 0.0
    in_network_high: float = 0.0
    out_of_network_low: float = 0.0
    out_of_network_high: float = 0.0
    in_network_items: list[LineItem] = []
    out_of_network_items: list[LineItem] = []
    summary: str = ""
    error: str = ""


# ---------------------------------------------------------------- call verifier (P1)
#
# Concierge <-> Call Verifier. The Verifier is the merchant (Stripe key, verify, capture,
# cancel). The Concierge relays the AgentPaymentProtocol messages to/from the ASI:One user.
# call_id is the idempotency key for everything (checkout, call, capture, cancel).

CallStatus = Literal["verified", "not_accepted", "no_answer", "failed", "no_consent", "payment_failed"]


class VerifyQuoteRequest(Model):
    """Concierge -> Verifier, after the user approves the review card."""

    call_id: str
    provider: Provider
    plan_id: str
    plan_name: str
    language: str = "en"


class VerifyQuote(Model):
    """Verifier -> Concierge: what to put in RequestPayment to the user."""

    call_id: str
    ok: bool
    amount: str = "1.99"  # decimal string, as Funds.amount expects
    currency: str = "USD"
    payment_method: str = "stripe"
    deadline_seconds: int = 1800
    stripe: dict[str, str] = {}  # embedded Checkout: client_secret, checkout_session_id, publishable_key, ...
    description: str = ""
    error: str = ""


class PaymentCommitted(Model):
    """Concierge -> Verifier: the user sent CommitPayment. Verifier verifies with Stripe itself."""

    call_id: str
    transaction_id: str  # Stripe Checkout Session id (cs_...)


class PaymentAbandoned(Model):
    """Concierge -> Verifier: user rejected/cancelled payment; release anything held."""

    call_id: str
    reason: str = ""


class VerifyCallUpdate(Model):
    """Verifier -> Concierge: progress to narrate to the user."""

    call_id: str
    stage: Literal["payment_rejected", "calling", "retrying", "in_progress", "needs_personal_info"]
    message: str


class VerifyCallResult(Model):
    """Verifier -> Concierge: final outcome. charged=True only if the authorization was captured."""

    call_id: str
    status: CallStatus
    accepts_plan: Optional[bool] = None
    walk_ins_until: str = ""
    notes: str = ""
    verified_at: Optional[str] = None
    charged: bool = False
    transaction_id: str = ""
    attempts: int = 0
