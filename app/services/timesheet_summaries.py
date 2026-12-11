"""AI summary of one person's timesheets for a whole month — generate on demand, store, reuse.

The model call goes through the resume analyser's dispatcher
(resume_analyser._call_llm): the same provider switch (LLM_PROVIDER — Amazon
Nova on Bedrock by default, Gemini as fallback), credentials and JSON handling
every other AI feature uses. Nothing new to configure in staging/production.

Avoiding needless calls:
  - a month with no written entry never reaches the model (status "empty");
  - a stored summary is returned as-is while the month's entries still match
    its fingerprint; any changed entry marks it stale and offers Regenerate;
  - forcing a re-write of an up-to-date summary waits REROLL_COOLDOWN;
  - one person can trigger at most HOURLY_CAP generations an hour.

ENABLE_DEV_AI_STUB (local machines without AI credentials) swaps the model for
a stand-in that only de-duplicates the entries' own lines; provider "dev_stub"
says so wherever the summary is shown.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.project import Project
from app.models.timesheet import Timesheet, TimesheetEntry
from app.models.timesheet_summary import TimesheetMonthSummary

log = logging.getLogger(__name__)

HOURLY_CAP = 30
REROLL_COOLDOWN = timedelta(minutes=2)
MAX_INPUT_CHARS = 30000
MAX_NOTE_CHARS = 1200

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "3-6 plain sentences covering the whole month; empty string if nothing was written"},
        "points": {"type": "array", "items": {"type": "string"}, "description": "the month's distinct pieces of work / workstreams, one short line each"},
    },
    "required": ["summary", "points"],
}

SYSTEM = """You summarise one employee's timesheet entries for a whole calendar month so their manager can understand the month at a glance.

Rules — follow all of them:
- Use ONLY what the entries say. Never add tasks, results, numbers, names, reasons or outcomes that are not written.
- Do not say something was completed, fixed, resolved, delivered or approved unless an entry says so. "Worked on X" stays "worked on X".
- Summarise across the month by theme or workstream. Do not walk through the month day by day, and mention recurring work once (you may say it recurred, e.g. "regularly").
- Keep technical details exactly as written: systems, modules, APIs, bug or ticket ids, requirement codes, client, tool and project names.
- Plain, professional business English. Third person ("The employee ..."), past tense, 3-6 sentences.
- If the entries are short or vague, keep the summary equally short. Do not elaborate or guess what was meant.
- "points": the month's distinct pieces of work, most prominent first, one short line each, no numbering, at most 10.
- If the entries contain no description of work at all, return an empty summary and no points."""


class SummaryError(Exception):
    """User-facing failure (rate limit, AI unavailable)."""

    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.status = status


def month_end(m: date) -> date:
    return (m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


# ── entries ───────────────────────────────────────────────────────────────────
def canonical(entries: list[dict]) -> list[dict]:
    """Drop untouched grid cells; normalise; stable order (date, project, note). Shared with the monthly report."""
    out = []
    for e in entries:
        note = (e.get("note") or "").strip()
        if not note and e.get("day_type") not in ("full", "half") and not e.get("hours"):
            continue
        out.append({"date": str(e.get("date") or ""), "project": e.get("project") or "", "day_type": e.get("day_type"),
                    "hours": round(float(e.get("hours") or 0), 2), "note": note})
    return sorted(out, key=lambda x: (x["date"], x["project"], x["note"]))


def month_entries(db: Session, user_id: str, month: date) -> list[dict]:
    """Every entry the person saved for the month, canonical: what the summary is written from."""
    rows = (
        db.query(TimesheetEntry.date, Project.name, TimesheetEntry.day_type, TimesheetEntry.hours, TimesheetEntry.note)
        .join(Timesheet, Timesheet.id == TimesheetEntry.timesheet_id)
        .join(Project, Project.id == TimesheetEntry.project_id)
        .filter(Timesheet.user_id == user_id, Timesheet.deleted_at.is_(None),
                TimesheetEntry.date >= month, TimesheetEntry.date <= month_end(month))
        .all()
    )
    return canonical([{"date": r[0].isoformat(), "project": r[1], "day_type": r[2], "hours": r[3], "note": r[4]} for r in rows])


def fingerprint(entries: list[dict]) -> str:
    return hashlib.sha1(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def _written(entries: list[dict]) -> list[dict]:
    return [e for e in entries if e["note"]]


# ── state ─────────────────────────────────────────────────────────────────────
def stored(db: Session, user_id: str, month: date) -> Optional[TimesheetMonthSummary]:
    return db.query(TimesheetMonthSummary).filter(TimesheetMonthSummary.user_id == user_id, TimesheetMonthSummary.month == month).first()


def serialize(row: TimesheetMonthSummary, stale: bool = False) -> dict:
    return {"summary": row.summary, "points": row.points or [], "provider": row.provider, "model": row.model,
            "generated_at": row.generated_at.isoformat() if row.generated_at else None,
            "generated_by_id": row.generated_by_id, "days_covered": row.days_covered, "entry_count": row.entry_count,
            "covers_until": row.covers_until.isoformat() if row.covers_until else None, "stale": stale}


def state(db: Session, user_id: str, month: date) -> dict:
    entries = month_entries(db, user_id, month)
    written = _written(entries)
    row = stored(db, user_id, month)
    if not written:
        status = "empty"
    elif row is None:
        status = "none"
    else:
        status = "fresh" if row.source_fingerprint == fingerprint(entries) else "stale"
    return {"month": month.strftime("%Y-%m"), "status": status, "entry_count": len(written),
            "days_with_entries": len({e["date"] for e in written}),
            "summary": serialize(row, status == "stale") if row and status != "empty" else None}


# ── generation ────────────────────────────────────────────────────────────────
def _prompt(month: date, entries: list[dict]) -> str:
    lines = [f"Month: {month.strftime('%B %Y')}", "Timesheet entries, grouped by date:"]
    current = None
    for e in _written(entries):
        if e["date"] != current:
            current = e["date"]
            lines.append(f"\n{date.fromisoformat(current).strftime('%a %d %b')}:")
        kind = {"full": "full day", "half": "half day"}.get(e["day_type"] or "", "")
        lines.append(f"- [{e['project']}{', ' + kind if kind else ''}] {e['note'][:MAX_NOTE_CHARS]}")
    text_ = "\n".join(lines)
    if len(text_) > MAX_INPUT_CHARS:
        text_ = text_[:MAX_INPUT_CHARS] + "\n(… later entries omitted for length)"
    return text_


_NUM = re.compile(r"^\s*(?:[-*•]+|\d+[.)]|\(\d+\))\s*")


def _stub(entries: list[dict]) -> dict:
    """Local stand-in: the month's own lines, de-duplicated, most frequent first — nothing added."""
    counts, first = Counter(), {}
    for i, e in enumerate(_written(entries)):
        for line in e["note"].splitlines():
            t = _NUM.sub("", line).strip().rstrip(".")
            if t:
                k = t.lower()
                counts[k] += 1
                first.setdefault(k, (i, t))
    if not counts:
        return {"summary": "", "points": []}
    ordered = sorted(counts, key=lambda k: (-counts[k], first[k][0]))[:10]
    points = [first[k][1][0].upper() + first[k][1][1:] + (f" ({counts[k]} days)" if counts[k] > 1 else "") for k in ordered]
    joined = "; ".join(first[k][1][0].lower() + first[k][1][1:] for k in ordered[:6])
    return {"summary": f"Across the month the employee recorded: {joined}.", "points": points}


