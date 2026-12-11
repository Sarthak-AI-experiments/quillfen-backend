"""Notification registry — the single source of truth for every kind.

Defaults live HERE, in code. The database (notification_kind_settings,
email_template_overrides) stores only deviations an admin made; deleting a
row restores these defaults. A fresh deploy always lands on curated,
working behaviour with zero configuration.

Timesheet kinds are fully curated (parties, subjects, template copy,
placeholders, sample contexts). Other kinds carry lighter entries and keep
their call-site behaviour until curated.
"""
from dataclasses import dataclass, field
from typing import Optional


# Recipient parties. A kind declares which of these receive it by default;
# admins toggle parties per kind in Settings. Resolution to real users
# happens at the notify() call site, which annotates its targets by party.
PARTIES: list[str] = [
    "employee",           # the person the event is about
    "approver",           # assigned approver on the record
    "line_manager",       # user.manager_id
    "secondary_manager",  # user.secondary_manager_id
    "resource_managers",  # RMs of the projects involved
    "managers",           # line + secondary combined (digest-style kinds)
    "hr",                 # HR-designated profile
]


@dataclass(frozen=True)
class KindDef:
    kind: str
    module: str                    # "timesheets", "leaves", "tasks", ...
    label: str
    description: str = ""
    # Parties that receive this kind by default. Empty = call-site targets
    # pass through unfiltered (kind not yet party-annotated).
    default_parties: list[str] = field(default_factory=list)
    # Parties an admin may additionally enable (shown as toggles).
    optional_parties: list[str] = field(default_factory=list)
    in_app: bool = True
    email: bool = True
    # False = the Studio shows this kind read-only. Two reasons a kind is not
    # editable: its sender calls render_notification directly and never
    # consults the override table (an edit would save and silently do
    # nothing), or the copy is deliberately locked — the candidate rejection
    # and vendor share are the most tone-sensitive mail we send and shouldn't
    # be reworded without review (Satish, 2026-08-29).
    editable: bool = True
    # Who this email is written for. The renderer varies the footer, greeting
    # and unsubscribe treatment by audience, so the Studio preview must know it
    # — previewing a candidate email with the internal prefs footer shows the
    # admin something no recipient ever gets.
    audience: str = "internal"   # internal | vendor | candidate | system
    # Detail rows the real send includes, with sample values, so the preview
    # shows the email's actual shape instead of a genericised card.
    sample_details: Optional[list] = None
    # Shown in the Studio in place of the editor, so "why can't I edit this?"
    # is answered on the screen rather than in someone's memory.
    not_editable_reason: Optional[str] = None
    batch_minutes: int = 0         # >0: outbox coalesces same-kind mail per recipient
    # Template defaults (sandboxed Jinja over the placeholders below).
    subject_tmpl: Optional[str] = None
    heading_tmpl: Optional[str] = None
    lead_tmpl: Optional[str] = None
    note_label: str = "Note"
    cta_label: str = "Open in Acme"
    # Visual identity of the email: tone drives colors; badge is the chip at
    # the top; stat_key names a context value shown as the hero number.
    tone: str = "info"                 # info | success | warning | danger
    badge: Optional[str] = None        # short emoji/char for the badge chip
    stat_key: Optional[str] = None
    stat_label: str = ""
    # Placeholder name -> human description (shown in the template editor).
    placeholders: dict = field(default_factory=dict)
    # Realistic values used for editor previews and save-time validation.
    sample_context: dict = field(default_factory=dict)
    # Copy each email to the BD monitoring inbox. Sales + Requirements actions
    # only — leave, timesheet, task and onboarding mail is not BD's business.
    bd_copy: bool = False
    # Tunables surfaced in the settings matrix (kind-specific).
    escalate_after_hours: Optional[int] = None
    renudge_hours: Optional[int] = None


_TS_PLACEHOLDERS = {
    "employee_name": "The employee the timesheet belongs to",
    "week": "Human week label, e.g. \"week of Aug 17\"",
    "total_hours": "Total hours on the timesheet",
    "week_amount": "The week's amount with its unit — '4.5 days' or '31.5 hours'",
    "manager_note": "The manager's decision note, verbatim",
    "actor_name": "Who performed the action",
    "waiting_days": "Days a submission has been waiting",
    "pending_count": "How many items await the recipient",
    "missing_names": "Names of reports who haven't submitted",
    "day": "Human day label for the daily nudge, e.g. \"Tue, Aug 25\"",
}

_TS_SAMPLE = {
    "employee_name": "Saloni P.",
    "week": "week of Aug 17",
    "total_hours": "31.5",
    "week_amount": "4.5 days",
    "manager_note": "Friday hours are coded to INITRODE but you were on the NPR rollout.",
    "actor_name": "Maya Manager",
    "waiting_days": "3",
    "pending_count": "3",
    "missing_names": "Vipul M., Adesh R.",
    "day": "Tue, Aug 25",
}


def _ts(kind: str, **kw) -> KindDef:
    kw.setdefault("module", "timesheets")
    kw.setdefault("placeholders", _TS_PLACEHOLDERS)
    kw.setdefault("sample_context", _TS_SAMPLE)
    return KindDef(kind=kind, **kw)


_JD_PLACEHOLDERS = {
    "jd_code": "Requirement code, e.g. JD-2026-025",
    "jd_title": "Requirement title",
    "client": "Client company name",
    "actor_name": "Person who performed the action",
    "candidate_name": "Candidate involved (submission kinds)",
    "status": "New status (status-change kinds)",
    "count": "Number of items (nudges / digests)",
    "label": "Discussion post type: Question / Feedback / Update",
    "excerpt": "First ~280 characters of a discussion post",
    "vendor_name": "Vendor company that replied (vendor kinds)",
    "vendor_contact": "Who at the vendor replied (vendor kinds)",
    "profiles": "How many profiles the vendor sent (vendor kinds)",
    "agreement": "Which agreement — NDA or MSA (agreement kinds)",
    "contractor_name": "The person deployed (deployment kinds)",
    "days": "How many days — waiting, elapsed, or remaining (reminder kinds)",
}
_JD_SAMPLE = {
    "jd_code": "JD-2026-025", "jd_title": "SAP CPI Consultant",
    "client": "Globex Corp", "actor_name": "Alex Morgan",
    "candidate_name": "Rahul Verma", "status": "filled", "count": 3,
    "label": "Question", "excerpt": "Is the client open to a hybrid candidate from Pune?",
    "vendor_name": "BlueOcean Tech Partners", "vendor_contact": "Ravi Menon", "profiles": 2,
    "agreement": "NDA", "contractor_name": "Rahul Verma", "days": 7,
}


def _jd(kind: str, **kw) -> KindDef:
    kw.setdefault("module", "jds")
    kw.setdefault("bd_copy", True)
    kw.setdefault("placeholders", _JD_PLACEHOLDERS)
    kw.setdefault("sample_context", _JD_SAMPLE)
    return KindDef(kind=kind, **kw)


def _mod(module: str, placeholders: dict, sample: dict):
    """Factory for a module's KindDef helper (shared placeholders + sample)."""
    def make(kind: str, **kw) -> KindDef:
        kw.setdefault("module", module)
        kw.setdefault("placeholders", placeholders)
        kw.setdefault("sample_context", sample)
        return KindDef(kind=kind, **kw)
    return make


_leave = _mod("leaves", {
    "employee_name": "Who the leave is for",
    "leave_type": "Leave type name, e.g. Casual Leave",
    "days": "Duration, e.g. \"2 days\" or \"½ day\"",
    "dates": "Human date range, e.g. \"Sep 1 → Sep 3\"",
    "actor_name": "Who acted (approver / admin)",
    "note": "Decision or admin note, verbatim",
    "step": "Approval step label, e.g. \"second approver\"",
    "waiting_days": "Days since the request was made",
}, {
    "employee_name": "Saloni P.", "leave_type": "Casual Leave", "days": "2 days",
    "dates": "Sep 1 → Sep 2", "actor_name": "Maya Manager",
    "note": "Please hand over the NPR runbook before you go.", "step": "second approver", "waiting_days": "3",
})

_task = _mod("tasks", {
    "task_title": "Task title", "actor_name": "Who assigned / completed it",
    "due": "Human due date, e.g. \"Thu, Aug 27\" (may be empty)",
    "description": "Task description (may be empty)",
}, {
    "task_title": "Send SOW to Globex Corp", "actor_name": "Alex Morgan",
    "due": "Thu, Aug 27", "description": "Use the v3 template; CC finance.",
})

_lead = _mod("leads", {
    "lead_name": "Lead / contact name", "actor_name": "Who acted",
    "from_state": "Previous stage label", "to_state": "New stage label",
    "idle_days": "Days without movement (stall kinds)", "sla_days": "Stage SLA in days",
}, {
    "lead_name": "Priya Nair (Initrode Corp)", "actor_name": "Vipul M.",
    "from_state": "Contacted", "to_state": "In follow up", "idle_days": "9", "sla_days": "4",
})

_ob = _mod("onboarding", {
    "employee_name": "Person being onboarded / offboarded",
    "status": "New onboarding status label", "document": "Document name",
    "actor_name": "Who acted (HR / candidate)", "note": "Reviewer's note, verbatim",
}, {
    "employee_name": "Adesh R.", "status": "Documents submitted", "document": "PAN card",
    "actor_name": "Neha (HR)", "note": "The scan is blurry — please re-upload.",
})

_meet = _mod("meetings", {
    "meeting_title": "Meeting title", "when": "Human time range in IST",
    "organizer_name": "Organizer", "location": "Location / link (may be empty)",
}, {
    "meeting_title": "Globex Corp — weekly sync", "when": "Thu, Aug 27 · 10:00–10:30 IST",
    "organizer_name": "Alex Morgan", "location": "Google Meet",
})

