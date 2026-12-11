"""End-to-end seed for the newer modules: users, attendance, projects, timesheets,
onboarding, offboarding, LMS.

Idempotent: safe to re-run. It looks up by code/email/slug and either reuses or
creates each row. Re-running resets passwords for the seed users and prints them
fresh.

Usage:
    python -m scripts.seed_all

The CRM seeds (leads, companies, candidates) are NOT touched here — run
`scripts/seed.py` separately if you want those.
"""
from __future__ import annotations

import secrets
import string
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.auth.password import hash_password
from app.models.user import User
from app.models.leave import (
    LeaveType, LeavePolicy, LeaveBalance, LeaveRequest, LeaveRequestStep, Holiday,
)
from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet, TimesheetEntry, TimesheetStep
from app.models.onboarding import (
    OnboardingDocTemplate, Onboarding, OnboardingDocument, OnboardingStep,
    CandidateInviteToken,
)
from app.models.lms import (
    LmsCategory, LmsCourse, LmsModule, LmsLesson, LmsQuiz, LmsQuizQuestion,
    LmsEnrollment, LmsLessonProgress, LmsQuizAttempt, LmsCertificate,
)
from app.services.onboarding_seed import seed_default_templates
from app.services.lms import _make_verification_code  # type: ignore[attr-defined]


# ─── Pretty-print collected credentials at the end ───────────────────────
CREDS: list[tuple[str, str, str]] = []  # (label, email, password)


def _gen_password() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(14))


# users.role was replaced by profiles (migration 0055+); map the old seed
# vocabulary onto the seeded system profiles.
_PROFILE_BY_ROLE = {
    "admin": "Administrator",
    "manager": "Manager",
    "member": "Member",
    "candidate": "Candidate",
}


def _profile_id_for_role(db: Session, role: str) -> Optional[str]:
    from app.models.permission import Profile
    name = _PROFILE_BY_ROLE.get(role, "Member")
    p = db.query(Profile).filter(Profile.name == name).first()
    return p.id if p else None


def upsert_user(
    db: Session, *, email: str, name: str, role: str,
    manager_id: Optional[str] = None, hire_date: Optional[date] = None,
    label: str,
) -> User:
    u = db.query(User).filter(User.email == email).first()
    pw = _gen_password()
    profile_id = _profile_id_for_role(db, role)
    lifecycle = "candidate" if role == "candidate" else "active"
    if u:
        u.password_hash = hash_password(pw)
        u.profile_id = profile_id
        u.lifecycle_stage = lifecycle
        u.active = True
        u.manager_id = manager_id
        if hire_date and not u.hire_date:
            u.hire_date = hire_date
    else:
        u = User(
            email=email, name=name, profile_id=profile_id,
            lifecycle_stage=lifecycle,
            password_hash=hash_password(pw), active=True,
            manager_id=manager_id, hire_date=hire_date,
        )
        db.add(u)
        db.flush()
    CREDS.append((label, email, pw))
    return u


# ─── Users ───────────────────────────────────────────────────────────────
def seed_users(db: Session) -> dict[str, User]:
    print("→ Users")
    today = date.today()
    admin = upsert_user(db, email="admin@example.dev", name="Acme Admin", role="admin",
                        hire_date=today - timedelta(days=365 * 3), label="Admin")
    manager = upsert_user(db, email="manager@example.dev", name="Maya Manager", role="manager",
                          hire_date=today - timedelta(days=365 * 2), label="Manager")
    alice = upsert_user(db, email="alice@example.dev", name="Alice Reports", role="member",
                        manager_id=manager.id, hire_date=today - timedelta(days=400), label="Member: Alice")
    bob = upsert_user(db, email="bob@example.dev", name="Bob Reports", role="member",
                      manager_id=manager.id, hire_date=today - timedelta(days=200), label="Member: Bob")
    carol = upsert_user(db, email="carol@example.dev", name="Carol Reports", role="member",
                        manager_id=manager.id, hire_date=today - timedelta(days=120), label="Member: Carol")
    candidate = upsert_user(db, email="candidate@example.dev", name="Charlie Candidate", role="candidate",
                            label="Candidate")
    db.commit()
    return {
        "admin": admin, "manager": manager,
        "alice": alice, "bob": bob, "carol": carol, "candidate": candidate,
    }


