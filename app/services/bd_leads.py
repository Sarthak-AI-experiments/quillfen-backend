"""The living sheet's engine: follow-up language, workbook import/export.

The follow-up parser exists because the sheet's own data says people type
"in 2 days", "1st sept", "next week" and "TBD" — and 31 rows of "TBD" can
never ring an alarm in Excel. Here the raw text is kept verbatim for display
while the parse gives sorting and overdue detection something to hold.
"""
from __future__ import annotations

import io
import re
from datetime import date, timedelta
from typing import Optional

from openpyxl import Workbook, load_workbook
from sqlalchemy.orm import Session

from app.models.bd_lead import CHANNELS, BdLead

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}

_NO_DATE = {"", "tbd", "na", "n/a", "-", "—"}


def parse_follow_up(raw: Optional[str], today: Optional[date] = None) -> Optional[date]:
    """Best-effort date from whatever a BD typed. None is a legitimate answer
    ("TBD") — never an error. Mirrors the vocabulary found in the workbook."""
    if raw is None:
        return None
    t = today or date.today()
    s = str(raw).strip().lower()
    if s in _NO_DATE:
        return None
    s = re.sub(r"\s+", " ", s)

    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)          # ISO (and Excel datetimes)
    if m:
        try: return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError: return None
    if s in ("today",): return t
    if s in ("tomorrow", "tmrw"): return t + timedelta(days=1)
    if s in ("next week",): return t + timedelta(weeks=1)
    if s in ("next month",): return _add_month(t)
    m = re.match(r"^(?:in )?(\d+) ?(day|week|month)s?(?: from now)?$", s)
    if m:
        n = int(m.group(1))
        return {"day": t + timedelta(days=n),
                "week": t + timedelta(weeks=n),
                "month": _add_month(t, n)}[m.group(2)]
    # "1st sept", "sept 1", "1 september 2026"
    m = re.match(r"^(\d{1,2})(?:st|nd|rd|th)? ([a-z]+)\.?(?: (\d{4}))?$", s) \
        or re.match(r"^([a-z]+)\.? (\d{1,2})(?:st|nd|rd|th)?(?:,? (\d{4}))?$", s)
    if m:
        g = m.groups()
        day_s, mon_s = (g[0], g[1]) if g[0].isdigit() else (g[1], g[0])
        mon = _MONTHS.get(mon_s[:3])
        if mon:
            year = int(g[2]) if g[2] else t.year
            try:
                d = date(year, mon, int(day_s))
                # A bare "1st sept" typed in December means next year.
                if not g[2] and d < t - timedelta(days=60):
                    d = date(year + 1, mon, int(day_s))
                return d
            except ValueError:
                return None
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?$", s)   # dd/mm(/yy)
    if m:
        dd, mm = int(m.group(1)), int(m.group(2))
        yy = int(m.group(3)) if m.group(3) else t.year
        if yy < 100: yy += 2000
        try: return date(yy, mm, dd)
        except ValueError: return None
    return None


def _add_month(t: date, n: int = 1) -> date:
    m = t.month - 1 + n
    y, m = t.year + m // 12, m % 12 + 1
    return date(y, m, min(t.day, 28))


# ── Workbook import ──────────────────────────────────────────────────────────

# Template fill colours: cream = the sample row shipped with the tracker;
# yellow/green = a BD's own highlighter, carried over as highlights.
_SAMPLE_FILLS = {"FFFFF2CC"}
_HIGHLIGHT_FILLS = {"FFFFFF00": "yellow", "FF00FF00": "green"}

_COLMAP = {
    "date": "added_on", "lead name": "name", "designation": "designation",
    "company": "company", "location": "location", "phone": "phone",
    "email": "email", "linkedin profile": "linkedin_url",
    "call status": "call_status", "email status": "email_status",
    "linkedin status": "linkedin_status", "whatsapp status": "whatsapp_status",
    "next follow-up date": "follow_up_raw", "remarks": "remarks",
}