_lms = _mod("lms", {
    "course_title": "Course title", "actor_name": "Who assigned it",
    "due": "Human due date (may be empty)",
}, {"course_title": "Security awareness 2026", "actor_name": "Neha (HR)", "due": "Fri, Sep 12"})

_wall = _mod("dept_wall", {
    "actor_name": "Who posted / commented", "excerpt": "First ~200 characters of the post or comment",
}, {"actor_name": "Vipul M.", "excerpt": "Great job on the Jade demo, team — client signed off on phase 2."})

_disc = _mod("discussions", {
    "label": "Post type: Question / Feedback / Update", "subject": "What the post is on",
    "actor_name": "Who posted", "excerpt": "First ~280 characters",
}, {"label": "Question", "subject": "JD-2026-025 · SAP CPI Consultant", "actor_name": "Alex Morgan",
    "excerpt": "Is the client open to a hybrid candidate from Pune?"})


REGISTRY: dict[str, KindDef] = {k.kind: k for k in [
    # ── Timesheets (fully curated) ─────────────────────────────────────────
    _ts("timesheet_pending",
        label="Timesheet to review",
        description="A report submitted their week — it's waiting on the approver (the secondary manager reviews with equal weight).",
        default_parties=["approver", "secondary_manager"],
        optional_parties=["hr"],
        batch_minutes=10,
        subject_tmpl="Timesheet to review — {{ week }}",
        heading_tmpl="{{ employee_name }} submitted their timesheet",
        lead_tmpl="{{ week_amount }} logged for the {{ week }}. It's waiting for your review.",
        cta_label="Review timesheet",
        tone="info", badge="📋", stat_key="total_hours", stat_label="hours submitted"),
    _ts("timesheet_feedback_request",
        label="Timesheet feedback requested",
        description="Reviewers (line + resource managers) are asked for private feedback on a submitted week.",
        default_parties=["line_manager", "resource_managers"],
        optional_parties=["secondary_manager"],
        batch_minutes=10,
        subject_tmpl="Feedback requested — {{ employee_name }}'s timesheet, {{ week }}",
        heading_tmpl="Your feedback is requested",
        lead_tmpl="{{ employee_name }} submitted {{ week_amount }} for the {{ week }}. Add your private feedback — it stays hidden from the employee.",
        cta_label="Add feedback",
        tone="info", badge="💬", stat_key="total_hours", stat_label="hours logged"),
    _ts("timesheet_approved",
        label="Timesheet approved",
        description="The employee's week was approved.",
        default_parties=["employee"],
        optional_parties=["hr"],
        subject_tmpl="Timesheet approved — {{ week }}",
        heading_tmpl="Your timesheet was approved",
        lead_tmpl="{{ actor_name }} approved your {{ total_hours }}-hour {{ week }}. Nothing more to do.",
        note_label="From your manager",
        cta_label="Open your timesheet",
        tone="success", badge="✓", stat_key="total_hours", stat_label="hours approved"),
    _ts("timesheet_returned",
        label="Timesheet returned",
        description="The employee's week was returned for changes, with the manager's reason.",
        default_parties=["employee"],
        optional_parties=["hr"],
        subject_tmpl="Timesheet returned — {{ week }}",
        heading_tmpl="Your timesheet needs changes",
        lead_tmpl="{{ actor_name }} returned your {{ week }}. Fix the entries below their note, then resubmit.",
        note_label="From your manager",
        cta_label="Fix and resubmit",
        tone="warning", badge="↩"),
    _ts("timesheet_rejected",
        label="Timesheet rejected",
        description="The employee's week was rejected.",
        default_parties=["employee"],
        optional_parties=["hr"],
        subject_tmpl="Timesheet rejected — {{ week }}",
        heading_tmpl="Your timesheet was rejected",
        lead_tmpl="{{ actor_name }} rejected your {{ week }}. Ask your manager to reopen it if it needs another pass.",
        note_label="From your manager",
        cta_label="Open your timesheet",
        tone="danger", badge="✕"),
    _ts("timesheet_submit_reminder",
        label="Timesheet submission reminder",
        description="Weekly automatic nudge (plus the manager's manual one) for an unsubmitted week.",
        default_parties=["employee"],
        subject_tmpl="Reminder: submit your timesheet — {{ week }}",
        heading_tmpl="Your timesheet is waiting",
        lead_tmpl="The {{ week }} hasn't been submitted yet. It takes a minute — your projects are pre-filled.",
        cta_label="Fill your timesheet",
        tone="warning", badge="⏰"),
    _ts("timesheet_unlocked",
        label="Week unlocked",
        description="A manager unlocked an auto-locked past week so the employee can update it.",
        default_parties=["employee"],
        subject_tmpl="Week unlocked — {{ week }}",
        heading_tmpl="You can edit this week again",
        lead_tmpl="{{ actor_name }} unlocked your {{ week }}. Update it soon — old weeks lock again automatically.",
        note_label="Manager's reason",
        cta_label="Open the week",
        tone="info", badge="🔓"),
    _ts("timesheet_review_overdue",
        label="Timesheet review overdue",
        description="A submission has waited more than the escalation threshold; the approver is re-nudged daily.",
        default_parties=["approver", "line_manager", "secondary_manager"],
        escalate_after_hours=48, renudge_hours=24,
        subject_tmpl="Still waiting — {{ employee_name }}'s timesheet, {{ week }}",
        heading_tmpl="A timesheet is waiting on you",
        lead_tmpl="{{ employee_name }}'s {{ week }} ({{ total_hours }}h) was submitted {{ waiting_days }} day(s) ago and hasn't been decided.",
        cta_label="Review timesheet",
        tone="warning", badge="🔔", stat_key="waiting_days", stat_label="days waiting"),
    _ts("timesheet_manager_digest",
        label="Monday team timesheet digest",
        description="One Monday-morning email per manager: pending reviews + reports who never submitted.",
        default_parties=["managers"],
        subject_tmpl="Your team's timesheets — {{ week }}",
        heading_tmpl="Monday timesheet roundup",
        lead_tmpl="{{ pending_count }} waiting for your review · not submitted: {{ missing_names }}.",
        cta_label="Open the review queue",
        tone="info", badge="📬", stat_key="pending_count", stat_label="waiting for review"),
    # In-app only, deliberately: confirming a reply by EMAIL would mean a
    # second message every evening for everyone who answers, which undoes the
    # convenience the reply was for. In-app it names the project the note was
    # filed against, so a wrong guess for a multi-project person is visible.
    _ts("timesheet_note_by_email",
        label="Update saved from your email reply",
        description="Your emailed reply to the evening nudge was saved as that day's update.",
        default_parties=["employee"],
        email=False,
        subject_tmpl="Update saved — {{ day }}",
        heading_tmpl="Saved from your reply",
        lead_tmpl="Your emailed update was saved against {{ project }} for {{ day }}.",
        cta_label="Open timesheet", tone="success", badge="✉️"),
    _ts("timesheet_daily_nudge",
        label="Daily update reminder",
        description="Evening nudge (6:30 PM IST, weekdays) when today's work update is still empty.",
        default_parties=["employee"],
        subject_tmpl="What did you work on today? — {{ day }}",
        heading_tmpl="Today's update is empty",
        lead_tmpl="A couple of lines about {{ day }} keeps your week ready to submit — hours are optional, the note is what counts.",
        cta_label="Write today's update",
        tone="warning", badge="✍️"),

    # ── Other modules (registered; behaviour unchanged until curated) ──────
    _leave("leave_pending",
        label="Leave approval pending",
        description="A leave request is waiting on you — new, moved to your step, or a daily reminder.",
        subject_tmpl="Leave to approve — {{ employee_name }}, {{ dates }}",
        heading_tmpl="{{ employee_name }} asked for {{ days }} off",
        lead_tmpl="{{ leave_type }} · {{ dates }}. It's waiting for your decision.",
        cta_label="Review request", tone="info", badge="🗓️", stat_key="days", stat_label="requested"),
    _leave("leave_approved",
        label="Leave approved",
        description="The applicant's leave was approved (by a manager, an admin, or policy).",
        subject_tmpl="Leave approved — {{ dates }}",
        heading_tmpl="Your leave is approved",
        lead_tmpl="{{ leave_type }} · {{ days }} · {{ dates }}. Approved by {{ actor_name }}.",
        note_label="From your approver", cta_label="Open my leave", tone="success", badge="✓"),
    _leave("leave_rejected",
        label="Leave rejected",
        description="The applicant's leave was rejected.",
        subject_tmpl="Leave rejected — {{ dates }}",
        heading_tmpl="Your leave was not approved",
        lead_tmpl="{{ leave_type }} · {{ days }} · {{ dates }}. {{ actor_name }} rejected it — their note is below.",
        note_label="From your approver", cta_label="Open my leave", tone="danger", badge="✕"),
    _leave("leave_edited",
        label="Leave request edited",
        description="The applicant changed a request that is waiting on you.",
        subject_tmpl="Leave request changed — {{ employee_name }}",
        heading_tmpl="{{ employee_name }} changed their request",
        lead_tmpl="Now {{ leave_type }} · {{ days }} · {{ dates }}. Have another look before deciding.",
        cta_label="Review request", tone="warning", badge="✏️"),
    _leave("leave_clarification",
        label="Clarification requested on your leave",
        description="Your approver asked a question before deciding — reply from My Leave.",
        subject_tmpl="A question about your leave — {{ dates }}",
        heading_tmpl="{{ actor_name }} asked about your leave request",
        lead_tmpl="{{ leave_type }} · {{ dates }}. {{ note }}",
        cta_label="Reply on My Leave", tone="warning", badge="❓"),
    _leave("leave_reply",
        label="Applicant replied on a leave request",
        description="The applicant answered on a request you're deciding.",
        email=False,
        heading_tmpl="{{ employee_name }} replied",
        lead_tmpl="On their {{ leave_type }} request for {{ dates }}.",
        cta_label="Open request", tone="info", badge="💬"),
    _leave("leave_note",
        label="Admin note on my leave",
        description="An admin added a note to your leave request.",
        email=False,
        heading_tmpl="A note was added to your leave",
        lead_tmpl="{{ actor_name }} added a note on your {{ leave_type }} for {{ dates }}.",
        cta_label="Open my leave", tone="info", badge="📝"),
    _leave("leave_revoked",
        label="Approved leave revoked",
        description="An admin reversed an already-approved leave; the balance was refunded.",
        subject_tmpl="Leave revoked — {{ dates }}",
        heading_tmpl="Your approved leave was revoked",
        lead_tmpl="{{ actor_name }} reversed your {{ leave_type }} for {{ dates }}. Your balance has been refunded — talk to them if this is unexpected.",
        note_label="Reason", cta_label="Open my leave", tone="danger", badge="⚠️"),
    _lead("lead_assigned",
        bd_copy=True,
        label="Lead assigned to me",
        description="You became the owner of a lead.",
        subject_tmpl="Lead assigned: {{ lead_name }}",
        heading_tmpl="{{ lead_name }} is yours",
        lead_tmpl="{{ actor_name }} made you the owner. First touch sets the tone — reach out today.",
        cta_label="Open lead", tone="info", badge="🎯"),
    _lead("lead_status_changed",
        bd_copy=True,
        label="Lead moved stage",
        description="A lead you own moved to a new stage.",
        subject_tmpl="{{ lead_name }} → {{ to_state }}",
        heading_tmpl="{{ lead_name }}: {{ to_state }}",
        lead_tmpl="{{ actor_name }} moved it from {{ from_state }} to {{ to_state }}.",
        cta_label="Open lead", tone="info", badge="🔄"),
    _lead("lead_resurfaced",
        label="Parked lead back in queue",
        description="A parked lead's wait period elapsed; it's back with its owner.",
        email=False,
        heading_tmpl="{{ lead_name }} is back",
        lead_tmpl="Its park period is over — time to re-engage.",
        cta_label="Open lead", tone="warning", badge="⏰"),
    _lead("sequence_linkedin_nudge",
        label="LinkedIn touch nudge",
        description="After the Day-4 follow-up, a prompt for a warm LinkedIn touch.",
        email=False,
        heading_tmpl="Warm LinkedIn touch: {{ lead_name }}",
        lead_tmpl="Day-4 follow-up is done — a LinkedIn touch before Day-8 keeps the thread warm.",
        cta_label="Open lead", tone="info", badge="🔗"),
    _lead("deal_stalled",
        label="Deal stalled",
        description="A deal you own has sat in one stage past its SLA.",
        email=False,
        heading_tmpl="{{ lead_name }} has stalled",
        lead_tmpl="No movement for {{ idle_days }} days in {{ to_state }} (SLA {{ sla_days }}).",
        cta_label="Open deal", tone="warning", badge="⏳", stat_key="idle_days", stat_label="days idle"),
    _lead("deal_stall_escalation",
        label="Deal stall escalation",
        description="A deal exceeded twice its stage SLA — BD heads are told.",
        subject_tmpl="Escalation: {{ lead_name }} stalled {{ idle_days }} days",
        heading_tmpl="{{ lead_name }} needs attention",
        lead_tmpl="{{ idle_days }} days in {{ to_state }} — more than twice the {{ sla_days }}-day SLA.",
        cta_label="Open deal", tone="danger", badge="🚨", stat_key="idle_days", stat_label="days idle"),
    _lead("opportunity_created",
        bd_copy=True,
        label="Deal created from my lead",
        description="A lead you own was converted into a deal.",
        subject_tmpl="Deal created: {{ lead_name }}",
        heading_tmpl="{{ lead_name }} is now a deal",
        lead_tmpl="{{ actor_name }} converted the lead. Keep the momentum — set the next step.",
        cta_label="Open deal", tone="success", badge="🤝"),
    _lead("opportunity_state_changed",
        bd_copy=True,
        label="Deal moved stage",
        description="A deal you own moved to a new stage.",
        subject_tmpl="{{ lead_name }} → {{ to_state }}",
        heading_tmpl="Deal: {{ to_state }}",
        lead_tmpl="{{ actor_name }} moved {{ lead_name }} from {{ from_state }} to {{ to_state }}.",
        cta_label="Open deal", tone="info", badge="🔄"),
    KindDef("lead_stale_nudge", "leads", "Stale-lead nudge",
        subject_tmpl="{{ count }} lead{{ 's' if count != 1 else '' }} need{{ 's' if count == 1 else '' }} a follow-up",
        heading_tmpl="{{ count }} lead{{ 's' if count != 1 else '' }} need{{ 's' if count == 1 else '' }} a follow-up",
        lead_tmpl="These leads haven't moved in {{ stale_days }}+ days. Time for a nudge?",
        placeholders={'count': 'How many stale leads', 'stale_days': 'Days without movement'},
        sample_context={'count': 3, 'stale_days': 7},
        sample_details=[('Rahul Verma', 'contacted · 9d cold'), ('Nina Shah', 'new · 12d cold')]),
    KindDef("lead_daily_report", "leads", "Daily lead summary",
        editable=False,
        not_editable_reason="A generated report — its layout is built from the data, not a template."),
    # ── Requirements / JDs (curated) ────────────────────────────────────────
    _jd("jd_assigned",
        label="Requirement assigned to me",
        description="A requirement was assigned to you as the recruiter. BD is not copied — it already hears about the requirement itself.",
        default_parties=["recruiter"], optional_parties=["account_manager"],
        bd_copy=False,
        subject_tmpl="Assigned to you: {{ jd_code }} — {{ jd_title }}",
        heading_tmpl="{{ jd_title }}",
        lead_tmpl="{{ actor_name }} assigned this requirement to you. Client: {{ client }}.",
        cta_label="Start sourcing", tone="info", badge="📋"),
    _jd("jd_co_recruiter_added",
        label="Added as co-recruiter",
        description="You were added as an additional recruiter on a requirement.",
        default_parties=["co_recruiters"], bd_copy=False,
        subject_tmpl="You're on {{ jd_code }} — {{ jd_title }}",
        heading_tmpl="{{ jd_title }}",
        lead_tmpl="{{ actor_name }} added you as a recruiter on this requirement. Client: {{ client }}.",
        cta_label="Open requirement", tone="info", badge="🤝"),
    _jd("jd_public_application",
        label="Applicant from the careers page",
        description="Someone applied online on a requirement you work or own. Their resume is already on the requirement.",
        default_parties=["recruiter", "co_recruiters"], optional_parties=["account_manager"],
        batch_minutes=10,
        subject_tmpl="New applicant on {{ jd_code }}: {{ candidate_name }}",
        heading_tmpl="{{ candidate_name }} applied — {{ jd_title }}",
        lead_tmpl="{{ candidate_name }} applied through the careers page for {{ jd_code }}{% if client and client != '—' %} ({{ client }}){% endif %}. Their resume and answers are on the requirement.",
        cta_label="Review applicant", tone="success", badge="🌐"),
    _jd("jd_submission",
        label="Profile sent on a requirement",
        description="A profile was put forward on a requirement you work or own.",
        default_parties=["recruiter", "account_manager"], optional_parties=["co_recruiters"],
        batch_minutes=10,
        subject_tmpl="New profile on {{ jd_code }}: {{ candidate_name }}",
        heading_tmpl="{{ candidate_name }} → {{ jd_title }}",
        lead_tmpl="{{ actor_name }} sent {{ candidate_name }} on {{ jd_code }}{% if client %} — for {{ client }}{% endif %}.",
        cta_label="Review profile", tone="success", badge="👤"),
    # Replaced "Submission moved stage" (2026-08-27): the two-state UI hides
    # the intermediate stages AUT-19 moves profiles through, so those emails
    # described transitions nobody could see. Only a client selection — the
    # moment that fills a position — is worth interrupting anyone for.
    _jd("jd_profile_selected",
        label="Client selected a profile",
        description="The client picked a candidate on a requirement you work or own. This fills a position.",
        default_parties=["recruiter", "account_manager"], optional_parties=["co_recruiters"],
        subject_tmpl="🎉 {{ candidate_name }} selected on {{ jd_code }} — {{ jd_title }}",
        heading_tmpl="{{ candidate_name }} — client selected",
        lead_tmpl="{{ actor_name }} marked {{ candidate_name }} as client-selected on {{ jd_code }} ({{ client }}). {{ filled }} of {{ positions }} position(s) now filled.",
        cta_label="Open requirement", tone="success", badge="🎉"),
    # Vendor reply kinds (2026-08-28). Satish's call, refined: a vendor reply
    # belongs to the CONVERSATION someone started, not to the requirement — so
    # it goes to whoever floated that share plus their line manager, NOT the
    # whole team. Team-wide notification is for requirement-level events
    # (status changes, the morning check, the weekly digest); a co-recruiter
    # does not need every other recruiter's vendor correspondence.
    # "recruiter" here is the FLOATER of this share, not jd.assigned_to.
    _jd("jd_vendor_replied",
        label="Vendor replied with profiles",
        description="A vendor sent profiles back on a float you sent, or one your report sent.",
        default_parties=["recruiter", "line_manager"],
        optional_parties=["account_manager", "co_recruiters"],
        batch_minutes=10,
        subject_tmpl="{{ vendor_name }} sent {{ profiles }} profile(s) on {{ jd_code }}",
        heading_tmpl="{{ vendor_name }} → {{ jd_title }}",
        lead_tmpl="{{ vendor_contact }} at {{ vendor_name }} replied on {{ jd_code }} ({{ client }}) with {{ profiles }} profile(s).",
        cta_label="Review profiles", tone="success", badge="📥"),
    _jd("vendor_engagement_started",
        label="Vendor engagement to start",
        description="A vendor's candidate was selected, so the vendor side now needs commercials and paperwork.",
        default_parties=["recruiter", "account_manager", "co_recruiters"],
        subject_tmpl="{{ candidate_name }} selected — start with {{ vendor_name }}",
        heading_tmpl="Engagement to start",
        lead_tmpl="{{ candidate_name }} was selected on {{ jd_code }}. Agree terms with {{ vendor_name }} and get the SOW signed.",
        cta_label="Open requirement", tone="success", badge="🤝"),
    _jd("vendor_agreement_received",
        label="Vendor sent an agreement — needs checking",
        description=(
            "A vendor replied with a document for their NDA or MSA. It is filed but does "
            "NOT count as signed until someone opens it and confirms it is the right, "
            "signed paper."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }} sent their {{ agreement }} — please check it",
        heading_tmpl="{{ agreement }} received — needs review",
        lead_tmpl=(
            "{{ vendor_name }} replied with a document for their {{ agreement }}. Open it "
            "and confirm it is the signed {{ agreement }} before it counts."
        ),
        # A to-do, not a completion — and the one most likely to be forgotten,
        # which is why BD gets a copy.
        cta_label="Review agreement", tone="warning", badge="🔍"),
    _jd("vendor_agreement_review_due",
        label="An agreement is still waiting to be checked",
        description=(
            "A vendor returned their NDA or MSA and nobody has confirmed it yet. Until "
            "someone does, the vendor counts as unpapered — they think they are done."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }}'s {{ agreement }} still needs checking",
        heading_tmpl="{{ agreement }} waiting {{ days }} days",
        lead_tmpl=(
            "{{ vendor_name }} sent their {{ agreement }} {{ days }} days ago and it "
            "has not been confirmed. Open it and approve or reject it."
        ),
        cta_label="Open vendors", tone="warning", badge="⏳"),
    _jd("vendor_agreement_unreturned",
        label="A vendor hasn't returned an agreement",
        description=(
            "An NDA or MSA was emailed and nothing has come back. The reply link lasts "
            "21 days; after that a reply is discarded, so the last nudge says to resend."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }} hasn't returned their {{ agreement }}",
        heading_tmpl="{{ agreement }} out for {{ days }} days",
        lead_tmpl=(
            "{{ vendor_name }} was sent their {{ agreement }} {{ days }} days ago and "
            "has not replied."
        ),
        cta_label="Open vendors", tone="warning", badge="📭"),
    _jd("vendor_agreement_rejected_stale",
        label="A rejected agreement was never re-sent",
        description=(
            "Someone rejected what a vendor sent but never asked them to try again, so "
            "the vendor is waiting on us and the record looks like nothing happened."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }}'s {{ agreement }} was rejected and never re-sent",
        heading_tmpl="{{ agreement }} rejected, no follow-up",
        lead_tmpl=(
            "What {{ vendor_name }} sent for their {{ agreement }} was rejected and "
            "nothing has gone back out. They are waiting on us."
        ),
        cta_label="Open vendors", tone="warning", badge="↩️"),
    _jd("deployment_checkin_due",
        label="Deployments waiting on a check-in",
        description=(
            "An active deployment has had no RM check-in for 30 days. One email per "
            "RM owner listing everything of theirs that is due — monthly rhythm, "
            "silence when nothing is."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ count }} deployment{{ plural }} waiting on your check-in",
        heading_tmpl="Check-ins due",
        lead_tmpl=(
            "{{ count }} of your running deployment{{ plural }} has had no check-in "
            "for 30 days. A colour and one line is enough — the note is the record."
        ),
        cta_label="Open deployments", tone="info", badge="🩺"),
    _jd("deployment_flagged",
        label="A deployment was flagged as a problem",
        description=(
            "An RM check-in marked a running deployment red. The RM owner, whoever "
            "opened the deployment, and admins hear immediately — this is the "
            "successor of the retired critical-feedback alert."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="Problem flagged: {{ contractor_name }} at {{ vendor_name }}",
        heading_tmpl="Deployment flagged",
        lead_tmpl=(
            "A check-in on {{ contractor_name }} at {{ vendor_name }} was marked as a "
            "problem. The note is below — act on it, then log the follow-up as the "
            "next check-in."
        ),
        cta_label="Open deployments", tone="critical", badge="🚨"),
    _jd("deployment_started",
        label="A deployment has opened",
        description=(
            "A placed profile — vendor-sourced or our own resource — opened a "
            "deployment record. The recruiter's job is done; the RM team now owns "
            "SOW, billing dates, and the engagement. Also fires when a placement "
            "could not open its deployment because the requirement has no client."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ contractor_name }} deployed to {{ vendor_name }} — add SOW and billing dates",
        heading_tmpl="Deployment opened",
        lead_tmpl=(
            "{{ contractor_name }} is placed at {{ vendor_name }} and the deployment "
            "record is open. Nothing is billable until the SOW is signed and the "
            "billing dates are set."
        ),
        cta_label="Open deployments", tone="info", badge="🚀"),
    _jd("deployment_ending",
        label="A deployment is ending",
        description=(
            "A contractor's billing period is running out. That date is also the SOW's "
            "expiry, and extending means issuing a new SOW rather than editing one."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ contractor_name }} at {{ vendor_name }} ends in {{ days }} days",
        heading_tmpl="Deployment ending in {{ days }} days",
        lead_tmpl=(
            "{{ contractor_name }} at {{ vendor_name }} finishes in {{ days }} days. "
            "Extending means a new SOW, so start it now if it is going ahead."
        ),
        cta_label="Open deployments", tone="warning", badge="📅"),
    _jd("deployment_sow_missing",
        label="Someone is working without a signed SOW",
        description=(
            "An active deployment has no signed Statement of Work. The paperwork gate "
            "covers generating one, not somebody starting work."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ contractor_name }} is working without a signed SOW",
        heading_tmpl="No signed SOW",
        lead_tmpl=(
            "{{ contractor_name }} at {{ vendor_name }} is active and there is no "
            "signed SOW on the deployment."
        ),
        cta_label="Open deployments", tone="warning", badge="📄"),
    _jd("vendor_agreement_problem",
        label="A vendor's agreement reply needs a person",
        description=(
            "A vendor replied about their NDA or MSA but it could not be filed — no "
            "readable document attached, or it failed to store. They think it is done, "
            "so somebody has to pick it up."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }}'s {{ agreement }} reply needs looking at",
        heading_tmpl="{{ agreement }} reply could not be filed",
        lead_tmpl=(
            "{{ vendor_name }} replied about their {{ agreement }} but nothing was "
            "filed against their record. They are waiting on us."
        ),
        cta_label="Open vendors", tone="warning", badge="⚠️"),
    _jd("vendor_agreement_approved",
        label="Agreement confirmed",
        description="Someone checked what a vendor sent and confirmed it is the signed agreement.",
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }}'s {{ agreement }} is confirmed signed",
        heading_tmpl="{{ agreement }} confirmed",
        lead_tmpl=(
            "{{ actor_name }} checked {{ vendor_name }}'s {{ agreement }} and confirmed it. "
            "They are cleared on that paperwork."
        ),
        cta_label="Open vendors", tone="success", badge="✍️"),
    _jd("vendor_agreement_rejected",
        label="Agreement not accepted",
        description="What a vendor sent was not the signed agreement, so they still need to send it.",
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }}'s {{ agreement }} was not accepted",
        heading_tmpl="{{ agreement }} rejected",
        lead_tmpl=(
            "{{ actor_name }} checked what {{ vendor_name }} sent for their {{ agreement }} "
            "and it was not the signed document. They still need to send it."
        ),
        cta_label="Open vendors", tone="warning", badge="↩️"),
    _jd("vendor_agreement_signed",
        label="Vendor returned a signed agreement (retired)",
        description=(
            "Superseded on 2026-08-29 by 'received' and 'confirmed' — an arriving document "
            "is no longer assumed to be signed. Kept so past notifications keep their label."
        ),
        default_parties=["recruiter", "line_manager"],
        subject_tmpl="{{ vendor_name }} returned their signed {{ agreement }}",
        heading_tmpl="Signed {{ agreement }} received",
        lead_tmpl="{{ vendor_name }} sent back their signed {{ agreement }}. It is on their record.",
        cta_label="Open vendors", tone="success", badge="✍️",
        # Nothing sends this any more. Deleting the entry would orphan the
        # notification rows and preference overrides that already reference it.
        editable=False,
        not_editable_reason="No longer sent — kept so earlier notifications keep their wording."),
    _jd("jd_vendor_message",
        label="Vendor asked a question",
        description="A vendor replied to a float you sent without attaching profiles — usually a question about the role or the rate.",
        default_parties=["recruiter", "line_manager"],
        optional_parties=["account_manager", "co_recruiters"],
        batch_minutes=10,
        subject_tmpl="{{ vendor_name }} replied on {{ jd_code }} — {{ jd_title }}",
        heading_tmpl="{{ vendor_name }} replied",
        lead_tmpl="{{ vendor_contact }} at {{ vendor_name }} sent a message on {{ jd_code }} ({{ client }}).",
        cta_label="Open requirement", tone="info", badge="💬"),
    _jd("jd_status_changed",
        label="Requirement status changed",
        description="The requirement was filled, put on hold, cancelled, or reopened.",
        default_parties=["recruiter", "account_manager", "co_recruiters"],
        subject_tmpl="{{ jd_code }} is now {{ status }} — {{ jd_title }}",
        heading_tmpl="{{ jd_title }}: {{ status }}",
        lead_tmpl="{{ actor_name }} moved this requirement to {{ status }}. Client: {{ client }}.",
        cta_label="Open requirement", tone="info", badge="🔄"),
    _jd("jd_comment",
        bd_copy=False,
        label="Requirement discussion",
        description="A question, feedback, or note on a requirement you follow.",
        batch_minutes=10, tone="info", badge="💬", cta_label="Open discussion",
        subject_tmpl="{{ label }} on {{ jd_code }} — {{ jd_title }}",
        heading_tmpl="{{ label }} from {{ actor_name }}"),
    _jd("jd_unassigned_nudge",
        bd_copy=False,  # recruiter-facing helper, not a BD event
        label="Unassigned requirement nudge",
        description="A requirement you created has had no recruiter for 24h+.",
        default_parties=["creator"],
        subject_tmpl="{{ count }} requirement(s) still need a recruiter",
        heading_tmpl="Assign a recruiter",
        lead_tmpl="{{ count }} of your requirements have no recruiter yet — nobody is sourcing them.",
        cta_label="Assign now", tone="warning", badge="👋"),
    _jd("jd_candidate_matches",
        bd_copy=False,  # recruiter-facing helper, not a BD event
        label="Talent-pool matches",
        description="Existing candidates whose tech stack matches a new requirement.",
        default_parties=["recruiter"], optional_parties=["creator"],
        subject_tmpl="{{ count }} talent-pool match(es) for {{ jd_code }}",
        heading_tmpl="Possible candidates for {{ jd_title }}",
        lead_tmpl="These existing candidates overlap the required skills — worth a look before sourcing fresh.",
        cta_label="Open requirement", tone="success", badge="✨"),
    _jd("jd_new_requirement",
        label="New requirement fed",
        description="A business account manager added a new requirement — the team hears before standup.",
        default_parties=["recruiters"],
        batch_minutes=30,
        subject_tmpl="New requirement: {{ jd_code }} — {{ jd_title }}",
        heading_tmpl="{{ jd_title }}",
        lead_tmpl="{{ actor_name }} added a new requirement for {{ client }}.",
        cta_label="See requirements", tone="info", badge="🆕"),
    _jd("jd_stale_nudge",
        bd_copy=False,
        label="Stale requirements nudge",
        description="Morning summary of your open requirements with no activity for 7+ days.",
        default_parties=["recruiter"],
        subject_tmpl="{{ count }} requirement(s) need a pulse",
        heading_tmpl="Requirements need a pulse",
        lead_tmpl="{{ count }} of your open requirements have had no activity for a week — a submission, a note, or ✓ active keeps them honest.",
        cta_label="Review requirements", tone="warning", badge="⏳"),
    _jd("jd_weekly_digest",
        bd_copy=False,
        label="Monday requirements digest",
        description="Standup snapshot: open, stale, unassigned, and last week's submissions.",
        default_parties=["recruiter", "account_manager"],
        subject_tmpl="Requirements standup: {{ count }} open",
        heading_tmpl="This week's requirements",
        lead_tmpl="Your Monday snapshot before standup.",
        cta_label="Open requirements", tone="info", badge="📊"),

    # ── Resume Analyser (curated) ───────────────────────────────────────────
    KindDef("resume_run_failed", "resume_analyzer", "My resume run failed",
        description="An analyser run you started failed after you left the page. In-app only by design — it's a 'come back and retry' tap.",
        default_parties=["actor"],
        tone="danger", badge="⚠️",
        placeholders={"candidate_name": "Candidate the run was for", "error": "Failure reason"},
        sample_context={"candidate_name": "Rahul Verma", "error": "Model timeout"}),
    KindDef("resume_weekly_usage", "resume_analyzer", "Analyser weekly usage",
        description="Monday summary for admins: runs, success rate, failures, token spend, top users.",
        default_parties=["admins"],
        subject_tmpl="Resume Analyser week: {{ count }} runs, {{ failures }} failed",
        heading_tmpl="Analyser usage — last 7 days",
        lead_tmpl="{{ count }} runs · {{ failures }} failed · {{ tokens }} tokens.",
        cta_label="Open usage", tone="info", badge="🤖",
        placeholders={"count": "Runs in the last 7 days", "failures": "Failed runs",
                      "tokens": "Total tokens", "attached": "Runs attached to a requirement"},
        sample_context={"count": 34, "failures": 2, "tokens": 512000, "attached": 19}),
    _task("task_assigned",
        label="Task assigned to me",
        description="Someone gave you a task.",
        subject_tmpl="Task for you: {{ task_title }}",
        heading_tmpl="{{ task_title }}",
        lead_tmpl="{{ actor_name }} assigned this to you{% if due %} — due {{ due }}{% endif %}.",
        note_label="Details", cta_label="Open task", tone="info", badge="☑️"),
    _task("task_unassigned",
        label="Task moved off me",
        description="A task you had was reassigned to someone else.",
        subject_tmpl="No longer yours: {{ task_title }}",
        heading_tmpl="{{ task_title }}",
        lead_tmpl="{{ actor_name }} reassigned this task. Nothing more for you to do on it.",
        cta_label="Open task", tone="info", badge="↪"),
    _task("task_completed",
        label="My delegated task was completed",
        description="A task you created was marked done. In-app only — the delegated-tasks daily summary carries completions by email.",
        email=False,
        subject_tmpl="Done: {{ task_title }}",
        heading_tmpl="{{ task_title }} is done",
        lead_tmpl="{{ actor_name }} completed it.",
        cta_label="Open task", tone="success", badge="✓"),
    _task("task_due_reminder",
        label="Task due reminder",
        description="A task is due within the hour.",
        email=False,
        heading_tmpl="Due soon: {{ task_title }}",
        lead_tmpl="Due {{ due }}.",
        cta_label="Open task", tone="warning", badge="⏰"),
    KindDef("lead_shared", "leads", "Lead shared with me",
        description="A colleague shared one of their leads so you can work it together. It appears on your sheet under Shared with me.",
        default_parties=["recipient"],
        subject_tmpl="{{ actor_name }} shared {{ lead }} with you",
        heading_tmpl="{{ lead }}{% if company %} — {{ company }}{% endif %}",
        lead_tmpl="{{ actor_name }} shared this lead with you. It's on your sheet now — every touch you log lands in the same trail.",
        cta_label="Open the sheet", tone="info", badge="🤝",
        placeholders={'actor_name': 'Who shared it', 'lead': 'Lead name', 'company': 'Company', 'note': 'The note they added'},
        sample_context={'actor_name': 'Priyam Jain', 'lead': 'Ayan Saha', 'company': 'Exavalu', 'note': 'Can you take the LinkedIn side? I have the email thread.'}),
    KindDef("lead_followup_due", "leads", "Lead follow-ups due",
        description="Your leads whose follow-up date has arrived (or passed) — one email, mornings only when non-empty.",
        in_app=False,
        subject_tmpl="{{ due }} lead follow-up{{ 's' if due != 1 else '' }} due{% if overdue %} · {{ overdue }} overdue{% endif %}",
        heading_tmpl="{{ due }} lead follow-up{{ 's' if due != 1 else '' }} waiting",
        lead_tmpl="These leads are waiting on you today{% if overdue %} — {{ overdue }} of them past the date you set{% endif %}.",
        placeholders={'due': 'How many are due (incl. overdue)', 'overdue': 'How many are past their date'},
        sample_context={'due': 3, 'overdue': 1},
        sample_details=[('Rachel Adams — Bluepeak Health', 'was due Aug 27 · "reconnect after the board week"'),
                        ('Meera Iyer — Novasoft', 'due today · "deck sent, wants intro call"')]),
    KindDef("lead_weekly_digest", "leads", "Lead outreach weekly digest",
        description="Monday summary of the team's outreach — the Summary tab, computed.",
        in_app=False,
        subject_tmpl="Lead outreach — {{ total }} leads worked, {{ connects }} connect{{ 's' if connects != 1 else '' }} last week",
        heading_tmpl="Lead outreach last week",
        lead_tmpl="{{ added }} new lead{{ 's' if added != 1 else '' }} added, {{ connects }} connect{{ 's' if connects != 1 else '' }} across the team.",
        placeholders={'total': 'Leads on the sheet', 'added': 'Added last week', 'connects': 'Channel connects last week'},
        sample_context={'total': 160, 'added': 24, 'connects': 11},
        sample_details=[('Priyam', '9 added · 6 connects · 4 due this week'),
                        ('Meynesh', '11 added · 3 connects · 2 due this week')]),
    KindDef("task_pending_nudge", "tasks", "Open-tasks nudge",
        subject_tmpl="{% if overdue %}{{ overdue }} overdue · {{ count }} open task{{ 's' if count != 1 else '' }}{% else %}{{ count }} open task{{ 's' if count != 1 else '' }} on your plate{% endif %}",
        heading_tmpl="{% if overdue %}{{ overdue }} overdue · {{ count }} open task{{ 's' if count != 1 else '' }}{% else %}{{ count }} open task{{ 's' if count != 1 else '' }} on your plate{% endif %}",
        lead_tmpl="You have {{ count }} open task{{ 's' if count != 1 else '' }}{% if overdue %}, {{ overdue }} of them overdue{% endif %}.",
        placeholders={'count': 'How many open tasks', 'overdue': 'How many are overdue'},
        sample_context={'count': 5, 'overdue': 2},
        sample_details=[('Update the JD tracker', 'due today · high'), ('Call Initrode about the SOW', 'overdue 2d · medium')]),
    KindDef("task_daily_report", "tasks", "Delegated-tasks daily summary",
        editable=False,
        not_editable_reason="A generated report — its layout is built from the data, not a template."),
    _meet("meeting_invited",
        label="Meeting invite",
        description="You were added to a meeting.",
        subject_tmpl="{{ meeting_title }} — {{ when }}",
        heading_tmpl="{{ meeting_title }}",
        lead_tmpl="{{ when }}{% if location %} · {{ location }}{% endif %}. Organised by {{ organizer_name }}.",
        cta_label="Open meeting", tone="info", badge="📅"),
    _meet("meeting_prep",
        label="Meeting tomorrow",
        description="Day-before reminder for a scheduled meeting.",
        subject_tmpl="Tomorrow: {{ meeting_title }}",
        heading_tmpl="{{ meeting_title }} is tomorrow",
        lead_tmpl="{{ when }}. A few minutes on notes and agenda now saves the first ten of the meeting.",
        cta_label="Open meeting", tone="info", badge="📅"),
    _meet("meeting_summary_nudge",
        label="Log the meeting summary",
        description="Two hours after a meeting ends, the organizer is nudged to capture the summary.",
        email=False,
        heading_tmpl="Log summary: {{ meeting_title }}",
        lead_tmpl="It ended a couple of hours ago — capture the summary and next steps while they're fresh.",
        cta_label="Add summary", tone="warning", badge="✍️"),
    _lms("lms_assigned",
        label="Course assigned to me",
        description="A course was assigned to you.",
        subject_tmpl="Course assigned: {{ course_title }}",
        heading_tmpl="{{ course_title }}",
        lead_tmpl="{{ actor_name }} assigned this course to you{% if due %} — due {{ due }}{% endif %}.",
        cta_label="Start course", tone="info", badge="📚"),
    _ob("onboarding_status_changed",
        label="Onboarding status changed",
        description="Your onboarding moved to a new stage.",
        email=False,
        heading_tmpl="Onboarding: {{ status }}",
        lead_tmpl="{{ actor_name }} moved your onboarding to {{ status }}.",
        note_label="From HR", cta_label="Open onboarding", tone="info", badge="🧭"),
    _ob("onboarding_doc_uploaded",
        label="Onboarding document received",
        description="HR is told when a candidate uploads, signs, or submits something.",
        email=False,
        heading_tmpl="{{ document }} — {{ employee_name }}",
        lead_tmpl="{{ actor_name }} submitted this for review.",
        cta_label="Review", tone="info", badge="📄"),
    _ob("onboarding_doc_review",
        label="Onboarding document needs attention",
        description="A document or KYC video was rejected or sent back for re-upload.",
        subject_tmpl="Action needed: {{ document }}",
        heading_tmpl="{{ document }} needs another go",
        lead_tmpl="{{ actor_name }} asked you to re-submit it — their note is below.",
        note_label="Reviewer's note", cta_label="Re-upload", tone="warning", badge="↩"),
    _ob("offboarding_started",
        label="Offboarding initiated",
        description="Your exit process has started.",
        subject_tmpl="Your offboarding has started",
        heading_tmpl="Offboarding initiated",
        lead_tmpl="{{ actor_name }} started your exit process. The checklist on your dashboard walks you through what's needed.",
        cta_label="Open checklist", tone="info", badge="🚪"),
    _wall("dept_wall_tag",
        label="Tagged in a wall post",
        description="Someone tagged you in a department wall post.",
        email=False,
        heading_tmpl="{{ actor_name }} tagged you in a post",
        cta_label="Open post", tone="info", badge="🏷️"),
    _wall("dept_wall_comment",
        label="Comment on my wall post",
        description="Someone commented on your department wall post.",
        email=False,
        heading_tmpl="{{ actor_name }} commented on your post",
        cta_label="Open post", tone="info", badge="💬"),
    _disc("lead_comment", label="Lead discussion", description="A question, feedback, or note on a lead you follow.",
        batch_minutes=10, subject_tmpl="{{ label }} on {{ subject }}", heading_tmpl="{{ label }} from {{ actor_name }}",
        cta_label="Open discussion", tone="info", badge="💬"),
    _disc("task_comment", label="Task discussion", description="A question, feedback, or note on a task you follow.",
        batch_minutes=10, subject_tmpl="{{ label }} on {{ subject }}", heading_tmpl="{{ label }} from {{ actor_name }}",
        cta_label="Open discussion", tone="info", badge="💬"),
    _disc("candidate_comment", label="Candidate discussion", description="A question, feedback, or note on a candidate you follow.",
        batch_minutes=10, subject_tmpl="{{ label }} on {{ subject }}", heading_tmpl="{{ label }} from {{ actor_name }}",
        cta_label="Open discussion", tone="info", badge="💬"),
    _disc("interview_comment", label="Interview discussion", description="A question, feedback, or note on an interview you follow.",
        batch_minutes=10, subject_tmpl="{{ label }} on {{ subject }}", heading_tmpl="{{ label }} from {{ actor_name }}",
        cta_label="Open discussion", tone="info", badge="💬"),
    _ts("timesheet_feedback_added",
        label="New feedback on a timesheet I review",
        description="Another reviewer added private feedback on a timesheet you're also reviewing.",
        email=False,
        heading_tmpl="New feedback on {{ employee_name }}'s timesheet",
        lead_tmpl="{{ actor_name }} added feedback on the {{ week }}.",
        cta_label="Open timesheet", tone="info", badge="💬"),
    KindDef("user_invite", "users", "Account invite", in_app=False,
        editable=False,
        not_editable_reason="Sent outside the notification pipeline — its copy lives in code.",
        audience="candidate"),
    KindDef("onboarding_invite", "onboarding", "Onboarding invite", in_app=False,
        editable=False,
        not_editable_reason="Sent outside the notification pipeline — its copy lives in code.",
        audience="candidate"),
    KindDef("candidate_rejection", "candidates", "Candidate rejection email", in_app=False,
        editable=False,
        not_editable_reason="External candidate mail — deliberately plain, and not reworded without review.",
        audience="candidate"),
    KindDef("ticket_created", "tickets", "Ticket created", in_app=False,
        editable=False,
        not_editable_reason="Sent outside the notification pipeline — its copy lives in code."),
    KindDef("ticket_closed", "tickets", "Ticket closed", in_app=False,
        editable=False,
        not_editable_reason="Sent outside the notification pipeline — its copy lives in code."),
    KindDef("mock_scheduled", "mocks", "Mock interview scheduled", in_app=False,
        subject_tmpl="Mock interview scheduled — {{ when }}",
        heading_tmpl="Your mock interview is scheduled",
        lead_tmpl="{{ panel_names }} will be interviewing you.",
        placeholders={'when': 'Date and time of the mock', 'panel_names': 'Who is on the panel'},
        sample_context={'when': 'Thu, 3 Sep at 15:00', 'panel_names': 'Ravi K, Meena S'},
        sample_details=[('When', 'Thu, 3 Sep at 15:00'), ('Tech stack / domain', 'React + Node'), ('Mode', 'Online')]),
    KindDef("mock_panel_invite", "mocks", "Mock interview panel invite", in_app=False,
        subject_tmpl="You're interviewing {{ subject_name }} — {{ when }}",
        heading_tmpl="You're interviewing {{ subject_name }}",
        lead_tmpl="You've been assigned as the interviewer for this mock.",
        placeholders={'when': 'Date and time', 'subject_name': 'Who is being interviewed'},
        sample_context={'when': 'Thu, 3 Sep at 15:00', 'subject_name': 'Ankit Jangra'},
        sample_details=[('When', 'Thu, 3 Sep at 15:00'), ('Tech stack / domain', 'React + Node'), ('Mode', 'Online')]),
    KindDef("mock_feedback", "mocks", "Mock interview feedback", in_app=False,
        subject_tmpl="Your mock interview feedback — {{ when }}",
        heading_tmpl="Your mock interview feedback",
        lead_tmpl="Feedback from your mock on {{ when }} is ready.",
        placeholders={'when': 'Date of the mock', 'score': 'Score out of 10'},
        sample_context={'when': 'Thu, 3 Sep', 'score': 8},
        sample_details=[('Score', '8/10'), ('Areas to improve', 'System design depth')]),
    KindDef("hygiene_report", "reports", "Weekly data hygiene report", in_app=False,
        editable=False,
        not_editable_reason="A generated report — its layout is built from the data, not a template.",
        audience="system"),
    KindDef("payroll_leave_digest", "reports", "Monthly payroll leave digest", in_app=False,
        editable=False,
        not_editable_reason="A generated report — its layout is built from the data, not a template.",
        audience="system"),
    KindDef("email_health_summary", "system", "Weekly email health summary", in_app=False,
        editable=False,
        not_editable_reason="A generated report — its layout is built from the data, not a template.",
        audience="system"),
    # ── AI Screener ─────────────────────────────────────────────────────────
    # Routine status (joined / not joined / expired) goes to the recruiter who
    # scheduled it. Outcomes (report ready, re-invite) also reach their managers.
    KindDef("ai_screen_report_ready", "screener", "Screening report ready",
        description="The AI screening finished and the report — transcript, recording, proctoring, rubric — is ready. Goes to whoever scheduled it and their managers.",
        default_parties=["recruiter", "line_manager", "secondary_manager"], optional_parties=["hr"],
        subject_tmpl="Screening report ready: {{ candidate }} ({{ score }})",
        heading_tmpl="Screening report ready — {{ candidate }}",
        lead_tmpl="The AI screening for {{ candidate }}{% if role %} ({{ role }}){% endif %} has finished and the full report is ready for review.",
        cta_label="Open the report", tone="info", badge="🎙",
        placeholders={"candidate": "Candidate name", "score": "Overall score and recommendation, e.g. '7.2/10 — proceed'", "role": "Role title, if linked", "recruiter": "Who scheduled the interview"},
        sample_context={"candidate": "Anshu Gupta", "score": "7.0/10 — proceed", "role": "AI/ML Engineer", "recruiter": "Vaishali"},
        sample_details=[("Role", "AI/ML Engineer"), ("AI recommendation", "Proceed — advisory, your decision"), ("Interview length", "39m 12s"), ("Integrity events", "3 noted")]),
    KindDef("ai_screen_started", "screener", "Candidate joined the screening",
        description="The candidate has joined and the interview is live. Useful when you want to watch along. Recruiter only by default — routine status, not something managers act on (Yash Rana, 2026-10-05).",
        default_parties=["recruiter"], optional_parties=["line_manager", "secondary_manager", "hr"],
        subject_tmpl="Live now: {{ candidate }}'s screening",
        heading_tmpl="{{ candidate }} has joined",
        lead_tmpl="The AI screening{% if role %} for {{ role }}{% endif %} is live now. Scheduled by {{ recruiter }}.",
        cta_label="Watch live", tone="info", badge="🔴",
        placeholders={"candidate": "Candidate name", "role": "Role title, if linked", "recruiter": "Who scheduled the interview", "slot": "The scheduled slot, IST"},
        sample_context={"candidate": "Jokhendra Prajapati", "role": "AI/ML Engineer", "recruiter": "Vaishali", "slot": "Thu 3 Sep, 10:00 IST"}),
    KindDef("ai_screen_no_show", "screener", "Candidate did not join",
        description="Two minutes past the scheduled slot and the candidate has not joined. The link stays valid until the invite expires — resend or reschedule from the list. Recruiter only by default — the recruiter is the one who follows up (Yash Rana, 2026-10-05).",
        default_parties=["recruiter"], optional_parties=["line_manager", "secondary_manager", "hr"],
        subject_tmpl="Not joined yet: {{ candidate }} — {{ slot }}",
        heading_tmpl="{{ candidate }} hasn't joined",
        lead_tmpl="The slot was {{ slot }} and nobody has joined after {{ minutes_late }} minutes. The invite link stays valid until {{ expires }} — resend it, or reschedule from the list.",
        cta_label="Open the screener list", tone="warning", badge="⏰",
        placeholders={"candidate": "Candidate name", "slot": "The scheduled slot, IST", "minutes_late": "Minutes past the slot", "expires": "When the invite link expires", "recruiter": "Who scheduled the interview", "role": "Role title, if linked"},
        sample_context={"candidate": "Singhbhavesh02", "slot": "Thu 3 Sep, 11:00 IST", "minutes_late": 2, "expires": "Tue 9 Sep", "recruiter": "Vaishali", "role": "AI/ML Engineer"},
        sample_details=[("Scheduled", "Thu 3 Sep, 11:00 IST"), ("Invite sent", "Wed 2 Sep, 18:50"), ("Opened", "not yet"), ("Link valid until", "Tue 9 Sep")]),
    KindDef("ai_screen_invite_expired", "screener", "Screening invite expired",
        description="The invite lapsed without the candidate opening it. Send a fresh one if the role is still open.",
        default_parties=["recruiter"], optional_parties=["line_manager", "secondary_manager"],
        subject_tmpl="Invite expired: {{ candidate }}",
        heading_tmpl="{{ candidate }}'s invite expired",
        lead_tmpl="The screening invite{% if role %} for {{ role }}{% endif %} was never opened and has now expired. Send a fresh invite if the role is still open.",
        cta_label="Open the screener list", tone="warning", badge="⌛",
        placeholders={"candidate": "Candidate name", "role": "Role title, if linked", "recruiter": "Who scheduled the interview"},
        sample_context={"candidate": "Ravi Rawat", "role": "Gen AI developer", "recruiter": "Ravi"}),
    KindDef("ai_screen_reattempt", "screener", "Candidate re-invited (new attempt)",
        description="A recruiter re-invited a candidate for the same requirement. The new attempt gets fresh questions; the earlier report stays on file. BD is copied on every re-invite.",
        default_parties=["recruiter", "line_manager", "secondary_manager"], optional_parties=["hr"],
        bd_copy=True,
        subject_tmpl="Re-invited: {{ candidate }} — attempt {{ attempt }}{% if role %} · {{ role }}{% endif %}",
        heading_tmpl="{{ candidate }} re-invited — attempt {{ attempt }}",
        lead_tmpl="{{ recruiter }} re-invited {{ candidate }}{% if role %} for {{ role }}{% endif %}. This is attempt {{ attempt }}; the questions are new and the previous attempt's report ({{ previous }}) stays on file.",
        # Yellow on purpose: a second attempt is a hiring judgement someone
        # should look at, not routine traffic to skim past (Sarthak, 2026-09-11).
        cta_label="Open the screening", tone="warning", badge="🔁",
        placeholders={"candidate": "Candidate name", "role": "Role title, if linked", "recruiter": "Who re-invited",
                      "attempt": "Attempt number, e.g. 2", "previous": "Previous attempt's outcome, e.g. '3.5/10 — hold'"},
        sample_context={"candidate": "Kishan Patel", "role": "Full Stack Developer", "recruiter": "Nikita",
                        "attempt": "2", "previous": "3.5/10 — hold"},
        sample_details=[("Role", "Full Stack Developer"), ("Attempt", "2 of 2"), ("Previous attempt", "3.5/10 — hold · 11 Sep"), ("Re-invited by", "Nikita Joshi")]),
    # ── Vendor self-registration ─────────────────────────────────────────
    KindDef("vendor_registration_invite", "vendors", "Vendor registration invite",
        description="The link a prospective vendor gets to fill in their own profile. Valid 14 days; the date is in the email.",
        audience="vendor", editable=True,
        subject_tmpl="Complete your Acme vendor profile — link valid until {{ until }}",
        heading_tmpl="Complete your Acme vendor profile",
        lead_tmpl="{{ inviter }} at Acme Software has invited {{ company }} to register as a vendor. It takes about ten minutes; you can save and come back with the same link.",
        cta_label="Complete your profile", tone="info", badge="🧾", note_label="From your Acme contact",
        placeholders={"inviter": "Who sent the invite", "company": "The vendor as we know them", "until": "Link expiry date"},
        sample_context={"inviter": "Yash Rana", "company": "NexGen Staffing", "until": "Tue 23 Sep 2026"},
        sample_details=[("Link valid until", "Tue 23 Sep 2026"), ("Invited by", "Yash Rana")]),
    KindDef("vendor_registration_submitted", "vendors", "Vendor registration submitted",
        description="A vendor finished their form (or asked for a fresh link). Goes to whoever invited them.",
        default_parties=["inviter"], optional_parties=["hr"],
        subject_tmpl="{{ company }} submitted their vendor registration",
        heading_tmpl="{{ company }} is ready for review",
        lead_tmpl="{{ contact }} completed the vendor form. Review, correct anything, and approve — approval creates the vendor and sends the agreement.",
        cta_label="Review registration", tone="info", badge="🧾",
        placeholders={"company": "Vendor company", "contact": "Who filled it in"},
        sample_context={"company": "NexGen Staffing Solutions", "contact": "Priya Sharma"}),
    KindDef("vendor_registration_changes", "vendors", "Vendor registration — changes requested",
        description="We sent the form back with a note; the link is refreshed for another 14 days.",
        audience="vendor", editable=True,
        subject_tmpl="A few changes needed on your Acme vendor profile",
        heading_tmpl="A few changes before we can approve",
        lead_tmpl="Thanks for registering. We need a small update before approval — the link below reopens your form.",
        cta_label="Update your profile", tone="warning", badge="🧾", note_label="What to change",
        placeholders={"company": "Vendor company", "note": "What to change"},
        sample_context={"company": "NexGen Staffing Solutions", "note": "Please upload the GST certificate as a PDF."}),
    KindDef("vendor_registration_approved", "vendors", "Vendor registration approved",
        description="Welcome mail once the profile is approved; says whether the agreement is on its way.",
        audience="vendor", editable=True,
        subject_tmpl="You're registered as an Acme vendor",
        heading_tmpl="Welcome aboard",
        lead_tmpl="Your vendor profile is approved. The agreement is on its way to your authorised signatory — once it's signed, requirements start flowing.",
        cta_label="", tone="success", badge="🤝", note_label="Note from Acme",
        placeholders={"company": "Vendor company", "note": "A line from the reviewer"},
        sample_context={"company": "NexGen Staffing Solutions", "note": ""}),
    KindDef("vendor_registration_declined", "vendors", "Vendor registration declined",
        description="A courteous no, with the reviewer's note if they added one.",
        audience="vendor", editable=True,
        subject_tmpl="Your Acme vendor registration",
        heading_tmpl="We won't be proceeding right now",
        lead_tmpl="Thank you for taking the time to register. We're not able to onboard new vendors for this profile at the moment.",
        cta_label="", tone="info", badge="🧾", note_label="Note from Acme",
        placeholders={"company": "Vendor company", "note": "Reason, if given"},
        sample_context={"company": "NexGen Staffing Solutions", "note": ""}),
]}