# ─── Attendance ──────────────────────────────────────────────────────────
def seed_attendance(db: Session, users: dict[str, User]) -> None:
    print("→ Attendance")
    year = date.today().year
    types_spec = [
        {"code": "CL", "name": "Casual Leave", "color": "#3b82f6", "default_annual_quota": 12,
         "kind": "leave", "accrual": "monthly"},
        {"code": "SL", "name": "Sick Leave", "color": "#ef4444", "default_annual_quota": 10,
         "kind": "leave", "accrual": "upfront", "allow_backdate": True,
         "requires_attachment_after_days": 2},
        {"code": "PL", "name": "Privilege Leave", "color": "#10b981", "default_annual_quota": 18,
         "kind": "leave", "accrual": "yearly", "carry_forward_cap": 30, "encashable": True},
        {"code": "WFH", "name": "Work From Home", "color": "#8b5cf6", "default_annual_quota": 0,
         "kind": "wfh", "accrual": "upfront"},
    ]
    types_by_code: dict[str, LeaveType] = {}
    for spec in types_spec:
        t = db.query(LeaveType).filter(LeaveType.code == spec["code"], LeaveType.deleted_at.is_(None)).first()
        if not t:
            t = LeaveType(**spec)
            db.add(t); db.flush()
        types_by_code[spec["code"]] = t

    # One simple policy per type: manager L1, no L2.
    for t in types_by_code.values():
        existing = db.query(LeavePolicy).filter(LeavePolicy.leave_type_id == t.id, LeavePolicy.active == True).first()  # noqa: E712
        if not existing:
            db.add(LeavePolicy(leave_type_id=t.id, l1_approver_kind="manager", l2_required=False, active=True))

    # Balances for everyone with a real role (admin/manager/members) so each
    # signed-in account sees something on /admin/attendance.
    for u in (users["admin"], users["manager"], users["alice"], users["bob"], users["carol"]):
        for t in types_by_code.values():
            bal = db.query(LeaveBalance).filter(
                LeaveBalance.user_id == u.id, LeaveBalance.leave_type_id == t.id, LeaveBalance.year == year,
            ).first()
            if not bal:
                db.add(LeaveBalance(user_id=u.id, leave_type_id=t.id, year=year,
                                    entitled=t.default_annual_quota, used=0, pending=0))

    # Holiday
    if not db.query(Holiday).filter(Holiday.date == date(year, 12, 25)).first():
        db.add(Holiday(name="Christmas Day", date=date(year, 12, 25), optional=False))

    db.commit()

    # Sample leave requests — one pending, one approved
    cl = types_by_code["CL"]
    pl = types_by_code["PL"]

    if not db.query(LeaveRequest).filter(LeaveRequest.user_id == users["alice"].id).first():
        # Pending
        start = date.today() + timedelta(days=10)
        end = start + timedelta(days=2)
        r = LeaveRequest(
            user_id=users["alice"].id, leave_type_id=cl.id,
            start_date=start, end_date=end, total_days=3.0, note="Family wedding",
            status="pending", current_step="l1",
            l1_approver_id=users["manager"].id,
        )
        db.add(r); db.flush()
        db.add(LeaveRequestStep(request_id=r.id, step="applied", actor_id=users["alice"].id))
        bal = db.query(LeaveBalance).filter(
            LeaveBalance.user_id == users["alice"].id, LeaveBalance.leave_type_id == cl.id, LeaveBalance.year == year,
        ).first()
        if bal:
            bal.pending = float(bal.pending) + 3.0

    if not db.query(LeaveRequest).filter(LeaveRequest.user_id == users["bob"].id).first():
        # Approved
        start = date.today() - timedelta(days=15)
        end = start
        r = LeaveRequest(
            user_id=users["bob"].id, leave_type_id=pl.id,
            start_date=start, end_date=end, total_days=1.0, note="Personal day",
            status="approved", current_step="done",
            l1_approver_id=users["manager"].id,
            decided_at=datetime.now(timezone.utc) - timedelta(days=20),
        )
        db.add(r); db.flush()
        db.add(LeaveRequestStep(request_id=r.id, step="applied", actor_id=users["bob"].id))
        db.add(LeaveRequestStep(request_id=r.id, step="l1_approved", actor_id=users["manager"].id))
        bal = db.query(LeaveBalance).filter(
            LeaveBalance.user_id == users["bob"].id, LeaveBalance.leave_type_id == pl.id, LeaveBalance.year == year,
        ).first()
        if bal:
            bal.used = float(bal.used) + 1.0

    db.commit()


