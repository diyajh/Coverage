# 3-minute demo script

Record everything inside ASI:One (Concierge → **Chat with Agent**). Use demo data only: a demo plan, ZIP 95112, no real member IDs.
Beats marked **[P1]** use the Call Verifier and Payment Protocol (live with `VERIFY_ENABLED=true`). The **P0 alternative** lines are a fallback if Twilio or Stripe isn't available on demo day.

| Time | Beat | What to show / say |
|---|---|---|
| 0:00–0:20 | **Hook** | "More than a million international students must carry US health insurance. Most have no idea how to use it. Coverage fixes that inside one ASI:One chat." |
| 0:20–0:35 | **Safety beat** | Type *"chest pain and can't breathe"* → the 🚨 Call 911 card appears instantly. Say: "Fixed rules run before any AI. They can't be skipped. If the triage agent is down, the Concierge runs the same rules itself." |
| 0:35–0:50 | **Symptom** | Type *"I'm an international student at SJSU, I twisted my ankle playing soccer and it's swollen. Where should I go?"* → the "Your insurance" form card. |
| 0:50–1:10 | **Plan** | Pick *University Student PPO (demo)*, enter ZIP 95112 → the "Your coverage in plain English" card. Point at: deductible left, $25 urgent care copay, X-rays 20% after the deductible. |
| 1:10–1:40 | **Care** | Tap **Find urgent care** → the carousel of real NPI-registered clinics with network badges, distance and "Est. visit $25 · X-ray if needed: +$100–$250" (the visit matches the plan's $25 copay; extras are labeled). Say: "Real provider data from the federal NPI Registry. Badges are honest: listed versus verified." |
| 1:40–2:15 | **[P1, live] Verify call** | Tap **Verify by phone ($1.99)** → review card (who, what it asks, AI disclosure, price, "demo: calls our test line") → Approve → Stripe test checkout in ASI:One (card 4242 4242 4242 4242): "that's only a hold" → live call on speaker to a teammate playing the receptionist: AI disclosure, consent, "Do you accept…?", "Walk-ins until…?". The receptionist asks for a date of birth → the AI says the patient will give it directly, and ASI:One shows the notice → "Verified ✅" card, payment captured, the badge becomes *Verified today*. **P0 alternative:** tap it and show the clinic's phone and directions link, then tap **Find a pharmacy** to show the pharmacy carousel. |
| 2:15–2:40 | **[P1, live] Failure case** | Verify again; the teammate lets it ring out twice → "Couldn't verify; here's the number, and you weren't charged" (CancelPayment; the Stripe hold is released, so nothing was ever charged). **P0 alternative:** show graceful degradation: "Live hours unavailable, call ahead", and say every tool call has a timeout, retry and fallback. |
| 2:40–3:00 | **Architecture and business** | Show the Agentverse "My Agents" page: six agents, each with its own profile, each hireable. Quick cut: chat *"urgent care near 95112"* directly to the Care Finder. "Universities license Coverage so verified calls are free for their students." |

## Prep checklist
- [ ] On good wifi the day before: `python scripts/snapshot_npi.py` is all OK, and `data/npi_snapshot/` is committed (venue wifi fallback: the carousel still works, labeled "saved listing")
- [ ] All agents running and showing the Mailbox tag; run one warm-up conversation first (the first NPI and ZIP lookups are slower; ZIPs are then cached)
- [ ] Optional: set `GOOGLE_PLACES_KEY` so cards show "Open now" and hours
- [ ] Type "start over" between takes
- [ ] **[P1]** `VERIFY_ENABLED=true`; `python scripts/p1_smoke.py` is all PASS (test-mode keys, Twilio number owned, demo numbers verified on a trial account)
- [ ] **[P1]** The teammate's phone is `DEMO_CLINIC_NUMBER`, ringer on, ready to play the receptionist (and to let it ring out for the failure take)
- [ ] **[P1]** Twilio trial account: the answerer presses a key after the trial announcement; cut that from the video
- [ ] **[P1]** Show the Stripe test dashboard afterwards: one captured $1.99 and one cancelled hold
