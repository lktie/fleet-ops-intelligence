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
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from core.detector import DetectionReport, FaultEvent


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

_DEMO_BRIEFING = """SHIFT SUMMARY
Today's shift had one major network outage affecting most of the fleet, plus three individual bus issues and one ticketing system fault requiring follow-up.

IMMEDIATE ACTIONS REQUIRED

Network Provider Outage — 39 Buses Affected (08:00–09:30)
A widespread internet outage hit 39 buses simultaneously at 08:00, lasting approximately 90 minutes. All affected buses lost GPS tracking and were unable to process tickets during this window. Service was restored by 09:30. Action needed: Contact the network provider to request an incident report and confirm no further risk today. Flag all transactions from affected buses between 08:00 and 09:30 for reconciliation review — some fares may not have been recorded. If this recurs, activate the personal hotspot protocol for buses that have not yet dispatched.

FOLLOW-UP REQUIRED

Bus B003 — Lost Connection Since 06:30 (420 minutes)
Bus B003 has been offline since 06:30 and has not recovered. It lost both internet and GPS tracking, suggesting a hardware or SIM card fault rather than a general network issue. Action: Arrange for B003 to return to the workshop once its duty is complete. Engineering to inspect the SIM card and onboard router.

Bus B047 — GPS Not Working (07:00–12:00)
Bus B047 was connected and processing tickets normally, but its GPS stopped sending location data for 5 hours. The bus was running blind — operations had no visibility of its position. Transactions were unaffected. Action: Schedule GPS hardware inspection at the next available workshop slot. Monitor B047's route manually today.

Bus B027 — Unstable Connection (Multiple Drops)
Bus B027 dropped and reconnected to the network 5 times between 06:50 and 11:08, accumulating over an hour of total downtime. This pattern suggests a weak SIM signal or deteriorating hardware. Action: Flag B027 for SIM card and antenna inspection before end of week.

Bus B049 — Ticketing App Stopped (09:00–10:00)
Bus B049's internet and GPS were working fine, but the ticketing app stopped accepting payments for one hour from 09:00. Passengers during this window may have travelled without payment being recorded. Action: Review B049's passenger logs for the 09:00–10:00 window. Investigate app crash logs. Ensure drivers know to report app failures immediately via the standard channel.

BUSES OPERATING NORMALLY
7 buses completed the shift with no issues: B001, B002, B004, B005, B046, B048, B050."""


# ── Live API call ─────────────────────────────────────────────────────────────

def _call_claude(prompt: str, api_key: str) -> str:
    """Call Claude API and return the text response."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1000,
        system=_SYSTEM_PROMPT,
        messages=[
            {"role": "user", "content": prompt}
        ],
    )
    return message.content[0].text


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
        briefing_text = _DEMO_BRIEFING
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
