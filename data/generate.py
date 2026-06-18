"""
generate.py
===========
Synthetic data generator for Fleet Ops Intelligence Agent.

Produces three JSON files representing one 8-hour operating day (06:00–14:00)
for a fleet of 50 buses:

    data/gps_events.json          — GPS position events via MQTT (5-sec interval)
    data/rabbitmq_events.json     — RabbitMQ connection/disconnection events per bus
    data/transaction_events.json  — Fare transaction timestamps per bus

Five fault scenarios are injected to exercise all classifier paths:

    SCENARIO A — Fleet-wide network outage (provider down)
                 Many buses lose GPS + RabbitMQ in same time window.

    SCENARIO B — Bus-specific network fault (SIM/router issue)
                 One bus offline all day or for extended period.

    SCENARIO C — GPS antenna fault (device online, location blind)
                 GPS silent for one bus, RabbitMQ stays alive.

    SCENARIO D — Intermittent connection (unstable SIM)
                 One bus repeatedly drops and reconnects.

    SCENARIO E — Ticketing app crash (network fine, broker dropped)
                 GPS present, RabbitMQ disconnected for one bus.

Usage:
    python data/generate.py

Output files are written to data/ relative to project root.
Seed is fixed — output is deterministic for demo reproducibility.
"""

import json
import random
from datetime import datetime, timedelta
from pathlib import Path

# ── Constants ────────────────────────────────────────────────────────────────

SEED = 42
random.seed(SEED)

FLEET_SIZE = 50
BUS_IDS = [f"B{str(i).zfill(3)}" for i in range(1, FLEET_SIZE + 1)]

# Operating day: 06:00 to 14:00
DAY = "2024-06-10"
SHIFT_START = datetime.fromisoformat(f"{DAY}T06:00:00")
SHIFT_END = datetime.fromisoformat(f"{DAY}T14:00:00")
SHIFT_SECONDS = int((SHIFT_END - SHIFT_START).total_seconds())  # 28800

GPS_INTERVAL_SEC = 5  # MQTT publishes every 5 seconds

# Johor Bahru bounding box (lat/lon) — realistic coordinates
LAT_MIN, LAT_MAX = 1.47, 1.58
LON_MIN, LON_MAX = 103.72, 103.85

# ── Fault scenario definitions ────────────────────────────────────────────────
# All times are offsets in seconds from SHIFT_START.

FAULT_A = {
    "type": "fleet_wide_outage",
    "label": "Scenario A — Fleet-wide network outage",
    "affected_buses": BUS_IDS[5:45],        # 40 of 50 buses: B006–B045
    "start_offset": 7200,                    # 08:00
    "duration": 5400,                        # 90 minutes — within 0.5–2 hr range
}

FAULT_B = {
    "type": "bus_specific_network",
    "label": "Scenario B — Bus-specific network fault",
    "affected_buses": ["B003"],              # Outside A range (B001–B005 unaffected)
    "start_offset": 1800,                    # 06:30 — gone most of the day
    "duration": 25200,                       # 7 hours
}

FAULT_C = {
    "type": "gps_antenna_fault",
    "label": "Scenario C — GPS antenna fault (RabbitMQ alive)",
    "affected_buses": ["B047"],              # B046–B050 outside Scenario A range
    "start_offset": 3600,                    # 07:00
    "duration": 18000,                       # 5 hours — GPS silent, MQ online
}

FAULT_D = {
    "type": "intermittent_connection",
    "label": "Scenario D — Intermittent connection",
    "affected_buses": ["B027"],              # Inside A range but different time windows
    "drop_intervals": [                      # (start_offset, duration) pairs
        (3000,  600),                        # 06:50 → 07:00
        (5400,  900),                        # 07:30 → 07:45
        (9000,  300),                        # 08:30 → 08:35 (overlaps A but distinct pattern)
        (12600, 1200),                       # 09:30 → 09:50
        (18000, 480),                        # 11:00 → 11:08
    ],
}

FAULT_E = {
    "type": "app_crash",
    "label": "Scenario E — Ticketing app crash (GPS fine, broker dropped)",
    "affected_buses": ["B049"],              # B046–B050 outside Scenario A range
    "start_offset": 10800,                   # 09:00
    "duration": 3600,                        # 1 hour
}

