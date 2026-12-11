"""Seed the STAGING database with a small, believable dataset for mobile-app testing.

Run from the repo root with the staging URL only:

    DATABASE_URL=postgresql://.../crm_staging ./venv/bin/python -m scripts.seed_staging

Idempotent: every record is looked up first (email / code / name / natural key) and
re-running leaves row counts unchanged. Nothing is deleted or truncated. The two
pre-existing users (admin@staging…, harsh.sharma@…) are never modified.

Business invariants are satisfied by going through the real services where they
exist: leave balances (get_or_create_balance + ledger accruals), leave requests
(pending → apply_decision / withdraw_or_cancel), timesheets (get_or_create_timesheet
+ save_entries + submit + decide) and attendance (derive_window — attendance is
DERIVED from timesheet daily notes, approved leave and the holiday calendar).
"""
import os
import secrets
import string
import sys
from datetime import date, datetime, timedelta, timezone

STAGING_SUFFIX = "/crm_staging"
CREDS_PATH = ("/private/tmp/claude-501/-Users-satishpandey-Documents-GitHub-crm-web/"
              "df5ba85d-90cf-4ab0-9c72-7f726a38bcff/scratchpad/staging-test-accounts.txt")
DOMAIN = "staging.example.com"
PROTECTED = {"admin@staging.example.com", "qa@example.com"}

# ── Safety guard: refuse anything that is not the staging database ──────────
_env_url = os.environ.get("DATABASE_URL", "")
if not _env_url.endswith(STAGING_SUFFIX):
    sys.exit(f"Refusing to run: DATABASE_URL must end with {STAGING_SUFFIX}")

from sqlalchemy import text  # noqa: E402
from app.config import get_settings  # noqa: E402

if not get_settings().database_url.endswith(STAGING_SUFFIX):
    sys.exit("Refusing to run: app settings resolved a non-staging database_url")

from app.database import SessionLocal  # noqa: E402
from app.auth.password import hash_password  # noqa: E402
from app.models import (  # noqa: E402
    User, Profile, Department, Designation, Holiday, LeaveType, LeaveRequest, LeaveRequestStep,
    Project, ProjectMember, Timesheet, TimesheetEntry, AttendanceDay, Notification,
    Company, CompanyContact, Candidate, Resource, ResourceEvent, Deployment,
    JobDescription, JDAssignment, Interview, BdLead, BdTeamMember,
)
from app.services.leave import (  # noqa: E402
    get_or_create_balance, count_leave_days, apply_decision, withdraw_or_cancel,
)
from app.services.leave_ledger import write_entry, sync_entitled_from_ledger, _eligible_for_grant  # noqa: E402
from app.services import timesheet as ts_svc  # noqa: E402
from app.services.attendance import derive_window  # noqa: E402

TODAY = date(2026, 9, 11)
YEAR = 2026
UTCNOW = datetime.now(timezone.utc)


def D(s: str) -> date:
    return date.fromisoformat(s)


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def first(db, model, **kw):
    return db.query(model).filter_by(**kw).first()


def upsert(db, model, lookup: dict, **values):
    """Look up by natural key; create with lookup+values if missing. Never updates."""
    row = first(db, model, **lookup)
    if row is None:
        row = model(**lookup, **values)
        db.add(row)
        db.flush()
    return row


def rand_password() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(16))


# ═══════════════════════════════════════════════════════════════════════════
# 1. Org lists + people
# ═══════════════════════════════════════════════════════════════════════════
DEPARTMENTS = ["Engineering", "Data Engineering", "Business Development", "Human Resources", "Quality Assurance"]
DESIGNATIONS = [("Engineering Manager", "Manager"), ("BD Head", "Manager"), ("Senior Software Engineer", "Member"),
                ("Software Engineer", "Member"), ("Associate Software Engineer", "Member"), ("Data Engineer", "Member"),
                ("QA Engineer", "Member"), ("Business Development Manager", "Member"),
                ("Lead Generation Executive", "Member"), ("HR Executive", "Administrator")]

# (first, last, gender, profile, department, designation, manager_email_key, secondary_key, hire_date, probation, location)
PEOPLE = [
    ("Priya", "Nair", "female", "Manager", "Engineering", "Engineering Manager", None, None, "2021-03-01", None, "Pune"),
    ("Rohit", "Verma", "male", "Manager", "Business Development", "BD Head", None, None, "2020-07-15", None, "Pune"),
    ("Divya", "Menon", "female", "Administrator", "Human Resources", "HR Executive", "rohit.verma", None, "2022-01-10", None, "Pune"),
    ("Ananya", "Iyer", "female", "Member", "Engineering", "Senior Software Engineer", "priya.nair", "rohit.verma", "2022-06-01", None, "Pune"),
    ("Karthik", "Reddy", "male", "Member", "Engineering", "Software Engineer", "priya.nair", None, "2023-02-13", None, "Hyderabad"),
    ("Sneha", "Kulkarni", "female", "Member", "Data Engineering", "Data Engineer", "priya.nair", "rohit.verma", "2023-09-04", None, "Pune"),
    ("Aditya", "Sharma", "male", "Member", "Quality Assurance", "QA Engineer", "priya.nair", None, "2024-01-08", None, "Remote"),
    ("Meera", "Krishnan", "female", "Member", "Business Development", "Business Development Manager", "rohit.verma", "priya.nair", "2022-11-01", None, "Bengaluru"),
    ("Arjun", "Mehta", "male", "Member", "Business Development", "Lead Generation Executive", "rohit.verma", None, "2025-04-07", None, "Pune"),
    ("Nikhil", "Joshi", "male", "Member", "Engineering", "Associate Software Engineer", "priya.nair", None, "2026-09-01", 90, "Pune"),
]