# ── Sender policy (Satish 2026-09-03) ────────────────────────────────────────
# "If a person did the thing and the recipient might reply, the email comes
# from that person. If a clock did the thing, it comes from Acme One."
# The From ADDRESS never changes (one verified sender keeps deliverability and
# everyone's Gmail filters intact); what changes is the display name and, when
# no reply-by-email token is minted, the Reply-To.
ACTOR_SENDER_KINDS: frozenset[str] = frozenset({
    # requirements / talent
    "jd_new_requirement", "jd_assigned", "jd_co_recruiter_added", "jd_submission", "jd_profile_selected",
    "jd_status_changed", "jd_comment", "jd_vendor_message", "jd_vendor_replied", "vendor_requirement_share",
    "interview_comment", "candidate_comment", "mock_scheduled", "mock_panel_invite", "mock_feedback",
    # leads / BD
    "lead_assigned", "lead_status_changed", "lead_comment", "lead", "opportunity_created",
    "opportunity_state_changed", "opportunity",
    # tasks / meetings / walls
    "task_assigned", "task_unassigned", "task_completed", "task_comment", "meeting_invited",
    "dept_wall_tag", "dept_wall_comment", "comment", "question", "note",
    # leave — applicant or approver is always a person
    "leave_pending", "leave_approved", "leave_rejected", "leave_edited", "leave_reply", "leave_note", "leave_revoked", "leave_clarification",
    # timesheets — the employee or the manager acted
    "timesheet_pending", "timesheet_approved", "timesheet_returned", "timesheet_rejected", "timesheet_unlocked",
    "timesheet_feedback_request", "timesheet_feedback_added", "timesheet_note_by_email",
    # onboarding / people
    "onboarding_invite", "onboarding_doc_uploaded", "onboarding_doc_review", "onboarding_status_changed",
    "offboarding_started", "user_invite", "lms_assigned",
    # deployments / vendors / tickets
    "deployment_started", "deployment_flagged", "ticket_created", "ticket_closed",
    "vendor_agreement_send", "vendor_agreement_received", "vendor_agreement_approved", "vendor_agreement_rejected",
    "vendor_agreement_problem", "vendor_engagement_started", "vendor_recruiter_reply",
    # external
    "ai_screen_invite", "candidate_rejection",
})
EXTERNAL_AUDIENCES = ("candidate", "vendor")
COMPANY_DISPLAY = "Acme Software"   # what an outsider recognises
PRODUCT_DISPLAY = "Acme One"        # what the team's filters match