ALL_FAULTS = [FAULT_A, FAULT_B, FAULT_C, FAULT_D, FAULT_E]


# ── Helpers ───────────────────────────────────────────────────────────────────

def ts(offset_sec: int) -> str:
    """Return ISO-8601 timestamp string for SHIFT_START + offset_sec."""
    return (SHIFT_START + timedelta(seconds=offset_sec)).isoformat()


def rand_coord() -> dict:
    """Random GPS coordinate within Johor Bahru bounding box."""
    return {
        "lat": round(random.uniform(LAT_MIN, LAT_MAX), 6),
        "lon": round(random.uniform(LON_MIN, LON_MAX), 6),
    }


def is_offline_gps(bus_id: str, offset: int) -> bool:
    """
    Return True if bus should have NO GPS signal at this offset.
    Covers: fleet-wide outage (A), bus-specific network (B),
    GPS antenna fault (C), intermittent drops (D).
    Note: Scenario E does NOT suppress GPS — app crash leaves GPS intact.
    """
    # Scenario A
    if bus_id in FAULT_A["affected_buses"]:
        if FAULT_A["start_offset"] <= offset < FAULT_A["start_offset"] + FAULT_A["duration"]:
            return True

    # Scenario B
    if bus_id in FAULT_B["affected_buses"]:
        if FAULT_B["start_offset"] <= offset < FAULT_B["start_offset"] + FAULT_B["duration"]:
            return True

    # Scenario C — GPS antenna fault: GPS silent regardless of network
    if bus_id in FAULT_C["affected_buses"]:
        if FAULT_C["start_offset"] <= offset < FAULT_C["start_offset"] + FAULT_C["duration"]:
            return True

    # Scenario D — intermittent drops
    if bus_id in FAULT_D["affected_buses"]:
        for start, dur in FAULT_D["drop_intervals"]:
            if start <= offset < start + dur:
                return True

    return False


def is_offline_mq(bus_id: str, offset: int) -> bool:
    """
    Return True if bus RabbitMQ connection is down at this offset.
    Scenario C keeps MQ alive — GPS antenna fault, not network.
    Scenario E drops MQ but NOT GPS.
    """
    # Scenario A
    if bus_id in FAULT_A["affected_buses"]:
        if FAULT_A["start_offset"] <= offset < FAULT_A["start_offset"] + FAULT_A["duration"]:
            return True

    # Scenario B
    if bus_id in FAULT_B["affected_buses"]:
        if FAULT_B["start_offset"] <= offset < FAULT_B["start_offset"] + FAULT_B["duration"]:
            return True

    # Scenario C — MQ stays ALIVE. Do not suppress.

    # Scenario D
    if bus_id in FAULT_D["affected_buses"]:
        for start, dur in FAULT_D["drop_intervals"]:
            if start <= offset < start + dur:
                return True

    # Scenario E — app crash drops MQ only
    if bus_id in FAULT_E["affected_buses"]:
        if FAULT_E["start_offset"] <= offset < FAULT_E["start_offset"] + FAULT_E["duration"]:
            return True

    return False


# ── GPS event generator ───────────────────────────────────────────────────────

def generate_gps_events() -> list[dict]:
    """
    Generate GPS events for all buses across the full shift.
    One event per 5-second tick per bus when online.
    No event emitted when bus is offline (network) or GPS antenna is faulty.
    """
    events = []

    for bus_id in BUS_IDS:
        offset = 0
        while offset <= SHIFT_SECONDS:
            if not is_offline_gps(bus_id, offset):
                coord = rand_coord()
                events.append({
                    "bus_id": bus_id,
                    "timestamp": ts(offset),
                    "lat": coord["lat"],
                    "lon": coord["lon"],
                    "speed_kmh": round(random.uniform(0, 60), 1),
                    "source": "mqtt_gps",
                })
            offset += GPS_INTERVAL_SEC

    # Sort by timestamp ascending
    events.sort(key=lambda e: e["timestamp"])
    return events