def load_creds() -> dict:
    out = {}
    if os.path.exists(CREDS_PATH):
        for line in open(CREDS_PATH):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 2 and "@" in parts[0]:
                out[parts[0]] = parts[1]
    return out


def seed_people(db, admin: User) -> dict:
    profiles = {p.name: p for p in db.query(Profile).filter(Profile.is_system.is_(True)).all()}
    for name in ("Administrator", "Manager", "Member"):
        assert name in profiles, f"system profile {name} missing"
    for i, name in enumerate(DEPARTMENTS):
        upsert(db, Department, {"name": name}, sort=i)
    for i, (name, prof) in enumerate(DESIGNATIONS):
        upsert(db, Designation, {"name": name}, default_profile_id=profiles[prof].id, sort=i)
    db.commit()

    known = load_creds()
    users, creds = {}, []
    for fn, ln, gender, prof, dept, desig, mgr_key, sec_key, hire, probation, loc in PEOPLE:
        key = f"{fn.lower()}.{ln.lower()}"
        email = f"{key}@{DOMAIN}"
        u = first(db, User, email=email)
        pwd = known.get(email, "(unchanged — set on first run)")
        if u is None:
            pwd = rand_password()
            dep, des = first(db, Department, name=dept), first(db, Designation, name=desig)
            u = User(
                email=email, name=f"{fn} {ln}", password_hash=hash_password(pwd),
                profile_id=profiles[prof].id, active=True, gender=gender, hire_date=D(hire),
                probation_days=probation, lifecycle_stage="active", stage_changed_at=UTCNOW,
                department=dep.name, department_id=dep.id, designation=des.name, designation_id=des.id,
                location=loc, phone=f"+91 98{secrets.randbelow(10**8):08d}",
            )
            db.add(u)
            db.flush()
        users[key] = u
        creds.append((email, pwd, prof, mgr_key))
    # Managers second pass (all users exist now). Top managers report to the staging admin
    # so their own leave/timesheets route to a real approver instead of the fallback.
    for fn, ln, *_rest in PEOPLE:
        key = f"{fn.lower()}.{ln.lower()}"
        row = next(p for p in PEOPLE if p[0] == fn)
        u = users[key]
        if u.manager_id is None:
            u.manager_id = users[row[6]].id if row[6] else admin.id
        if row[7] and u.secondary_manager_id is None:
            u.secondary_manager_id = users[row[7]].id
    db.commit()

    with open(CREDS_PATH, "w") as fh:
        fh.write("# Acme One STAGING test accounts — email | password | profile | manager\n")
        fh.write(f"# API https://staging-api.example.com/api  (POST /auth/login {{email,password}})\n")
        for email, pwd, prof, mgr in creds:
            fh.write(f"{email} | {pwd} | {prof} | {(mgr + '@' + DOMAIN) if mgr else 'admin@' + DOMAIN}\n")
    os.chmod(CREDS_PATH, 0o600)
    return users


# ═══════════════════════════════════════════════════════════════════════════
# 2. Holidays, balances, leave requests
# ═══════════════════════════════════════════════════════════════════════════
HOLIDAYS = [
    ("2026-01-14", "Makar Sankranti", True), ("2026-01-26", "Republic Day", False),
    ("2026-03-04", "Holi", False), ("2026-03-20", "Eid ul-Fitr", False),
    ("2026-03-26", "Ram Navami", True), ("2026-04-03", "Good Friday", False),
    ("2026-04-14", "Dr. Ambedkar Jayanti", True), ("2026-05-01", "Maharashtra Day", False),
    ("2026-08-15", "Independence Day", False), ("2026-09-14", "Ganesh Chaturthi", False),
    ("2026-10-02", "Gandhi Jayanti", False), ("2026-10-20", "Dussehra", False),
    ("2026-11-09", "Diwali", False), ("2026-11-10", "Diwali (Bhai Dooj)", True),
    ("2026-11-24", "Guru Nanak Jayanti", True), ("2026-12-25", "Christmas", False),
]


def seed_holidays(db):
    for iso, name, optional in HOLIDAYS:
        if not first(db, Holiday, date=D(iso)):
            db.add(Holiday(name=name, date=D(iso), optional=optional))
    db.commit()


