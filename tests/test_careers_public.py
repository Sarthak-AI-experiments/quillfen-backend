"""Careers page (app.routers.careers) — the pure parts: form validation, the
honeypot, the rate limiter, the public projection. No DB, no network."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routers.careers import (  # noqa: E402
    ApplicationError, RateLimiter, jd_text_for_scoring, public_job, resume_check, validate_application,
)


def _form(**over):
    base = dict(full_name="Sri Sailam", email="Sri@Example.com", phone="+91 98765 43210", location="Hyderabad",
                current_title="Data Scientist", current_company="Initrode", years_of_experience="4",
                notice_period="30_days", expected_ctc="18 LPA", current_ctc="14 LPA",
                linkedin_url="linkedin.com/in/sri", portfolio_url=None, cover_note="  hi  ",
                consent=True, website="")
    base.update(over)
    return base


def test_valid_form_is_normalised():
    f = validate_application(**_form())
    assert f["email"] == "sri@example.com"
    assert f["years_of_experience"] == 4
    assert f["linkedin_url"] == "https://linkedin.com/in/sri"
    assert f["cover_note"] == "hi"
    assert f["phone_norm"]


def test_honeypot_rejects_bots():
    with pytest.raises(ApplicationError) as e:
        validate_application(**_form(website="http://spam"))
    assert e.value.field == "website"


@pytest.mark.parametrize("field,value", [
    ("full_name", " "), ("email", "not-an-email"), ("phone", "abc"), ("years_of_experience", "99"),
    ("years_of_experience", "four"), ("notice_period", "whenever"),
])
def test_bad_fields_name_the_field(field, value):
    with pytest.raises(ApplicationError) as e:
        validate_application(**_form(**{field: value}))
    assert e.value.field == field


def test_consent_is_required():
    with pytest.raises(ApplicationError) as e:
        validate_application(**_form(consent=False))
    assert e.value.field == "consent"


def test_optional_fields_can_be_blank():
    f = validate_application(**_form(phone=None, years_of_experience="", notice_period=None, linkedin_url=""))
    assert f["phone"] is None and f["years_of_experience"] is None and f["linkedin_url"] is None


def test_resume_type_and_size():
    resume_check("cv.pdf", 1000)
    resume_check("CV.DOCX", 1000)
    for fn, size, field in (("cv.exe", 10, "resume"), ("cv.pdf", 0, "resume"), ("cv.pdf", 11 * 1024 * 1024, "resume")):
        with pytest.raises(ApplicationError) as e:
            resume_check(fn, size)
        assert e.value.field == field


def test_rate_limiter_is_a_sliding_window():
    rl = RateLimiter(limit=2, window_sec=60)
    assert rl.allow("ip", now=0) and rl.allow("ip", now=1)
    assert not rl.allow("ip", now=2)
    assert rl.allow("other", now=2)          # per key
    assert rl.allow("ip", now=61.1)          # first hit aged out


def _jd(**over):
    base = dict(id="j1", code="JD-2026-09-22-01", title="AI Scientist", location="Pune", department="AI",
                seniority="senior", employment_type="full_time", years_of_experience_min=3, years_of_experience_max=6,
                required_skills=["Python", "LLMs"], nice_to_have_skills=["RAG"], positions=2,
                apply_opened_at=datetime(2026, 9, 20, tzinfo=timezone.utc), published_at=None,
                created_at=datetime(2026, 9, 1, tzinfo=timezone.utc), description="Build things.",
                client_company_id="c1", rate_or_salary="₹30 LPA", budget_monthly=250000, priority="high",
                assigned_to_user_id="u1", custom_fields={})
    base.update(over)
    return SimpleNamespace(**base)


def test_public_projection_hides_client_money_and_people():
    out = public_job(_jd(), applicants=3, detail=True)
    assert out["title"] == "AI Scientist" and out["applicants"] == 3 and out["description"] == "Build things."
    assert out["posted_at"] == datetime(2026, 9, 20, tzinfo=timezone.utc)
    for secret in ("client_company_id", "rate_or_salary", "budget_monthly", "priority", "assigned_to_user_id"):
        assert secret not in out
    assert "description" not in public_job(_jd())   # list view stays light


def test_posted_at_falls_back_to_published_then_created():
    assert public_job(_jd(apply_opened_at=None, published_at=datetime(2026, 9, 10, tzinfo=timezone.utc)))["posted_at"].day == 10
    assert public_job(_jd(apply_opened_at=None))["posted_at"].day == 1


def test_scoring_text_matches_the_analyser_shape():
    t = jd_text_for_scoring(_jd())
    assert t.startswith("Title: AI Scientist") and "Required skills: Python, LLMs" in t and "Experience: 3–6 years" in t
    assert t.endswith("Build things.")


# ─── client name must not leak through the title or description ────────────
from app.routers.careers import public_title, scrub  # noqa: E402


@pytest.mark.parametrize("title,expected", [
    ("AI Engineer - Nexturn", "AI Engineer"),
    ("Java Developer - Incture", "Java Developer"),
    ("Java Developer – Incture Technologies Pvt Ltd", "Java Developer"),
    ("Incture: Senior Java Developer", "Senior Java Developer"),
    ("AI Engineer (Nexturn)", "AI Engineer"),
    ("Data Engineer for Nexturn - Remote", "Data Engineer - Remote"),
    ("Nexturn AI Engineer", "AI Engineer"),
    ("AI Engineer @ Nexturn | Remote", "AI Engineer | Remote"),
    ("AI Engineer", "AI Engineer"),                       # nothing to strip
    ("Java Developer - Persistent", "Java Developer"),
])
def test_public_title_strips_known_clients(title, expected):
    names = ["Nexturn", "Incture Technologies Pvt Ltd", "Persistent Systems"]
    assert public_title(title, names) == expected


def test_public_title_never_goes_empty_or_strips_generic_words():
    assert public_title("Nexturn", ["Nexturn"]) == "Nexturn"        # fallback to original rather than ""
    # "Global" / "Systems" alone must not be treated as a client
    assert public_title("Global Systems Engineer", ["Global Systems Ltd"]) == "Global Systems Engineer"


def test_description_is_scrubbed():
    d = "Nexturn is hiring an AI engineer. You will work with Nexturn's platform team."
    assert "Nexturn" not in scrub(d, ["Nexturn"])
    assert scrub(d, ["Nexturn"]).startswith("our client is hiring")


def test_recruiter_override_wins():
    jd = _jd(title="AI Engineer - Nexturn", custom_fields={"public_title": "Senior AI Engineer (Remote)"})
    assert public_job(jd, client_names=["Nexturn"])["title"] == "Senior AI Engineer (Remote)"


def test_projection_uses_public_title_and_scrubbed_description():
    jd = _jd(title="AI Engineer - Nexturn", description="Join Nexturn.", custom_fields={})
    out = public_job(jd, detail=True, client_names=["Nexturn"])
    assert out["title"] == "AI Engineer" and "Nexturn" not in out["description"]