# ─── Projects ────────────────────────────────────────────────────────────
def seed_projects(db: Session, users: dict[str, User]) -> dict[str, Project]:
    print("→ Projects")
    specs = [
        {"code": "INITRODE", "name": "Initrode Engagement", "color": "#3b82f6", "billable": True,
         "default_hourly_rate": 120, "status": "active"},
        {"code": "INTERNAL", "name": "Internal Improvements", "color": "#10b981", "billable": False,
         "status": "active"},
    ]
    out: dict[str, Project] = {}
    for spec in specs:
        p = db.query(Project).filter(Project.code == spec["code"], Project.deleted_at.is_(None)).first()
        if not p:
            p = Project(**spec)
            db.add(p); db.flush()
        out[spec["code"]] = p

    # Memberships: admin + manager (lead) + 3 members on both projects.
    # Admin is added so signed-in admin sees themselves on the project list.
    for project in out.values():
        for u, role in [
            (users["admin"], "lead"),
            (users["manager"], "lead"),
            (users["alice"], "member"),
            (users["bob"], "member"),
            (users["carol"], "member"),
        ]:
            m = db.query(ProjectMember).filter(
                ProjectMember.project_id == project.id, ProjectMember.user_id == u.id,
            ).first()
            if not m:
                db.add(ProjectMember(
                    project_id=project.id, user_id=u.id, role=role,
                    allocation_pct=50 if role == "member" else None,
                    assigned_by_id=users["admin"].id,
                ))
    db.commit()
    return out


# ─── Timesheets ──────────────────────────────────────────────────────────
def _monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def seed_timesheets(db: Session, users: dict[str, User], projects: dict[str, Project]) -> None:
    print("→ Timesheets")
    week_start = _monday_of(date.today())
    for u in (users["admin"], users["manager"], users["alice"], users["bob"], users["carol"]):
        ts = db.query(Timesheet).filter(
            Timesheet.user_id == u.id, Timesheet.period_start == week_start, Timesheet.deleted_at.is_(None),
        ).first()
        if not ts:
            ts = Timesheet(
                user_id=u.id, period_start=week_start, period_end=week_start + timedelta(days=6),
                status="draft", total_hours=0,
            )
            db.add(ts); db.flush()
            db.add(TimesheetStep(timesheet_id=ts.id, step="created", actor_id=u.id))
            # 4 entries: 2 days × 2 projects
            total = 0.0
            for day_off in (0, 1):  # Mon, Tue
                d = week_start + timedelta(days=day_off)
                for code, hours in [("INITRODE", 5.0), ("INTERNAL", 3.0)]:
                    db.add(TimesheetEntry(
                        timesheet_id=ts.id, project_id=projects[code].id,
                        date=d, hours=hours, billable=projects[code].billable,
                    ))
                    total += hours
            ts.total_hours = total
    db.commit()


# ─── Onboarding ──────────────────────────────────────────────────────────
def seed_onboarding(db: Session, users: dict[str, User]) -> None:
    print("→ Onboarding (templates + Charlie's onboarding)")
    seed_default_templates(db)  # idempotent — adds onboarding + offboarding templates

    # Onboarding for the candidate
    candidate = users["candidate"]
    ob = db.query(Onboarding).filter(
        Onboarding.candidate_user_id == candidate.id, Onboarding.kind == "onboarding",
        Onboarding.deleted_at.is_(None),
    ).first()
    if not ob:
        ob = Onboarding(
            candidate_user_id=candidate.id, hr_owner_id=users["admin"].id,
            kind="onboarding",
            role_title="Software Engineer", department="Engineering",
            start_date=date.today() + timedelta(days=14),
            due_date=date.today() + timedelta(days=20),
            status="started", invited_at=datetime.now(timezone.utc),
            started_at=datetime.now(timezone.utc),
        )
        db.add(ob); db.flush()
        db.add(OnboardingStep(onboarding_id=ob.id, step="created", actor_id=users["admin"].id))
        db.add(OnboardingStep(onboarding_id=ob.id, step="invited", actor_id=users["admin"].id))
        db.add(OnboardingStep(onboarding_id=ob.id, step="started", actor_id=candidate.id))

    # Generate a usable invite link for Charlie
    tok_row = db.query(CandidateInviteToken).filter(
        CandidateInviteToken.candidate_user_id == candidate.id,
        CandidateInviteToken.consumed_at.is_(None),
    ).first()
    if not tok_row:
        tok = CandidateInviteToken(
            candidate_user_id=candidate.id, onboarding_id=ob.id,
            token=secrets.token_urlsafe(32),
            expires_at=datetime.now(timezone.utc) + timedelta(days=14),
        )
        db.add(tok)
    db.commit()