def seed_balances(db, users: dict):
    # Staging has UNPAID / WFH / COMP_OFF live and the legacy PAID type soft-deleted by
    # migration 0110 (production retired it in favour of PL: 12/yr, one a month, January
    # encashment). PL does not exist on staging yet, so create it to match the house policy.
    if not first(db, LeaveType, code="PL"):
        print("NOTE: creating leave type PL (Privilege Leave, 12/yr monthly accrual)")
        db.add(LeaveType(code="PL", name="Privilege Leave", color="#2563eb", paid=True, kind="leave",
                         default_annual_quota=12, accrual="monthly", carry_forward_cap=0, encashable=True,
                         allow_half_day=True, allow_negative=False, allow_backdate=False, notice_days=2, active=True))
        db.commit()
    types = {t.code: t for t in db.query(LeaveType).filter(LeaveType.deleted_at.is_(None), LeaveType.active.is_(True)).all()}
    paid = types["PL"]
    per_month = float(paid.default_annual_quota) / 12.0
    for u in users.values():
        for t in types.values():
            bal = get_or_create_balance(db, u.id, t.id, YEAR)
            if t.code == "PL":
                # Ledger-authoritative type: mirror the monthly accrual engine's rows +
                # dedupe keys for Jan..Sep so entitled == grant-side ledger sum.
                for m in range(1, TODAY.month + 1):
                    ms = date(YEAR, m, 1)
                    if _eligible_for_grant(u, ms):
                        write_entry(db, user_id=u.id, leave_type_id=t.id, year=YEAR, kind="accrual",
                                    days=per_month, note=f"Monthly grant — {ms.strftime('%B %Y')}",
                                    entry_date=ms, dedupe_key=f"accrual:{u.id}:{t.id}:{ms:%Y-%m}")
                sync_entitled_from_ledger(db, bal)
            elif t.code == "COMP_OFF" and u.email.startswith(("ananya.", "karthik.")) and not bal.entitled:
                bal.entitled = 1.0
                bal.notes = "Weekend release support (seeded)"
    db.commit()
    return types


# (user_key, leave_code, start, end, half_day, slot, note, outcome, decision_note)
# outcome: pending | approved | rejected | cancelled | withdrawn
LEAVES = [
    ("ananya.iyer", "PL", "2026-08-27", "2026-08-28", False, None, "Family function in Kochi, back on Monday.", "approved", "Approved — enjoy."),
    ("karthik.reddy", "WFH", "2026-09-02", "2026-09-02", False, None, "Plumber visit at home, working from home all day.", "approved", None),
    ("sneha.kulkarni", "PL", "2026-09-04", "2026-09-04", True, "first", "Dentist appointment in the morning.", "approved", None),
    ("aditya.sharma", "UNPAID", "2026-09-08", "2026-09-08", False, None, "Passport office appointment.", "approved", "Noted, unpaid as requested."),
    ("aditya.sharma", "WFH", "2026-08-25", "2026-08-25", False, None, "Internet installation at the new flat.", "approved", None),
    ("meera.krishnan", "PL", "2026-09-21", "2026-09-23", False, None, "Cousin's wedding in Chennai.", "pending", None),
    ("arjun.mehta", "PL", "2026-09-18", "2026-09-18", True, "second", "Bank work in the afternoon.", "pending", None),
    ("karthik.reddy", "PL", "2026-09-15", "2026-09-17", False, None, "Short trip to Goa with friends.", "rejected", "Sprint release is on the 16th — please move it to the following week."),
    ("ananya.iyer", "PL", "2026-10-05", "2026-10-09", False, None, "Diwali shopping trip home, a week off.", "cancelled", "Plans changed, cancelling."),
    ("sneha.kulkarni", "PL", "2026-09-25", "2026-09-25", False, None, "Personal work.", "withdrawn", "Not needed anymore."),
    ("nikhil.joshi", "WFH", "2026-09-16", "2026-09-16", False, None, "Laptop pickup from the service centre, will work from home.", "pending", None),
    ("divya.menon", "PL", "2026-10-19", "2026-10-23", False, None, "Annual family vacation, approved well in advance.", "approved", "Approved."),
    ("priya.nair", "PL", "2026-09-28", "2026-09-29", False, None, "Parents visiting, two days off.", "pending", None),
]