def sender_for(kind: str) -> str:
    """'actor' when the email should carry the acting person's name, else 'system'."""
    return "actor" if kind in ACTOR_SENDER_KINDS else "system"


def sender_display(actor_name: str, external: bool) -> str:
    """Display name for the From header. Internal mail keeps the product word so
    existing 'Acme One' filters still catch it; outsiders get the company."""
    return f"{actor_name} · {COMPANY_DISPLAY}" if external else f"{actor_name} ({PRODUCT_DISPLAY})"


def get_kind(kind: str) -> Optional[KindDef]:
    return REGISTRY.get(kind)


# --- Resources roster (Bench-to-Billing) --------------------------------------
_res = _mod("candidates", {
    "resource_name": "Who",
    "detail": "Mock outcome / idle summary",
}, {"resource_name": "A. Sharma", "detail": "Qualified · score 8 · Java"})

for _kd in [
    _res("resource_ready_suggested",
         label="A resource passed the mock — bench suggested",
         description=(
             "A training resource qualified in a mock interview. The bench is "
             "mock-gated: this suggests the move; RM confirms on the roster."
         ),
         default_parties=["employee"],
         subject_tmpl="{{ resource_name }} passed the mock — move to Bench?",
         heading_tmpl="Ready for the bench",
         lead_tmpl="{{ resource_name }}: {{ detail }}. Confirm the move on the roster.",
         cta_label="Open the roster", tone="success", badge="\u2705",
         bd_copy=False),
    _res("resource_idle_digest",
         label="Weekly: sellable-but-idle resources",
         description=(
             "Monday digest, two lines only: bench resources with no live "
             "submission (sellable and idle — the money line) and training "
             "resources stalled 30+ days without a mock. A digest or silence, "
             "never a per-day drip."
         ),
         default_parties=["employee"],
         subject_tmpl="Bench this week: {{ detail }}",
         heading_tmpl="The idle-bench digest",
         lead_tmpl="{{ detail }}",
         cta_label="Open the roster", tone="warning", badge="\U0001fa91",
         bd_copy=False),
]:
    REGISTRY[_kd.kind] = _kd


