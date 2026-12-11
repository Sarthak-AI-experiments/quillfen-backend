"""Downloads for monthly work reports: Excel (one report or the team) and PDF.

Both render the stored snapshot, never a fresh read of the modules — a
download of an approved report shows exactly what was approved.

PDF uses ReportLab (pure Python) rather than WeasyPrint/Chromium: it needs no
system libraries, so it works on a laptop and on the EB box alike.
"""
from __future__ import annotations

import io
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

IST = ZoneInfo("Asia/Kolkata")
STATUS_LABEL = {
    "generated": "Generated", "submitted": "Pending approval", "approved": "Approved",
    "rejected": "Rejected", "resubmitted": "Resubmitted", "missing": "Missing",
}
HEAD = Font(bold=True, color="FFFFFF")
HEAD_FILL = PatternFill("solid", fgColor="2F70FF")
BOLD = Font(bold=True)


def fmt_dt(v) -> str:
    if not v:
        return ""
    try:
        d = v if isinstance(v, datetime) else datetime.fromisoformat(v)
    except ValueError:
        return v
    if d.tzinfo:
        return d.astimezone(IST).strftime("%d %b %Y, %H:%M")
    return d.strftime("%d %b %Y")


def fmt_d(v: Optional[str]) -> str:
    if not v:
        return ""
    try:
        return date.fromisoformat(v[:10]).strftime("%d %b %Y")
    except ValueError:
        return v


def _ai_text(ts: dict) -> str:
    """The month's stored AI timesheet summary, with honest caveats."""
    a = ts.get("ai_summary")
    if not a:
        return ""
    return a["summary"] + (" [out of date — entries changed after it was written]" if a.get("stale") else "") \
        + (" [local stand-in, not AI]" if a.get("provider") == "dev_stub" else "")


def month_label(data: dict) -> str:
    return date.fromisoformat(data["period"]["from"]).strftime("%B %Y")