# ── RabbitMQ event generator ──────────────────────────────────────────────────

def generate_rabbitmq_events() -> list[dict]:
    """
    Generate RabbitMQ connection state change events per bus.
    Emits a 'connected' event at shift start, then 'disconnected'/'connected'
    pairs whenever the bus enters/exits an offline window.
    """
    events = []

    for bus_id in BUS_IDS:
        # All buses start connected at shift start
        events.append({
            "bus_id": bus_id,
            "timestamp": ts(0),
            "event": "connected",
            "broker_ack": True,
        })

        prev_offline = False

        # Sample every 30 seconds to detect state changes
        for offset in range(30, SHIFT_SECONDS + 1, 30):
            currently_offline = is_offline_mq(bus_id, offset)

            if currently_offline and not prev_offline:
                # Transition: online → offline
                events.append({
                    "bus_id": bus_id,
                    "timestamp": ts(offset),
                    "event": "disconnected",
                    "broker_ack": False,
                })

            elif not currently_offline and prev_offline:
                # Transition: offline → online
                events.append({
                    "bus_id": bus_id,
                    "timestamp": ts(offset),
                    "event": "connected",
                    "broker_ack": True,
                })

            prev_offline = currently_offline

    events.sort(key=lambda e: e["timestamp"])
    return events


# ── Transaction event generator ───────────────────────────────────────────────

def generate_transaction_events() -> list[dict]:
    """
    Generate fare transaction events per bus.
    Buses process roughly 1 transaction every 3–8 minutes when online.
    No transactions when bus network is offline (can't settle to backend).
    GPS antenna fault (C) does NOT suppress transactions — bus still tickets.
    App crash (E) suppresses transactions for that window.
    """
    events = []

    PAYMENT_METHODS = ["NFC_card", "QR_code", "cash", "MyDebit"]
    FARE_RANGE = (1.00, 5.50)

    for bus_id in BUS_IDS:
        offset = random.randint(60, 300)  # first transaction 1–5 min after start

        while offset <= SHIFT_SECONDS:
            # Suppress if network offline (A, B, D) or app crashed (E)
            # Do NOT suppress for GPS antenna fault (C) — bus is still online
            network_down = is_offline_mq(bus_id, offset)

            if not network_down:
                events.append({
                    "bus_id": bus_id,
                    "timestamp": ts(offset),
                    "amount": round(random.uniform(*FARE_RANGE), 2),
                    "payment_method": random.choice(PAYMENT_METHODS),
                    "status": "settled",
                    "source": "ticketing_terminal",
                })

            # Next transaction: 3–8 minutes later
            offset += random.randint(180, 480)

    events.sort(key=lambda e: e["timestamp"])
    return events


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    out_dir = Path(__file__).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    print("Fleet Ops Intelligence — Synthetic Data Generator")
    print(f"Fleet size : {FLEET_SIZE} buses")
    print(f"Shift      : {SHIFT_START.strftime('%H:%M')} – {SHIFT_END.strftime('%H:%M')}")
    print(f"Date       : {DAY}")
    print(f"Seed       : {SEED}")
    print()

    print("Injecting fault scenarios:")
    for fault in ALL_FAULTS:
        print(f"  {fault['label']}")
    print()

    print("Generating GPS events...", end=" ", flush=True)
    gps = generate_gps_events()
    path_gps = out_dir / "gps_events.json"
    path_gps.write_text(json.dumps(gps, indent=2))
    print(f"{len(gps):,} events → {path_gps.name}")

    print("Generating RabbitMQ events...", end=" ", flush=True)
    mq = generate_rabbitmq_events()
    path_mq = out_dir / "rabbitmq_events.json"
    path_mq.write_text(json.dumps(mq, indent=2))
    print(f"{len(mq):,} events → {path_mq.name}")

    print("Generating transaction events...", end=" ", flush=True)
    tx = generate_transaction_events()
    path_tx = out_dir / "transaction_events.json"
    path_tx.write_text(json.dumps(tx, indent=2))
    print(f"{len(tx):,} events → {path_tx.name}")

    print()
    print("Done. All data files written to data/")


if __name__ == "__main__":
    main()