def seed_leaves(db, users: dict, types: dict, admin: User):
    for key, code, start, end, half, slot, note, outcome, dnote in LEAVES:
        u, lt = users[key], types[code]
        if first(db, LeaveRequest, user_id=u.id, leave_type_id=lt.id, start_date=D(start)):
            continue
        counted = count_leave_days(db, u.id, D(start), D(end), half)
        approver = u.manager_id or admin.id
        req = LeaveRequest(
            user_id=u.id, leave_type_id=lt.id, start_date=D(start), end_date=D(end),
            half_day=half, half_day_slot=slot, total_days=counted["total"], note=note,
            sandwich_days=counted["sandwich"], day_breakdown=counted["breakdown"] or None,
            attachments=[], status="pending", current_step="l1", l1_approver_id=approver, custom_fields={},
        )
        db.add(req)
        db.flush()
        db.add(LeaveRequestStep(request_id=req.id, step="applied", actor_id=u.id, note=note))
        if lt.kind != "wfh":  # mirrors apply_leave: pending days are reserved on the balance
            bal = get_or_create_balance(db, u.id, lt.id, D(start).year)
            bal.pending = float(bal.pending) + float(counted["total"])
        db.commit()
        if outcome == "approved":
            apply_decision(db, req, approver, "approve", dnote)
        elif outcome == "rejected":
            apply_decision(db, req, approver, "reject", dnote)
        elif outcome == "cancelled":
            apply_decision(db, req, approver, "approve", "Approved.")
            withdraw_or_cancel(db, req, u.id, dnote)
        elif outcome == "withdrawn":
            withdraw_or_cancel(db, req, u.id, dnote)


# ═══════════════════════════════════════════════════════════════════════════
# 3. Projects, timesheets, attendance
# ═══════════════════════════════════════════════════════════════════════════
PROJECTS = [
    ("INT-PLT", "Acme Internal Platform", None, False, "#6366f1",
     ["priya.nair", "rohit.verma", "divya.menon", "meera.krishnan", "arjun.mehta", "nikhil.joshi", "aditya.sharma"]),
    ("NX-DATA", "Nexus Retail — Data Platform", "Nexus Retail Pvt Ltd", True, "#0ea5e9",
     ["priya.nair", "sneha.kulkarni", "karthik.reddy"]),
    ("HZ-MOB", "Helix Health — Patient Mobile App", "Helix Health Technologies", True, "#10b981",
     ["priya.nair", "ananya.iyer", "karthik.reddy", "aditya.sharma", "nikhil.joshi"]),
]

NOTE_TEMPLATES = [
    "Worked on {p} — finished the {a} changes, reviewed two pull requests and updated the ticket board.",
    "Pairing session on {p}: debugged the {a} issue reported yesterday, wrote regression tests, deployed to staging.",
    "Daily standup, then {p} planning for the {a} module; refined estimates and cleared blockers with the client.",
    "Spent the day on {p} {a} work: implemented the API contract, documented edge cases, and demoed to Priya.",
    "Client call for {p} in the morning, afternoon on {a} bug fixes and a small performance improvement.",
]
AREAS = ["authentication", "reporting", "sync", "onboarding", "notifications", "billing"]


def seed_projects(db, users: dict, admin: User) -> dict:
    projects = {}
    for code, name, client_name, billable, color, member_keys in PROJECTS:
        client = first(db, Company, name=client_name) if client_name else None
        p = upsert(db, Project, {"code": code}, name=name, client_company_id=client.id if client else None,
                   resource_manager_id=users["priya.nair"].id, status="active", start_date=D("2026-04-01"),
                   billable=billable, default_hourly_rate=1800.0 if billable else None, color=color,
                   description=f"{name} — seeded staging project.")
        for k in member_keys:
            upsert(db, ProjectMember, {"project_id": p.id, "user_id": users[k].id},
                   role="lead" if k == "priya.nair" else "member", allocation_pct=50.0, assigned_by_id=admin.id)
        projects[code] = p
    db.commit()
    return projects


def _leave_days_for(db, user_id: str) -> dict:
    """day -> 'full' | 'half' | 'wfh' for approved leave (so notes match the calendar)."""
    out = {}
    rows = (db.query(LeaveRequest, LeaveType).join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)
            .filter(LeaveRequest.user_id == user_id, LeaveRequest.status == "approved", LeaveRequest.deleted_at.is_(None)).all())
    for r, lt in rows:
        d = r.start_date
        while d <= r.end_date:
            out[d] = "wfh" if lt.kind == "wfh" else ("half" if r.half_day else "full")
            d += timedelta(days=1)
    return out


