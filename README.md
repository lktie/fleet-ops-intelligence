# Fleet Ops Intelligence Agent

An AI-powered operations briefing tool for bus fleet management.

Detects silent failures across a 50-bus fleet — network outages, GPS faults, ticketing app crashes — and generates a plain-English daily briefing for an operations supervisor. Built as a portfolio project demonstrating AI product thinking applied to a real operational domain.

---

## The problem this solves

Bus fleet operations run on multiple overlapping systems: GPS tracking via MQTT, device connectivity via RabbitMQ, and fare transactions via ticketing terminals. When something goes wrong, the information exists in backend logs — but nobody is watching all three signals together.

In practice, failures surfaced like this:

- A driver calls in because the ticketing machine won't work
- An engineer notices unsettled transactions while reviewing logs for a different issue
- Operations realises a bus has been offline for hours only when it doesn't return to depot

The gap is not data — it's detection and classification. This tool closes that gap.

### Before vs after

| Metric | Manual process | With this tool | Basis |
|--------|---------------|----------------|-------|
| First bus offline → ops aware | ~1 hour | ~5 minutes | Observed |
| Classify fleet-wide vs bus-specific fault | ~1 hour | Instant | Observed |
| Buses with unsettled transactions found late | ~20 / month | 0 missed | Estimated |
| Daily ops briefing preparation time | ~4 hours | ~30 minutes | Estimated |
| GPS antenna faults going undetected | ~30 / month | 0 missed | Estimated |

*Observed = directly witnessed in production operations. Estimated = informed by domain experience, not formally measured.*

---

## What the tool does

Ingests three signal streams from a simulated 8-hour operating day across 50 buses:

- **GPS via MQTT** — position events every 5 seconds per bus
- **RabbitMQ heartbeat** — broker connection state per device
- **Transaction timestamps** — fare payment events per terminal

Detects anomalies by cross-referencing all three signals, then classifies each fault into one of five types:

| Fault type | Signal pattern | What it means |
|------------|---------------|---------------|
| `FLEET_WIDE_OUTAGE` | Many buses: GPS silent + MQ down, same window | Network provider outage — call the provider |
| `BUS_SPECIFIC_NETWORK` | One bus: GPS silent + MQ down, extended | SIM or device fault — send to workshop |
| `GPS_ANTENNA_FAULT` | One bus: GPS silent, MQ alive, tx flowing | GPS hardware fault — bus running location-blind |
| `INTERMITTENT` | One bus: repeated short drops across shift | Unstable SIM or antenna — schedule inspection |
| `APP_CRASH` | One bus: GPS fine, MQ down, tx stopped | Ticketing app crashed — network was never the issue |

The classification matters. Most alert systems say "something is down." This tool tells the supervisor whether to call the network provider, send a mechanic, or restart an app. Those are three different actions with very different costs.

Passes the structured fault report to Claude API, which generates a plain-English briefing written for a non-technical operations supervisor — no jargon, action-first, under 400 words.

---

## Architecture

```
┌─────────────────────────────────────────────────────┐
│              Layer 1 — Synthetic data                │
│                                                      │
│  GPS via MQTT      RabbitMQ heartbeat   Tx timestamps│
│  (5-sec interval)  (connect/disconnect) (per fare)  │
└──────────────┬──────────────┬──────────────┬────────┘
               │              │              │
               ▼              ▼              ▼
┌─────────────────────────────────────────────────────┐
│           Layer 2 — Detection engine                 │
│                                                      │
│  Signal aggregator (joins all three per bus)         │
│       │                                              │
│  Anomaly scorer (GPS gaps · MQ drops · tx silence)  │
│       │                                              │
│  Classifier (5 fault types, priority-ordered)        │
└───────────────────────────┬─────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────┐
│              Layer 3 — AI briefing                   │
│                                                      │
│  Context builder → Claude API (claude-sonnet-4-6)   │
│  Plain-English ops briefing for supervisor           │
└───────────────────────────┬─────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────┐
│              Streamlit dashboard                     │
│                                                      │
│  Status bar · Fleet stats · Fault cards · Briefing  │
└─────────────────────────────────────────────────────┘
```