# --- Leave ledger (Phase 2) ---------------------------------------------------
for _kd in [
    _leave("leave_accrued",
           label="My monthly paid leave accrued",
           description=(
               "The monthly grant landed: +1 PL (or the type's monthly slice) "
               "with the new balance. Digest-friendly; unused days accumulate "
               "and pay out in January."
           ),
           default_parties=["employee"],
           subject_tmpl="+{{ days }} {{ leave_type }} — balance {{ balance }}",
           heading_tmpl="{{ month }} grant landed",
           lead_tmpl=(
               "Your {{ month }} {{ leave_type }} accrued: +{{ days }}, balance "
               "{{ balance }}. Unused days accumulate through December and are "
               "paid out in the January payroll."
           ),
           placeholders={
               "leave_type": "Leave type name", "days": "Days granted",
               "balance": "Balance after the grant", "month": "Month, e.g. \"September 2026\"",
           },
           sample_context={"leave_type": "Paid Leave", "days": "1", "balance": "4.5", "month": "September 2026"},
           cta_label="Open my leave", tone="success", badge="\U0001f331",
           bd_copy=False),
    _leave("leave_encashed",
           label="My unused paid leave was encashed",
           description=(
               "Written when December closes: the year's unused PL balance "
               "converts to a January-payroll payout (Phase 3 sends this)."
           ),
           default_parties=["employee"],
           subject_tmpl="{{ days }} unused PL day(s) → January payout",
           heading_tmpl="Encashment recorded",
           lead_tmpl=(
               "Your unused {{ leave_type }} balance of {{ days }} day(s) was "
               "encashed and will be paid out in the January payroll."
           ),
           placeholders={"leave_type": "Leave type name", "days": "Days encashed"},
           sample_context={"leave_type": "Paid Leave", "days": "3"},
           cta_label="Open my leave", tone="info", badge="\U0001f4b0",
           bd_copy=False),
]:
    REGISTRY[_kd.kind] = _kd