def seed_timesheets(db, users: dict, projects: dict, admin: User):
    weeks = [monday(TODAY) - timedelta(weeks=2), monday(TODAY) - timedelta(weeks=1), monday(TODAY)]
    memberships = {}
    for p in projects.values():
        for m in db.query(ProjectMember).filter(ProjectMember.project_id == p.id).all():
            memberships.setdefault(m.user_id, []).append(p)
    absent_day = D("2026-09-03")  # Karthik writes no update that Thursday → derived ABSENT (provisional)
    for key, u in users.items():
        projs = memberships.get(u.id)
        if not projs:
            continue
        leave_days = _leave_days_for(db, u.id)
        for wi, ws in enumerate(weeks):
            if u.hire_date and u.hire_date > ws + timedelta(days=4):
                continue
            ts = ts_svc.get_or_create_timesheet(db, u.id, ws)
            if db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).count() or ts.status != "draft":
                continue
            entries = []
            for i in range(5):
                d = ws + timedelta(days=i)
                if d >= TODAY or (u.hire_date and d < u.hire_date):
                    continue
                if leave_days.get(d) == "full" or (key == "karthik.reddy" and d == absent_day):
                    continue
                proj = projs[(i + wi) % len(projs)]
                note = NOTE_TEMPLATES[(i + wi + len(key)) % len(NOTE_TEMPLATES)].format(p=proj.code, a=AREAS[(i + wi) % len(AREAS)])
                entries.append({"project_id": proj.id, "date": d, "hours": 0,
                                "day_type": "half" if leave_days.get(d) == "half" else "full", "note": note})
            if not entries:
                continue
            ts_svc.save_entries(db, ts, entries, u.id)
            approver = u.manager_id or admin.id
            if wi == 0:                       # two weeks ago: submitted and approved (locked)
                ts_svc.submit(db, ts, u.id)
                ts_svc.decide(db, ts, approver, "approve", "Looks good, thanks.")
            elif wi == 1:                     # last week: submitted, awaiting the manager (one returned)
                ts_svc.submit(db, ts, u.id)
                if key == "aditya.sharma":
                    ts_svc.decide(db, ts, approver, "return", "Please add the Thursday update — it only says 'testing'.")
            # wi == 2: current week stays draft


def seed_attendance(db, users: dict, admin: User):
    start = monday(TODAY) - timedelta(weeks=2)
    result = derive_window(db, start=start, end=TODAY - timedelta(days=1))
    # One HR override — the logged exception the register allows.
    row = first(db, AttendanceDay, user_id=users["meera.krishnan"].id, day=D("2026-08-26"))
    if row and row.decided_by != "override":
        row.status, row.decided_by, row.provisional = "present", "override", False
        row.override_reason = "Full-day client visit at Nexus Retail — no daily update written."
        row.override_by = users["divya.menon"].id
        db.commit()
    return result


# ═══════════════════════════════════════════════════════════════════════════
# 4. Notifications (in-app only; no email delivery)
# ═══════════════════════════════════════════════════════════════════════════
def seed_notifications(db, users: dict):
    def add(u, kind, title, body, entity_type=None, entity_id=None):
        if not first(db, Notification, user_id=u.id, kind=kind, title=title):
            db.add(Notification(user_id=u.id, kind=kind, title=title, body=body,
                                entity_type=entity_type, entity_id=entity_id))

    for r in db.query(LeaveRequest).filter(LeaveRequest.status == "pending").all():
        appl = db.get(User, r.user_id)
        approver = db.get(User, r.l1_approver_id) if r.l1_approver_id else None
        if approver:
            add(approver, "leave_pending", f"Leave to approve — {appl.name}, {r.start_date:%d %b}",
                f"{r.total_days:g} day(s) · {r.note or ''}", "leave_request", r.id)
    for r in db.query(LeaveRequest).filter(LeaveRequest.status.in_(("approved", "rejected"))).all():
        add(db.get(User, r.user_id), f"leave_{r.status}", f"Leave {r.status} — {r.start_date:%d %b}",
            f"{r.total_days:g} day(s)", "leave_request", r.id)
    for t in db.query(Timesheet).filter(Timesheet.status == "submitted").all():
        if t.approver_id:
            emp = db.get(User, t.user_id)
            add(db.get(User, t.approver_id), "timesheet_pending", f"Timesheet to review — {emp.name}, week of {t.period_start:%d %b}",
                f"{t.total_days:g} day(s) logged", "timesheet", t.id)
    for t in db.query(Timesheet).filter(Timesheet.status.in_(("approved", "returned"))).all():
        add(db.get(User, t.user_id), f"timesheet_{t.status}", f"Timesheet {t.status} — week of {t.period_start:%d %b}",
            "Your manager has reviewed your week.", "timesheet", t.id)
    for u in users.values():
        add(u, "timesheet_daily_nudge", "Daily update pending — write today's note",
            "Two lines about what you did today keep your attendance derived automatically.")
    db.commit()


# ═══════════════════════════════════════════════════════════════════════════
# 5. CRM: companies, candidates, resources, deployments, JDs, interviews, BD leads
# ═══════════════════════════════════════════════════════════════════════════
COMPANIES = [
    # name, type, segment, industry, city, status, extras
    ("Nexus Retail Pvt Ltd", "client", "Enterprise", "Retail", "Mumbai", "active", {}),
    ("Helix Health Technologies", "client", "MidMarket", "Healthcare", "Bengaluru", "active", {}),
    ("Orbital Fintech Services", "client", "GCC", "Financial Services", "Hyderabad", "active", {}),
    ("Crestline Logistics", "client", "MidMarket", "Logistics", "Pune", "prospect", {}),
    ("TalentBridge Staffing Solutions", "vendor", None, "Staffing", "Noida", "active",
     dict(vendor_type="staffing", payment_terms_days=45, priority="A", spoc_name="Ramesh Gupta",
          spoc_email="ramesh.gupta@talentbridge.example.com", spoc_phone="+91 98110 22334")),
    ("Quantum Hire Consultants", "vendor", None, "Recruitment", "Gurugram", "active",
     dict(vendor_type="recruitment", commission_value=8.33, commission_unit="percent", priority="B",
          spoc_name="Neha Bansal", spoc_email="neha.bansal@quantumhire.example.com", spoc_phone="+91 98990 11223")),
]

