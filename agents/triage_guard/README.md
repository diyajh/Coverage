<!-- address: fill after first run -->
# Coverage Triage Guard

**A deterministic medical-emergency screener.** Send symptoms in plain text (English, Spanish, Mandarin, Hindi/Hinglish or Korean), and get back either an emergency card (call 911 / go to the ER; 988 for a mental-health crisis; Poison Control for an overdose; RAINN after a sexual assault) or the *type* of care that usually fits: telehealth, urgent care, clinic or pharmacy.

- **No LLM in the decision.** Versioned regex rules (`rules.yaml`) cover cardiac, breathing, stroke, bleeding, loss of consciousness and seizure, anaphylaxis, mental-health crisis, major trauma, and poisoning.
- **Negation-aware within a clause.** "no chest pain" is not flagged; "No, I have chest pain" is.
- **Designed to over-trigger.** A false 911 card costs a click; a missed emergency can cost a life.
- **Never diagnoses.**
- **Logs only the decision** (rule id and care type), never the symptom text.

## Chat usage
- *"sore throat and a cough"* → "No emergency red flags… The usual place for this is telehealth."
- *"my throat is closing"* → 🚨 emergency card
- *"I want to hurt myself"* → 988 crisis card

## Agent-to-agent messages
`TriageRequest`
| field | type |
|---|---|
| `text` | str |

`TriageResult`
| field | type | notes |
|---|---|---|
| `emergency` | bool | |
| `category` | str \| null | `cardiac`, `respiratory`, `neurological`, `bleeding`, `allergic`, `mental_health`, `trauma`, `other` |
| `rule_id` | str \| null | matched rule |
| `care_type` | `telehealth` \| `urgent_care` \| `clinic` \| `pharmacy` \| `er` | `er` when emergency |
| `likely_services` | list[str] | e.g. `["urgent_care", "xray"]` for an injury |
| `ruleset_version` | str | |

## Protocols
- AgentChatProtocol 0.3.0
- CoverageTriage 1.0.0 (`TriageRequest` → `TriageResult`)

## Limitations
Keyword rules in English only. This is not a medical device and not a substitute for calling 911 if you think it's an emergency.