**Key design decision — classifier priority order:**

Classifiers run in sequence. Fleet-wide is checked first so buses caught in a provider outage are not double-classified as individual faults. Intermittent runs before bus-specific so a bus with repeated drops is not misclassified as a single sustained outage on its first drop window. Classification is mutually exclusive — each bus appears in at most one fault type.

---

## Project structure

```
fleet-ops-intelligence/
├── data/
│   ├── generate.py           # Synthetic data generator
│   ├── gps_events.json       # 235,574 GPS events (generated)
│   ├── rabbitmq_events.json  # 140 MQ state change events (generated)
│   └── transaction_events.json # 3,583 fare transactions (generated)
├── core/
│   ├── detector.py           # Anomaly detection + classification engine
│   └── briefing.py           # Claude API integration + demo mode
├── ui/
│   └── dashboard.py          # Streamlit dashboard (signal timeline, fleet map, briefing)
├── tests/
│   └── test_detector.py      # Classifier + priority-order test suite
├── requirements.txt
└── README.md
```

---

## How to run

### Prerequisites

- Python 3.10 or higher
- pip

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Generate synthetic data

```bash
python data/generate.py
```

This creates the three JSON files in `data/`. Output is deterministic — same data every run (seeded). You will see:

```
Fleet Ops Intelligence — Synthetic Data Generator
Fleet size : 50 buses
Shift      : 06:00 – 14:00
...
Generating GPS events... 235,574 events → gps_events.json
Generating RabbitMQ events... 140 events → rabbitmq_events.json
Generating transaction events... 3,583 events → transaction_events.json
```

### 3. Run the dashboard

**Demo mode (default — no API key needed, zero cost):**

```bash
streamlit run ui/dashboard.py
```

Open `http://localhost:8501` in your browser.

**Live mode (calls Claude API — charges apply):**

```bash
export ANTHROPIC_API_KEY=your_key_here
export DEMO_MODE=false
streamlit run ui/dashboard.py
```

In live mode, the dashboard calls `claude-sonnet-4-6` to generate the briefing from the actual detected faults. The toggle in the UI lets you switch between modes mid-session. The briefing is cached per mode, so reruns and toggles don't repeat the API call — use the **↻ Reload data** button to regenerate.

The dashboard renders three views of the shift:

- **Signal timeline** — per-bus Gantt of every GPS / broker / ticketing gap, so you can see when each bus went dark and for how long
- **Fleet map** — last known position of every bus, coloured by worst severity this shift
- **Fault cards + AI briefing** — the classified faults with recommended actions, and the plain-English supervisor briefing

### 4. Run the tests

```bash
pytest tests/ -q
```

Covers all five fault classifiers, the priority/mutual-exclusivity ordering, threshold boundaries, and the report fields the dashboard consumes.

---

## Demo mode vs live mode

| | Demo mode | Live mode |
|--|-----------|-----------|
| Cost | Free | Claude API usage |
| Briefing source | Pre-generated, written from real operational experience | Generated by Claude from live detection output |
| API key required | No | Yes (`ANTHROPIC_API_KEY`) |
| Default | Yes | Set `DEMO_MODE=false` |
| Use case | Portfolio demos, local testing | Production simulation |

The pre-generated demo briefing is written from direct operational experience — the recommended actions, escalation paths, and plain-English descriptions reflect how these issues were actually handled in production.

---

## Fault scenarios injected

The data generator injects five fault scenarios to exercise all classifier paths:

| Scenario | Bus(es) | Window | What it tests |
|----------|---------|--------|---------------|
| A — Fleet-wide outage | 39 buses (B006–B045) | 08:00–09:30 | Provider outage detection |
| B — Bus-specific network | B003 | 06:30–13:30 | Sustained single-bus fault |
| C — GPS antenna fault | B047 | 07:00–12:00 | GPS silent, MQ alive, tx flowing |
| D — Intermittent connection | B027 | 5 drops across shift | Repeated drop pattern |
| E — App crash | B049 | 09:00–10:00 | GPS fine, broker dropped |

