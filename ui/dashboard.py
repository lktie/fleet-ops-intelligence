"""
ui/dashboard.py
===============
Streamlit dashboard for Fleet Ops Intelligence Agent.

Run:
    streamlit run ui/dashboard.py

Environment:
    DEMO_MODE=true     Use pre-generated briefing (default, zero cost)
    DEMO_MODE=false    Call Claude API (requires ANTHROPIC_API_KEY)
    ANTHROPIC_API_KEY  Your Anthropic API key (live mode only)

Design intent:
    NOC / ops-screen aesthetic. Dark panels, amber/red/green status
    indicators, monospaced data. The supervisor sees the status bar
    first — one colour (plus its text label) tells them how bad it is
    before they read a word. Below it: the signal timeline answers
    "when and how long was each bus dark", the fleet map answers
    "where is everything right now".
"""

import html
import os
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import pydeck as pdk
import streamlit as st

# Resolve project root so imports work regardless of cwd
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.detector import FleetDetector, DetectionReport
from core.briefing import generate_briefing, BriefingError

# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Fleet Ops Intelligence",
    page_icon="🚌",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ── Colour tokens ─────────────────────────────────────────────────────────────
# Status colours (reserved for severity — always paired with a text label).
SEVERITY_HEX = {"critical": "#E5534B", "warning": "#F0A500", "healthy": "#3FB950"}
SEVERITY_RGB = {"critical": [229, 83, 75], "warning": [240, 165, 0], "healthy": [63, 185, 80]}
# Categorical colours for signal identity (validated CVD-safe on #0D1117).
SIGNAL_HEX = {"gps": "#388BFD", "mq": "#DB6D28", "tx": "#A371F7"}
SIGNAL_LABELS = {"gps": "GPS signal", "mq": "Broker link", "tx": "Ticketing"}

SURFACE = "#0D1117"
CARD_BG = "#161B22"
GRID = "#21262D"
INK = "#C9D1D9"
INK_SOFT = "#9DA7B3"

# ── Styling ───────────────────────────────────────────────────────────────────

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;600&display=swap');

/* ── Reset & base ── */
html, body, [class*="css"] {
    font-family: 'Inter', sans-serif;
    background-color: #0D1117;
    color: #C9D1D9;
}

