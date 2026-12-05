"""Environment config and agent identity/address resolution."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# python.org macOS builds ship without a CA bundle, so aiohttp (used by uagents for
# Agentverse / Almanac / mailbox) fails TLS verification. Point it at certifi's bundle.
try:
    import certifi

    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    # aiohttp builds its verified SSLContext at import time, which may already have happened
    # (uagents imports it), so also load the bundle into that existing context.
    import aiohttp.connector as _aio_conn

    _ctx = getattr(_aio_conn, "_SSL_CONTEXT_VERIFIED", None)
    if _ctx is not None:
        _ctx.load_verify_locations(cafile=certifi.where())
except ImportError:  # pragma: no cover
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
load_dotenv(REPO_ROOT / ".env")


@dataclass(frozen=True)
class AgentSpec:
    key: str  # env prefix, e.g. CARE_FINDER
    name: str  # Agentverse display name
    port: int


AGENTS: dict[str, AgentSpec] = {
    "concierge": AgentSpec("CONCIERGE", "Coverage Concierge", 8000),
    "triage_guard": AgentSpec("TRIAGE_GUARD", "Coverage Triage Guard", 8001),
    "plan_reader": AgentSpec("PLAN_READER", "Coverage Plan Reader", 8002),
    "care_finder": AgentSpec("CARE_FINDER", "Coverage Care Finder", 8003),
    "cost_estimator": AgentSpec("COST_ESTIMATOR", "Coverage Cost Estimator", 8004),
    "call_verifier": AgentSpec("CALL_VERIFIER", "Coverage Call Verifier", 8005),
}


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def agent_mode() -> str:
    """'mailbox' (Agentverse / ASI:One) or 'local' (127.0.0.1 endpoints, dev only)."""
    return env("AGENT_MODE", "mailbox").lower()


def seed_for(agent: str) -> str:
    spec = AGENTS[agent]
    seed = env(f"{spec.key}_SEED")
    if not seed:
        # Dev fallback only. Anyone who knows this string controls the address,
        # so real deployments MUST set <AGENT>_SEED in .env.
        seed = f"coverage-{agent}-insecure-dev-seed"
    return seed


def address_for(agent: str) -> str:
    """Address of a specialist: explicit override, else derived from its seed."""
    override = env(f"{AGENTS[agent].key}_ADDRESS")
    if override:
        return override
    from uagents_core.identity import Identity

    return Identity.from_seed(seed_for(agent), 0).address
