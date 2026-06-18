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
    first — one colour tells them how bad it is before they read a word.
"""

import os
import sys
from pathlib import Path

import streamlit as st

# Resolve project root so imports work regardless of cwd
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.detector import FleetDetector
from core.briefing import generate_briefing, BriefingResult

# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Fleet Ops Intelligence",
    page_icon="🚌",
    layout="wide",
    initial_sidebar_state="collapsed",
)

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
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    opacity: 0.7;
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
    color: #8B949E;
    text-align: right;
}

/* ── Section headers ── */
.section-header {
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: #8B949E;
    border-bottom: 1px solid #21262D;
    padding-bottom: 6px;
    margin-bottom: 12px;
    margin-top: 20px;
}

/* ── Stat cards row ── */
.stat-row {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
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
    font-size: 11px;
    color: #8B949E;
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
    margin-bottom: 6px;
}
.fault-card .fault-type {
    font-family: 'JetBrains Mono', monospace;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
}
.fault-card.critical .fault-type { color: #E5534B; }
.fault-card.warning  .fault-type { color: #F0A500; }

.fault-card .fault-time {
    font-family: 'JetBrains Mono', monospace;
    font-size: 11px;
    color: #8B949E;
}
.fault-card .fault-buses {
    font-family: 'JetBrains Mono', monospace;
    font-size: 12px;
    color: #C9D1D9;
    margin-bottom: 6px;
}
.fault-card .fault-desc {
    font-size: 12px;
    color: #8B949E;
    line-height: 1.5;
    margin-bottom: 8px;
}
.fault-card .fault-action {
    font-size: 12px;
    color: #C9D1D9;
    background: #0D1117;
    border-radius: 4px;
    padding: 8px 10px;
    line-height: 1.5;
    border-left: 2px solid #30363D;
}
.fault-action-label {
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: #8B949E;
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
    font-size: 11px;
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
    font-size: 10px;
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
    font-size: 13px;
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
    font-size: 11px;
    color: #8B949E;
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
    color: #8B949E;
}
.stSpinner > div { color: #F0A500; }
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


def _render_fault_card(fault: dict):
    severity  = fault["severity"]
    type_label = _fault_type_label(fault["fault_type"])
    buses_str  = _buses_display(fault["buses"])
    time_str   = f"{fault['started_at']} – {fault['ended_at']}  ·  {fault['duration_min']} min"

    st.markdown(f"""
<div class="fault-card {severity}">
  <div class="fault-header">
    <span class="fault-type">{type_label}</span>
    <span class="fault-time">{time_str}</span>
  </div>
  <div class="fault-buses">{buses_str}</div>
  <div class="fault-desc">{fault['description']}</div>
  <div class="fault-action-label">Recommended action</div>
  <div class="fault-action">{fault['recommended_action']}</div>
</div>
""", unsafe_allow_html=True)


# ── Data loading ──────────────────────────────────────────────────────────────

@st.cache_data(show_spinner=False)
def load_report():
    data_dir = str(ROOT / "data")
    return FleetDetector(data_dir=data_dir).run()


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
    bar_icon     = "🔴" if has_critical else ("🟡" if has_faults else "🟢")

    status_text = (
        f"{report.critical_count} critical · {report.warning_count} warnings · "
        f"{len(report.healthy_buses)}/{report.fleet_size} buses healthy"
        if has_faults else
        f"All {report.fleet_size} buses operating normally"
    )

    st.markdown(f"""
<div class="status-bar {bar_class}">
  <div>
    <div class="status-label">{bar_icon} Shift status</div>
    <div class="status-text">{status_text}</div>
  </div>
  <div class="status-meta">
    {report.shift_date}<br>
    {report.shift_start.strftime('%H:%M')} – {report.shift_end.strftime('%H:%M')}<br>
    Fleet: {report.fleet_size} buses
  </div>
</div>
""", unsafe_allow_html=True)

    # ── Two-column layout ─────────────────────────────────────────────────────
    left, right = st.columns([1, 1], gap="large")

    # ── LEFT: fleet status + fault cards ─────────────────────────────────────
    with left:
        # Stat cards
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

        # Fault cards — critical first
        if report.faults:
            st.markdown('<div class="section-header">Detected faults</div>', unsafe_allow_html=True)
            briefing_data = load_briefing(demo_mode)
            critical_faults = [f for f in briefing_data.fault_blocks if f["severity"] == "critical"]
            warning_faults  = [f for f in briefing_data.fault_blocks if f["severity"] == "warning"]
            for fault in critical_faults + warning_faults:
                _render_fault_card(fault)
        else:
            st.markdown('<div class="section-header">Detected faults</div>', unsafe_allow_html=True)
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
                st.caption("Calling Claude API — charges apply")
            else:
                st.caption("Demo mode — pre-generated briefing")

        use_demo = not live_toggle

        # Generate briefing
        with st.spinner("Generating briefing..." if not use_demo else ""):
            try:
                briefing = load_briefing(use_demo)
            except ValueError as e:
                st.error(str(e))
                return

        # Mode badge
        badge_class = "demo" if briefing.mode == "demo" else "live"
        badge_text  = "Demo mode — pre-generated" if briefing.mode == "demo" else "Live — Claude API"
        st.markdown(
            f'<span class="briefing-mode-badge {badge_class}">{badge_text}</span>',
            unsafe_allow_html=True,
        )

        # Briefing text — render section headers as bold
        formatted = briefing.full_briefing
        for header in [
            "SHIFT SUMMARY", "IMMEDIATE ACTIONS REQUIRED",
            "FOLLOW-UP REQUIRED", "BUSES OPERATING NORMALLY",
        ]:
            formatted = formatted.replace(header, f"**{header}**")

        st.markdown(
            f'<div class="briefing-text">{formatted}</div>',
            unsafe_allow_html=True,
        )

        # Prompt transparency expander
        st.markdown("<br>", unsafe_allow_html=True)
        with st.expander("View raw prompt sent to Claude"):
            st.markdown(
                f'<div class="prompt-box">{briefing.raw_prompt}</div>',
                unsafe_allow_html=True,
            )

    # ── Footer ────────────────────────────────────────────────────────────────
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown(
        '<div style="text-align:center;font-size:11px;color:#30363D;font-family:\'JetBrains Mono\',monospace;">'
        'Fleet Ops Intelligence Agent · Portfolio project · Data is synthetic · '
        f'Generated {report.generated_at.strftime("%Y-%m-%d %H:%M")}'
        '</div>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