CANDIDATES = [
    # name, email, title, company, location, stack, expertise, yoe, type, vendor, status, resource_state
    ("Vikram Singh", "vikram.singh@example.com", "Senior Java Developer", "Infosys", "Pune", ["Java", "Spring Boot", "Kafka"], "backend", 7, "MR", None, "active", "bench"),
    ("Pooja Deshmukh", "pooja.deshmukh@example.com", "React Developer", "Freelance", "Pune", ["React", "TypeScript", "Next.js"], "frontend", 4, "MR", None, "active", "bench"),
    ("Rahul Bhatt", "rahul.bhatt@example.com", "Data Engineer", "Wipro", "Hyderabad", ["Python", "Airflow", "Snowflake"], "data engineering", 5, "MR", None, "active", "training"),
    ("Kavya Ramesh", "kavya.ramesh@example.com", "Flutter Developer", "Zoho", "Chennai", ["Flutter", "Dart", "Firebase"], "mobile", 3, "MR", None, "active", "bench"),
    ("Suresh Pillai", "suresh.pillai@example.com", "SAP CPI Consultant", "TCS", "Kochi", ["SAP CPI", "SAP PI/PO", "Groovy"], "sap", 9, "V", "TalentBridge Staffing Solutions", "active", None),
    ("Anjali Gupta", "anjali.gupta@example.com", "DevOps Engineer", "Mindtree", "Bengaluru", ["AWS", "Terraform", "Kubernetes"], "devops", 6, "V", "TalentBridge Staffing Solutions", "active", None),
    ("Manish Tiwari", "manish.tiwari@example.com", "QA Automation Lead", "HCL", "Noida", ["Selenium", "Playwright", "Java"], "qa", 8, "V", "Quantum Hire Consultants", "on_hold", None),
    ("Ritika Agarwal", "ritika.agarwal@example.com", "Business Analyst", "Capgemini", "Mumbai", ["SQL", "Power BI", "Jira"], "analysis", 5, "V", "Quantum Hire Consultants", "active", None),
    ("Deepak Nambiar", "deepak.nambiar@example.com", ".NET Developer", "Cognizant", "Kochi", [".NET Core", "C#", "Azure"], "backend", 6, "V", "TalentBridge Staffing Solutions", "placed", None),
    ("Shruti Rao", "shruti.rao@example.com", "Android Developer", "Swiggy", "Bengaluru", ["Kotlin", "Jetpack Compose"], "mobile", 4, "MR", None, "rejected", None),
]


