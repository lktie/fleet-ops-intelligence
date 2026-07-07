"""
Tests for core.detector — the five fault classifiers, their priority order,
and the report fields the dashboard consumes.

Each test builds a minimal synthetic dataset in a tmp directory rather than
depending on the 235k-row generated files. An "anchor" healthy bus pins the
shift bounds (06:00–10:00) in every scenario.
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.detector import FleetDetector

SHIFT_START = datetime(2025, 6, 2, 6, 0)
SHIFT_END   = datetime(2025, 6, 2, 10, 0)


# ── Fixture builders ──────────────────────────────────────────────────────────

def _ts(dt: datetime) -> str:
    return dt.isoformat()


def gps_events(bus_id, start, end, interval_sec=60):
    """Continuous GPS pings from start to end (inclusive of start)."""
    events, t = [], start
    while t <= end:
        events.append({
            "bus_id": bus_id, "timestamp": _ts(t),
            "lat": 1.4927, "lon": 103.7414, "speed_kmh": 30, "source": "gps",
        })
        t += timedelta(seconds=interval_sec)
    return events


def tx_events(bus_id, start, end, interval_sec=300):
    """Regular transactions from start to end."""
    events, t = [], start
    while t <= end:
        events.append({
            "bus_id": bus_id, "timestamp": _ts(t),
            "amount": 2.5, "payment_method": "card", "status": "settled", "source": "tx",
        })
        t += timedelta(seconds=interval_sec)
    return events


def mq_event(bus_id, at, event):
    return {"bus_id": bus_id, "timestamp": _ts(at), "event": event, "broker_ack": True}


def healthy_bus(bus_id):
    """A bus with continuous GPS, a stable broker connection, and regular tx."""
    gps = gps_events(bus_id, SHIFT_START, SHIFT_END)
    mq  = [mq_event(bus_id, SHIFT_START, "connected")]
    tx  = tx_events(bus_id, SHIFT_START, SHIFT_END)
    return gps, mq, tx


def run_detector(tmp_path, gps, mq, tx):
    (tmp_path / "gps_events.json").write_text(json.dumps(gps))
    (tmp_path / "rabbitmq_events.json").write_text(json.dumps(mq))
    (tmp_path / "transaction_events.json").write_text(json.dumps(tx))
    return FleetDetector(data_dir=str(tmp_path)).run()


def fleet_with(tmp_path, extra_gps, extra_mq, extra_tx, anchors=("A001", "A002")):
    """Run the detector on N healthy anchor buses plus the scenario events."""
    gps, mq, tx = [], [], []
    for a in anchors:
        g, m, t = healthy_bus(a)
        gps += g; mq += m; tx += t
    return run_detector(tmp_path, gps + extra_gps, mq + extra_mq, tx + extra_tx)


def faults_for(report, bus_id):
    return [f for f in report.faults if bus_id in f.buses]


# ── Healthy fleet ─────────────────────────────────────────────────────────────

def test_healthy_fleet_reports_no_faults(tmp_path):
    report = fleet_with(tmp_path, [], [], [])
    assert not report.has_faults
    assert report.faults == []
    assert sorted(report.healthy_buses) == ["A001", "A002"]
    assert report.bus_severity == {"A001": "healthy", "A002": "healthy"}


# ── One test per classifier ───────────────────────────────────────────────────

def test_fleet_wide_outage(tmp_path):
    """≥10 buses losing GPS+MQ within the cluster window → one critical fleet fault."""
    gap_start = datetime(2025, 6, 2, 7, 0)
    gap_end   = datetime(2025, 6, 2, 8, 0)
    buses = [f"B{i:03d}" for i in range(1, 11)]

    gps, mq, tx = [], [], []
    for b in buses:
        gps += gps_events(b, SHIFT_START, gap_start)
        gps += gps_events(b, gap_end, SHIFT_END)
        mq  += [mq_event(b, SHIFT_START, "connected"),
                mq_event(b, gap_start, "disconnected"),
                mq_event(b, gap_end, "connected")]
        tx  += tx_events(b, SHIFT_START, gap_start)
        tx  += tx_events(b, gap_end, SHIFT_END)

    report = fleet_with(tmp_path, gps, mq, tx)

    fleet_faults = [f for f in report.faults if f.fault_type == "FLEET_WIDE_OUTAGE"]
    assert len(fleet_faults) == 1
    fault = fleet_faults[0]
    assert fault.severity == "critical"
    assert sorted(fault.buses) == buses
    # Fleet-wide claims every affected bus — no double classification
    assert len(report.faults) == 1
    assert all(report.bus_severity[b] == "critical" for b in buses)


def test_bus_specific_network_fault(tmp_path):
    """One bus with a single overlapping GPS+MQ gap → BUS_SPECIFIC_NETWORK warning."""
    gap_start = datetime(2025, 6, 2, 7, 0)
    gap_end   = datetime(2025, 6, 2, 8, 0)

    gps = gps_events("B010", SHIFT_START, gap_start) + gps_events("B010", gap_end, SHIFT_END)
    mq  = [mq_event("B010", SHIFT_START, "connected"),
           mq_event("B010", gap_start, "disconnected"),
           mq_event("B010", gap_end, "connected")]
    tx  = tx_events("B010", SHIFT_START, gap_start) + tx_events("B010", gap_end, SHIFT_END)

    report = fleet_with(tmp_path, gps, mq, tx)

    faults = faults_for(report, "B010")
    assert len(faults) == 1
    assert faults[0].fault_type == "BUS_SPECIFIC_NETWORK"
    assert faults[0].severity == "warning"


def test_gps_antenna_fault(tmp_path):
    """GPS silent, broker alive, transactions flowing → GPS_ANTENNA_FAULT."""
    gps_stop = datetime(2025, 6, 2, 7, 0)

    gps = gps_events("B020", SHIFT_START, gps_stop)          # GPS dies at 07:00
    mq  = [mq_event("B020", SHIFT_START, "connected")]       # broker never drops
    tx  = tx_events("B020", SHIFT_START, SHIFT_END)          # tickets keep selling

    report = fleet_with(tmp_path, gps, mq, tx)

    faults = faults_for(report, "B020")
    assert len(faults) == 1
    assert faults[0].fault_type == "GPS_ANTENNA_FAULT"
    assert faults[0].severity == "warning"


def test_intermittent_connection(tmp_path):
    """≥3 broker drop/reconnect cycles → INTERMITTENT."""
    gps = gps_events("B030", SHIFT_START, SHIFT_END)
    tx  = tx_events("B030", SHIFT_START, SHIFT_END)
    mq  = [mq_event("B030", SHIFT_START, "connected")]
    for hour, minute in [(6, 30), (7, 0), (7, 30)]:
        down = datetime(2025, 6, 2, hour, minute)
        mq += [mq_event("B030", down, "disconnected"),
               mq_event("B030", down + timedelta(minutes=5), "connected")]

    report = fleet_with(tmp_path, gps, mq, tx)

    faults = faults_for(report, "B030")
    assert len(faults) == 1
    assert faults[0].fault_type == "INTERMITTENT"


def test_app_crash(tmp_path):
    """GPS fine, broker dropped, zero transactions in the window → APP_CRASH."""
    down = datetime(2025, 6, 2, 7, 0)
    up   = datetime(2025, 6, 2, 8, 0)

    gps = gps_events("B040", SHIFT_START, SHIFT_END)         # GPS never stops
    mq  = [mq_event("B040", SHIFT_START, "connected"),
           mq_event("B040", down, "disconnected"),
           mq_event("B040", up, "connected")]
    # Transactions before and after the window, none during
    tx  = tx_events("B040", SHIFT_START, down - timedelta(minutes=5))
    tx += tx_events("B040", up + timedelta(minutes=5), SHIFT_END)

    report = fleet_with(tmp_path, gps, mq, tx)

    faults = faults_for(report, "B040")
    assert len(faults) == 1
    assert faults[0].fault_type == "APP_CRASH"


# ── Priority / mutual exclusivity ─────────────────────────────────────────────

def test_intermittent_wins_over_bus_specific(tmp_path):
    """
    A bus with 3 broker drops AND an overlapping GPS gap matches both the
    intermittent and bus-specific classifiers. Intermittent runs first in
    priority order, so it must claim the bus — exactly one fault.
    """
    gps = gps_events("B050", SHIFT_START, datetime(2025, 6, 2, 7, 0))
    gps += gps_events("B050", datetime(2025, 6, 2, 8, 0), SHIFT_END)
    tx  = tx_events("B050", SHIFT_START, SHIFT_END)
    mq  = [mq_event("B050", SHIFT_START, "connected")]
    for hour, minute in [(6, 30), (7, 0), (7, 30)]:
        down = datetime(2025, 6, 2, hour, minute)
        mq += [mq_event("B050", down, "disconnected"),
               mq_event("B050", down + timedelta(minutes=10), "connected")]

    report = fleet_with(tmp_path, gps, mq, tx)

    faults = faults_for(report, "B050")
    assert len(faults) == 1
    assert faults[0].fault_type == "INTERMITTENT"


def test_each_bus_classified_at_most_once(tmp_path):
    """No bus appears in more than one fault (the `claimed` set invariant)."""
    # Reuse the multi-signal scenario: antenna bus + app-crash bus together
    gps = gps_events("B020", SHIFT_START, datetime(2025, 6, 2, 7, 0))
    mq  = [mq_event("B020", SHIFT_START, "connected")]
    tx  = tx_events("B020", SHIFT_START, SHIFT_END)

    gps += gps_events("B040", SHIFT_START, SHIFT_END)
    mq  += [mq_event("B040", SHIFT_START, "connected"),
            mq_event("B040", datetime(2025, 6, 2, 7, 0), "disconnected"),
            mq_event("B040", datetime(2025, 6, 2, 8, 0), "connected")]
    tx  += tx_events("B040", SHIFT_START, datetime(2025, 6, 2, 6, 55))
    tx  += tx_events("B040", datetime(2025, 6, 2, 8, 5), SHIFT_END)

    report = fleet_with(tmp_path, gps, mq, tx)

    seen = []
    for fault in report.faults:
        seen += fault.buses
    assert len(seen) == len(set(seen)), f"bus classified twice: {seen}"


# ── Threshold boundary ────────────────────────────────────────────────────────

def test_gps_gap_threshold_boundary(tmp_path):
    """A gap of exactly the threshold is not a silence; one second over is."""
    at_threshold  = FleetDetector.GPS_SILENCE_THRESHOLD_SEC        # 120s → no gap
    over_threshold = FleetDetector.GPS_SILENCE_THRESHOLD_SEC + 60  # 180s → gap

    def bus_with_spacing(bus_id, spacing_sec):
        gps = gps_events(bus_id, SHIFT_START, datetime(2025, 6, 2, 7, 0))
        resume = datetime(2025, 6, 2, 7, 0) + timedelta(seconds=spacing_sec)
        gps += gps_events(bus_id, resume, SHIFT_END)
        mq  = [mq_event(bus_id, SHIFT_START, "connected")]
        tx  = tx_events(bus_id, SHIFT_START, SHIFT_END, interval_sec=30)
        return gps, mq, tx

    g1, m1, t1 = bus_with_spacing("B060", at_threshold)
    g2, m2, t2 = bus_with_spacing("B061", over_threshold)

    report = fleet_with(tmp_path, g1 + g2, m1 + m2, t1 + t2)

    assert faults_for(report, "B060") == []            # exactly at threshold: healthy
    faults = faults_for(report, "B061")
    assert len(faults) == 1                            # over threshold: antenna fault
    assert faults[0].fault_type == "GPS_ANTENNA_FAULT"


# ── Dashboard-facing report fields ────────────────────────────────────────────

def test_report_exposes_signal_windows_and_positions(tmp_path):
    gps_stop = datetime(2025, 6, 2, 7, 0)
    gps = gps_events("B020", SHIFT_START, gps_stop)
    mq  = [mq_event("B020", SHIFT_START, "connected")]
    tx  = tx_events("B020", SHIFT_START, SHIFT_END)

    report = fleet_with(tmp_path, gps, mq, tx)

    # Signal windows: the faulty bus has a GPS gap covering 07:00 → shift end
    assert "B020" in report.signal_windows
    gps_gaps = report.signal_windows["B020"]["gps"]
    assert len(gps_gaps) == 1
    assert gps_gaps[0][0] == gps_stop
    assert gps_gaps[0][1] == SHIFT_END

    # Healthy anchors have no gaps, so they don't appear in signal_windows
    assert "A001" not in report.signal_windows

    # Last positions carry lat/lon for every bus that sent GPS
    assert set(report.last_positions) == {"A001", "A002", "B020"}
    pos = report.last_positions["B020"]
    assert pos["lat"] == pytest.approx(1.4927)
    assert pos["lon"] == pytest.approx(103.7414)
    assert pos["seen_at"] == gps_stop

    # Severity map covers the whole fleet
    assert report.bus_severity["B020"] == "warning"
    assert report.bus_severity["A001"] == "healthy"
