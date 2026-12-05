"""End-to-end check of the P0 flow without ASI:One.

Runs every P0 agent plus a scripted test-client agent in one Bureau, sends the demo
conversation to the Concierge as real ChatMessages, prints every reply (text + card kind +
pretty-printed card_payload) and asserts the expected card at each step.

    .venv/bin/python scripts/test_client.py          # exit code 0 = all steps passed
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from uagents import Agent, Context  # noqa: E402
from uagents_core.contrib.protocols.chat import (  # noqa: E402
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    MetadataContent,
    TextContent,
)

from scripts.run_local import make_bureau  # noqa: E402

STEP_TIMEOUT = 75  # live NPI + ZIP lookups can be slow
QUIET = 2.0

client = Agent(name="coverage-test-client", seed="coverage-test-client-dev-seed")
inbox: asyncio.Queue[ChatMessage] = asyncio.Queue()


@client.on_message(ChatMessage)
async def _on_chat(ctx: Context, sender: str, msg: ChatMessage):
    await ctx.send(sender, ChatAcknowledgement(timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id))
    await inbox.put(msg)


@client.on_message(ChatAcknowledgement)
async def _on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
    pass


def chat(text: str | None = None, end: bool = False) -> ChatMessage:
    content = []
    if text is not None:
        content.append(TextContent(type="text", text=text))
    if end:
        content.append(EndSessionContent(type="end-session"))
    return ChatMessage(timestamp=datetime.now(timezone.utc), msg_id=uuid4(), content=content)


async def collect() -> list[ChatMessage]:
    """Wait for the first reply, then keep collecting until QUIET seconds pass with nothing new."""
    out = [await asyncio.wait_for(inbox.get(), STEP_TIMEOUT)]
    while True:
        try:
            out.append(await asyncio.wait_for(inbox.get(), QUIET))
        except asyncio.TimeoutError:
            return out


def describe(msgs: list[ChatMessage]) -> list[dict]:
    """-> [{'text': ..., 'meta': {...}, 'payload': {...}}] and print them."""
    out = []
    for m in msgs:
        item: dict = {"text": "", "meta": None, "payload": None}
        for c in m.content:
            if isinstance(c, TextContent):
                item["text"] += c.text
            elif isinstance(c, MetadataContent):
                item["meta"] = dict(c.metadata)
                item["payload"] = json.loads(c.metadata["card_payload"])
        print(f"  TEXT: {item['text']}")
        if item["meta"]:
            m2 = {k: v for k, v in item["meta"].items() if k != "card_payload"}
            print(f"  CARD: {m2}")
            print("  PAYLOAD: " + json.dumps(item["payload"], indent=2, ensure_ascii=False).replace("\n", "\n  "))
        out.append(item)
    return out


def card(items: list[dict]) -> dict | None:
    return next((i for i in items if i["meta"]), None)


async def run_script(ctx: Context, concierge: str) -> int:
    await asyncio.sleep(2)
    results: list[tuple[str, bool, str]] = []

    async def step(name: str, text: str | None, check, end: bool = False):
        print(f"\n=== {name}: {text!r}")
        await ctx.send(concierge, chat(text, end=end))
        try:
            items = describe(await collect())
        except asyncio.TimeoutError:
            results.append((name, False, "no reply"))
            print("  !! no reply")
            return None
        ok, why = check(items)
        results.append((name, ok, why))
        print(f"  => {'PASS' if ok else 'FAIL'} {why}")
        return items

    def is_kind(kind: str, terminal: bool | None = None):
        def check(items):
            c = card(items)
            if not c:
                return False, f"expected {kind} card, got text only"
            if c["meta"]["card_kind"] != kind:
                return False, f"expected {kind}, got {c['meta']['card_kind']}"
            if c["meta"].get("card_protocol_version") != "1":
                return False, "missing card_protocol_version"
            t = c["meta"].get("is_terminal") == "true"
            if terminal is not None and t != terminal:
                return False, f"is_terminal={t}"
            return True, f"{kind} card '{c['payload'].get('title')}'"

        return check

    await step("a emergency", "chest pain and can't breathe", is_kind("detail", terminal=True))

    # new session: EndSessionContent clears the Concierge's stored state
    print("\n=== (end session)")
    await ctx.send(concierge, chat(end=True))
    await asyncio.sleep(1)

    await step(
        "b symptom",
        "I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen",
        is_kind("form", terminal=False),
    )
    await step(
        "c submit form",
        json.dumps({"action": "submit_insurance", "plan_id": "demo-university-ppo", "zip": "95112", "language": "en"}),
        is_kind("detail", terminal=False),
    )

    def carousel_check(items):
        ok, why = is_kind("carousel", terminal=False)(items)
        if not ok:
            return ok, why
        its = card(items)["payload"]["items"]
        if not all(i["id"].isdigit() and len(i["id"]) == 10 for i in its):
            return False, "item ids are not NPIs"
        if not any("$" in i.get("secondary_text", "") for i in its):
            return False, "no cost estimates on items"
        return True, f"{len(its)} providers, e.g. {its[0]['title']} | {its[0]['secondary_text']}"

    car = await step("d find care", json.dumps({"action": "find_care", "care_type": "urgent_care"}), carousel_check)
    first_npi = None
    if car and card(car):
        first_npi = card(car)["payload"]["items"][0]["id"]

    def verify_check(items):
        txt = " ".join(i["text"] for i in items).lower()
        if card(items):
            return False, "unexpected card"
        return ("isn't switched on yet" in txt), "verification-disabled text" if "switched on" in txt else txt[:80]

    await step("e verify", json.dumps({"action": "verify", "npi": first_npi or "0000000000"}), verify_check)

    print("\n=== SUMMARY")
    for name, ok, why in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}: {why}")
    return 0 if results and all(ok for _, ok, _ in results) else 1


def main() -> None:
    bureau, agents = make_bureau(extra=[client])
    concierge = agents["concierge"].address

    @client.on_event("startup")
    async def _start(ctx: Context):
        async def runner():
            code = 1
            try:
                code = await run_script(ctx, concierge)
            finally:
                sys.stdout.flush()
                os._exit(code)

        asyncio.get_event_loop().create_task(runner())

    bureau.run()


if __name__ == "__main__":
    main()
