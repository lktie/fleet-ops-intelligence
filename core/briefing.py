"""
core/briefing.py
================
AI briefing layer for Fleet Ops Intelligence Agent.

Takes a DetectionReport from the detector, builds a structured prompt,
calls Claude API, and returns a BriefingResult for the dashboard to render.

Two modes:
    LIVE mode  — calls Claude API (requires ANTHROPIC_API_KEY env variable)
    DEMO mode  — returns a pre-generated briefing instantly, zero cost

Demo mode is the default for portfolio demos and local runs without an API key.
Set DEMO_MODE=false in your environment to enable live API calls.

The prompt is engineered for an operations supervisor audience:
    - Plain English, no jargon
    - Action-first: what to do RIGHT NOW at the top
    - Severity-ordered: critical before warnings
    - Concise: one paragraph per fault, not a wall of text
"""

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from core.detector import DetectionReport, FaultEvent


class BriefingError(RuntimeError):
    """Raised when a live briefing cannot be generated (API/auth/network)."""


# ── Output dataclass ──────────────────────────────────────────────────────────

@dataclass
class BriefingResult:
    """Structured briefing returned to the dashboard."""
    generated_at:    datetime
    mode:            str           # "live" or "demo"
    shift_date:      str
    fleet_size:      int
    healthy_count:   int
    critical_count:  int
    warning_count:   int
    summary_line:    str           # one-line status for the dashboard header
    full_briefing:   str           # full plain-English briefing from Claude
    fault_blocks:    list[dict]    # structured per-fault data for UI rendering
    raw_prompt:      Optional[str] = None   # exposed for README/portfolio transparency


# ── Prompt builder ────────────────────────────────────────────────────────────

def _build_prompt(report: DetectionReport) -> str:
    """
    Build the user prompt from a DetectionReport.
    System prompt is kept separate (passed as system= in the API call).
    """
    lines = []

    lines.append(f"SHIFT DATE    : {report.shift_date}")
    lines.append(f"SHIFT HOURS   : {report.shift_start.strftime('%H:%M')} – {report.shift_end.strftime('%H:%M')}")
    lines.append(f"FLEET SIZE    : {report.fleet_size} buses")
    lines.append(f"HEALTHY BUSES : {len(report.healthy_buses)} operating normally")
    lines.append(f"FAULTS FOUND  : {len(report.faults)} ({report.critical_count} critical, {report.warning_count} warning)")
    lines.append("")

    if not report.faults:
        lines.append("No faults detected. All buses operating normally.")
        return "\n".join(lines)

    # Critical faults first, then warnings — matching severity order
    critical = [f for f in report.faults if f.severity == "critical"]
    warnings = [f for f in report.faults if f.severity == "warning"]

    for group_label, group in [("CRITICAL", critical), ("WARNING", warnings)]:
        if not group:
            continue
        lines.append(f"── {group_label} FAULTS ──────────────────────────────")
        for fault in group:
            lines.append(f"")
            lines.append(f"Fault type  : {fault.fault_type}")
            lines.append(f"Buses       : {', '.join(fault.buses[:10])}"
                         + (f" ... and {len(fault.buses) - 10} more" if len(fault.buses) > 10 else ""))
            lines.append(f"Started     : {fault.started_at.strftime('%H:%M')}")
            lines.append(f"Ended       : {fault.ended_at.strftime('%H:%M') if fault.ended_at else 'ONGOING'}")
            lines.append(f"Duration    : {fault.duration_min} minutes")
            lines.append(f"What happened: {fault.description}")
            lines.append(f"Recommended : {fault.recommended_action}")

    lines.append("")
    lines.append(f"Healthy buses (no issues): {', '.join(report.healthy_buses)}")

    return "\n".join(lines)


_SYSTEM_PROMPT = """You are an operations briefing assistant for a bus fleet management centre.

Your job is to read a structured fault report and write a clear, plain-English daily briefing 
for an operations supervisor. The supervisor is non-technical — they manage bus schedules and 
driver communications. They do not understand terms like RabbitMQ, MQTT, or GPS daemon.

Rules for your briefing:
1. Start with a one-sentence overall status (e.g. "Today's shift had one major network outage 
   and three minor device issues requiring follow-up.")
2. Lead with critical issues — what needs action RIGHT NOW.
3. For each fault, write one short paragraph: what happened in plain English, which buses 
   were affected, and exactly what the supervisor should do.
4. Use plain language — say "lost internet connection" not "RabbitMQ disconnection". 
   Say "GPS stopped working" not "MQTT telemetry gap". Say "ticketing app stopped" not 
   "broker connection dropped".
5. End with a brief "All clear" section listing buses with no issues.
6. Keep the entire briefing under 400 words.
7. Use this structure exactly:

   SHIFT SUMMARY
   [one-sentence status]

   IMMEDIATE ACTIONS REQUIRED
   [critical faults only, or "None" if no critical faults]

   FOLLOW-UP REQUIRED
   [warning faults — schedule for today or this week]

   BUSES OPERATING NORMALLY
   [healthy bus count and IDs]"""


