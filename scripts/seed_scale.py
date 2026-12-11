"""Generate 100k leads for perf testing. Run after `seed.py`.

Usage: python -m scripts.seed_scale [count]
"""
import sys
import uuid
import random
from datetime import datetime, timezone

from sqlalchemy import text
from app.database import SessionLocal, engine
from app.models.entity_settings import EntitySettings
from app.models.user import User


def main(count: int = 100_000) -> None:
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.email == "admin@local").first()
        if not admin:
            print("Run scripts/seed.py first.")
            sys.exit(1)

        settings = db.query(EntitySettings).filter(EntitySettings.entity_type == "lead").first()
        defs = settings.custom_field_definitions if settings else []
        by_key = {d["key"]: d for d in defs}

        statuses = ["new", "contacted", "qualified", "disqualified", "converted"]
        industries = ["SaaS", "Fintech", "Healthcare", "E-commerce", "Other"]
        channels_pool = ["Email", "LinkedIn", "Phone", "Referral"]
    finally:
        db.close()

    print(f"Inserting {count} leads...")
    batch_size = 5000
    inserted = 0
    with engine.begin() as conn:
        for batch_start in range(0, count, batch_size):
            rows = []
            for i in range(batch_start, min(batch_start + batch_size, count)):
                cf = {}
                if "company" in by_key:
                    cf[by_key["company"]["id"]] = f"Company {i}"
                if "lead_score" in by_key:
                    cf[by_key["lead_score"]["id"]] = random.randint(0, 100)
                if "industry" in by_key:
                    cf[by_key["industry"]["id"]] = random.choice(industries)
                if "channels" in by_key:
                    cf[by_key["channels"]["id"]] = random.sample(
                        channels_pool, k=random.randint(1, 3)
                    )
                if "subscribed" in by_key:
                    cf[by_key["subscribed"]["id"]] = random.random() > 0.5

                rows.append({
                    "id": str(uuid.uuid4()),
                    "full_name": f"Lead {i}",
                    "primary_email": f"lead{i}@example.com",
                    "primary_phone": f"+1555{i % 10000000:07d}",
                    "source": random.choice(["web", "referral", "cold", "import"]),
                    "status": random.choice(statuses),
                    "owner_id": admin.id,
                    "created_by": admin.id,
                    "custom_fields": cf,
                })

            conn.execute(
                text("""
                    INSERT INTO leads
                        (id, full_name, primary_email, primary_phone, source, status,
                         owner_id, created_by, custom_fields)
                    VALUES
                        (:id, :full_name, :primary_email, :primary_phone, :source, :status,
                         :owner_id, :created_by, CAST(:custom_fields AS jsonb))
                """),
                [{**r, "custom_fields": _json(r["custom_fields"])} for r in rows],
            )
            inserted += len(rows)
            print(f"  {inserted}/{count}")

    print("Done.")


def _json(obj):
    import json
    return json.dumps(obj)


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    main(n)