def seed_crm(db, users: dict, admin: User):
    meera, arjun, rohit, priya = users["meera.krishnan"], users["arjun.mehta"], users["rohit.verma"], users["priya.nair"]
    companies = {}
    for name, ctype, seg, industry, city, status, extra in COMPANIES:
        c = upsert(db, Company, {"name": name}, company_type=ctype, segment=seg, industry=industry, city=city,
                   country="India", status=status, owner_id=meera.id if ctype == "client" else rohit.id,
                   created_by=admin.id, website=f"https://www.{name.split()[0].lower()}.example.com",
                   primary_email=f"contact@{name.split()[0].lower()}.example.com", **extra)
        companies[name] = c
        slug = name.split()[0].lower()
        if ctype == "vendor":
            upsert(db, CompanyContact, {"company_id": c.id, "level": "L1"}, name=extra["spoc_name"],
                   email=extra["spoc_email"], phone=extra["spoc_phone"], title="Account Manager")
        else:
            upsert(db, CompanyContact, {"company_id": c.id, "email": f"cto@{slug}.example.com"},
                   full_name=f"{slug.title()} CTO", designation="CTO", role_in_deal="decision_maker", timezone="Asia/Kolkata")
    db.commit()

    cands = {}
    for name, email, title, comp, loc, stack, exp, yoe, ctype, vendor, status, res_state in CANDIDATES:
        c = upsert(db, Candidate, {"primary_email": email}, full_name=name, primary_phone=f"+91 99{secrets.randbelow(10**8):08d}",
                   current_title=title, current_company=comp, location=loc, tech_stack=stack, expertise=exp,
                   years_of_experience=yoe, status=status, candidate_type=ctype,
                   vendor_company_id=companies[vendor].id if vendor else None, talent_pool=(status == "rejected"),
                   source="vendor" if ctype == "V" else "referral", owner_id=meera.id, created_by=admin.id)
        cands[name] = c
        if res_state:
            r = first(db, Resource, candidate_id=c.id)
            if r is None:
                r = Resource(candidate_id=c.id, state=res_state, state_since=D("2026-07-01"), added_by_id=priya.id)
                db.add(r)
                db.flush()
                db.add(ResourceEvent(resource_id=r.id, event="added", actor_id=priya.id))
                if res_state == "bench":
                    db.add(ResourceEvent(resource_id=r.id, event="to_bench", reason="Cleared mock interview (8/10)", actor_id=priya.id))
    db.commit()

    # Deployments — the manual-create endpoint stores the CLIENT in vendor_company_id.
    nexus, helix, orbital = companies["Nexus Retail Pvt Ltd"], companies["Helix Health Technologies"], companies["Orbital Fintech Services"]

    def dep(cand, client, status, origin, start, end, rate, role, prev=None):
        lookup = {"candidate_id": cand.id, "billing_start": D(start), "origin": origin}
        return upsert(db, Deployment, lookup, vendor_company_id=client.id, status=status, monthly_rate=rate,
                      rate_currency="INR", role=role, work_location=client.city, onboarding_date=D(start),
                      billing_end=D(end), previous_deployment_id=prev.id if prev else None,
                      rm_owner_id=priya.id, created_by_id=admin.id)

    d1 = dep(cands["Vikram Singh"], nexus, "ended", "new", "2026-01-05", "2026-06-30", 210000, "Senior Java Developer")
    dep(cands["Vikram Singh"], nexus, "active", "extension", "2026-07-01", "2026-12-31", 225000, "Senior Java Developer", prev=d1)
    dep(cands["Suresh Pillai"], orbital, "active", "new", "2026-05-01", "2026-10-31", 260000, "SAP CPI Consultant")
    dep(cands["Anjali Gupta"], helix, "pending", "new", "2026-09-22", "2027-03-21", 190000, "DevOps Engineer")
    db.commit()

    jd1 = upsert(db, JobDescription, {"code": "JD-2026-09-01-01"}, title="Flutter Developer — Patient App",
                 client_company_id=helix.id, location="Bengaluru / Hybrid", seniority="mid", employment_type="contract",
                 rate_or_salary="₹1.6L – ₹1.9L / month", budget_monthly=190000, budget_currency="INR", priority="high",
                 positions=2, required_skills=["Flutter", "Dart", "REST APIs"], nice_to_have_skills=["Firebase", "CI/CD"],
                 years_of_experience_min=3, years_of_experience_max=6, status="open", assigned_to_user_id=meera.id,
                 handler_user_id=rohit.id, assigned_at=UTCNOW, assigned_by_id=admin.id, due_date=D("2026-09-30"),
                 created_by_id=admin.id, published_at=UTCNOW,
                 description="Build and ship the patient-facing Flutter app with the Helix product team.")
    jd2 = upsert(db, JobDescription, {"code": "JD-2026-09-08-01"}, title="Data Engineer — Retail Analytics",
                 client_company_id=nexus.id, location="Mumbai", seniority="senior", employment_type="c2h",
                 rate_or_salary="₹2.2L / month", budget_monthly=220000, budget_currency="INR", priority="medium",
                 positions=1, required_skills=["Python", "Airflow", "Snowflake", "SQL"], nice_to_have_skills=["dbt"],
                 years_of_experience_min=5, status="open", assigned_to_user_id=meera.id, handler_user_id=rohit.id,
                 assigned_at=UTCNOW, assigned_by_id=admin.id, due_date=D("2026-10-15"), created_by_id=admin.id,
                 description="Own the nightly ELT pipelines feeding Nexus Retail's analytics warehouse.")
    a1 = upsert(db, JDAssignment, {"jd_id": jd1.id, "candidate_id": cands["Kavya Ramesh"].id}, status="interviewing",
                submitted_by_id=meera.id, notes="Strong Flutter portfolio; client L1 scheduled.")
    upsert(db, JDAssignment, {"jd_id": jd2.id, "candidate_id": cands["Rahul Bhatt"].id}, status="submitted",
           submitted_by_id=meera.id, quoted_monthly_rate=200000, quoted_currency="INR")
    upsert(db, JDAssignment, {"jd_id": jd2.id, "candidate_id": cands["Ritika Agarwal"].id}, status="rejected",
           submitted_by_id=meera.id, decided_at=UTCNOW, notes="Client wants hands-on pipeline experience.")
    db.commit()

    upsert(db, Interview, {"candidate_id": cands["Kavya Ramesh"].id, "jd_id": jd1.id, "stage": "l1"},
           company_id=helix.id, status="scheduled", format="virtual", location="Google Meet",
           scheduled_at=datetime(2026, 9, 15, 5, 30, tzinfo=timezone.utc), interviewer_user_ids=[priya.id], created_by=meera.id)
    upsert(db, Interview, {"candidate_id": cands["Rahul Bhatt"].id, "jd_id": jd2.id, "stage": "screening"},
           company_id=nexus.id, status="completed", format="virtual", scheduled_at=datetime(2026, 9, 9, 9, 0, tzinfo=timezone.utc),
           completed_at=datetime(2026, 9, 9, 9, 45, tzinfo=timezone.utc), interviewer_user_ids=[priya.id, meera.id],
           score=7.5, feedback="Solid Airflow fundamentals; Snowflake exposure is lighter than the JD asks for.", created_by=meera.id)
    db.commit()

    for u in (meera, arjun, rohit):
        upsert(db, BdTeamMember, {"user_id": u.id}, added_by=admin.id)
    leads = [
        (meera, "Sanjay Kapoor", "VP Engineering", "Crestline Logistics", "Pune", "sanjay.kapoor@crestline.example.com",
         "Connected", "Attempted", "Connected", "Not Started", "2026-09-15", "Warm — wants a 2-dev pilot in Q4.", "green", "Crestline Logistics"),
        (meera, "Farah Sheikh", "Head of Digital", "Meridian Insurance", "Mumbai", "farah.sheikh@meridian.example.com",
         "Attempted", "Connected", "Not Started", "Not Started", "2026-09-12", "Asked for a capability deck.", "yellow", None),
        (meera, "Gaurav Malhotra", "CTO", "Bluepeak Edtech", "Bengaluru", "gaurav.m@bluepeak.example.com",
         "No Response", "No Response", "Attempted", "Not Started", "2026-09-19", "Third attempt; try LinkedIn again.", None, None),
        (meera, "Lakshmi Venkat", "Director – Data", "Aurora Pharma", "Hyderabad", "lakshmi.v@aurorapharma.example.com",
         "Connected", "Connected", "Connected", "Connected", "2026-09-24", "Sharing two data engineer profiles.", "blue", None),
        (arjun, "Imran Qureshi", "Founder", "Kite Mobility", "Delhi", "imran@kitemobility.example.com",
         "Not Started", "Attempted", "Not Started", "Not Started", "2026-09-14", "Cold email sent, no reply yet.", None, None),
        (arjun, "Neelam Chawla", "HR Head", "Stratus Fintech", "Gurugram", "neelam.c@stratus.example.com",
         "Rejected", "Rejected", "Not Started", "Not Started", None, "Has an existing staffing partner; revisit in 2027.", "pink", None),
        (arjun, "Tarun Sethi", "Engineering Manager", "Pinecone Analytics", "Pune", "tarun.sethi@pinecone.example.com",
         "Attempted", "Connected", "Connected", "Attempted", "2026-09-16", "Interested in Flutter contractors.", "yellow", None),
        (arjun, "Rekha Nair", "COO", "Harbourline Shipping", "Kochi", "rekha.nair@harbourline.example.com",
         "Connected", "Not Started", "Attempted", "Connected", "2026-09-30", "Follow up after their board meeting.", None, None),
    ]
    for owner, name, desig, comp, loc, email, call, mail, li, wa, fu, remarks, hl, conv in leads:
        upsert(db, BdLead, {"owner_id": owner.id, "email": email}, added_on=D("2026-08-20"), name=name, designation=desig,
               company=comp, location=loc, phone=f"+91 97{secrets.randbelow(10**8):08d}",
               linkedin_url=f"https://www.linkedin.com/in/{name.lower().replace(' ', '-')}", call_status=call,
               email_status=mail, linkedin_status=li, whatsapp_status=wa, follow_up_raw=fu, follow_up_on=D(fu) if fu else None,
               source="LinkedIn", remarks=remarks, highlight=hl, converted_company_id=companies[conv].id if conv else None)
    db.commit()