# ── Demo briefing ─────────────────────────────────────────────────────────────
# Generated from the actual DetectionReport (not hardcoded) so demo mode can
# never contradict the fault cards rendered beside it. Plain-English templates
# per fault type, filled with the detected buses, times, and durations.

_DEMO_TITLES = {
    "FLEET_WIDE_OUTAGE":    "Network Provider Outage — {n} Buses Affected",
    "BUS_SPECIFIC_NETWORK": "Bus {bus} — Lost Connection",
    "GPS_ANTENNA_FAULT":    "Bus {bus} — GPS Not Working",
    "INTERMITTENT":         "Bus {bus} — Unstable Connection",
    "APP_CRASH":            "Bus {bus} — Ticketing App Stopped",
}

_DEMO_BODIES = {
    "FLEET_WIDE_OUTAGE": (
        "A widespread internet outage hit {n} buses simultaneously at {start}, "
        "lasting approximately {dur} minutes. Affected buses lost GPS tracking and "
        "were unable to process tickets during this window.{restored} "
        "Action needed: Contact the network provider to request an incident report "
        "and confirm no further risk today. Flag all transactions from affected "
        "buses between {start} and {end} for reconciliation review — some fares "
        "may not have been recorded."
    ),
    "BUS_SPECIFIC_NETWORK": (
        "Bus {bus} lost both its internet connection and GPS tracking from {start} "
        "to {end} ({dur} minutes). No other buses were affected in this window, "
        "which points to a hardware or SIM card fault on this bus rather than a "
        "general network issue. Action: Arrange for {bus} to return to the workshop "
        "once its duty is complete for a SIM card and onboard router inspection."
    ),
    "GPS_ANTENNA_FAULT": (
        "Bus {bus} stayed connected and processed tickets normally, but its GPS "
        "stopped sending location data from {start} to {end} ({dur} minutes). The "
        "bus was running blind — operations had no visibility of its position. "
        "Transactions were unaffected. Action: Schedule a GPS hardware inspection "
        "at the next available workshop slot and monitor the route manually today."
    ),
    "INTERMITTENT": (
        "Bus {bus} repeatedly dropped and reconnected to the network between "
        "{start} and {end}, accumulating {dur} minutes of total downtime. This "
        "pattern suggests a weak SIM signal or deteriorating onboard hardware. "
        "Action: Flag {bus} for SIM card and antenna inspection before end of week."
    ),
    "APP_CRASH": (
        "Bus {bus}'s internet and GPS were working fine, but the ticketing app "
        "stopped accepting payments from {start} to {end} ({dur} minutes). "
        "Passengers during this window may have travelled without payment being "
        "recorded. Action: Restart the ticketing terminal on {bus}, review its "
        "passenger logs for the affected window, and investigate app crash logs."
    ),
}


def _demo_fault_paragraph(fault: FaultEvent) -> str:
    start = fault.started_at.strftime("%H:%M")
    end   = fault.ended_at.strftime("%H:%M") if fault.ended_at else "end of shift"
    dur   = fault.duration_min if fault.duration_min is not None else "unknown"
    n     = len(fault.buses)
    bus   = fault.buses[0] if n == 1 else ", ".join(fault.buses[:5])
    restored = (
        f" Service was restored by {end}." if fault.ended_at else " The outage is ongoing."
    )

    title = _DEMO_TITLES.get(fault.fault_type, fault.fault_type).format(n=n, bus=bus)
    body  = _DEMO_BODIES.get(fault.fault_type, fault.description).format(
        n=n, bus=bus, start=start, end=end, dur=dur, restored=restored
    )
    return f"{title} ({start}–{end})\n{body}"


def _build_demo_briefing(report: DetectionReport) -> str:
    """Deterministic, zero-cost briefing assembled from the detection report."""
    critical = [f for f in report.faults if f.severity == "critical"]
    warnings = [f for f in report.faults if f.severity == "warning"]

    if not report.faults:
        summary = f"All {report.fleet_size} buses completed the shift with no issues detected."
    else:
        parts = []
        if critical:
            parts.append(f"{len(critical)} major incident{'s' if len(critical) > 1 else ''}")
        if warnings:
            parts.append(f"{len(warnings)} bus-level issue{'s' if len(warnings) > 1 else ''} requiring follow-up")
        summary = f"Today's shift had {' and '.join(parts)}."

    sections = ["SHIFT SUMMARY", summary, "", "IMMEDIATE ACTIONS REQUIRED"]
    if critical:
        for fault in critical:
            sections += ["", _demo_fault_paragraph(fault)]
    else:
        sections.append("None — no critical faults this shift.")

    sections += ["", "FOLLOW-UP REQUIRED"]
    if warnings:
        for fault in warnings:
            sections += ["", _demo_fault_paragraph(fault)]
    else:
        sections.append("None — no faults requiring follow-up.")

    healthy_ids = ", ".join(report.healthy_buses)
    sections += [
        "",
        "BUSES OPERATING NORMALLY",
        f"{len(report.healthy_buses)} buses completed the shift with no issues: {healthy_ids}.",
    ]
    return "\n".join(sections)