# --- Derived attendance (Phase 1, "Attendance on Autopilot") -----------------
_att = _mod("attendance", {
    "days": 'The affected day(s), e.g. "Tue 3 Sep" or "Tue 3 Sep + Wed 4 Sep"',
    "count": "How many days are flagged",
    "month": 'The month under review, e.g. "September 2026"',
    "issues": "Summary of open issues, e.g. \"3 provisional absents\"",
}, {
    "days": "Tue 3 Sep", "count": "1", "month": "September 2026",
    "issues": "3 provisional absent day(s) \u00b7 1 person with no project \u00b7 2 pending leave(s)",
})

for _kd in [
    _att("attendance_provisional_absent",
         label="A day of mine has no update and no leave",
         description=(
             "A working day passed with no daily update and no approved leave, so "
             "it is provisionally marked absent. Fires when the day crosses the "
             "grace window and once more just before the timesheet week locks — "
             "never a daily drip, and nobody hears about it before the person does."
         ),
         default_parties=["employee"],
         subject_tmpl="{{ days }}: no update and no leave yet",
         heading_tmpl="{{ count }} day(s) provisionally absent",
         lead_tmpl=(
             "{{ days }} has no daily update and no approved leave, so it is "
             "provisionally marked absent. Write the update, or apply for leave "
             "if you were away."
         ),
         cta_label="Open my timesheet", tone="warning", badge="\u23f3",
         bd_copy=False),
    _att("payroll_export_ready",
         label="A month closed and the payroll CSV went out",
         description=(
             "HR closed a month: attendance froze, the hours ladder graded, "
             "and the payroll CSV was emailed to the configured recipients."
         ),
         default_parties=["hr"],
         subject_tmpl="{{ month }} closed — payroll CSV sent",
         heading_tmpl="{{ month }} is closed",
         lead_tmpl="{{ month }} attendance froze and the payroll export went out: {{ issues }}.",
         cta_label="Open the month grid", tone="success", badge="\U0001f4e4",
         bd_copy=False),
    _att("attendance_carried_adjustment",
         label="A day of mine was corrected after month-close",
         description=(
             "A timesheet edit after the month closed changed a frozen "
             "verdict. The frozen export is never rewritten — the correction "
             "rides the next month's payroll as a carried adjustment."
         ),
         default_parties=["employee"],
         subject_tmpl="{{ days }} corrected after the close",
         heading_tmpl="Carried to next payroll",
         lead_tmpl=(
             "{{ days }} changed after {{ month }} was closed. The correction "
             "rides next month's payroll — the numbers that went out are not "
             "rewritten."
         ),
         cta_label="Open my leave", tone="info", badge="\u21aa",
         bd_copy=False),
    _att("attendance_month_ready",
         label="Last month's attendance is ready to review",
         description=(
             "Sent to HR on the 1st: the derived attendance grid for the month "
             "just ended is complete, with counts of what still needs resolving."
         ),
         default_parties=["hr"],
         subject_tmpl="{{ month }} attendance is ready to review",
         heading_tmpl="{{ month }} is ready",
         lead_tmpl=(
             "The derived attendance grid for {{ month }} is complete: "
             "{{ issues }}. Review the grid and resolve the open items."
         ),
         cta_label="Open the month grid", tone="info", badge="\U0001f4cb",
         bd_copy=False),
]:
    REGISTRY[_kd.kind] = _kd