# ═══════════════════════════════════════════════════════════════════════════
def counts(db) -> dict:
    tables = ["users", "departments", "designations", "holidays", "leave_balances", "leave_ledger", "leave_requests",
              "leave_request_steps", "projects", "project_members", "timesheets", "timesheet_entries", "timesheet_steps",
              "attendance_days", "notifications", "companies", "company_contacts", "candidates", "resources",
              "resource_events", "deployments", "job_descriptions", "jd_assignments", "interviews", "bd_leads", "bd_team_members"]
    return {t: db.execute(text(f"select count(*) from {t}")).scalar() for t in tables}


def main():
    db = SessionLocal()
    try:
        dbname = db.execute(text("select current_database()")).scalar()
        print(f"current_database() = {dbname}")
        if dbname != "crm_staging":
            sys.exit("Refusing to run: connected database is not crm_staging")
        admin = first(db, User, email="admin@staging.example.com")
        assert admin, "staging admin missing"
        before = counts(db)

        users = seed_people(db, admin)
        assert not (set(u.email for u in users.values()) & PROTECTED)
        seed_holidays(db)
        types = seed_balances(db, users)
        seed_leaves(db, users, types, admin)
        seed_crm(db, users, admin)          # companies first: projects link to clients
        projects = seed_projects(db, users, admin)
        seed_timesheets(db, users, projects, admin)
        att = seed_attendance(db, users, admin)
        seed_notifications(db, users)

        after = counts(db)
        print(f"attendance derive: {att}")
        print(f"{'table':24} {'before':>7} {'after':>7}")
        for t in after:
            print(f"{t:24} {before[t]:>7} {after[t]:>7}")
        print(f"credentials written to {CREDS_PATH}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