# ─── Offboarding ─────────────────────────────────────────────────────────
def seed_offboarding(db: Session, users: dict[str, User]) -> None:
    print("→ Offboarding (Carol)")
    carol = users["carol"]
    ob = db.query(Onboarding).filter(
        Onboarding.candidate_user_id == carol.id, Onboarding.kind == "offboarding",
        Onboarding.deleted_at.is_(None),
    ).first()
    if not ob:
        ob = Onboarding(
            candidate_user_id=carol.id, hr_owner_id=users["admin"].id,
            kind="offboarding",
            last_working_day=date.today() + timedelta(days=30),
            status="started", invited_at=datetime.now(timezone.utc),
            started_at=datetime.now(timezone.utc),
            notes="Resigned amicably; pursuing higher studies.",
        )
        db.add(ob); db.flush()
        db.add(OnboardingStep(onboarding_id=ob.id, step="created", actor_id=users["admin"].id,
                              note="Offboarding initiated"))
        db.add(OnboardingStep(onboarding_id=ob.id, step="started", actor_id=users["admin"].id))
        db.commit()


# ─── LMS ─────────────────────────────────────────────────────────────────
def seed_lms(db: Session, users: dict[str, User]) -> None:
    print("→ LMS (categories, course, lessons, quiz, enrollments)")

    # Categories
    cat_compliance = db.query(LmsCategory).filter(LmsCategory.slug == "compliance").first()
    if not cat_compliance:
        cat_compliance = LmsCategory(name="Compliance", slug="compliance", color="#ef4444")
        db.add(cat_compliance); db.flush()
    cat_eng = db.query(LmsCategory).filter(LmsCategory.slug == "engineering").first()
    if not cat_eng:
        cat_eng = LmsCategory(name="Engineering", slug="engineering", color="#3b82f6")
        db.add(cat_eng); db.flush()

    # Course
    course = db.query(LmsCourse).filter(LmsCourse.code == "SEC-101", LmsCourse.deleted_at.is_(None)).first()
    if not course:
        course = LmsCourse(
            code="SEC-101", title="Security Awareness 101",
            description="Spot phishing, handle credentials, report incidents.",
            category_id=cat_compliance.id, tags=["mandatory", "compliance"],
            visibility="published", difficulty="beginner",
            estimated_minutes=20, pass_threshold_pct=70,
            max_attempts=3, cooldown_hours=24, issues_certificate=True,
            author_id=users["admin"].id,
            published_at=datetime.now(timezone.utc),
        )
        db.add(course); db.flush()

    # Modules + lessons
    if not db.query(LmsModule).filter(LmsModule.course_id == course.id).first():
        m1 = LmsModule(course_id=course.id, title="Phishing", description="Recognise and report.", order=0)
        m2 = LmsModule(course_id=course.id, title="Credentials", description="Passwords + 2FA.", order=1)
        db.add_all([m1, m2]); db.flush()

        l1 = LmsLesson(module_id=m1.id, title="What is phishing?", type="text", order=0,
                       body=("# What is phishing?\n\nAttackers impersonate trusted senders to steal info.\n\n"
                             "Common signs: urgency, unfamiliar links, attachments you didn't expect."),
                       duration_seconds=180)
        l2 = LmsLesson(module_id=m1.id, title="Phishing examples (link)", type="link", order=1,
                       external_url="https://en.wikipedia.org/wiki/Phishing")
        l3 = LmsLesson(module_id=m2.id, title="Strong passwords", type="text", order=0,
                       body="Use a password manager. Never reuse passwords across services.")
        db.add_all([l1, l2, l3]); db.flush()

        # Quiz lesson
        quiz = LmsQuiz(title="Phishing & credentials check",
                       description="Quick check on the basics.",
                       pass_threshold_pct=70, time_limit_minutes=10,
                       randomize_questions=False, randomize_answers=False, show_feedback="end")
        db.add(quiz); db.flush()

        questions = [
            LmsQuizQuestion(
                quiz_id=quiz.id, type="single_choice", order=0, points=1,
                prompt="Which of these is the strongest sign of a phishing email?",
                explanation="Suspicious links + urgency are classic.",
                choices=[
                    {"id": "a", "text": "Personalised greeting", "correct": False},
                    {"id": "b", "text": "Urgent request to click an unfamiliar link", "correct": True},
                    {"id": "c", "text": "Sent during business hours", "correct": False},
                ],
            ),
            LmsQuizQuestion(
                quiz_id=quiz.id, type="multi_choice", order=1, points=2,
                prompt="Which of these are good password habits?",
                explanation="Reuse and 'simple' are the bad ones.",
                choices=[
                    {"id": "a", "text": "Use a password manager", "correct": True},
                    {"id": "b", "text": "Reuse the same password everywhere", "correct": False},
                    {"id": "c", "text": "Enable 2FA when available", "correct": True},
                    {"id": "d", "text": "Pick something memorable like 'Password123'", "correct": False},
                ],
            ),
            LmsQuizQuestion(
                quiz_id=quiz.id, type="true_false", order=2, points=1,
                prompt="It's safe to click links in unsolicited emails as long as the sender's name looks familiar.",
                choices=[
                    {"id": "true", "text": "True", "correct": False},
                    {"id": "false", "text": "False", "correct": True},
                ],
                explanation="Senders can be spoofed; verify out-of-band.",
            ),
        ]
        db.add_all(questions); db.flush()

        l4 = LmsLesson(module_id=m2.id, title="Final quiz", type="quiz", order=1,
                       quiz_id=quiz.id, duration_seconds=600)
        db.add(l4)

    db.commit()

    # Enroll admin + manager + 3 members so every account sees an enrollment in /admin/learn.
    for u in (users["admin"], users["manager"], users["alice"], users["bob"], users["carol"]):
        e = db.query(LmsEnrollment).filter(
            LmsEnrollment.user_id == u.id, LmsEnrollment.course_id == course.id,
            LmsEnrollment.deleted_at.is_(None),
        ).first()
        if not e:
            e = LmsEnrollment(
                user_id=u.id, course_id=course.id,
                assigned_by_id=users["admin"].id,
                due_date=date.today() + timedelta(days=14),
            )
            db.add(e); db.flush()

    # Bob completed → cert
    bob_e = db.query(LmsEnrollment).filter(
        LmsEnrollment.user_id == users["bob"].id, LmsEnrollment.course_id == course.id,
    ).first()
    if bob_e and bob_e.status != "completed":
        bob_e.status = "completed"
        bob_e.started_at = datetime.now(timezone.utc) - timedelta(days=2)
        bob_e.completed_at = datetime.now(timezone.utc) - timedelta(days=1)
        bob_e.score_pct = 90
        bob_e.attempts_used = 1
        # Mark every lesson complete for Bob
        lessons = (
            db.query(LmsLesson).join(LmsModule, LmsLesson.module_id == LmsModule.id)
            .filter(LmsModule.course_id == course.id).all()
        )
        for l in lessons:
            existing = db.query(LmsLessonProgress).filter(
                LmsLessonProgress.enrollment_id == bob_e.id, LmsLessonProgress.lesson_id == l.id,
            ).first()
            if not existing:
                db.add(LmsLessonProgress(
                    enrollment_id=bob_e.id, lesson_id=l.id,
                    completed_at=datetime.now(timezone.utc) - timedelta(days=1),
                ))
        # Cert
        cert = db.query(LmsCertificate).filter(LmsCertificate.enrollment_id == bob_e.id).first()
        if not cert:
            db.add(LmsCertificate(
                enrollment_id=bob_e.id, user_id=bob_e.user_id, course_id=bob_e.course_id,
                verification_code=_make_verification_code(),
            ))
    db.commit()


