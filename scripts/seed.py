"""Seed an admin + sample users + sample lead custom fields + a few leads.

Usage: python -m scripts.seed
"""
import uuid
from datetime import datetime, timezone

from app.database import SessionLocal
from app.models.user import User
from app.models.entity_settings import EntitySettings
from app.models.lead import Lead
from app.models.company import Company
from app.models.candidate import Candidate, CandidateEngagement
from app.models.interview import Interview
from app.auth.password import hash_password


SAMPLE_FIELDS = [
    {"key": "company", "label": "Company", "type": "text"},
    {"key": "title", "label": "Title", "type": "text"},
    {"key": "lead_score", "label": "Lead Score", "type": "number"},
    {"key": "industry", "label": "Industry", "type": "single_select",
     "options": ["SaaS", "Fintech", "Healthcare", "E-commerce", "Other"]},
    {"key": "channels", "label": "Channels", "type": "multi_select",
     "options": ["Email", "LinkedIn", "Phone", "Referral"]},
    {"key": "subscribed", "label": "Subscribed", "type": "checkbox"},
    {"key": "next_followup", "label": "Next Follow-up", "type": "date"},
    {"key": "linkedin", "label": "LinkedIn", "type": "url"},
]


def main() -> None:
    db = SessionLocal()
    try:
        # Users
        if not db.query(User).filter(User.email == "admin@local").first():
            db.add(User(
                email="admin@local",
                name="Admin",
                password_hash=hash_password("admin1234"),
                role="admin",
            ))
        if not db.query(User).filter(User.email == "manager@local").first():
            db.add(User(
                email="manager@local",
                name="Manager",
                password_hash=hash_password("manager1234"),
                role="manager",
            ))
        if not db.query(User).filter(User.email == "member@local").first():
            db.add(User(
                email="member@local",
                name="Member",
                password_hash=hash_password("member1234"),
                role="member",
            ))
        db.commit()

        # Custom field definitions for leads
        settings = db.query(EntitySettings).filter(EntitySettings.entity_type == "lead").first()
        if not settings:
            settings = EntitySettings(entity_type="lead", custom_field_definitions=[])
            db.add(settings)
            db.commit()
            db.refresh(settings)

        existing_keys = {d["key"] for d in settings.custom_field_definitions or []}
        defs = list(settings.custom_field_definitions or [])
        next_order = len(defs)
        for f in SAMPLE_FIELDS:
            if f["key"] in existing_keys:
                continue
            defs.append({
                "id": str(uuid.uuid4()),
                "key": f["key"],
                "label": f["label"],
                "type": f["type"],
                "options": f.get("options"),
                "config": {},
                "required": False,
                "order": next_order,
                "archived": False,
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            next_order += 1
        settings.custom_field_definitions = defs
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(settings, "custom_field_definitions")
        db.commit()

        # A few sample leads
        if db.query(Lead).count() == 0:
            admin = db.query(User).filter(User.email == "admin@local").first()
            field_by_key = {d["key"]: d for d in defs}
            for i in range(5):
                cf = {
                    field_by_key["company"]["id"]: f"Initrode {i}",
                    field_by_key["title"]["id"]: "VP Sales",
                    field_by_key["lead_score"]["id"]: 50 + i * 10,
                    field_by_key["industry"]["id"]: "SaaS",
                    field_by_key["channels"]["id"]: ["Email", "LinkedIn"],
                    field_by_key["subscribed"]["id"]: True,
                }
                db.add(Lead(
                    full_name=f"Sample Lead {i}",
                    primary_email=f"lead{i}@example.com",
                    primary_phone=f"+1-555-010{i:02d}",
                    source="seed",
                    status="new",
                    owner_id=admin.id,
                    created_by=admin.id,
                    custom_fields=cf,
                ))
            db.commit()

        # Phase 2 sample data
        admin = db.query(User).filter(User.email == "admin@local").first()
        if db.query(Company).count() == 0:
            vendor = Company(
                company_type="vendor", name="Initrode Staffing",
                website="https://initrodestaffing.example.com",
                primary_email="contact@initrodestaffing.example.com",
                city="Mumbai", country="IN", status="active",
                owner_id=admin.id, created_by=admin.id,
            )
            client = Company(
                company_type="client", name="BigCo Inc",
                website="https://bigco.example.com",
                primary_email="hr@bigco.example.com",
                city="San Francisco", country="US", status="active",
                owner_id=admin.id, created_by=admin.id,
            )
            db.add_all([vendor, client])
            db.commit()

            cand = Candidate(
                full_name="Jane Doe", primary_email="jane@example.com",
                primary_phone="+1-555-2000", current_title="Senior Engineer",
                current_company="StartupCo", location="Remote", status="active",
                source="referral", owner_id=admin.id, created_by=admin.id,
            )
            db.add(cand)
            db.commit()

            db.add(CandidateEngagement(
                candidate_id=cand.id, company_id=vendor.id,
                engagement_type="vendor_submission",
                role_title="Senior Engineer", status="active",
                created_by=admin.id,
            ))
            db.add(CandidateEngagement(
                candidate_id=cand.id, company_id=client.id,
                engagement_type="client_pursuit",
                role_title="Senior Engineer", status="active",
                created_by=admin.id,
            ))
            db.add(Interview(
                candidate_id=cand.id, company_id=client.id,
                stage="screening", status="completed",
                score=4.0, feedback="Strong fundamentals.",
                created_by=admin.id,
            ))
            db.commit()

        print("Seed complete.")
        print("  admin@local / admin1234")
        print("  manager@local / manager1234")
        print("  member@local / member1234")
    finally:
        db.close()


if __name__ == "__main__":
    main()
