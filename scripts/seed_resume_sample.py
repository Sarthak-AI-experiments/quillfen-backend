"""Seed a sample resume for the House plain template.

Gives the resume analyser a ready-made, fully-populated run so the `house`
layout can be previewed (and regressions spotted) without uploading a CV and
waiting on an LLM parse. The content comes from a real data-platform CV and
exercises every branch of the template: centred header with the
"title | skills | years" strip, 9 summary bullets, 14 skill groups, 6 projects
with description / tech stack / bullets, and an education line.

Idempotent: re-running updates the existing seeded run in place rather than
piling up duplicates.

Usage:
    python -m scripts.seed_resume_sample
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.database import SessionLocal
from app.models.bench import ResumeRun
from app.models.user import User


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "resume_house_sample.json"
TEMPLATE_CODE = "house"
# Stable id so re-runs update the same row.
SEED_RUN_ID = "seed-resume-house-sample"


def main() -> None:
    resume = json.loads(FIXTURE.read_text())
    db = SessionLocal()
    try:
        actor = (
            db.query(User)
            .filter(User.active.is_(True))
            .order_by(User.created_at)
            .first()
        )

        run = db.query(ResumeRun).filter(ResumeRun.id == SEED_RUN_ID).first()
        created = run is None
        if run is None:
            run = ResumeRun(id=SEED_RUN_ID)
            db.add(run)

        run.html_template_code = TEMPLATE_CODE
        run.actor_id = actor.id if actor else None
        run.status = "succeeded"
        run.error = None
        run.score_pct = 88
        run.structured_resume = resume
        run.source_cv_filename = "Mehul_CV_DataPlatformEngineer.docx"
        run.output_filename = f"{resume.get('name', 'resume')}_{TEMPLATE_CODE}.pdf"
        run.recommendations = [
            "Quantify pipeline scale (rows/day, tenant count) in the migration project.",
            "Lead with Spark/Databricks exposure if applying to data-platform roles.",
        ]
        run.updated_at = datetime.now(timezone.utc)

        db.commit()

        exp = resume.get("experience") or []
        print("=" * 68)
        print(f"{'Created' if created else 'Updated'} sample resume run  id={SEED_RUN_ID}")
        print("=" * 68)
        print(f"  template          {TEMPLATE_CODE}")
        print(f"  candidate         {resume.get('name')} — {resume.get('title')}")
        print(f"  summary bullets   {len(resume.get('summary_bullets') or [])}")
        print(f"  skill groups      {len(resume.get('skills_grouped') or [])}")
        print(f"  projects          {len(exp)}")
        print(f"  education         {len(resume.get('education') or [])}")
        print("=" * 68)
        print("Preview it from the Resume Analyzer → My Runs, or render directly:")
        print("  python -c \"import json;from app.services.resume_renderer import render_pdf;"
              "open('/tmp/house.pdf','wb').write(render_pdf('house', "
              "json.load(open('scripts/fixtures/resume_house_sample.json'))))\"")
        print("=" * 68)
    finally:
        db.close()


if __name__ == "__main__":
    main()