# ── Offers (2026-09-16) ─────────────────────────────────────────────────────
for _kd in [
    KindDef(kind="offer_response", module="offers", label="Offer accepted or declined",
            description="The candidate responded to an offer through the link (or HR recorded the response).",
            default_parties=["owner"], in_app=True, email=True),
    KindDef(kind="offer_approval_requested", module="offers", label="Offer sent for approval", description="A drafter asked an approver to clear an offer before it is generated.", default_parties=["owner"]),
    KindDef(kind="offer_approval_decided", module="offers", label="Offer approval decided", description="The approver approved or sent back an offer.", default_parties=["owner"]),
    KindDef(kind="letter_approval_requested", module="offers", label="Letter sent for approval", description="A drafter asked an approver to clear an HR letter.", default_parties=["owner"]),
    KindDef(kind="letter_approval_decided", module="offers", label="Letter approval decided", description="The approver approved or sent back an HR letter.", default_parties=["owner"]),
    KindDef(kind="letter_acknowledged", module="offers", label="Letter acknowledged online", description="The employee accepted an appointment letter or acknowledged an increment through the link.", default_parties=["owner"]),
    KindDef(kind="offer_comment", module="offers", label="Comment on an offer", description="Someone commented on an offer thread you are part of.", default_parties=["owner"]),
    KindDef(kind="letter_comment", module="offers", label="Comment on a letter", description="Someone commented on a letter thread you are part of.", default_parties=["owner"]),
    KindDef(kind="offer_lapsed", module="offers", label="Offer lapsed",
            description="An issued offer passed its validity date without a response.",
            default_parties=["owner"], in_app=True, email=True),
]:
    REGISTRY[_kd.kind] = _kd
