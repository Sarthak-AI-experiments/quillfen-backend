"""Automation rules catalogue (M8 / AUT-01..12).

A declarative registry of every automation rule in the system: its trigger,
effect, where it's implemented, and how it runs (event vs scheduled). Exposed
read-only so admins can see what's wired and (for scheduled rules) the Celery
beat entry that drives it. This is documentation-as-data, kept next to the code
so it can't drift silently.
"""
from __future__ import annotations

from typing import List, Dict


# kind: "event" (fires inline on a mutation) or "scheduled" (Celery beat).
AUTOMATION_RULES: List[Dict] = [
    {
        "code": "AUT-01", "name": "First outreach → Day-4 task",
        "trigger": "First outbound touch logged on a QUALIFIED lead",
        "effect": "Lead → CONTACTED; sequence starts; Day-4 follow-up task created",
        "kind": "event", "implemented_in": "services/outreach.log_touch + sequence_engine.start_sequence",
        "status": "active",
    },
    {
        "code": "AUT-02", "name": "FU1 done → Day-8 task + LinkedIn nudge",
        "trigger": "Day-4 follow-up task completed",
        "effect": "Day-8 task created; BDM notified for a warm LinkedIn touch",
        "kind": "event", "implemented_in": "services/sequence_engine.advance_on_task_complete",
        "status": "active",
    },
    {
        "code": "AUT-03", "name": "Day-12 no reply → PARKED",
        "trigger": "Day-12 follow-up task completed with no inbound reply",
        "effect": "Lead → PARKED (parked_until = today + 30)",
        "kind": "event", "implemented_in": "services/sequence_engine._park",
        "status": "active",
    },
    {
        "code": "AUT-04", "name": "parked_until reached → re-surface",
        "trigger": "Daily job: PARKED lead whose parked_until ≤ today",
        "effect": "Lead → CONTACTED, tagged re-engage; owner notified",
        "kind": "scheduled", "implemented_in": "services/parked_leads.resurface_parked_leads",
        "beat": "resurface-parked-leads-daily", "status": "active",
    },
    {
        "code": "AUT-05", "name": "Voicemail → same-day email task",
        "trigger": "Call logged with outcome=voicemail",
        "effect": "Same-day email follow-up task auto-created",
        "kind": "event", "implemented_in": "services/outreach.log_touch",
        "status": "active",
    },
    {
        "code": "AUT-06", "name": "MEETING_SCHEDULED → convert to Opportunity",
        "trigger": "Lead reaches MEETING_SCHEDULED and is converted",
        "effect": "Opportunity created (carries account/contact/history); T-1 prep reminder",
        "kind": "event", "implemented_in": "services/conversions.create_opportunity + reminders.send_meeting_prep_reminders",
        "status": "active",
    },
    {
        "code": "AUT-07", "name": "Meeting ended → 2h summary nudge",
        "trigger": "Meeting ended ~2h ago",
        "effect": "Organizer nudged to log a summary; profile-submission SLA tracked",
        "kind": "scheduled", "implemented_in": "services/reminders.send_meeting_summary_nudges",
        "beat": "run-hourly-reminders", "status": "active",
    },
    {
        "code": "AUT-08", "name": "Stage SLA breach → amber + escalate",
        "trigger": "Daily: PROPOSAL_SENT idle >5d or NEGOTIATION idle >7d",
        "effect": "Amber flag + top of owner queue; at 2× SLA escalate to BD_HEAD",
        "kind": "scheduled", "implemented_in": "services/pipeline.run_stall_detection",
        "beat": "run-stall-detection-daily", "status": "active",
    },
    {
        "code": "AUT-09", "name": "CLOSED_LOST → 60-day re-engage task",
        "trigger": "Opportunity → CLOSED_LOST",
        "effect": "60-day re-engage task created with loss context",
        "kind": "event", "implemented_in": "routers/conversions.transition_opp (CLOSED_LOST hook)",
        "status": "active",
    },
    {
        "code": "AUT-10", "name": "CLOSED_WON → handover + lock fields",
        "trigger": "Opportunity → CLOSED_WON",
        "effect": "Handover checklist generated; commercial fields locked",
        "kind": "event", "implemented_in": "services/handover.ensure_handover_for_won + routers/conversions PATCH guard",
        "status": "active",
    },
    {
        "code": "AUT-11", "name": "Template reply-rate <3% → flag",
        "trigger": "Template version reply-rate <3% over trailing 30d",
        "effect": "Flagged in analytics; BD_HEAD notified",
        "kind": "event", "implemented_in": "services/templates.reply_rate (flagged); notify pending",
        "status": "partial",
    },
    {
        "code": "AUT-12", "name": "Out-of-window send → override + report",
        "trigger": "Outbound send outside approved window",
        "effect": "override_reason required + logged; weekly compliance report",
        "kind": "event", "implemented_in": "services/outreach.log_touch + routers/outreach.compliance_report",
        "status": "active",
    },
    # ── Requirements (JDs) ──────────────────────────────────────────────────
    {
        "code": "AUT-13", "name": "Requirement auto-numbering",
        "trigger": "Requirement created",
        "effect": "Code JD-YYYY-MM-DD-NN assigned (date fed + per-day counter)",
        "kind": "event", "implemented_in": "routers/jds._next_code", "status": "active",
    },
    {
        "code": "AUT-14", "name": "All seats placed → auto-fill",
        "trigger": "Submission moves to placed and placed count reaches positions",
        "effect": "Requirement status → filled; everyone on it notified",
        "kind": "event", "implemented_in": "routers/jds.update_submission", "status": "active",
    },
    {
        "code": "AUT-15", "name": "Stale requirements nudge",
        "trigger": "Weekday 10:00 IST: open requirement untouched 7d+",
        "effect": "One aggregated email per recruiter (AM cc'd at 14d)",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
    {
        "code": "AUT-16", "name": "Monday requirements digest",
        "trigger": "Monday 09:45 IST",
        "effect": "Standup snapshot (open/stale/unassigned/submissions) to recruiters + AMs",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_weekly_digest",
        "beat": "send-jd-weekly-digest", "status": "active",
    },
    {
        "code": "AUT-17", "name": "Activity keeps freshness honest",
        "trigger": "Discussion post or ✓ Confirm active on a requirement",
        "effect": "updated_at bumped — staleness signal self-maintains",
        "kind": "event", "implemented_in": "routers/comments.create_comment + routers/jds.touch_jd",
        "status": "active",
    },
    {
        "code": "AUT-18", "name": "New requirement → team broadcast",
        "trigger": "Requirement created",
        "effect": "Recruiter-profile users notified (30-min batch); BD copy via registry",
        "kind": "event", "implemented_in": "routers/jds.create_jd", "status": "active",
    },
    {
        "code": "AUT-19", "name": "Interview scheduled → submission interviewing",
        "trigger": "Interview created against a JD + candidate",
        "effect": "Submission auto-moves submitted → interviewing; stage-move notification fires",
        "kind": "event", "implemented_in": "routers/interviews.create (jd sync block)", "status": "active",
    },
    {
        "code": "AUT-20", "name": "Placed withdrawn → reopen seat",
        "trigger": "A placed submission moves to withdrawn/rejected on a filled requirement",
        "effect": "Requirement reopens; recruiters + AM notified",
        "kind": "event", "implemented_in": "routers/jds.update_submission", "status": "active",
    },
    {
        "code": "AUT-21", "name": "Unassigned 24h → creator nudge",
        "trigger": "Weekday 10:00 IST: open requirement with no recruiter 24h after creation",
        "effect": "Creator nudged to assign",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
    {
        "code": "AUT-22", "name": "Client-tier default priority",
        "trigger": "Requirement created for an A-priority client without a priority",
        "effect": "Priority defaults to high",
        "kind": "event", "implemented_in": "routers/jds.create_jd", "status": "active",
    },
    {
        "code": "AUT-23", "name": "Submission chase reminder",
        "trigger": "Weekday 10:00 IST: submission sitting in 'submitted' 5d+",
        "effect": "Chase section in the recruiter's morning email",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
    {
        "code": "AUT-24", "name": "Due-date guard",
        "trigger": "Weekday 10:00 IST: due within 3 days with open seats",
        "effect": "Due-soon section in the recruiter's morning email",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
    {
        "code": "AUT-25", "name": "Zombie requirements auto-hold",
        "trigger": "Weekday 10:00 IST: open, untouched 30d+, zero submissions",
        "effect": "Auto-moved to on-hold; everyone on it notified",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
    {
        "code": "AUT-26", "name": "Paste-JD auto-extract",
        "trigger": "Requirement created with a description but no skills/YOE",
        "effect": "LLM extracts skills, YOE range and seniority into empty fields (async)",
        "kind": "event", "implemented_in": "services/jd_intake.process_new_jd", "status": "active",
    },
    {
        "code": "AUT-27", "name": "Talent-pool auto-match",
        "trigger": "Requirement created (after extraction) with required skills",
        "effect": "Top matching candidates by tech-stack overlap sent to the recruiter",
        "kind": "event", "implemented_in": "services/jd_intake.process_new_jd", "status": "active",
    },
    {
        "code": "AUT-28", "name": "Vendor chase",
        "trigger": "Weekday 10:00 IST: floated to a vendor 5d+ ago, still no reply",
        "effect": "Chase-the-vendor section in the requirement team's morning email",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
    {
        "code": "AUT-29", "name": "Vendor link expiry warning",
        "trigger": "Weekday 10:00 IST: a vendor portal link expires within 3 days",
        "effect": "Expiring-links section, while a resend still helps",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
    {
        "code": "AUT-30", "name": "Deployment expiry",
        "trigger": "Weekday 10:00 IST: an active deployment ends within 30 days, or already has",
        "effect": "Deployments-ending section — extend (a new SOW) or let it close",
        "kind": "scheduled", "implemented_in": "services/jd_nudges.send_jd_stale_nudges",
        "beat": "send-jd-stale-nudges", "status": "active",
    },
]


def list_rules() -> List[Dict]:
    return AUTOMATION_RULES
