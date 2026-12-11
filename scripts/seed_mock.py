"""Seed lots of believable mock data across all entities.

Run after `scripts.seed`. Idempotent at row-count level: it only adds rows
when the entity has fewer than the target counts, so re-running won't keep
piling up duplicates.

Usage: python -m scripts.seed_mock
"""
import random
from datetime import datetime, timedelta, timezone

from app.database import SessionLocal
from app.models.user import User
from app.models.lead import Lead
from app.models.company import Company
from app.models.candidate import Candidate
from app.models.task import Task
from app.models.meeting import Meeting
from app.models.cadence import Cadence


random.seed(42)

FIRST = ["Alex", "Priya", "Marcus", "Sara", "Jin", "Olivia", "Diego", "Maya",
         "Kenji", "Aisha", "Lucas", "Nora", "Ravi", "Emma", "Tom", "Zara",
         "Ethan", "Yuki", "Ben", "Lila"]
LAST  = ["Patel", "Chen", "Brooks", "Garcia", "Khan", "Rossi", "Müller",
         "Tanaka", "Singh", "Hughes", "Ortiz", "Cohen", "Park", "Silva",
         "Nguyen", "Wright"]
COMPANIES = ["Initrode", "Globex", "Initech", "Umbrella", "Hooli", "Pied Piper",
             "Wayne Industries", "Stark Industries", "Massive Dynamic",
             "Tyrell", "Soylent", "Cyberdyne", "Aperture", "Black Mesa",
             "Weyland", "Nakatomi", "Vandelay", "Vehement Capital",
             "Strickland Propane", "Krusty Krab"]
TITLES = ["VP Sales", "Account Executive", "Engineering Manager",
          "Senior Engineer", "Director of Ops", "CTO", "CFO", "Head of HR",
          "Designer", "Product Manager", "Recruiter", "Solutions Architect"]
CITIES = [("Mumbai", "IN"), ("Bangalore", "IN"), ("Delhi", "IN"),
          ("San Francisco", "US"), ("New York", "US"), ("Austin", "US"),
          ("London", "GB"), ("Berlin", "DE"), ("Singapore", "SG"),
          ("Toronto", "CA"), ("Sydney", "AU"), ("Dubai", "AE")]
SOURCES = ["LinkedIn", "Referral", "Inbound", "Cold outreach", "Conference",
           "Webinar", "Partner"]
LEAD_STATUS = ["new", "contacted", "qualified", "disqualified", "converted"]
TASK_STATUS = ["todo", "in_progress", "blocked", "done", "cancelled"]
TASK_PRIORITY = ["low", "normal", "high", "urgent"]
CAND_STATUS = ["active", "on_hold", "placed", "rejected", "withdrawn"]
COMPANY_STATUS = ["active", "inactive", "prospect"]


def name() -> tuple[str, str, str]:
    f, l = random.choice(FIRST), random.choice(LAST)
    return f, l, f"{f.lower()}.{l.lower()}@example.com"


def phone() -> str:
    return f"+1-555-{random.randint(1000, 9999)}"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def maybe_due() -> datetime | None:
    if random.random() < 0.2:
        return None
    days = random.randint(-7, 30)
    return now_utc() + timedelta(days=days, hours=random.randint(0, 23))


def seed_users_more(db, admin_id: str) -> list[str]:
    """Add a handful of realistic users so 'assignee' isn't always Admin."""
    extras = [
        ("Priya Patel",   "priya@example.local",   "member"),
        ("Marcus Brooks", "marcus@example.local",  "member"),
        ("Sara Khan",     "sara@example.local",    "manager"),
        ("Jin Tanaka",    "jin@example.local",     "member"),
    ]
    from app.auth.password import hash_password
    ids = [admin_id]
    for nm, em, role in extras:
        u = db.query(User).filter(User.email == em).first()
        if not u:
            u = User(name=nm, email=em, role=role,
                    password_hash=hash_password("password"))
            db.add(u)
            db.flush()
        ids.append(u.id)
    db.commit()
    return ids


def seed_leads(db, owners: list[str], target=30) -> int:
    have = db.query(Lead).count()
    need = max(0, target - have)
    for _ in range(need):
        f, l, em = name()
        city, country = random.choice(CITIES)
        owner = random.choice(owners)
        db.add(Lead(
            full_name=f"{f} {l}",
            primary_email=em,
            primary_phone=phone(),
            status=random.choice(LEAD_STATUS),
            source=random.choice(SOURCES),
            notes=f"Contact at {random.choice(COMPANIES)} in {city}",
            owner_id=owner, created_by=owner,
            custom_fields={},
        ))
    db.commit()
    return need


def seed_companies(db, owners: list[str], vendors=15, clients=15) -> int:
    added = 0
    for kind, target in (("vendor", vendors), ("client", clients)):
        have = db.query(Company).filter(Company.company_type == kind).count()
        need = max(0, target - have)
        for i in range(need):
            base = random.choice(COMPANIES)
            suffix = random.choice([" Labs", " Ventures", " Group", " Inc", " Co", ""])
            city, country = random.choice(CITIES)
            owner = random.choice(owners)
            db.add(Company(
                company_type=kind,
                name=f"{base}{suffix} {i + have}",
                website=f"https://{base.lower().replace(' ', '')}{i+have}.example.com",
                primary_email=f"hello@{base.lower().replace(' ', '')}{i+have}.example.com",
                primary_phone=phone(),
                city=city, country=country,
                status=random.choice(COMPANY_STATUS),
                notes=f"{kind.title()} relationship since {2020 + random.randint(0,5)}",
                owner_id=owner, created_by=owner,
                custom_fields={},
            ))
            added += 1
    db.commit()
    return added


