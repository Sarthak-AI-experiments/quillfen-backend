"""New-requirement intake automations (AUT-26 / AUT-27).

Runs in a daemon thread right after a requirement is created:
  1. AUT-26 — if a description was pasted but skills/YOE/seniority are empty,
     extract them with the LLM (same provider dispatch as the Resume Analyser:
     Bedrock Nova by default, Gemini only when LLM_PROVIDER=gemini) and fill
     ONLY the empty fields. Human edits always win later.
  2. AUT-27 — match the (possibly just-extracted) required skills against the
     active talent pool's tech stacks and send the recruiter the top matches.

Best-effort by design: any failure is logged and swallowed — creation never
depends on this.
"""
import json
import logging
import threading

from app.config import get_settings

log = logging.getLogger(__name__)

_EXTRACT_PROMPT = """You are given a job description. Extract structured fields.
Return ONLY a JSON object with these keys (omit a key if unknown):
  "required_skills": list of up to 10 short skill strings,
  "nice_to_have_skills": list of up to 6 short skill strings,
  "years_of_experience_min": integer,
  "years_of_experience_max": integer,
  "seniority": one of "junior" | "mid" | "senior" | "lead" | "principal".

Job description:
---
{jd_text}
---"""


def kickoff_new_jd(jd_id: str) -> None:
    threading.Thread(target=process_new_jd, args=(jd_id,), daemon=True).start()


_EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "required_skills": {"type": "array", "items": {"type": "string"}},
        "nice_to_have_skills": {"type": "array", "items": {"type": "string"}},
        "years_of_experience_min": {"type": "integer"},
        "years_of_experience_max": {"type": "integer"},
        "seniority": {"type": "string",
                      "enum": ["junior", "mid", "senior", "lead", "principal"]},
    },
}


def _llm_available(settings) -> bool:
    """Bedrock needs no key (instance role); Gemini does."""
    return settings.llm_provider != "gemini" or bool(settings.gemini_api_key)


def _extract_fields(jd_text: str) -> dict:
    # Same dispatcher the Resume Analyser and the screener planner use, so the
    # provider switch (LLM_PROVIDER) governs this call too. Moved off the
    # direct Gemini client 2026-11-05 when the shared Gemini key died.
    from app.services.resume_analyser import _call_llm
    settings = get_settings()
    out = _call_llm(
        system="You extract structured hiring fields from a job description.",
        user=_EXTRACT_PROMPT.format(jd_text=jd_text[:12000]),
        model=settings.gemini_model,
        schema=_EXTRACT_SCHEMA,
    )
    return out["parsed"] or {}


def process_new_jd(jd_id: str) -> dict:
    from app.database import SessionLocal
    from app.models.jd import JobDescription
    from app.models.candidate import Candidate
    from app.services.notifications import notify

    settings = get_settings()
    db = SessionLocal()
    result: dict = {"extracted": False, "matches": 0}
    try:
        jd = db.query(JobDescription).filter(JobDescription.id == jd_id).first()
        if not jd:
            return result

        # ── AUT-26: fill empty fields from the pasted description ──────────
        if (
            _llm_available(settings) and jd.description
            and not (jd.required_skills or [])
        ):
            try:
                parsed = _extract_fields(jd.description) or {}
                if isinstance(parsed.get("required_skills"), list) and not (jd.required_skills or []):
                    jd.required_skills = [str(s)[:60] for s in parsed["required_skills"][:10]]
                if isinstance(parsed.get("nice_to_have_skills"), list) and not (jd.nice_to_have_skills or []):
                    jd.nice_to_have_skills = [str(s)[:60] for s in parsed["nice_to_have_skills"][:6]]
                if jd.years_of_experience_min is None and isinstance(parsed.get("years_of_experience_min"), int):
                    jd.years_of_experience_min = max(0, min(80, parsed["years_of_experience_min"]))
                if jd.years_of_experience_max is None and isinstance(parsed.get("years_of_experience_max"), int):
                    jd.years_of_experience_max = max(0, min(80, parsed["years_of_experience_max"]))
                if not jd.seniority and parsed.get("seniority") in ("junior", "mid", "senior", "lead", "principal"):
                    jd.seniority = parsed["seniority"]
                db.commit()
                result["extracted"] = True
            except Exception:
                db.rollback()
                log.exception("jd intake: extraction failed for %s", jd_id)

        # ── AUT-27: talent-pool match on required skills ────────────────────
        skills = {s.strip().lower() for s in (jd.required_skills or []) if s and s.strip()}
        if skills:
            cands = (
                db.query(Candidate)
                .filter(Candidate.status == "active", Candidate.tech_stack.isnot(None))
                .limit(2000)
                .all()
            )
            scored = []
            for c in cands:
                stack = {str(s).strip().lower() for s in (c.tech_stack or [])}
                overlap = skills & stack
                if overlap:
                    scored.append((len(overlap), c, sorted(overlap)))
            scored.sort(key=lambda t: -t[0])
            top = scored[:5]
            recipient = jd.assigned_to_user_id or jd.created_by_id
            if top and recipient:
                lines = [
                    f"• {c.full_name} — matches: {', '.join(ov)}"
                    for _, c, ov in top
                ]
                notify(
                    db, user_ids=[recipient], actor_id=None,
                    kind="jd_candidate_matches",
                    title=f"{len(top)} talent-pool match(es) for {jd.code}",
                    body=f"{len(top)} existing candidates overlap the required skills.",
                    email_body=(
                        f"Existing candidates matching {jd.code} — {jd.title}:\n\n"
                        + "\n".join(lines)
                        + "\n\nWorth a look before sourcing fresh."
                    ),
                    entity_type="job_description", entity_id=jd.id,
                    also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
                    party_targets={"recruiter": [recipient], "creator": [recipient]},
                    email_context={"count": len(top), "jd_code": jd.code, "jd_title": jd.title},
                    email_dedupe_key=f"jd-match:{jd.id}",
                    bd_copy=False,
                )
                db.commit()
                result["matches"] = len(top)
    except Exception:
        db.rollback()
        log.exception("jd intake failed for %s", jd_id)
    finally:
        db.close()
    return result
