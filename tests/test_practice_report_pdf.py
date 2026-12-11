"""The practice coaching-sheet HTML builds without a database (regression:
NameError 'e' took down every practice PDF on 2026-10-23)."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.screening_report import build_report_html  # noqa: E402


class _Q:
    def __init__(self, rows): self.rows = rows
    def filter(self, *a, **k): return self
    def order_by(self, *a, **k): return self
    def all(self): return self.rows


class _DB:
    def __init__(self, cand, turns): self.cand, self.turns = cand, turns
    def get(self, model, _id): return self.cand
    def query(self, model): return _Q(self.turns)


def test_practice_sheet_renders_with_hindi_and_without_hiring_sections():
    now = datetime.now(timezone.utc)
    sess = SimpleNamespace(
        id="x", candidate_id="c1", status="completed", started_at=now, created_at=now, duration_sec=257,
        overall_score=6.0, summary="Sarthak, good first call.", outcome_reason=None,
        jd_snapshot={"title": "Volunteer Caller – LEJC"},
        blueprint={"mode": "practice", "persona": {"name": "श्री रामचंद्र", "role": "trustee"}},
        report={"coaching": {
            "readiness": "practise_more", "facts_covered": 1, "facts_total": 2, "objections_handled": 1,
            "objections_raised": 1, "asks_made": 1, "asks_total": 1,
            "closing": {"next_step_named": True, "polite": True, "note": ""},
            "top_fixes": ["Name the census date: 2 February 2027."],
            "objections": [{"label": "Already writing Jain", "raised": True, "score": 7, "what_worked": "Agreed",
                            "what_to_fix": "Explain the habit", "say_it_like_this": "हाँ, पर कुछ परिवार आदत से 'हिंदू' लिख देते हैं।", "evidence": ""}],
            "pitch_points": [{"text": "Not government", "covered": True, "accurate": True, "evidence": "", "note": ""},
                             {"text": "Helpline 92898-11008", "covered": False, "accurate": True, "evidence": "", "note": "say the number"}],
            "unsupported_claims": [{"quote": "चार सौ से ऊपर कैम्प", "why": "the brief gives no camp count"}],
            "asks": [{"text": "A line after pravachan", "made": True}]}},
    )
    cand = SimpleNamespace(full_name="Sarthak <b>", primary_email="s@x.com")
    turn = SimpleNamespace(seq=1, question_text="नमस्ते, कौन बोल रहा है?", answer_text="सार्थक बोल रहा हूँ")
    html = build_report_html(_DB(cand, [turn]), sess)
    assert "Call Practice" in html and "COACHING SHEET" in html
    assert "Sarthak &lt;b&gt;" in html                       # escaped
    assert "हाँ, पर कुछ परिवार" in html and "चार सौ से ऊपर कैम्प" in html
    assert "Noto Sans Devanagari" in html and "NotoSansDevanagari-Regular.ttf" in html
    for hiring_only in ("AI recommendation", "Rubric", "Proctoring coverage", "Identity verification", "Trust score"):
        assert hiring_only not in html