# ── excel ─────────────────────────────────────────────────────────────────────
def _table(ws, headers: list[str], rows: list[list], start_row: int = 1, widths: Optional[list[int]] = None) -> int:
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=start_row, column=c, value=h)
        cell.font, cell.fill = HEAD, HEAD_FILL
    for r, row in enumerate(rows, start_row + 1):
        for c, v in enumerate(row, 1):
            cell = ws.cell(row=r, column=c, value=v)
            if isinstance(v, str) and ("\n" in v or len(v) > 60):
                cell.alignment = Alignment(wrap_text=True, vertical="top")
    for i, w in enumerate(widths or [], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    return start_row + len(rows) + 1


def _kv(ws, pairs: list[tuple[str, object]], start_row: int) -> int:
    r = start_row
    for k, v in pairs:
        ws.cell(row=r, column=1, value=k).font = BOLD
        ws.cell(row=r, column=2, value=v)
        r += 1
    return r


def report_xlsx(data: dict, meta: dict) -> bytes:
    """meta: status, submitted_at, decided_at, decided_by, decision_note, employee_note, events[]."""
    emp, ts, rq, dp, sc, sm = data["employee"], data["timesheet"], data["requirements"], data["deployments"], data["screenings"], data["summary"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 70
    ws.cell(row=1, column=1, value=f"Monthly work report — {month_label(data)}").font = Font(bold=True, size=14)
    r = _kv(ws, [
        ("Employee", emp["name"]), ("Employee ID", emp.get("employee_code") or ""),
        ("Designation", emp.get("designation") or ""), ("Department", emp.get("department") or ""),
        ("Manager", emp.get("manager") or ""), ("Reporting month", month_label(data)),
        ("Status", STATUS_LABEL.get(meta.get("status"), meta.get("status"))),
        ("Submitted", fmt_dt(meta.get("submitted_at"))), ("Decided", fmt_dt(meta.get("decided_at"))),
        ("Decided by", meta.get("decided_by") or ""), ("Feedback", meta.get("decision_note") or ""),
        ("Employee note", meta.get("employee_note") or ""),
        ("Data as of", fmt_dt(data.get("as_of"))),
        ("AI summary of the month's timesheets", _ai_text(ts) or "Not generated"),
    ], 3)
    ws.cell(row=r - 1, column=2).alignment = Alignment(wrap_text=True, vertical="top")
    r = _kv(ws, [
        ("", ""),
        ("Total activities", sm["total_activities"]), ("Completed", sm["completed"]), ("Pending", sm["pending"]),
        ("Days logged (full + ½ half)", ts["days_logged"]), ("Hours logged", ts["hours"]),
        ("Working days recorded", f"{ts['days_recorded']} of {ts['working_days']} working days"),
        ("Requirements handled", rq["counts"]["handled"]),
        ("Requirements completed / in progress / pending", f"{rq['counts']['completed']} / {rq['counts']['in_progress']} / {rq['counts']['pending']}"),
        ("Profiles submitted / selected", f"{rq['counts']['submitted']} / {rq['counts']['placed']}"),
        ("Deployments handled", dp["counts"]["handled"]), ("Deployment check-ins", dp["counts"]["checkins"]),
        ("AI screenings sent / completed", f"{sc['counts']['sent']} / {sc['counts']['completed']}"),
    ], r)
    r += 1
    ws.cell(row=r, column=1, value="Highlights (from records)").font = BOLD
    for h in sm["highlights"] or ["—"]:
        ws.cell(row=r, column=2, value=h); r += 1
    r += 1
    ws.cell(row=r, column=1, value="Carried forward").font = BOLD
    for c in sm["carried_forward"] or [{"module": "", "label": "—", "status": ""}]:
        ws.cell(row=r, column=2, value=f"[{c['module']}] {c['label']} — {c['status']}" if c["module"] else "—"); r += 1
    r += 1
    ws.cell(row=r, column=1, value="Missing / incomplete").font = BOLD
    for i in data["issues"] or [{"message": "Nothing flagged"}]:
        ws.cell(row=r, column=2, value=i["message"]); r += 1

    w = wb.create_sheet("Timesheet")
    start = 1
    if ts.get("ai_summary"):
        w.cell(row=1, column=1, value="AI summary of the month").font = BOLD
        c = w.cell(row=1, column=2, value=_ai_text(ts))
        c.alignment = Alignment(wrap_text=True, vertical="top")
        w.merge_cells(start_row=1, start_column=2, end_row=1, end_column=6)
        w.row_dimensions[1].height = 90
        start = 3
    _table(w, ["Date", "Day", "Day type", "Hours", "Projects", "Daily update (original)"],
           [[fmt_d(d["date"]), date.fromisoformat(d["date"]).strftime("%a"), d["day_type"] or "", d["hours"],
             ", ".join(d["projects"]), d["note"] or ""] for d in ts["days"]],
           start_row=start, widths=[14, 6, 10, 8, 26, 90])

    mn = data.get("manual") or {"items": []}
    w = wb.create_sheet("Added by employee")
    _table(w, ["Date", "Title", "Category", "Project", "Description", "Link", "Attachment", "Added", "Last edited"],
           [[fmt_d(a["date"]), a["title"], a["category"].replace("_", " "), a.get("project_name") or "", a["description"],
             a.get("link_url") or "", a.get("attachment_name") or "", fmt_dt(a.get("created_at")), fmt_dt(a.get("updated_at"))]
            for a in mn["items"]],
           widths=[14, 30, 14, 20, 60, 30, 20, 18, 18])

    w = wb.create_sheet("Requirements")
    end = _table(w, ["Code", "Title", "Client", "Role", "Status", "Category", "Priority", "Positions", "Profiles sent (month)", "Selected (month)"],
                 [[i["code"], i["title"], i["client"] or "", ", ".join(i["roles"]), i["status"], i["category"].replace("_", " "),
                   i["priority"] or "", i["positions"], i["submitted_in_month"], i["placed_in_month"]] for i in rq["items"]],
                 widths=[18, 34, 22, 18, 12, 12, 10, 10, 18, 14])
    _table(w, ["Profile submitted", "Requirement", "Status", "Submitted", "Decided"],
           [[s["candidate"] or "", f"{s['jd_code'] or ''} {s['jd_title'] or ''}".strip(), s["status"], fmt_dt(s["submitted_at"]), fmt_dt(s["decided_at"])]
            for s in rq["submissions"]], start_row=end + 2)

    w = wb.create_sheet("Deployments")
    end = _table(w, ["Person", "Role", "Client", "Vendor", "Status", "Origin", "Billing start", "Billing end", "Involvement", "Check-ins (month)"],
                 [[d["candidate"] or "", d["role"] or "", d["client"] or "", d["vendor"] or "", d["status"], d["origin"],
                   fmt_d(d["billing_start"]), fmt_d(d["billing_end"]), ", ".join(d["involvement"]), d["checkins_in_month"]] for d in dp["items"]],
                 widths=[22, 22, 22, 22, 10, 12, 14, 14, 22, 16])
    end = _table(w, ["Check-in", "Person", "Health", "Note"],
                 [[fmt_d(c["date"]), c["candidate"] or "", c["health"], c["note"]] for c in dp["checkins"]], start_row=end + 2)
    if dp["own"]:
        _table(w, ["Own deployment", "Role", "Client", "Status", "Billing start", "Billing end"],
               [[d["candidate"] or "", d["role"] or "", d["client"] or "", d["status"], fmt_d(d["billing_start"]), fmt_d(d["billing_end"])]
                for d in dp["own"]], start_row=end + 2)

    w = wb.create_sheet("AI Screener")
    end = _table(w, ["Candidate", "Requirement", "Client", "Status", "Invited", "Ended", "Score", "AI verdict", "Decision"],
                 [[s["candidate"] or "", f"{s['jd_code'] or ''} {s['jd_title'] or ''}".strip(), s["client"] or "", s["status"],
                   fmt_dt(s["invite_sent_at"]), fmt_dt(s["ended_at"]), s["score"], s["ai_verdict"] or "",
                   s["decision"] or ("awaiting" if s["awaiting"] else "")] for s in sc["items"]],
                 widths=[22, 34, 20, 12, 18, 18, 8, 12, 12])
    if sc["decisions"]:
        _table(w, ["Decision recorded", "Candidate", "Requirement", "Score", "Decided"],
               [[d["decision"] or "", d["candidate"] or "", d["jd_code"] or "", d["score"], fmt_dt(d["decided_at"])] for d in sc["decisions"]],
               start_row=end + 2)

    w = wb.create_sheet("History")
    _table(w, ["When", "Event", "By", "Note"],
           [[fmt_dt(e["created_at"]), e["event"], e.get("actor") or "Scheduler", e.get("note") or ""] for e in meta.get("events", [])],
           widths=[20, 14, 24, 60])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def team_xlsx(month: date, rows: list[dict]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = month.strftime("%b %Y")
    _table(ws, ["Employee", "Employee ID", "Designation", "Department", "Status", "Days logged", "Hours", "Working days recorded",
                "Missing days", "Requirements handled", "Profiles submitted", "Selected", "Deployments handled", "Check-ins",
                "Screenings sent", "Screenings completed", "Total activities", "Issues", "Submitted", "Decided", "Decided by", "Feedback"],
           [[r["name"], r.get("employee_code") or "", r.get("designation") or "", r.get("department") or "",
             STATUS_LABEL.get(r["status"], r["status"]), r.get("days_logged"), r.get("hours"),
             f"{r['days_recorded']} / {r['working_days']}" if r.get("working_days") is not None else "",
             r.get("missing_days"), r.get("req_handled"), r.get("submitted"), r.get("placed"), r.get("dep_handled"),
             r.get("checkins"), r.get("screens_sent"), r.get("screens_completed"), r.get("activity_count"),
             "; ".join(r.get("issues") or []), fmt_dt(r.get("submitted_at")), fmt_dt(r.get("decided_at")),
             r.get("decided_by") or "", r.get("decision_note") or ""] for r in rows],
           widths=[24, 14, 22, 16, 16, 11, 8, 12, 10, 12, 12, 9, 12, 10, 12, 12, 12, 50, 18, 18, 18, 40])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── pdf ───────────────────────────────────────────────────────────────────────
def report_pdf(data: dict, meta: dict) -> bytes:
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["Normal"], fontSize=8.5, leading=11)
    small = ParagraphStyle("s", parent=body, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#555555"))
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], fontSize=15, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=11, spaceBefore=8, spaceAfter=4, textColor=colors.HexColor("#1f3d99"))

    def P(v, st=body):
        return Paragraph(escape(str(v if v not in (None, "") else "—")).replace("\n", "<br/>"), st)

    def grid(headers, rows, widths):
        t = Table([[P(h, small) for h in headers]] + [[P(c) for c in row] for row in rows] if rows else
                  [[P(h, small) for h in headers], [P("None this month", small)] + [""] * (len(headers) - 1)],
                  colWidths=[w * mm for w in widths], repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2ff")),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ]))
        return t

    emp, ts, rq, dp, sc, sm = data["employee"], data["timesheet"], data["requirements"], data["deployments"], data["screenings"], data["summary"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"Work report {emp['name']} {month_label(data)}")
    els = [
        P(f"Monthly work report — {month_label(data)}", h1),
        P(" · ".join(x for x in [emp["name"], emp.get("employee_code"), emp.get("designation"), emp.get("department")] if x)),
        P(f"Status: {STATUS_LABEL.get(meta.get('status'), meta.get('status'))}"
          + (f" · decided {fmt_dt(meta.get('decided_at'))} by {meta.get('decided_by')}" if meta.get("decided_at") else "")
          + f" · data as of {fmt_dt(data.get('as_of'))}", small),
        Spacer(1, 4),
    ]
    if meta.get("decision_note"):
        els.append(P(f"Feedback: {meta['decision_note']}"))
    if meta.get("employee_note"):
        els.append(P(f"Employee note: {meta['employee_note']}"))

    els += [P("Overall summary", h2), grid(
        ["Activities", "Completed", "Pending", "Days logged", "Hours", "Days recorded", "Requirements", "Deployments", "Screenings"],
        [[sm["total_activities"], sm["completed"], sm["pending"], ts["days_logged"], ts["hours"],
          f"{ts['days_recorded']} / {ts['working_days']}", rq["counts"]["handled"], dp["counts"]["handled"], sc["counts"]["sent"]]],
        [20, 20, 18, 20, 16, 22, 22, 22, 20])]
    if sm["highlights"]:
        els += [Spacer(1, 4), P("Highlights (from records)", small)] + [P(f"• {h}") for h in sm["highlights"]]
    if sm["carried_forward"]:
        els += [Spacer(1, 4), P("Carried forward to next month", small)] + [P(f"• [{c['module']}] {c['label']} — {c['status']}") for c in sm["carried_forward"]]
    if data["issues"]:
        els += [Spacer(1, 4), P("Missing / incomplete", small)] + [P(f"• {i['message']}") for i in data["issues"]]

    els += [P("Timesheet", h2), P(f"{ts['days_logged']} days ({ts['full']} full, {ts['half']} half) · {ts['hours']} h · "
                                  f"{ts['days_recorded']} of {ts['working_days']} working days recorded · "
                                  + ", ".join(f"{p['name']} {p['days']} d" for p in ts["by_project"]), small),
            *([P("AI summary of the month", small), P(_ai_text(ts)), Spacer(1, 4)] if ts.get("ai_summary") else []),
            grid(["Date", "Type", "Hours", "Projects", "Daily update (original)"],
                 [[fmt_d(d["date"]), d["day_type"], d["hours"], ", ".join(d["projects"]), d["note"]] for d in ts["days"]],
                 [20, 12, 12, 32, 106])]
    mn = data.get("manual") or {"items": []}
    els += [P("Added by the employee", h2), P(f"{len(mn['items'])} activities the employee added by hand — not from a module.", small),
            grid(["Date", "Title", "Category", "Description"],
                 [[fmt_d(a["date"]), a["title"] + (f" ({a['project_name']})" if a.get("project_name") else ""),
                   a["category"].replace("_", " "), a["description"] + (f"\n{a['link_url']}" if a.get("link_url") else "")]
                  for a in mn["items"]], [20, 46, 24, 92])]
    c = rq["counts"]
    els += [P("Requirements", h2), P(f"{c['handled']} handled · {c['assigned_in_month']} assigned this month · {c['completed']} completed · "
                                     f"{c['in_progress']} in progress · {c['pending']} pending · {c['submitted']} profiles submitted · {c['placed']} selected", small),
            grid(["Code", "Title", "Client", "Role", "Status", "Sent", "Selected"],
                 [[i["code"], i["title"], i["client"], ", ".join(i["roles"]), i["status"], i["submitted_in_month"], i["placed_in_month"]] for i in rq["items"]],
                 [26, 50, 30, 26, 18, 16, 16])]
    if rq["submissions"]:
        els += [Spacer(1, 4), grid(["Profile", "Requirement", "Status", "Submitted"],
                                   [[s["candidate"], s["jd_code"], s["status"], fmt_dt(s["submitted_at"])] for s in rq["submissions"]],
                                   [50, 40, 30, 62])]
    c = dp["counts"]
    els += [P("Deployments", h2), P(f"{c['handled']} handled · {c['active']} active · {c['pending']} pending · {c['started_in_month']} started · "
                                    f"{c['ended_in_month']} ended this month · {c['checkins']} check-ins", small),
            grid(["Person", "Role", "Client", "Status", "Billing", "Involvement"],
                 [[d["candidate"], d["role"], d["client"], d["status"], f"{fmt_d(d['billing_start'])} → {fmt_d(d['billing_end']) or 'open'}",
                   ", ".join(d["involvement"])] for d in dp["items"]],
                 [32, 30, 32, 16, 42, 30])]
    if dp["checkins"]:
        els += [Spacer(1, 4), grid(["Check-in", "Person", "Health", "Note"],
                                   [[fmt_d(x["date"]), x["candidate"], x["health"], x["note"]] for x in dp["checkins"]], [20, 36, 16, 110])]
    c = sc["counts"]
    els += [P("AI Screener reports", h2), P(f"{c['sent']} sent · {c['completed']} completed · {c['in_flight']} in flight · "
                                            f"{c['awaiting_decision']} awaiting decision · {c['decided']} decided · {c['decisions_recorded']} decisions recorded by them", small),
            grid(["Candidate", "Requirement", "Status", "Invited", "Score", "AI verdict", "Decision"],
                 [[s["candidate"], s["jd_code"], s["status"], fmt_dt(s["invite_sent_at"]), s["score"], s["ai_verdict"],
                   s["decision"] or ("awaiting" if s["awaiting"] else "")] for s in sc["items"]],
                 [34, 26, 20, 34, 14, 22, 32])]
    if meta.get("events"):
        els += [P("History", h2), grid(["When", "Event", "By", "Note"],
                                       [[fmt_dt(e["created_at"]), e["event"], e.get("actor") or "Scheduler", e.get("note")] for e in meta["events"]],
                                       [34, 24, 40, 84])]
    doc.build(els)
    return buf.getvalue()