def seed_candidates(db, owners: list[str], target=25) -> int:
    have = db.query(Candidate).count()
    need = max(0, target - have)
    for _ in range(need):
        f, l, em = name()
        city, _ = random.choice(CITIES)
        owner = random.choice(owners)
        db.add(Candidate(
            full_name=f"{f} {l}",
            primary_email=em,
            primary_phone=phone(),
            current_title=random.choice(TITLES),
            current_company=random.choice(COMPANIES),
            location=city,
            status=random.choice(CAND_STATUS),
            source=random.choice(SOURCES),
            notes="Open to remote.",
            owner_id=owner, created_by=owner,
            custom_fields={},
        ))
    db.commit()
    return need


def seed_tasks(db, owners: list[str], target=50) -> int:
    have = db.query(Task).count()
    need = max(0, target - have)
    leads = db.query(Lead).all()
    cands = db.query(Candidate).all()
    comps = db.query(Company).all()
    titles = [
        "Follow up via email", "Schedule intro call", "Send pricing deck",
        "Prepare offer letter", "Reference check", "Pipeline review",
        "Demo scheduled", "Contract review", "Onboarding kickoff",
        "Renewal discussion", "Proposal draft", "Internal sync",
    ]
    for _ in range(need):
        owner = random.choice(owners)
        kind = random.choice(["lead", "company", "candidate", None, None])
        eid: str | None = None
        if kind == "lead" and leads:
            eid = random.choice(leads).id
        elif kind == "company" and comps:
            eid = random.choice(comps).id
        elif kind == "candidate" and cands:
            eid = random.choice(cands).id
        else:
            kind = None
        db.add(Task(
            title=random.choice(titles),
            description=None,
            status=random.choice(TASK_STATUS),
            priority=random.choice(TASK_PRIORITY),
            due_at=maybe_due(),
            assignee_id=random.choice(owners),
            originator_id=owner,
            entity_type=kind,
            entity_id=eid,
            custom_fields={},
        ))
    db.commit()
    return need


def seed_meetings(db, owners: list[str], target=10) -> int:
    have = db.query(Meeting).count()
    need = max(0, target - have)
    leads = db.query(Lead).all()
    cands = db.query(Candidate).all()
    titles = ["Discovery call", "Demo", "Pricing discussion",
              "Technical deep-dive", "Stakeholder intro", "Quarterly review"]
    for _ in range(need):
        when = now_utc() + timedelta(days=random.randint(-3, 14),
                                     hours=random.randint(9, 17))
        organizer = random.choice(owners)
        kind = random.choice(["lead", "candidate", None])
        eid = None
        if kind == "lead" and leads:
            eid = random.choice(leads).id
        elif kind == "candidate" and cands:
            eid = random.choice(cands).id
        else:
            kind = None
        db.add(Meeting(
            title=random.choice(titles),
            start_at=when,
            end_at=when + timedelta(minutes=30),
            organizer_id=organizer,
            entity_type=kind,
            entity_id=eid,
        ))
    db.commit()
    return need


def seed_cadences(db, owners: list[str], target=4) -> int:
    have = db.query(Cadence).count()
    need = max(0, target - have)
    raw = [
        ("Outbound — SaaS founders", [
            (0, "Quick intro",   "Hey {{first_name}}, ..."),
            (3, "Following up",  "Circling back..."),
            (7, "Last note",     "Closing the loop..."),
        ]),
        ("Re-engage cold leads", [
            (0, "Still interested?", "Hey {{first_name}}..."),
        ]),
        ("Candidate nurture", [
            (0,  "Welcome",  "Thanks for applying."),
            (14, "Update",   "Where things stand."),
        ]),
        ("Renewal — 60 day window", [
            (0,  "60-day check-in", "Quick renewal note."),
            (30, "30 days out",     "Renewal options."),
        ]),
    ]
    for nm, items in raw[:need]:
        steps = [
            {
                "order": i,
                "kind": "email",
                "delay_days": delay,
                "subject_template": subject,
                "body_template": body,
            }
            for i, (delay, subject, body) in enumerate(items)
        ]
        owner = random.choice(owners)
        db.add(Cadence(
            name=nm,
            description=f"Auto-seeded cadence: {nm}",
            steps=steps,
            status="active",
            created_by=owner,
        ))
    db.commit()
    return need


def main() -> None:
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.email == "admin@local.dev").first() \
                or db.query(User).filter(User.email == "admin@local").first()
        if not admin:
            print("Run scripts.seed first to create the admin user.")
            return
        owners = seed_users_more(db, admin.id)

        added = {
            "leads":      seed_leads(db, owners),
            "companies":  seed_companies(db, owners),
            "candidates": seed_candidates(db, owners),
            "tasks":      seed_tasks(db, owners),
            "meetings":   seed_meetings(db, owners),
            "cadences":   seed_cadences(db, owners),
        }
        print("Mock seed complete. Added:")
        for k, v in added.items():
            print(f"  {k:11s} +{v}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