# ─── Driver ──────────────────────────────────────────────────────────────
def main() -> None:
    db = SessionLocal()
    try:
        users = seed_users(db)
        seed_attendance(db, users)
        projects = seed_projects(db, users)
        seed_timesheets(db, users, projects)
        seed_onboarding(db, users)
        seed_offboarding(db, users)
        seed_lms(db, users)
    finally:
        db.close()

    # Print credentials
    print()
    print("=" * 72)
    print("Seed complete. Sign in at http://localhost:3000/login")
    print("=" * 72)
    width = max(len(label) for label, _, _ in CREDS) + 2
    for label, email, pw in CREDS:
        print(f"  {label.ljust(width)} {email:30s}  {pw}")
    print("=" * 72)
    print("Notes:")
    print("  - Charlie (candidate) uses /onboarding/accept?token=<TOK> first.")
    print("    Run this query to see his token:")
    print("      SELECT token FROM candidate_invite_tokens "
          "WHERE consumed_at IS NULL ORDER BY created_at DESC LIMIT 1;")
    print("  - Bob has a completed Security Awareness 101 with a downloadable cert.")
    print("  - Alice has a pending CL request → Maya (manager) sees it in /admin/attendance/team.")
    print("  - Carol is being offboarded → admin sees it in /admin/offboarding.")
    print("=" * 72)


if __name__ == "__main__":
    main()
