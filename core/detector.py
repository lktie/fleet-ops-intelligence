"""
core/detector.py
================
Detection and classification engine for Fleet Ops Intelligence Agent.

Reads GPS, RabbitMQ, and transaction JSON files, builds a per-bus signal
summary across configurable time windows, then classifies each anomaly into
one of five fault types:

    FLEET_WIDE_OUTAGE      — many buses lose GPS + MQ in same time window
    BUS_SPECIFIC_NETWORK   — one bus offline for extended period (GPS + MQ)
    GPS_ANTENNA_FAULT      — one bus: GPS silent, MQ alive, tx still flowing
    INTERMITTENT           — one bus: repeated short drops across the shift
    APP_CRASH              — one bus: GPS fine, MQ dropped, tx stopped

Returns a DetectionReport dataclass consumed by the briefing layer.

Detection thresholds (all tunable via constructor):

    GPS_SILENCE_THRESHOLD_SEC   = 120   — gap considered a silence
    MQ_DOWN_THRESHOLD_SEC       = 120   — offline window considered a drop
    FLEET_WIDE_MIN_BUSES        = 10    — min buses offline together → fleet event
    FLEET_WIDE_TIME_WINDOW_SEC  = 300   — buses must drop within this window
    INTERMITTENT_MIN_DROPS      = 3     — min drops to classify as intermittent
    TX_SILENCE_THRESHOLD_SEC    = 1200  — 20 min with no tx = suspicious
"""

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class BusSignal:
    """Aggregated signal state for one bus across the full shift."""
    bus_id: str
    gps_gap_windows: list[tuple[datetime, datetime]] = field(default_factory=list)
    mq_down_windows: list[tuple[datetime, datetime]] = field(default_factory=list)
    tx_gap_windows:  list[tuple[datetime, datetime]] = field(default_factory=list)
    total_gps_events: int = 0
    total_tx_events:  int = 0
    last_gps_seen:    Optional[datetime] = None
    last_tx_seen:     Optional[datetime] = None


@dataclass
class FaultEvent:
    """One classified fault detected in the data."""
    fault_type: str           # one of the five constants above
    severity:   str           # "critical" | "warning" | "info"
    buses:      list[str]
    started_at: datetime
    ended_at:   Optional[datetime]
    duration_min: Optional[float]
    description: str          # plain-English, for the Claude prompt
    recommended_action: str   # plain-English, for the Claude prompt


@dataclass
class DetectionReport:
    """Full output of the detection engine, passed to the briefing layer."""
    generated_at:   datetime
    shift_date:     str
    shift_start:    datetime
    shift_end:      datetime
    fleet_size:     int
    healthy_buses:  list[str]
    faults:         list[FaultEvent]
    # bus_id -> {"gps"|"mq"|"tx": [(gap_start, gap_end), ...]} — only buses with gaps
    signal_windows: dict[str, dict[str, list[tuple[datetime, datetime]]]] = field(default_factory=dict)
    # bus_id -> {"lat": float, "lon": float, "seen_at": datetime} — last GPS fix
    last_positions: dict[str, dict] = field(default_factory=dict)
    # bus_id -> "critical" | "warning" | "healthy"
    bus_severity:   dict[str, str] = field(default_factory=dict)

    @property
    def has_faults(self) -> bool:
        return len(self.faults) > 0

    @property
    def critical_count(self) -> int:
        return sum(1 for f in self.faults if f.severity == "critical")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.faults if f.severity == "warning")


# ── Detector ──────────────────────────────────────────────────────────────────