def _call_model(month: date, entries: list[dict]) -> dict:
    s = get_settings()
    if s.enable_dev_ai_stub:
        return {"parsed": _stub(entries), "provider": "dev_stub", "model": "local stand-in (no AI)"}
    from app.services import resume_analyser
    try:
        res = resume_analyser._call_llm(system=SYSTEM, user=_prompt(month, entries), model=s.gemini_model, schema=SCHEMA)
    except Exception as e:  # credentials, throttling, network, malformed JSON
        log.warning("timesheet month summary: model call failed (%s): %s", type(e).__name__, e)
        raise SummaryError("The AI summary service isn't available right now. Try again in a minute.")
    return {**res, "provider": s.llm_provider}


def generate(db: Session, user_id: str, month: date, actor_id: str, *, force: bool = False) -> dict:
    """Summarise the month unless an up-to-date summary already exists. Commits."""
    month = month.replace(day=1)
    entries = month_entries(db, user_id, month)
    written = _written(entries)
    if not written:
        return state(db, user_id, month)            # nothing written → nothing generated
    fp = fingerprint(entries)
    row = stored(db, user_id, month)
    now = datetime.now(timezone.utc)
    if row and row.source_fingerprint == fp and (not force or now - row.generated_at < REROLL_COOLDOWN):
        return state(db, user_id, month)            # already current — no call
    recent = db.query(TimesheetMonthSummary).filter(
        TimesheetMonthSummary.generated_by_id == actor_id, TimesheetMonthSummary.generated_at >= now - timedelta(hours=1)).count()
    if recent >= HOURLY_CAP:
        raise SummaryError("You've generated a lot of summaries in the last hour — try again later.", status=429)

    res = _call_model(month, entries)
    parsed = res.get("parsed") or {}
    summary = str(parsed.get("summary") or "").strip()
    points = [str(p).strip() for p in (parsed.get("points") or []) if str(p).strip()][:10]
    if not summary:
        raise SummaryError("The AI couldn't write a summary from these entries — check that the month has written updates.", status=422)
    if row is None:
        row = TimesheetMonthSummary(user_id=user_id, month=month)
        db.add(row)
    row.summary, row.points, row.source_fingerprint = summary, points, fp
    row.days_covered, row.entry_count = len({e["date"] for e in written}), len(written)
    row.covers_until = date.fromisoformat(max(e["date"] for e in written))
    row.provider, row.model = res.get("provider"), res.get("model")
    row.prompt_tokens, row.completion_tokens = res.get("prompt_tokens"), res.get("completion_tokens")
    row.generated_at, row.generated_by_id = now, actor_id
    db.commit()
    log.info("timesheet month summary user=%s month=%s provider=%s days=%s tokens=%s/%s", user_id, month, row.provider,
             row.days_covered, row.prompt_tokens, row.completion_tokens)
    return state(db, user_id, month)