# ── Live API call ─────────────────────────────────────────────────────────────

def _call_claude(prompt: str, api_key: str) -> str:
    """Call Claude API and return the text response."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    try:
        message = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=1000,
            system=_SYSTEM_PROMPT,
            messages=[
                {"role": "user", "content": prompt}
            ],
        )
    except anthropic.AuthenticationError as e:
        raise BriefingError(
            "The Claude API rejected the API key. Check ANTHROPIC_API_KEY, "
            "or switch back to demo mode."
        ) from e
    except anthropic.RateLimitError as e:
        raise BriefingError(
            "Claude API rate limit reached. Wait a moment and try again, "
            "or use demo mode."
        ) from e
    except anthropic.APIConnectionError as e:
        raise BriefingError(
            "Could not reach the Claude API — check your network connection, "
            "or use demo mode."
        ) from e
    except anthropic.APIStatusError as e:
        raise BriefingError(
            f"Claude API returned an error (HTTP {e.status_code}). "
            "Try again shortly, or use demo mode."
        ) from e

    text = "".join(block.text for block in message.content if block.type == "text")
    if not text.strip():
        raise BriefingError("Claude returned an empty briefing. Try again, or use demo mode.")
    return text


# ── Fault block builder (for UI rendering) ────────────────────────────────────

def _build_fault_blocks(report: DetectionReport) -> list[dict]:
    """
    Convert FaultEvent list into plain dicts for the Streamlit dashboard.
    Keeps the UI layer free of dataclass imports.
    """
    blocks = []
    for fault in report.faults:
        blocks.append({
            "fault_type":         fault.fault_type,
            "severity":           fault.severity,
            "buses":              fault.buses,
            "bus_count":          len(fault.buses),
            "started_at":         fault.started_at.strftime("%H:%M"),
            "ended_at":           fault.ended_at.strftime("%H:%M") if fault.ended_at else "Ongoing",
            "duration_min":       fault.duration_min,
            "description":        fault.description,
            "recommended_action": fault.recommended_action,
        })
    return blocks


# ── Summary line builder ──────────────────────────────────────────────────────

def _build_summary_line(report: DetectionReport) -> str:
    """One-line status for the dashboard header card."""
    if not report.faults:
        return f"All {report.fleet_size} buses operating normally."

    parts = []
    if report.critical_count:
        parts.append(f"{report.critical_count} critical")
    if report.warning_count:
        parts.append(f"{report.warning_count} warning{'s' if report.warning_count > 1 else ''}")

    fault_summary = " · ".join(parts)
    healthy_pct   = round(len(report.healthy_buses) / report.fleet_size * 100)

    return (
        f"{fault_summary} · "
        f"{len(report.healthy_buses)}/{report.fleet_size} buses healthy ({healthy_pct}%)"
    )


# ── Main entry point ──────────────────────────────────────────────────────────

def generate_briefing(
    report: DetectionReport,
    demo_mode: Optional[bool] = None,
) -> BriefingResult:
    """
    Generate an ops briefing from a DetectionReport.

    demo_mode:
        True  — use pre-generated briefing (no API call, zero cost)
        False — call Claude API (requires ANTHROPIC_API_KEY)
        None  — auto-detect: use demo if no API key found in environment

    Returns a BriefingResult ready for the dashboard to render.
    """
    # Resolve mode
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()

    if demo_mode is None:
        demo_mode = not bool(api_key)

    prompt = _build_prompt(report)

    if demo_mode:
        briefing_text = _build_demo_briefing(report)
        mode = "demo"
    else:
        if not api_key:
            raise ValueError(
                "ANTHROPIC_API_KEY environment variable not set. "
                "Run with DEMO_MODE=true or set your API key."
            )
        briefing_text = _call_claude(prompt, api_key)
        mode = "live"

    return BriefingResult(
        generated_at   = report.generated_at,
        mode           = mode,
        shift_date     = report.shift_date,
        fleet_size     = report.fleet_size,
        healthy_count  = len(report.healthy_buses),
        critical_count = report.critical_count,
        warning_count  = report.warning_count,
        summary_line   = _build_summary_line(report),
        full_briefing  = briefing_text,
        fault_blocks   = _build_fault_blocks(report),
        raw_prompt     = prompt,
    )