class FleetDetector:
    """
    Loads signal data and runs anomaly detection + classification.

    Usage:
        detector = FleetDetector(data_dir="data/")
        report   = detector.run()
    """

    # Thresholds
    GPS_SILENCE_THRESHOLD_SEC  = 120   # 2 min gap in GPS = silence
    MQ_DOWN_THRESHOLD_SEC      = 120   # 2 min offline = drop
    FLEET_WIDE_MIN_BUSES       = 10    # ≥10 buses dropping together = fleet event
    FLEET_WIDE_TIME_WINDOW_SEC = 300   # drops must cluster within 5 min
    INTERMITTENT_MIN_DROPS     = 3     # ≥3 drops = intermittent pattern
    TX_SILENCE_THRESHOLD_SEC   = 1200  # 20 min no tx = suspicious

    def __init__(self, data_dir: str = "data/"):
        self.data_dir   = Path(data_dir)
        self._gps_df    = None
        self._mq_df     = None
        self._tx_df     = None
        self._bus_ids   = []
        self._shift_start: Optional[datetime] = None
        self._shift_end:   Optional[datetime] = None

    # ── Loading ───────────────────────────────────────────────────────────────

    def _load(self):
        """Load all three JSON files into DataFrames."""
        gps_raw = json.loads((self.data_dir / "gps_events.json").read_text())
        mq_raw  = json.loads((self.data_dir / "rabbitmq_events.json").read_text())
        tx_raw  = json.loads((self.data_dir / "transaction_events.json").read_text())

        self._gps_df = pd.DataFrame(gps_raw)
        self._mq_df  = pd.DataFrame(mq_raw)
        self._tx_df  = pd.DataFrame(tx_raw)

        # Parse timestamps
        for df in [self._gps_df, self._mq_df, self._tx_df]:
            df["timestamp"] = pd.to_datetime(df["timestamp"])

        # Derive shift bounds from actual data
        all_ts = pd.concat([
            self._gps_df["timestamp"],
            self._mq_df["timestamp"],
            self._tx_df["timestamp"],
        ])
        self._shift_start = all_ts.min().to_pydatetime()
        self._shift_end   = all_ts.max().to_pydatetime()

        # All bus IDs seen across any signal source
        self._bus_ids = sorted(set(
            self._gps_df["bus_id"].unique().tolist() +
            self._mq_df["bus_id"].unique().tolist() +
            self._tx_df["bus_id"].unique().tolist()
        ))

    # ── Per-bus signal analysis ───────────────────────────────────────────────

    def _gps_gaps(self, bus_id: str) -> list[tuple[datetime, datetime]]:
        """
        Find windows where GPS was silent for > GPS_SILENCE_THRESHOLD_SEC.
        Returns list of (gap_start, gap_end) tuples.
        """
        events = (
            self._gps_df[self._gps_df["bus_id"] == bus_id]
            .sort_values("timestamp")["timestamp"]
            .tolist()
        )

        gaps = []
        threshold = timedelta(seconds=self.GPS_SILENCE_THRESHOLD_SEC)

        if not events:
            # No GPS at all — entire shift is a gap
            gaps.append((self._shift_start, self._shift_end))
            return gaps

        # Gap before first event
        if (events[0] - self._shift_start) > threshold:
            gaps.append((self._shift_start, events[0]))

        # Gaps between consecutive events
        for i in range(len(events) - 1):
            gap = events[i + 1] - events[i]
            if gap > threshold:
                gaps.append((events[i], events[i + 1]))

        # Gap after last event
        if (self._shift_end - events[-1]) > threshold:
            gaps.append((events[-1], self._shift_end))

        return gaps

    def _mq_down_windows(self, bus_id: str) -> list[tuple[datetime, datetime]]:
        """
        Derive offline windows from RabbitMQ connect/disconnect events.
        Returns list of (offline_start, offline_end) tuples.
        """
        events = (
            self._mq_df[self._mq_df["bus_id"] == bus_id]
            .sort_values("timestamp")
            [["timestamp", "event"]]
            .values.tolist()
        )

        windows = []
        offline_since = None
        threshold = timedelta(seconds=self.MQ_DOWN_THRESHOLD_SEC)

        for ts, event in events:
            ts = ts if isinstance(ts, datetime) else ts.to_pydatetime()
            if event == "disconnected":
                offline_since = ts
            elif event == "connected" and offline_since is not None:
                duration = ts - offline_since
                if duration > threshold:
                    windows.append((offline_since, ts))
                offline_since = None

        # If still offline at end of shift
        if offline_since is not None:
            duration = self._shift_end - offline_since
            if duration > threshold:
                windows.append((offline_since, self._shift_end))

        return windows

    def _tx_gaps(self, bus_id: str) -> list[tuple[datetime, datetime]]:
        """
        Find windows where no transactions were recorded for > TX_SILENCE_THRESHOLD_SEC.
        Only meaningful for buses that had at least some transactions.
        """
        events = (
            self._tx_df[self._tx_df["bus_id"] == bus_id]
            .sort_values("timestamp")["timestamp"]
            .tolist()
        )

        gaps = []
        threshold = timedelta(seconds=self.TX_SILENCE_THRESHOLD_SEC)

        if not events:
            return gaps  # No tx at all — handled separately in classification

        for i in range(len(events) - 1):
            gap = events[i + 1] - events[i]
            if gap > threshold:
                gaps.append((events[i], events[i + 1]))

        return gaps

    def _build_bus_signals(self) -> dict[str, BusSignal]:
        """Build BusSignal for every bus in the fleet."""
        signals = {}
        for bus_id in self._bus_ids:
            bus_gps = self._gps_df[self._gps_df["bus_id"] == bus_id]
            bus_tx  = self._tx_df[self._tx_df["bus_id"] == bus_id]

            sig = BusSignal(
                bus_id           = bus_id,
                gps_gap_windows  = self._gps_gaps(bus_id),
                mq_down_windows  = self._mq_down_windows(bus_id),
                tx_gap_windows   = self._tx_gaps(bus_id),
                total_gps_events = len(bus_gps),
                total_tx_events  = len(bus_tx),
                last_gps_seen    = bus_gps["timestamp"].max().to_pydatetime() if len(bus_gps) else None,
                last_tx_seen     = bus_tx["timestamp"].max().to_pydatetime() if len(bus_tx) else None,
            )
            signals[bus_id] = sig
        return signals

    # ── Classification ────────────────────────────────────────────────────────

    def _classify_fleet_wide(
        self,
        signals: dict[str, BusSignal],
        claimed: set[str],
    ) -> list[FaultEvent]:
        """
        Scenario A — Fleet-wide outage.
        Detect if ≥ FLEET_WIDE_MIN_BUSES buses have overlapping GPS+MQ gaps
        that started within FLEET_WIDE_TIME_WINDOW_SEC of each other.
        """
        faults = []

        # Collect (bus_id, gap_start) for buses with both GPS and MQ gaps
        drop_starts = []
        for bus_id, sig in signals.items():
            if bus_id in claimed:
                continue
            if sig.gps_gap_windows and sig.mq_down_windows:
                # Use the earliest GPS gap start as the drop time
                drop_starts.append((bus_id, sig.gps_gap_windows[0][0]))

        if len(drop_starts) < self.FLEET_WIDE_MIN_BUSES:
            return faults

        # Sort by drop time and find clusters
        drop_starts.sort(key=lambda x: x[1])
        window = timedelta(seconds=self.FLEET_WIDE_TIME_WINDOW_SEC)

        i = 0
        while i < len(drop_starts):
            cluster = [drop_starts[i]]
            j = i + 1
            while j < len(drop_starts):
                if drop_starts[j][1] - drop_starts[i][1] <= window:
                    cluster.append(drop_starts[j])
                    j += 1
                else:
                    break

            if len(cluster) >= self.FLEET_WIDE_MIN_BUSES:
                cluster_buses  = [b for b, _ in cluster]
                cluster_start  = min(t for _, t in cluster)

                # Estimate end: earliest time all affected buses came back online
                end_times = []
                for bus_id in cluster_buses:
                    sig = signals[bus_id]
                    if sig.mq_down_windows:
                        end_times.append(sig.mq_down_windows[0][1])
                cluster_end = max(end_times) if end_times else None
                duration_min = (
                    round((cluster_end - cluster_start).total_seconds() / 60, 1)
                    if cluster_end else None
                )

                faults.append(FaultEvent(
                    fault_type  = "FLEET_WIDE_OUTAGE",
                    severity    = "critical",
                    buses       = sorted(cluster_buses),
                    started_at  = cluster_start,
                    ended_at    = cluster_end,
                    duration_min = duration_min,
                    description = (
                        f"{len(cluster_buses)} buses lost GPS signal and RabbitMQ connection "
                        f"within a {self.FLEET_WIDE_TIME_WINDOW_SEC // 60}-minute window "
                        f"starting at {cluster_start.strftime('%H:%M')}. "
                        f"Pattern is consistent with a network provider outage affecting "
                        f"multiple routes simultaneously."
                        + (f" Service restored at approximately {cluster_end.strftime('%H:%M')} "
                           f"({duration_min} minutes total downtime)." if cluster_end else "")
                    ),
                    recommended_action = (
                        "Contact network provider immediately to report fleet-wide outage. "
                        "Instruct operations team to activate personal hotspot protocol for "
                        "buses that have not yet dispatched. Flag unsettled transactions "
                        "on affected buses for reconciliation review."
                    ),
                ))
                claimed.update(cluster_buses)
                i = j
            else:
                i += 1

        return faults

    def _classify_bus_specific(
        self,
        signals: dict[str, BusSignal],
        claimed: set[str],
    ) -> list[FaultEvent]:
        """
        Scenario B — Bus-specific network fault.
        One bus: GPS silent + MQ down for extended period.
        Distinguished from fleet-wide by affecting only one bus.
        """
        faults = []

        for bus_id, sig in signals.items():
            if bus_id in claimed:
                continue
            if not sig.gps_gap_windows or not sig.mq_down_windows:
                continue

            # Look for matching GPS + MQ gaps (both down together)
            for gps_gap in sig.gps_gap_windows:
                for mq_gap in sig.mq_down_windows:
                    # Gaps overlap if they share any time
                    overlap_start = max(gps_gap[0], mq_gap[0])
                    overlap_end   = min(gps_gap[1], mq_gap[1])
                    if overlap_end > overlap_start:
                        duration_min = round(
                            (overlap_end - overlap_start).total_seconds() / 60, 1
                        )
                        faults.append(FaultEvent(
                            fault_type   = "BUS_SPECIFIC_NETWORK",
                            severity     = "warning",
                            buses        = [bus_id],
                            started_at   = overlap_start,
                            ended_at     = overlap_end,
                            duration_min = duration_min,
                            description  = (
                                f"Bus {bus_id} lost both GPS signal and RabbitMQ connection "
                                f"from {overlap_start.strftime('%H:%M')} to "
                                f"{overlap_end.strftime('%H:%M')} ({duration_min} minutes). "
                                f"No other buses were affected in this window, indicating a "
                                f"device-specific or SIM-specific network issue rather than "
                                f"a provider outage."
                            ),
                            recommended_action = (
                                f"Arrange for bus {bus_id} to return to workshop when duty "
                                f"is completed. Engineering team to inspect SIM card, "
                                f"onboard router, and network settings. Review unsettled "
                                f"transactions from this bus for reconciliation."
                            ),
                        ))
                        claimed.add(bus_id)
                        break
                if bus_id in claimed:
                    break

        return faults

    def _classify_gps_antenna(
        self,
        signals: dict[str, BusSignal],
        claimed: set[str],
    ) -> list[FaultEvent]:
        """
        Scenario C — GPS antenna fault.
        GPS silent, but MQ stays connected and transactions still flowing.
        Bus is online — only the GPS module/antenna has failed.
        """
        faults = []

        for bus_id, sig in signals.items():
            if bus_id in claimed:
                continue
            if not sig.gps_gap_windows:
                continue
            if sig.mq_down_windows:
                continue  # MQ is also down — not this scenario
            if sig.total_tx_events == 0:
                continue  # No transactions — can't confirm bus is online

            for gap_start, gap_end in sig.gps_gap_windows:
                # Confirm transactions exist during the GPS gap
                tx_during = self._tx_df[
                    (self._tx_df["bus_id"] == bus_id) &
                    (self._tx_df["timestamp"] >= gap_start) &
                    (self._tx_df["timestamp"] <= gap_end)
                ]
                if len(tx_during) > 0:
                    duration_min = round(
                        (gap_end - gap_start).total_seconds() / 60, 1
                    )
                    faults.append(FaultEvent(
                        fault_type   = "GPS_ANTENNA_FAULT",
                        severity     = "warning",
                        buses        = [bus_id],
                        started_at   = gap_start,
                        ended_at     = gap_end,
                        duration_min = duration_min,
                        description  = (
                            f"Bus {bus_id} stopped sending GPS location data from "
                            f"{gap_start.strftime('%H:%M')} to {gap_end.strftime('%H:%M')} "
                            f"({duration_min} minutes), but remained connected to the broker "
                            f"and processed {len(tx_during)} transactions during this window. "
                            f"Network connectivity is intact — the fault is isolated to the "
                            f"GPS module or antenna. Bus location is unknown for this period."
                        ),
                        recommended_action = (
                            f"Bus {bus_id} is operating blind — no location tracking. "
                            f"Schedule GPS hardware inspection at next available workshop slot. "
                            f"Operations to monitor route manually until resolved. "
                            f"Transactions are unaffected."
                        ),
                    ))
                    claimed.add(bus_id)
                    break

        return faults

    def _classify_intermittent(
        self,
        signals: dict[str, BusSignal],
        claimed: set[str],
    ) -> list[FaultEvent]:
        """
        Scenario D — Intermittent connection.
        Bus repeatedly drops and reconnects. MQ shows many state transitions.
        """
        faults = []

        for bus_id, sig in signals.items():
            if bus_id in claimed:
                continue

            drop_count = len(sig.mq_down_windows)
            if drop_count < self.INTERMITTENT_MIN_DROPS:
                continue

            all_starts = [w[0] for w in sig.mq_down_windows]
            all_ends   = [w[1] for w in sig.mq_down_windows]
            first_drop = min(all_starts)
            last_recovery = max(all_ends)

            total_down_min = round(
                sum((e - s).total_seconds() for s, e in sig.mq_down_windows) / 60, 1
            )

            faults.append(FaultEvent(
                fault_type   = "INTERMITTENT",
                severity     = "warning",
                buses        = [bus_id],
                started_at   = first_drop,
                ended_at     = last_recovery,
                duration_min = total_down_min,
                description  = (
                    f"Bus {bus_id} experienced {drop_count} connection drops "
                    f"between {first_drop.strftime('%H:%M')} and "
                    f"{last_recovery.strftime('%H:%M')}, totalling {total_down_min} "
                    f"minutes of accumulated downtime. The repeated drop-reconnect "
                    f"pattern suggests an unstable SIM signal or deteriorating "
                    f"onboard network hardware."
                ),
                recommended_action = (
                    f"Flag bus {bus_id} for SIM card inspection and antenna check. "
                    f"Monitor for recurrence — if drops continue, arrange workshop "
                    f"visit before end of week. Review transaction gaps for "
                    f"reconciliation."
                ),
            ))
            claimed.add(bus_id)

        return faults

    def _classify_app_crash(
        self,
        signals: dict[str, BusSignal],
        claimed: set[str],
    ) -> list[FaultEvent]:
        """
        Scenario E — Ticketing app crash.
        GPS is present (network fine), but MQ dropped and transactions stopped.
        """
        faults = []

        for bus_id, sig in signals.items():
            if bus_id in claimed:
                continue
            if not sig.mq_down_windows:
                continue
            if sig.gps_gap_windows:
                continue  # GPS also down — not this scenario

            # Confirm GPS was active during MQ down window
            for mq_start, mq_end in sig.mq_down_windows:
                gps_during = self._gps_df[
                    (self._gps_df["bus_id"] == bus_id) &
                    (self._gps_df["timestamp"] >= mq_start) &
                    (self._gps_df["timestamp"] <= mq_end)
                ]
                tx_during = self._tx_df[
                    (self._tx_df["bus_id"] == bus_id) &
                    (self._tx_df["timestamp"] >= mq_start) &
                    (self._tx_df["timestamp"] <= mq_end)
                ]

                if len(gps_during) > 0 and len(tx_during) == 0:
                    duration_min = round(
                        (mq_end - mq_start).total_seconds() / 60, 1
                    )
                    faults.append(FaultEvent(
                        fault_type   = "APP_CRASH",
                        severity     = "warning",
                        buses        = [bus_id],
                        started_at   = mq_start,
                        ended_at     = mq_end,
                        duration_min = duration_min,
                        description  = (
                            f"Bus {bus_id} continued sending GPS data from "
                            f"{mq_start.strftime('%H:%M')} to {mq_end.strftime('%H:%M')}, "
                            f"confirming network connectivity was intact. However, the "
                            f"RabbitMQ broker connection dropped and zero transactions "
                            f"were recorded during this {duration_min}-minute window. "
                            f"This pattern indicates the ticketing application crashed "
                            f"rather than a network or hardware failure."
                        ),
                        recommended_action = (
                            f"Remote restart of ticketing application on bus {bus_id} "
                            f"if supported. Otherwise notify driver to restart terminal "
                            f"at next stop. Investigate application crash logs. "
                            f"Review transaction gap — passengers during this window "
                            f"may have travelled without payment recorded."
                        ),
                    ))
                    claimed.add(bus_id)
                    break

        return faults

    # ── Main entry point ──────────────────────────────────────────────────────

    def run(self) -> DetectionReport:
        """
        Load data, build signals, run all classifiers in priority order,
        return a DetectionReport.

        Classifier order matters — fleet-wide is checked first so individual
        buses caught in a fleet outage are not double-classified.
        """
        self._load()
        signals = self._build_bus_signals()

        # claimed = buses already assigned to a fault (no double classification)
        claimed: set[str] = set()
        faults: list[FaultEvent] = []

        # Priority order matters:
        # 1. Fleet-wide first — claims all affected buses before individual checks
        # 2. Intermittent before bus-specific — repeated drops must not be
        #    misclassified as a single sustained outage on first overlap
        # 3. GPS antenna and app crash last — narrower signal combinations
        faults += self._classify_fleet_wide(signals, claimed)
        faults += self._classify_intermittent(signals, claimed)
        faults += self._classify_bus_specific(signals, claimed)
        faults += self._classify_gps_antenna(signals, claimed)
        faults += self._classify_app_crash(signals, claimed)

        # Sort faults by start time
        faults.sort(key=lambda f: f.started_at)

        healthy = sorted(set(self._bus_ids) - claimed)

        # Per-bus gap windows for the dashboard timeline
        signal_windows = {
            bus_id: {
                "gps": sig.gps_gap_windows,
                "mq":  sig.mq_down_windows,
                "tx":  sig.tx_gap_windows,
            }
            for bus_id, sig in signals.items()
            if sig.gps_gap_windows or sig.mq_down_windows or sig.tx_gap_windows
        }

        # Worst severity per bus (critical > warning > healthy) for the fleet map
        bus_severity = {bus_id: "healthy" for bus_id in self._bus_ids}
        for fault in faults:
            for bus_id in fault.buses:
                if fault.severity == "critical":
                    bus_severity[bus_id] = "critical"
                elif bus_severity[bus_id] == "healthy":
                    bus_severity[bus_id] = fault.severity

        # Last known GPS fix per bus for the fleet map
        last_positions: dict[str, dict] = {}
        if len(self._gps_df) and {"lat", "lon"} <= set(self._gps_df.columns):
            last_fix = self._gps_df.sort_values("timestamp").groupby("bus_id").tail(1)
            last_positions = {
                row.bus_id: {
                    "lat": float(row.lat),
                    "lon": float(row.lon),
                    "seen_at": row.timestamp.to_pydatetime(),
                }
                for row in last_fix.itertuples()
            }

        return DetectionReport(
            generated_at   = datetime.now(),
            shift_date     = self._shift_start.strftime("%Y-%m-%d"),
            shift_start    = self._shift_start,
            shift_end      = self._shift_end,
            fleet_size     = len(self._bus_ids),
            healthy_buses  = healthy,
            faults         = faults,
            signal_windows = signal_windows,
            last_positions = last_positions,
            bus_severity   = bus_severity,
        )