Scenario C is the most operationally significant — a bus running for 5 hours with no location data while still processing tickets. This fault was previously invisible in manual operations.

---

## Domain context

This tool is built on 10 years of direct experience in bus fleet technology — AFC ticketing systems, NFC/HCE virtual card architecture, MQTT-based GPS infrastructure, and cross-border payment operations. The fault scenarios, signal patterns, escalation paths, and recommended actions are grounded in real operational problems observed in production fleet environments.

The synthetic data uses realistic coordinates (Johor Bahru bounding box), realistic transaction frequencies (1 fare per 3–8 minutes per bus), and realistic fault durations (network outages of 30–120 minutes, SIM faults persisting for hours).

> **Data notice:** All data in this project is fully synthetic, generated by `data/generate.py`. No proprietary data, systems, confidential information, or intellectual property from any employer was used in this project. The operational patterns described reflect industry-wide challenges common across fleet-based transit operators.

---

## Tech stack

| Component | Choice | Why |
|-----------|--------|-----|
| Language | Python 3.10+ | Readable, no build step, portfolio-friendly |
| Signal processing | pandas | DataFrame joins across three signal types |
| AI integration | Anthropic SDK (`claude-sonnet-4-6`) | Plain-English briefing generation |
| Dashboard | Streamlit | Single-file UI, runs locally, no frontend build |
| Data | Synthetic JSON | No NDAs, no real passenger data, fully reproducible |

---

## Business value

Most alert systems tell you something is down. This tool tells you what kind of down it is and what to do about it. That distinction drives three separate layers of value.

**Layer 1 — Detection speed**

Time from first bus going offline to ops team aware drops from ~1 hour to ~5 minutes. But the real value is not the time saved — it is what happens *during that hour*. Buses dispatch without ticketing. Drivers call ops. Ops calls tech. Tech calls MIS. MIS calls the network provider. Each handoff adds 10–15 minutes. The tool catches the failure before the first handoff, which changes the entire response chain, not just the detection time.

**Layer 2 — Classification prevents wrong actions**

Without classification, an alert says: *"B003 is offline."*

With classification, it says: *"B003 has a bus-specific network fault — SIM or router. Send to workshop after duty. This is not a provider issue."*

That distinction prevents wrong escalation. If ops calls the network provider about a bus-specific SIM fault, the provider reports everything is fine — because it is, on their end. That is a wasted escalation, a wasted hour, and the bus still does not get fixed. Wrong classification = wrong action = problem persists. The classifier eliminates this entire failure mode.

**Layer 3 — The invisible faults (most significant)**

The GPS antenna fault scenario is the most operationally significant finding: a bus running for hours with GPS silent while RabbitMQ stays connected and transactions keep flowing. Network is fine. Ticketing is fine. But the bus has no location data.

In manual operations, this was completely invisible. The consequences:

- Operations has no visibility of where the bus is
- If an incident occurs on that bus, there is no GPS record
- Compliance and audit logs have a multi-hour location gap
- Passenger complaints about routing cannot be verified

This is not an efficiency problem. It is a liability and compliance problem — happening roughly 30 times a month, undetected. The tool makes it visible as a distinct fault class, separate from network issues, with its own recommended action.

> The tool does not just speed up what operations already knew. It surfaces a class of operational risk that was previously invisible.

---

## What this demonstrates

**AI product thinking:** The AI layer is not decorative. Claude is used specifically where rule-based logic stops — translating structured fault data into natural language a non-technical supervisor can act on immediately. The prompt is engineered for the actual audience.

**Domain-grounded design:** Every fault type, threshold, and recommended action is derived from operational experience, not invented. The GPS antenna fault scenario (GPS silent, MQ alive, transactions flowing) is a real failure mode that was genuinely invisible in manual operations.

**Cost-aware architecture:** Demo mode eliminates API cost for portfolio demos while keeping the live path fully functional. The toggle is one environment variable. This is a real product consideration.

**Prompt transparency:** The dashboard exposes the raw prompt sent to Claude. The hiring manager or interviewer can see exactly what the AI received and why the briefing reads the way it does.