.stApp { background-color: #0D1117; }

/* ── Hide streamlit chrome ── */
#MainMenu, footer, header { visibility: hidden; }
.block-container { padding: 1.5rem 2rem 2rem 2rem; max-width: 100%; }

/* ── Status bar ── */
.status-bar {
    width: 100%;
    padding: 14px 24px;
    border-radius: 6px;
    margin-bottom: 1.5rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-wrap: wrap;
    font-family: 'Inter', sans-serif;
}
.status-bar.critical {
    background: #3D1A1A;
    border-left: 4px solid #E5534B;
}
.status-bar.warning {
    background: #2D2208;
    border-left: 4px solid #F0A500;
}
.status-bar.healthy {
    background: #0D2318;
    border-left: 4px solid #3FB950;
}
.status-bar .status-label {
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: #9DA7B3;
    margin-bottom: 2px;
}
.status-bar .status-text {
    font-size: 15px;
    font-weight: 600;
    color: #F0F6FC;
}
.status-bar .status-meta {
    font-family: 'JetBrains Mono', monospace;
    font-size: 12px;
    color: #9DA7B3;
    text-align: right;
}
.severity-word {
    display: inline-block;
    font-family: 'JetBrains Mono', monospace;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.1em;
    padding: 2px 8px;
    border-radius: 3px;
    margin-right: 8px;
    vertical-align: middle;
}
.severity-word.critical { background: #E5534B; color: #0D1117; }
.severity-word.warning  { background: #F0A500; color: #0D1117; }
.severity-word.healthy  { background: #3FB950; color: #0D1117; }

/* ── Section headers ── */
.section-header {
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: #9DA7B3;
    border-bottom: 1px solid #21262D;
    padding-bottom: 6px;
    margin-bottom: 12px;
    margin-top: 20px;
}

/* ── Stat cards row ── */
.stat-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 10px;
    margin-bottom: 20px;
}
.stat-card {
    background: #161B22;
    border: 1px solid #21262D;
    border-radius: 6px;
    padding: 14px 16px;
}
.stat-card .stat-value {
    font-family: 'JetBrains Mono', monospace;
    font-size: 26px;
    font-weight: 600;
    line-height: 1;
    margin-bottom: 4px;
}
.stat-card .stat-label {
    font-size: 12px;
    color: #9DA7B3;
    letter-spacing: 0.04em;
}
.stat-card.critical .stat-value { color: #E5534B; }
.stat-card.warning  .stat-value { color: #F0A500; }
.stat-card.healthy  .stat-value { color: #3FB950; }
.stat-card.neutral  .stat-value { color: #C9D1D9; }

/* ── Fault cards ── */
.fault-card {
    background: #161B22;
    border: 1px solid #21262D;
    border-radius: 6px;
    padding: 14px 16px;
    margin-bottom: 10px;
    border-left-width: 3px;
}
.fault-card.critical { border-left-color: #E5534B; }
.fault-card.warning  { border-left-color: #F0A500; }

.fault-card .fault-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 6px;
}
.fault-card .fault-type {
    font-family: 'JetBrains Mono', monospace;
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
}
.fault-card.critical .fault-type { color: #E5534B; }
.fault-card.warning  .fault-type { color: #F0A500; }

.fault-card .fault-time {
    font-family: 'JetBrains Mono', monospace;
    font-size: 12px;
    color: #9DA7B3;
}
.fault-card .fault-buses {
    font-family: 'JetBrains Mono', monospace;
    font-size: 13px;
    color: #C9D1D9;
    margin-bottom: 6px;
}
.fault-card .fault-desc {
    font-size: 13px;
    color: #9DA7B3;
    line-height: 1.5;
    margin-bottom: 8px;
}
.fault-card .fault-action {
    font-size: 13px;
    color: #C9D1D9;
    background: #0D1117;
    border-radius: 4px;
    padding: 8px 10px;
    line-height: 1.5;
    border-left: 2px solid #30363D;
}
.fault-action-label {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: #9DA7B3;
    margin-bottom: 4px;
}

/* ── Healthy bus list ── */
.bus-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
}
.bus-tag {
    font-family: 'JetBrains Mono', monospace;
    font-size: 12px;
    padding: 3px 8px;
    border-radius: 3px;
    background: #0D2318;
    color: #3FB950;
    border: 1px solid #1A4A2A;
}

/* ── AI briefing panel ── */
.briefing-panel {
    background: #161B22;
    border: 1px solid #21262D;
    border-radius: 6px;
    padding: 20px;
    height: 100%;
}
.briefing-mode-badge {
    display: inline-block;
    font-family: 'JetBrains Mono', monospace;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    padding: 3px 8px;
    border-radius: 3px;
    margin-bottom: 14px;
}
.briefing-mode-badge.demo {
    background: #1C2333;
    color: #79C0FF;
    border: 1px solid #2D4A7A;
}
.briefing-mode-badge.live {
    background: #0D2318;
    color: #3FB950;
    border: 1px solid #1A4A2A;
}
.briefing-text {
    font-size: 14px;
    line-height: 1.7;
    color: #C9D1D9;
    white-space: pre-wrap;
}
.briefing-text strong {
    color: #F0F6FC;
    font-weight: 600;
}

/* ── Prompt expander ── */
.prompt-box {
    background: #0D1117;
    border: 1px solid #21262D;
    border-radius: 4px;
    padding: 12px;
    font-family: 'JetBrains Mono', monospace;
    font-size: 12px;
    color: #9DA7B3;
    line-height: 1.6;
    white-space: pre-wrap;
    overflow-x: auto;
    margin-top: 10px;
}

/* ── Mode toggle ── */
.mode-row {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 16px;
}

/* ── Streamlit overrides ── */
div[data-testid="stExpander"] {
    background: #161B22;
    border: 1px solid #21262D;
    border-radius: 6px;
}
div[data-testid="stExpander"] summary {
    font-size: 12px;
    color: #9DA7B3;
}
.stSpinner > div { color: #F0A500; }

/* ── Responsive: stack the main columns on narrow viewports ── */
@media (max-width: 900px) {
    div[data-testid="stHorizontalBlock"] { flex-wrap: wrap; }
    div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
    div[data-testid="stHorizontalBlock"] > div[data-testid="column"] {
        min-width: 100% !important;
        flex: 1 1 100% !important;
    }
    .status-bar .status-meta { text-align: left; }
    .block-container { padding: 1rem; }
}
</style>
""", unsafe_allow_html=True)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fault_type_label(fault_type: str) -> str:
    return {
        "FLEET_WIDE_OUTAGE":    "Fleet-Wide Outage",
        "BUS_SPECIFIC_NETWORK": "Bus Network Fault",
        "GPS_ANTENNA_FAULT":    "GPS Antenna Fault",
        "INTERMITTENT":         "Intermittent Connection",
        "APP_CRASH":            "Ticketing App Crash",
    }.get(fault_type, fault_type)


def _buses_display(buses: list, max_show: int = 8) -> str:
    if len(buses) <= max_show:
        return "  ".join(buses)
    shown = "  ".join(buses[:max_show])
    return f"{shown}  +{len(buses) - max_show} more"


def _render_fault_card(fault):
    severity   = fault.severity
    type_label = _fault_type_label(fault.fault_type)
    buses_str  = _buses_display(fault.buses)
    started    = fault.started_at.strftime("%H:%M")
    ended      = fault.ended_at.strftime("%H:%M") if fault.ended_at else "Ongoing"
    duration   = f"{fault.duration_min} min" if fault.duration_min is not None else "—"
    time_str   = f"{started} – {ended}  ·  {duration}"

    st.markdown(f"""
<div class="fault-card {severity}">
  <div class="fault-header">
    <span><span class="severity-word {severity}">{severity.upper()}</span><span class="fault-type">{type_label}</span></span>
    <span class="fault-time">{time_str}</span>
  </div>
  <div class="fault-buses">{buses_str}</div>
  <div class="fault-desc">{fault.description}</div>
  <div class="fault-action-label">Recommended action</div>
  <div class="fault-action">{fault.recommended_action}</div>
</div>
""", unsafe_allow_html=True)


# ── Charts ────────────────────────────────────────────────────────────────────

def _build_timeline(report: DetectionReport) -> "go.Figure | None":
    """
    Per-bus timeline of signal gaps across the shift. One row per affected bus;
    each signal type (GPS / broker / ticketing) is its own lane within the row,
    coloured by signal identity. Severity lives in the fault cards and map.
    """
    if not report.signal_windows:
        return None

    sev_rank = {"critical": 0, "warning": 1, "healthy": 2}
    buses = sorted(
        report.signal_windows.keys(),
        key=lambda b: (sev_rank.get(report.bus_severity.get(b, "healthy"), 2), b),
    )

    fig = go.Figure()
    for sig_key in ("gps", "mq", "tx"):
        ys, bases, widths, custom = [], [], [], []
        for bus in buses:
            for start, end in report.signal_windows[bus].get(sig_key, []):
                dur_min = round((end - start).total_seconds() / 60, 1)
                ys.append(bus)
                # ISO strings serialize cleanly on plotly's date axis
                # (gap windows may be pandas Timestamps)
                bases.append(start.isoformat())
                widths.append((end - start).total_seconds() * 1000)  # ms for date axis
                custom.append([
                    bus, SIGNAL_LABELS[sig_key],
                    start.strftime("%H:%M"), end.strftime("%H:%M"), dur_min,
                ])
        fig.add_trace(go.Bar(
            name=SIGNAL_LABELS[sig_key],
            y=ys, base=bases, x=widths,
            orientation="h",
            offsetgroup=sig_key,
            marker=dict(color=SIGNAL_HEX[sig_key], line=dict(width=0)),
            customdata=custom,
            hovertemplate=(
                "<b>%{customdata[0]}</b> · %{customdata[1]}<br>"
                "%{customdata[2]} – %{customdata[3]} · %{customdata[4]} min lost"
                "<extra></extra>"
            ),
        ))

    height = min(980, max(280, 90 + 22 * len(buses)))
    fig.update_layout(
        barmode="group",
        bargap=0.35,
        bargroupgap=0.15,
        height=height,
        margin=dict(l=64, r=16, t=36, b=10),
        paper_bgcolor=CARD_BG,
        plot_bgcolor=CARD_BG,
        font=dict(family="Inter, sans-serif", size=12, color=INK_SOFT),
        legend=dict(
            orientation="h", yanchor="bottom", y=1.0, x=0,
            bgcolor="rgba(0,0,0,0)", font=dict(size=12, color=INK),
        ),
        xaxis=dict(
            type="date",
            range=[report.shift_start.isoformat(), report.shift_end.isoformat()],
            gridcolor=GRID, gridwidth=1,
            tickformat="%H:%M",
            tickfont=dict(family="JetBrains Mono, monospace", size=11),
            fixedrange=True,
        ),
        yaxis=dict(
            autorange="reversed",
            showgrid=False,
            tickfont=dict(family="JetBrains Mono, monospace", size=11, color=INK),
            fixedrange=True,
        ),
        hoverlabel=dict(
            bgcolor="#1C2128", bordercolor=GRID,
            font=dict(family="Inter, sans-serif", size=12, color=INK),
        ),
    )
    return fig


def _build_fleet_map(report: DetectionReport) -> "pdk.Deck | None":
    """Last-known position per bus, coloured by worst severity this shift."""
    if not report.last_positions:
        return None

    bus_fault_label = {}
    for fault in report.faults:
        for bus in fault.buses:
            bus_fault_label.setdefault(bus, _fault_type_label(fault.fault_type))

    rows = []
    for bus_id, pos in report.last_positions.items():
        sev = report.bus_severity.get(bus_id, "healthy")
        rows.append({
            "bus": bus_id,
            "lat": pos["lat"],
            "lon": pos["lon"],
            "color": SEVERITY_RGB[sev] + [230],
            "severity": sev.upper(),
            "fault": bus_fault_label.get(bus_id, "No faults"),
            "seen": pos["seen_at"].strftime("%H:%M"),
        })
    # Draw healthy first so critical/warning dots render on top
    sev_rank = {"HEALTHY": 0, "WARNING": 1, "CRITICAL": 2}
    rows.sort(key=lambda r: sev_rank[r["severity"]])
    df = pd.DataFrame(rows)

    layer = pdk.Layer(
        "ScatterplotLayer",
        df,
        get_position=["lon", "lat"],
        get_fill_color="color",
        get_radius=140,
        radius_min_pixels=5,
        radius_max_pixels=14,
        stroked=True,
        get_line_color=[13, 17, 23, 255],
        line_width_min_pixels=1,
        pickable=True,
    )
    view = pdk.ViewState(
        latitude=float(df["lat"].mean()),
        longitude=float(df["lon"].mean()),
        zoom=11.5,
    )
    return pdk.Deck(
        layers=[layer],
        initial_view_state=view,
        map_provider="carto",
        map_style="dark",
        tooltip={
            "html": (
                "<b>{bus}</b> · {severity}<br>"
                "{fault}<br>"
                "Last GPS fix {seen}"
            ),
            "style": {
                "backgroundColor": "#1C2128",
                "color": "#C9D1D9",
                "fontFamily": "Inter, sans-serif",
                "fontSize": "12px",
            },
        },
    )


# ── Data loading ──────────────────────────────────────────────────────────────

@st.cache_data(show_spinner=False)
def load_report():
    data_dir = str(ROOT / "data")
    return FleetDetector(data_dir=data_dir).run()


@st.cache_data(show_spinner=False)
def load_briefing(demo_mode: bool):
    report = load_report()
    return generate_briefing(report, demo_mode=demo_mode)


# ── App ───────────────────────────────────────────────────────────────────────

def main():
    # ── Mode resolution ───────────────────────────────────────────────────────
    env_demo   = os.environ.get("DEMO_MODE", "true").lower()
    api_key    = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    demo_mode  = (env_demo != "false") or (not api_key)

    # ── Load data ─────────────────────────────────────────────────────────────
    with st.spinner("Loading fleet data..."):
        report = load_report()

    # ── Top bar ───────────────────────────────────────────────────────────────
    has_critical = report.critical_count > 0
    has_faults   = report.has_faults
    bar_class    = "critical" if has_critical else ("warning" if has_faults else "healthy")
    bar_word     = bar_class.upper()

    status_text = (
        f"{report.critical_count} critical · {report.warning_count} warnings · "
        f"{len(report.healthy_buses)}/{report.fleet_size} buses healthy"
        if has_faults else
        f"All {report.fleet_size} buses operating normally"
    )

    st.markdown(f"""
<div class="status-bar {bar_class}">
  <div>
    <div class="status-label">Shift status</div>
    <div class="status-text"><span class="severity-word {bar_class}">{bar_word}</span>{status_text}</div>
  </div>
  <div class="status-meta">
    {report.shift_date}<br>
    {report.shift_start.strftime('%H:%M')} – {report.shift_end.strftime('%H:%M')}<br>
    Fleet: {report.fleet_size} buses
  </div>
</div>
""", unsafe_allow_html=True)

    # ── Stat cards (full width) ───────────────────────────────────────────────
    healthy_pct = round(len(report.healthy_buses) / report.fleet_size * 100)
    st.markdown(f"""
<div class="stat-row">
  <div class="stat-card neutral">
    <div class="stat-value">{report.fleet_size}</div>
    <div class="stat-label">Fleet size</div>
  </div>
  <div class="stat-card healthy">
    <div class="stat-value">{len(report.healthy_buses)}</div>
    <div class="stat-label">Healthy ({healthy_pct}%)</div>
  </div>
  <div class="stat-card critical">
    <div class="stat-value">{report.critical_count}</div>
    <div class="stat-label">Critical</div>
  </div>
  <div class="stat-card warning">
    <div class="stat-value">{report.warning_count}</div>
    <div class="stat-label">Warnings</div>
  </div>
</div>
""", unsafe_allow_html=True)

    # ── Signal timeline (full width) ──────────────────────────────────────────
    header_col, btn_col = st.columns([5, 1])
    with header_col:
        st.markdown('<div class="section-header">Signal timeline — when each bus went dark</div>',
                    unsafe_allow_html=True)
    with btn_col:
        if st.button("↻ Reload data", use_container_width=True):
            load_report.clear()
            load_briefing.clear()
            st.rerun()

    timeline = _build_timeline(report)
    if timeline is not None:
        st.plotly_chart(timeline, use_container_width=True, config={"displayModeBar": False})
        st.caption(
            f"Showing the {len(report.signal_windows)} buses that lost at least one signal. "
            "Each bar is a gap: hover for the exact window and duration."
        )
    else:
        st.caption("No signal gaps this shift — every bus reported continuously.")

    # ── Two-column layout ─────────────────────────────────────────────────────
    left, right = st.columns([1, 1], gap="large")

    # ── LEFT: fleet map + fault cards + healthy buses ─────────────────────────
    with left:
        st.markdown('<div class="section-header">Fleet map — last known positions</div>',
                    unsafe_allow_html=True)
        deck = _build_fleet_map(report)
        if deck is not None:
            st.pydeck_chart(deck, use_container_width=True)
            missing = sorted(set(report.bus_severity) - set(report.last_positions))
            legend_bits = "  ·  ".join(
                f"{sev.upper()}" for sev in ("critical", "warning", "healthy")
            )
            st.caption(f"Dot colour = worst severity this shift ({legend_bits}). Hover a dot for details.")
            if missing:
                st.caption(f"No GPS fix all shift (not on map): {', '.join(missing)}")
        else:
            st.caption("No GPS positions available to map.")

        # Fault cards — critical first (built from the detection report directly,
        # so they render even if the briefing layer fails)
        st.markdown('<div class="section-header">Detected faults</div>', unsafe_allow_html=True)
        if report.faults:
            ordered = sorted(report.faults, key=lambda f: (f.severity != "critical", f.started_at))
            for fault in ordered:
                _render_fault_card(fault)
        else:
            st.markdown(
                '<div class="fault-card" style="border-left-color:#3FB950">'
                '<div class="fault-type" style="color:#3FB950">No faults detected</div>'
                '<div class="fault-desc" style="margin-top:6px">All buses completed the shift with no anomalies.</div>'
                '</div>',
                unsafe_allow_html=True,
            )

        # Healthy buses
        st.markdown('<div class="section-header">Buses operating normally</div>', unsafe_allow_html=True)
        tags = "".join(f'<span class="bus-tag">{b}</span>' for b in report.healthy_buses)
        st.markdown(f'<div class="bus-grid">{tags}</div>', unsafe_allow_html=True)

    # ── RIGHT: AI briefing ────────────────────────────────────────────────────
    with right:
        st.markdown('<div class="section-header">AI ops briefing</div>', unsafe_allow_html=True)

        # Mode toggle
        col_toggle, col_label = st.columns([1, 3])
        with col_toggle:
            live_toggle = st.toggle(
                "Live API",
                value=not demo_mode,
                disabled=not api_key,
                help="Requires ANTHROPIC_API_KEY. Off = demo mode (free).",
            )
        with col_label:
            if not api_key:
                st.caption("Set ANTHROPIC_API_KEY to enable live mode")
            elif live_toggle:
                st.caption("Calling Claude API — cached until you reload data")
            else:
                st.caption("Demo mode — briefing generated from the detection report")

        use_demo = not live_toggle

        # Generate briefing (cached — reruns and toggles don't re-bill the API)
        briefing = None
        with st.spinner("Generating briefing..." if not use_demo else ""):
            try:
                briefing = load_briefing(use_demo)
            except (ValueError, BriefingError) as e:
                st.error(str(e))

        if briefing is not None:
            # Mode badge
            badge_class = "demo" if briefing.mode == "demo" else "live"
            badge_text  = "Demo mode — generated locally" if briefing.mode == "demo" else "Live — Claude API"
            st.markdown(
                f'<span class="briefing-mode-badge {badge_class}">{badge_text}</span>',
                unsafe_allow_html=True,
            )

            # Briefing text — escape model output, then bold the section headers
            formatted = html.escape(briefing.full_briefing)
            for header in [
                "SHIFT SUMMARY", "IMMEDIATE ACTIONS REQUIRED",
                "FOLLOW-UP REQUIRED", "BUSES OPERATING NORMALLY",
            ]:
                formatted = formatted.replace(header, f"<strong>{header}</strong>")

            st.markdown(
                f'<div class="briefing-text">{formatted}</div>',
                unsafe_allow_html=True,
            )

            # Prompt transparency expander
            st.markdown("<br>", unsafe_allow_html=True)
            with st.expander("View raw prompt sent to Claude"):
                st.markdown(
                    f'<div class="prompt-box">{html.escape(briefing.raw_prompt or "")}</div>',
                    unsafe_allow_html=True,
                )

    # ── Footer ────────────────────────────────────────────────────────────────
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown(
        '<div style="text-align:center;font-size:12px;color:#8B949E;font-family:\'JetBrains Mono\',monospace;">'
        'Fleet Ops Intelligence Agent · Portfolio project · Data is synthetic · '
        f'Generated {report.generated_at.strftime("%Y-%m-%d %H:%M")}'
        '</div>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