def parse_workbook(blob: bytes) -> dict:
    """Rows from a Lead_Tracker-shaped workbook, grouped by tab (= owner name).
    Sample rows (the cream template example) are skipped; highlighter fills
    become highlights. Nothing raises for a messy cell — mess is the format."""
    wb = load_workbook(io.BytesIO(blob), data_only=True)
    out: dict = {"tabs": [], "skipped_samples": 0}
    for ws in wb.worksheets:
        # Find the header row (first row whose cells include "lead name").
        hdr_row = None
        for r in range(1, 6):
            vals = [str(c.value or "").strip().lower() for c in ws[r]]
            if "lead name" in vals:
                hdr_row = r
                cols = {i: _COLMAP[v] for i, v in enumerate(vals) if v in _COLMAP}
                break
        if hdr_row is None:
            continue                                   # Summary tab, etc.
        rows = []
        for row in ws.iter_rows(min_row=hdr_row + 1):
            data: dict = {}
            fill_names = set()
            for c in row:
                fld = cols.get(c.column - 1)
                f = c.fill
                if f is not None and f.patternType and f.fgColor and f.fgColor.rgb:
                    fill_names.add(str(f.fgColor.rgb))
                if fld is None or c.value in (None, ""):
                    continue
                v = c.value
                if fld == "added_on":
                    data[fld] = v.date().isoformat() if hasattr(v, "date") else str(v).strip()
                elif fld == "phone":
                    # An Excel numeric cell arrives as a float — 9266788119.0
                    # is not a phone number anyone typed.
                    if isinstance(v, float) and v.is_integer():
                        v = int(v)
                    data[fld] = re.sub(r"\s+", " ", str(v)).strip()
                else:
                    data[fld] = str(v).strip()
            if not any(data.get(k) for k in ("name", "email", "phone", "linkedin_url", "company")):
                continue                               # blank spacer row
            if fill_names & _SAMPLE_FILLS:
                out["skipped_samples"] += 1
                continue
            for rgb, hl in _HIGHLIGHT_FILLS.items():
                if rgb in fill_names:
                    data["highlight"] = hl
                    break
            rows.append(data)
        if rows:
            out["tabs"].append({"tab": ws.title, "rows": rows})
    return out


# ── Workbook export ──────────────────────────────────────────────────────────

_EXPORT_COLS = [
    ("Date", "added_on"), ("Lead Name", "name"), ("Designation", "designation"),
    ("Company", "company"), ("Location", "location"), ("Phone", "phone"),
    ("Email", "email"), ("LinkedIn Profile", "linkedin_url"),
    ("Call Status", "call_status"), ("Email Status", "email_status"),
    ("LinkedIn Status", "linkedin_status"), ("WhatsApp Status", "whatsapp_status"),
    ("Next Follow-up Date", "follow_up_raw"), ("Remarks", "remarks"),
]


def export_workbook(db: Session, owner_names: dict[str, str]) -> bytes:
    """The team's exact workbook shape back out — the escape hatch. One tab per
    owner plus a Summary whose numbers are computed, not COUNTIFs that break."""
    leads = db.query(BdLead).filter(BdLead.deleted_at.is_(None)).all()
    by_owner: dict[str, list] = {}
    for l in leads:
        by_owner.setdefault(l.owner_id, []).append(l)

    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    summary.append(["Team Lead Tracker — Summary"])
    summary.append(["Member", "Total Leads", "Call - Connected", "Email - Connected",
                    "LinkedIn - Connected", "WhatsApp - Connected"])
    for owner_id, rows in by_owner.items():
        member = owner_names.get(owner_id, "Unknown")
        summary.append([
            member, len(rows),
            *[sum(1 for r in rows if getattr(r, ch) == "Connected") for ch in CHANNELS],
        ])
        ws = wb.create_sheet((member or "Leads")[:28])
        ws.append([h for h, _ in _EXPORT_COLS])
        for r in sorted(rows, key=lambda x: (x.added_on or date.min), reverse=True):
            ws.append([
                (r.added_on.isoformat() if r.added_on else None) if f == "added_on"
                else getattr(r, f)
                for _, f in [(h, f) for h, f in _EXPORT_COLS]
            ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
