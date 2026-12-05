"""P1 preflight: checks Twilio, Stripe (test mode), numbers and the webhook tunnel.

Read-only by default: it never places a call or creates a charge, and never prints
secrets (keys, tokens, SIDs and phone numbers are masked).

    .venv/bin/python scripts/p1_smoke.py
    .venv/bin/python scripts/p1_smoke.py --place-test-call   # one call to DEMO_CLINIC_NUMBER, asks y/N first
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common.config import env  # noqa: E402  (loads .env, sets up CA certs)

E164 = re.compile(r"^\+[1-9]\d{7,14}$")
REQUIRED = [
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "TWILIO_FROM_NUMBER",
    "DEMO_CLINIC_NUMBER",
    "DEMO_USER_NUMBER",
    "STRIPE_SECRET_KEY",
    "STRIPE_PUBLISHABLE_KEY",
]
TEST_SENTENCE = (
    "Hello. This is a one-time test call from the Coverage hackathon project, placed by an automated AI "
    "assistant. No action is needed. Goodbye."
)

results: list[tuple[str, bool | None, str]] = []


def check(name: str, ok: bool | None, detail: str = "") -> None:
    results.append((name, ok, detail))
    tag = {True: "PASS", False: "FAIL", None: "SKIP"}[ok]
    print(f"[{tag}] {name}" + (f": {detail}" if detail else ""))


def mask(value: str, keep: int = 4) -> str:
    """Fixed-width mask: reveals neither the secret nor its length."""
    if not value:
        return "(empty)"
    return "••••" + value[-keep:] if len(value) > keep * 2 else "••••"


def check_env() -> None:
    for name in REQUIRED:
        check(f"env {name} is set", bool(env(name)))
    v = env("VERIFY_ENABLED", "false").lower()
    check("env VERIFY_ENABLED", v in ("1", "true", "yes", "on"), f"currently '{v}' (set true to turn on phone verification)")


def check_numbers() -> None:
    for name in ("TWILIO_FROM_NUMBER", "DEMO_CLINIC_NUMBER", "DEMO_USER_NUMBER"):
        val = env(name)
        check(f"{name} is E.164 (+15551234567)", bool(E164.match(val)), mask(val))
    clinic, user = env("DEMO_CLINIC_NUMBER"), env("DEMO_USER_NUMBER")
    if clinic and user:
        check("DEMO_CLINIC_NUMBER differs from DEMO_USER_NUMBER", clinic != user,
              "the 'clinic' and the 'patient' should be two different team phones")


def check_stripe() -> None:
    sk, pk = env("STRIPE_SECRET_KEY"), env("STRIPE_PUBLISHABLE_KEY")
    check("STRIPE_SECRET_KEY is a TEST key (sk_test_)", sk.startswith("sk_test_"), "sk_test_" + mask(sk[8:]) if sk.startswith("sk_test_") else mask(sk))
    check("STRIPE_PUBLISHABLE_KEY is a TEST key (pk_test_)", pk.startswith("pk_test_"), "pk_test_" + mask(pk[8:]) if pk.startswith("pk_test_") else mask(pk))
    if not sk.startswith("sk_test_"):
        check("Stripe API reachable (read-only Balance.retrieve)", None, "skipped: refusing to call Stripe with a non-test key")
        return
    try:
        import stripe

        stripe.api_key = sk
        stripe.max_network_retries = 1
        bal = stripe.Balance.retrieve()
        livemode = getattr(bal, "livemode", None)
        check("Stripe API reachable (read-only Balance.retrieve)", True, f"livemode={livemode}")
        check("Stripe account is in test mode", livemode is False)
    except Exception as e:  # noqa: BLE001
        check("Stripe API reachable (read-only Balance.retrieve)", False, type(e).__name__)


def twilio_client():
    from twilio.rest import Client

    return Client(env("TWILIO_ACCOUNT_SID"), env("TWILIO_AUTH_TOKEN"))


def check_twilio() -> bool | None:
    """Returns True if trial account, False if full, None if unknown."""
    sid = env("TWILIO_ACCOUNT_SID")
    if not (sid and env("TWILIO_AUTH_TOKEN")):
        check("Twilio credentials valid", None, "skipped: credentials not set")
        return None
    try:
        client = twilio_client()
        acct = client.api.v2010.accounts(sid).fetch()
        check("Twilio credentials valid (read-only account fetch)", True, f"account {mask(sid)}, status={acct.status}")
        check("Twilio account is active", acct.status == "active", acct.status)
        trial = (acct.type or "").lower() == "trial"
        check("Twilio account type", True, f"{acct.type}" + (" (trial restrictions apply, see below)" if trial else ""))
    except Exception as e:  # noqa: BLE001
        check("Twilio credentials valid (read-only account fetch)", False, type(e).__name__)
        return None

    frm = env("TWILIO_FROM_NUMBER")
    try:
        owned = client.incoming_phone_numbers.list(phone_number=frm, limit=1)
        ok = bool(owned)
        detail = mask(frm)
        if not ok:
            n_owned = len(client.incoming_phone_numbers.list(limit=50))
            detail += (
                f": not a Twilio number on this account (it owns {n_owned} number(s)). "
                "Get one in Twilio Console > Phone Numbers > Buy a number (trial accounts get one free), "
                "then put it in TWILIO_FROM_NUMBER"
            )
        if ok:
            caps = owned[0].capabilities or {}
            detail += f", voice={caps.get('voice')}"
            ok = bool(caps.get("voice", True))
        check("TWILIO_FROM_NUMBER belongs to this account and can make calls", ok, detail)
    except Exception as e:  # noqa: BLE001
        check("TWILIO_FROM_NUMBER belongs to this account", False, type(e).__name__)

    if trial:
        for name in ("DEMO_CLINIC_NUMBER", "DEMO_USER_NUMBER"):
            num = env(name)
            try:
                verified = bool(client.outgoing_caller_ids.list(phone_number=num, limit=1))
                check(f"trial: {name} is a verified caller ID", verified,
                      mask(num) + ("" if verified else ": verify it in Twilio Console > Phone Numbers > Verified Caller IDs"))
            except Exception as e:  # noqa: BLE001
                check(f"trial: {name} is a verified caller ID", False, type(e).__name__)
    return trial


def check_tunnel() -> None:
    import httpx

    check("cloudflared installed", shutil.which("cloudflared") is not None)
    port = env("CALL_WEBHOOK_PORT", "8010")
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=3)
        check(f"Call Verifier webhook server on localhost:{port} (/healthz)", r.status_code == 200, f"HTTP {r.status_code}")
    except httpx.HTTPError as e:
        check(f"Call Verifier webhook server on localhost:{port} (/healthz)", None,
              f"not running ({type(e).__name__}); start agents with VERIFY_ENABLED=true")
    base = os.environ.get("PUBLIC_BASE_URL") or env("PUBLIC_BASE_URL")
    if not base:
        check("public tunnel reachable (PUBLIC_BASE_URL/healthz)", None,
              "PUBLIC_BASE_URL not set (run_all.sh sets it when VERIFY_ENABLED=true)")
        return
    try:
        r = httpx.get(base.rstrip("/") + "/healthz", timeout=8)
        check("public tunnel reachable (PUBLIC_BASE_URL/healthz)", r.status_code == 200, f"HTTP {r.status_code}")
    except httpx.HTTPError as e:
        check("public tunnel reachable (PUBLIC_BASE_URL/healthz)", False, type(e).__name__)


def place_test_call() -> None:
    clinic = env("DEMO_CLINIC_NUMBER")
    if not E164.match(clinic):
        print("Refusing: DEMO_CLINIC_NUMBER is not a valid E.164 number.")
        return
    print(f"\nThis will place ONE real call from your Twilio number to DEMO_CLINIC_NUMBER ({mask(clinic)}).")
    print("It only says a fixed test sentence and hangs up. It never calls any other number.")
    if input("Place the test call? [y/N] ").strip().lower() != "y":
        print("Not calling.")
        return
    from twilio.twiml.voice_response import VoiceResponse

    vr = VoiceResponse()
    vr.say(TEST_SENTENCE, language="en-US")
    call = twilio_client().calls.create(to=clinic, from_=env("TWILIO_FROM_NUMBER"), twiml=str(vr), timeout=20)
    print(f"Call placed (sid {mask(call.sid)}). Status: {call.status}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--place-test-call", action="store_true", help="place ONE call to DEMO_CLINIC_NUMBER (asks first)")
    args = ap.parse_args()

    print("Coverage P1 preflight (read-only; secrets and numbers are masked)\n")
    check_env()
    check_numbers()
    check_stripe()
    trial = check_twilio()
    check_tunnel()

    failed = [n for n, ok, _ in results if ok is False]
    print(f"\n{len(results) - len(failed)} ok/skipped, {len(failed)} failed.")
    if trial:
        print(
            "Note: Twilio TRIAL account. Calls can only go to verified caller IDs, and every call starts with "
            "Twilio's trial announcement (the callee must press a key before the AI speaks). Upgrade the "
            "account to remove both."
        )
    if args.place_test_call:
        place_test_call()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
