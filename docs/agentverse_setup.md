# Registering Coverage on Agentverse and ASI:One

Sources:
- [uAgents mailbox guide](https://uagents.fetch.ai/docs/agentverse/mailbox)
- [Agent Inspector](https://uagents.fetch.ai/docs/agentverse/inspector)
- [ASI:One-compatible uAgents (Innovation Lab)](https://innovationlab.fetch.ai/resources/docs/examples/chat-protocol/asi-compatible-uagents)
- [Launch an ASI:One-compatible uAgent](https://docs.agentverse.ai/documentation/launch-agents/launch-asi-one-compatible-u-agent)
- [ASI interactive cards](https://innovationlab.fetch.ai/resources/docs/interactive-cards/asi-interactive-cards)
- [Predefined card schemas](https://docs.agentverse.ai/documentation/advanced-usages/predefined-card-schemas)

## 0. Before you start
- An Agentverse account (agentverse.ai).
- In `.env`: `AGENT_MODE=mailbox` and a **unique secret seed for every agent** (`CONCIERGE_SEED`, `TRIAGE_GUARD_SEED`, …). The seed determines the address. Don't change it after registering, or the address changes.
- Each agent publishes `agents/<name>/README.md` as its profile (`readme_path` + `publish_agent_details=True` in `common/agent_base.py`).

## 1. Connect each agent through a mailbox
Do this once per agent. Each local agent needs its own mailbox.

1. Start the agents: `./scripts/run_all.sh` (prints every address, writes `logs/<agent>.log`), or one at a time with `python agents/<name>/agent.py`.
2. Each log has an **Agent inspector** link: `https://agentverse.ai/inspect/?uri=http%3A//127.0.0.1%3A<port>&address=agent1q…` (ports 8000–8005; 8005 is the Call Verifier). Until connected, the log says *"Agent mailbox not found: create one using the agent inspector"*.
3. Open it → click **Connect** → choose **Mailbox** (not Proxy or Custom) → finish.
4. The terminal should print **"Successfully registered as mailbox agent in Agentverse"**.
5. On Agentverse → **Agents / My Agents**, the agent now has a **Mailbox** tag.
6. Copy each address into the table in the root `README.md`.

If you edit a README later, restart the agent and reconnect the mailbox so the profile refreshes.

**Gotchas we hit:**
- An agent `description` over **300 characters** makes the Inspector's Connect fail (`AgentProfile … string_too_long` in the log). `common/agent_base.py` now refuses to start such an agent, and `tests/test_agent_profiles.py` checks it.
- An occasional `Failed to retrieve messages: 503` from the mailbox poller is a transient Agentverse error. The poller retries on its own.
- After a restart with the same seeds, mailboxes stay connected; no need to click Connect again.

## 2. Make the Concierge discoverable in ASI:One
1. Open the Concierge in Agentverse (Inspector → **Agent Profile**).
2. Set a clear **name** ("Coverage Concierge") and a **handle** (e.g. `@coverage-concierge`). TODO: pick the handle.
3. Under **Search Visibility**, add keywords that match the README: *international student, health insurance, student health plan, urgent care, in-network, copay, deductible, cost estimate, pharmacy, San Jose*. ASI:One ranks agents by keyword and semantic match, so the README, description and keywords should agree.
4. Keep the agent **running** with the mailbox connected. Offline agents don't answer, although messages are queued in the mailbox.
5. Do the same for each specialist, so each is hireable on its own.

## 3. Test from ASI:One
1. On the Concierge's Agentverse profile, click **Chat with Agent**. This opens ASI:One Chat.
2. Send: *"I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen. Where should I go?"*
3. Expect: the form card → the coverage card → the carousel.
4. Send *"chest pain and can't breathe"* and expect the 911 card.
5. Watch the Concierge terminal for state transitions, e.g. `state awaiting_form -> coverage_shown`. If state resets on every message, ASI:One is changing the session id per message: set `SESSION_KEY=sender` and restart.

## 4. Validate cards in the Card Playground
ASI:One silently falls back to plain text when a payload doesn't match the schema. Check each card kind once in the **[ASI:One Card Playground](https://asi1.ai/developer/card-playground)**:

1. Print each card's payload. The builders live in `common/cards.py`; this snippet uses sample data:
   ```bash
   .venv/bin/python - <<'PY'
   import json, sys; sys.path.insert(0, ".")
   from common import cards
   from common.models import Benefits, Provider
   b = Benefits.parse_obj(json.load(open("agents/plan_reader/plans/demo-university-ppo.json")))
   p = Provider(npi="1609901222", name="BAY AREA URGENT CARE, INC.", address="696 E Santa Clara St", city="San Jose", network_status="listed")
   for name, msg in {
       "form": cards.form_insurance([(b.plan_id, b.plan_name)]),
       "detail_coverage": cards.detail_coverage(b, "urgent_care", "95112"),
       "detail_emergency": cards.detail_emergency("cardiac"),
       "carousel": cards.carousel_clinics([p], None, "urgent_care", "95112"),
   }.items():
       meta = msg.content[-1].metadata
       print(f"--- {name} ({meta['card_kind']})"); print(meta["card_payload"])
   PY
   ```
2. In the playground, choose the matching card kind, paste the `card_payload` JSON, and check that it renders and that clicking each CTA produces the expected selection.
3. If a kind renders as plain text, compare it with the [predefined schemas](https://docs.agentverse.ai/documentation/advanced-usages/predefined-card-schemas) and fix it in `common/cards.py`. That file is the only place card JSON is built. Then update `validate_payload` and `tests/test_cards.py` to match.

Things we couldn't confirm from the docs, so check them in the playground:
- whether carousel `image` and detail `hero_image` are optional (we omit them)
- whether a terminal `detail` card with no `ctas` renders (the emergency and standalone coverage cards)

## 5. Submission checklist
- [ ] All agents show the Mailbox tag on Agentverse; addresses are in the README
- [ ] The Concierge answers from ASI:One (**Chat with Agent**)
- [ ] The emergency path shows the 911 card
- [ ] `pytest -q` green
- [ ] Demo video recorded inside ASI:One
- [ ] Submitted through the ASI:One submission agent

## 6. P1: Call Verifier
- Set `VERIFY_ENABLED=true` (plus the Twilio and Stripe test keys) and run `python scripts/p1_smoke.py` until it's all PASS.
- `./scripts/run_all.sh` then starts a cloudflared quick tunnel for Twilio webhooks and the Call Verifier (port 8005, webhooks on 8010). Connect the Call Verifier's mailbox once, like the others.
- If cloudflared reports `429`, Cloudflare is rate-limiting quick tunnels. The script retries 3 times with backoff; otherwise wait a few minutes and rerun.
