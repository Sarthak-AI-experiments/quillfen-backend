"""Branded, downloadable PDF report for a screening session.

Renders a self-contained HTML document (Acme header, score, rubric with
verbatim evidence, identity photos, integrity signals with their snapshot
proof, timeline, transcript, coding exercise) and prints it via the same
headless-Chromium pipeline the resume renderer uses. All images are inlined
as data URIs pulled from S3, so the PDF is a complete evidence pack.
"""
import base64
import html as H
import pathlib
import logging
from pathlib import Path
from datetime import timezone

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.jd import JobDescription
from app.models.screening import ScreeningSession, ScreeningTurn, ScreeningMedia
from app.services import s3 as s3svc

log = logging.getLogger(__name__)

BRAND_GRAD = "linear-gradient(135deg,#2F70FF,#7B61FF)"
_LOCKUP = pathlib.Path(__file__).resolve().parent.parent / "templates" / "report" / "brand-lockup-dark.png"


# Devanagari glyphs for Hindi interviews and practice calls: the prod box ships
# only Noto Sans (Latin) and Liberation, so every Hindi line in the PDF rendered
# as boxes (2026-10-23). The TTFs are bundled with the app, not the OS.
_FONT_DIR = str((Path(__file__).resolve().parent.parent / "assets" / "fonts"))


def _brand_logo() -> str:
    """Official white Acme One lockup, inlined; tiny mic glyph fallback."""
    try:
        b64 = base64.b64encode(_LOCKUP.read_bytes()).decode()
        return f'<img src="data:image/png;base64,{b64}" style="height:20px;vertical-align:-4px"/>'
    except Exception:
        return ('<svg viewBox="0 0 24 24" width="22" height="22" fill="#fff" style="vertical-align:-5px">'
                '<path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 1 0-6 0v6a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2z"/></svg>')


def _img_uri(s3_key: str, cap: int = 400_000) -> str | None:
    try:
        raw = s3svc.get_object_bytes(s3_key)
        if len(raw) > cap:
            return None
        return "data:image/jpeg;base64," + base64.b64encode(raw).decode()
    except Exception:
        log.warning("report: could not inline %s", s3_key)
        return None


def _ev_text(q) -> str:
    """Evidence items are strings in schema v2, but Nova (schema-in-prompt on
    Bedrock, not hard-enforced) sometimes emits {quote, turn} objects here too.
    Render either."""
    if isinstance(q, dict):
        t = q.get("turn")
        return str(q.get("quote", "")) + (f" (Q{t})" if t else "")
    return str(q)


def _fmt(dt) -> str:
    if not dt:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%d %b %Y, %H:%M")


def _rel(dt, start) -> str:
    if not dt or not start:
        return ""
    a = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    b = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    s = max(0, int((a - b).total_seconds()))
    return f"+{s // 60:02d}:{s % 60:02d}"


def _score_color(v: float | None) -> str:
    if v is None:
        return "#aeaeb2"
    return "#1d7a35" if v >= 7 else "#a04d00" if v >= 4 else "#c40012"


_REC_LABEL = {"proceed": "Proceed", "hold": "Hold", "reject": "Reject", "inconclusive": "Inconclusive"}
_REC_COLOR = {"proceed": "#1d7a35", "hold": "#a04d00", "reject": "#c40012", "inconclusive": "#6e6e73"}


def build_report_html(db: Session, sess: ScreeningSession) -> str:
    if (sess.blueprint or {}).get("mode") == "practice":
        return _build_practice_html(db, sess)
    return _build_screening_html(db, sess)


def _build_practice_html(db: Session, sess: ScreeningSession) -> str:
    """Call Practice: a coaching sheet, not a hiring report. No recommendation
    pill, no rubric, no proctoring, no identity check — those are screening
    concepts. Same page chrome and CSS."""
    import html as H
    from app.models.candidate import Candidate
    from app.models.screening import ScreeningTurn
    e = H.escape
    cand = db.get(Candidate, sess.candidate_id) if sess.candidate_id else None
    rpt = sess.report or {}
    c = rpt.get("coaching") or {}
    persona = c.get("persona") or (sess.blueprint or {}).get("persona") or {}
    role = str((sess.jd_snapshot or {}).get("title") or "Practice call")
    ready = {"ready": ("Ready to call", "#1a7f37"), "practise_more": ("Practise more", "#b35c00"),
             "not_yet": ("Not yet", "#b42318")}.get(c.get("readiness") or "", ("—", "#6e6e73"))
    turns = (db.query(ScreeningTurn).filter(ScreeningTurn.session_id == sess.id).order_by(ScreeningTurn.seq).all())
    parts: list[str] = []
    parts.append(f"""
    <div class="band">
      <div class="brand">{_brand_logo()}<span>Call Practice</span></div>
      <div class="conf">COACHING SHEET — FOR THE CALLER AND THEIR COACH</div>
    </div>
    <div class="hero">
      <div>
        <div class="role">{e(role.upper())}</div>
        <h1>{e(cand.full_name if cand else 'Caller')}</h1>
        <div class="meta">{e(cand.primary_email or '') if cand else ''}
          &nbsp;·&nbsp; {_fmt(sess.started_at or sess.created_at)}
          {f"&nbsp;·&nbsp; {sess.duration_sec // 60}m {sess.duration_sec % 60}s" if sess.duration_sec else ""}
          {f"&nbsp;·&nbsp; spoke with {e(persona.get('name', ''))}{', ' + e(persona.get('role', '')) if persona.get('role') else ''}" if persona.get('name') else ''}</div>
        <div class="recpill" style="color:{ready[1]}">Readiness: <b>{ready[0]}</b> — a practice verdict, not a hiring decision</div>
      </div>
      <div class="scorebox" style="border-color:{_score_color(sess.overall_score)}">
        <div class="scoreval" style="color:{_score_color(sess.overall_score)}">
          {f"{sess.overall_score:.1f}" if sess.overall_score is not None else "—"}</div>
        <div class="scorecap">/ 10 pitch</div>
      </div>
    </div>""")
    if sess.outcome_reason:
        parts.append(f'<div class="notice">{e(sess.outcome_reason)}</div>')
    if not c:
        parts.append('<div class="sec"><h2>No coaching sheet</h2><p class="mut">The call was too short to coach, or scoring is still running.</p></div>')
    else:
        parts.append(f"""
    <div class="sec"><h2>At a glance</h2>
      <div class="kpis">
        <span>Facts covered <b>{c.get('facts_covered', 0)}/{c.get('facts_total', 0)}</b></span>
        <span>Objections handled <b>{c.get('objections_handled', 0)}/{c.get('objections_raised', 0)} raised</b></span>
        <span>Asks made <b>{c.get('asks_made', 0)}/{c.get('asks_total', 0)}</b></span>
        <span>Next step named <b>{'yes' if (c.get('closing') or {}).get('next_step_named') else 'no'}</b></span>
      </div></div>""")
        if sess.summary:
            parts.append(f'<div class="sec"><h2>Coach\'s note</h2><p>{e(sess.summary)}</p></div>')
        fixes = c.get("top_fixes") or []
        if fixes:
            parts.append('<div class="sec"><h2>Fix these three first</h2><ol>' + "".join(f"<li>{e(x)}</li>" for x in fixes) + "</ol></div>")
        objs = c.get("objections") or []
        if objs:
            rows = []
            for o in objs:
                if not o.get("raised"):
                    rows.append(f'<div class="obj"><div class="q">{e(o.get("label", ""))} <span class="mut">— not raised this time</span></div>'
                                + (f'<div class="say"><b>Say it like this</b> {e(o.get("say_it_like_this", ""))}</div>' if o.get("say_it_like_this") else "") + "</div>")
                    continue
                sc = float(o.get("score") or 0)
                rows.append(f"""<div class="obj">
          <div class="q">{e(o.get("label", ""))} <span style="color:{_score_color(sc)}">{sc:.0f}/10</span></div>
          {f'<div class="a"><b>Worked</b> {e(o.get("what_worked", ""))}</div>' if o.get("what_worked") else ''}
          {f'<div class="a"><b>Fix</b> {e(o.get("what_to_fix", ""))}</div>' if o.get("what_to_fix") else ''}
          {f'<div class="a mut">“{e(o.get("evidence", ""))}”</div>' if o.get("evidence") else ''}
          {f'<div class="say"><b>Say it like this</b> {e(o.get("say_it_like_this", ""))}</div>' if o.get("say_it_like_this") else ''}
        </div>""")
            parts.append('<div class="sec"><h2>Objections</h2>' + "".join(rows) + "</div>")
        pts = c.get("pitch_points") or []
        if pts:
            li = []
            for ptx in pts:
                ok = ptx.get("covered") and ptx.get("accurate", True)
                mark = "✓" if ok else ("△" if ptx.get("covered") else "✗")
                col = "#1a7f37" if ok else ("#b35c00" if ptx.get("covered") else "#b42318")
                note = ptx.get("note") or ""
                li.append(f'<li><span style="color:{col};font-weight:700">{mark}</span> {e(ptx.get("text", ""))}'
                          + (f' <span class="mut">— {e(note)}</span>' if note and not ok else "") + "</li>")
            parts.append('<div class="sec"><h2>The facts</h2><ul class="plain">' + "".join(li) + "</ul></div>")
        unsup = c.get("unsupported_claims") or []
        if unsup:
            parts.append('<div class="sec"><h2>Said, but not in the brief</h2><ul class="plain">'
                         + "".join(f'<li><span style="color:#b42318;font-weight:700">!</span> “{e(u.get("quote", ""))}” <span class="mut">— {e(u.get("why", ""))}</span></li>' for u in unsup) + "</ul></div>")
        asks = c.get("asks") or []
        if asks:
            parts.append('<div class="sec"><h2>The asks</h2><ul class="plain">'
                         + "".join(f'<li><span style="color:{"#1a7f37" if a.get("made") else "#b42318"};font-weight:700">{"✓" if a.get("made") else "✗"}</span> {e(a.get("text", ""))}</li>' for a in asks) + "</ul></div>")
        clo = c.get("closing") or {}
        if clo:
            parts.append(f'<div class="sec"><h2>The close</h2><p>Concrete next step: <b>{"yes" if clo.get("next_step_named") else "no"}</b> &nbsp;·&nbsp; Polite: <b>{"yes" if clo.get("polite") else "no"}</b>'
                         + (f'<br><span class="mut">{e(clo.get("note", ""))}</span>' if clo.get("note") else "") + "</p></div>")
    if turns:
        who = e(persona.get("name") or "Persona")
        me = e((cand.full_name or "Caller").split(" ")[0] if cand else "Caller")
        parts.append('<div class="sec"><h2>Transcript</h2>' + "".join(
            f'<div class="turn"><div class="q">{who}: {e(t.question_text or "")}</div>'
            + (f'<div class="a">{me}: {e(t.answer_text)}</div>' if t.answer_text else "") + "</div>"
            for t in turns) + "</div>")
    return _wrap(parts, footer="Acme One Call Practice · coaching sheet — practice, not a hiring decision")


def _build_screening_html(db: Session, sess: ScreeningSession) -> str:
    cand = db.get(Candidate, sess.candidate_id)
    jd = db.get(JobDescription, sess.jd_id) if sess.jd_id else None
    turns = (db.query(ScreeningTurn).filter_by(session_id=sess.id)
             .order_by(ScreeningTurn.seq).all())
    media = {m.id: m for m in db.query(ScreeningMedia)
             .filter_by(session_id=sess.id)
             .filter(ScreeningMedia.deleted_at.is_(None)).all()}
    reference = next((m for m in media.values() if m.kind == "reference"), None)
    selfie = next((m for m in media.values() if m.kind == "selfie"), None)

    e = H.escape
    role = (sess.jd_snapshot or {}).get("title") or (jd.title if jd else "Screening interview")
    rec = sess.recommendation or "—"

    parts: list[str] = []
    parts.append(f"""
    <div class="band">
      <div class="brand">{_brand_logo()}<span>AI Screener</span></div>
      <div class="conf">CONFIDENTIAL — INTERVIEW REPORT</div>
    </div>
    <div class="hero">
      <div>
        <div class="role">{e(role.upper())}</div>
        <h1>{e(cand.full_name if cand else 'Candidate')}</h1>
        <div class="meta">{e(cand.primary_email or '') if cand else ''}
          &nbsp;·&nbsp; {_fmt(sess.started_at or sess.created_at)}
          {f"&nbsp;·&nbsp; {sess.duration_sec // 60}m {sess.duration_sec % 60}s" if sess.duration_sec else ""}
          &nbsp;·&nbsp; {e(sess.status.replace('_', ' '))}</div>
        <div class="recpill" style="color:{_REC_COLOR.get(rec, '#6e6e73')}">
          AI recommendation: <b>{e(_REC_LABEL.get(rec, rec))}</b> — final decision rests with a human reviewer
        </div>
      </div>
      <div class="scorebox" style="border-color:{_score_color(sess.overall_score)}">
        <div class="scoreval" style="color:{_score_color(sess.overall_score)}">
          {f"{sess.overall_score:.1f}" if sess.overall_score is not None else "—"}</div>
        <div class="scorecap">/ 10 overall</div>
      </div>
    </div>""")

    if sess.outcome_reason:
        parts.append(f'<div class="notice">{e(sess.outcome_reason)}</div>')

    if sess.summary:
        parts.append(f'<h2>Summary</h2><p class="summary">{e(sess.summary)}</p>')

    # JD fit — requirement coverage, a separate instrument from the rubric
    fit = (sess.report or {}).get("jd_fit") or {}
    if fit.get("requirements"):
        _ST = {"demonstrated": ("Demonstrated", "#1d7a35"), "partial": ("Partial", "#a04d00"),
               "not_demonstrated": ("Not demonstrated", "#c40012"), "not_asked": ("Not asked", "#6e6e73")}
        score_html = (f'<span class="fitscore" style="color:{_score_color((fit["score"] or 0) / 10)}">'
                      f'{fit["score"]}<small>/100</small></span>' if fit.get("score") is not None else "")
        cov = ("All important requirements were probed." if fit.get("coverage") == "all_covered"
               else f'{len(fit.get("missed_questions") or [])} important requirement(s) were never probed — see below.')
        rows = ""
        for q in fit["requirements"]:
            lbl, col = _ST.get(q.get("status"), _ST["not_asked"])
            rows += (f'<tr><td class="imp">{e((q.get("importance") or "").upper())}</td>'
                     f'<td>{e(q.get("requirement") or "")}<div class="why">{e(q.get("reasoning") or "")}</div></td>'
                     f'<td class="st" style="color:{col}">{lbl}</td>'
                     f'<td class="sc">{"—" if q.get("status") == "not_asked" else f"{q.get(chr(115)+chr(99)+chr(111)+chr(114)+chr(101)):g}/10"}</td></tr>')
        missed = ""
        for m in fit.get("missed_questions") or []:
            missed += (f'<div class="missed"><b>{e(m.get("requirement") or "")}</b> — {e(m.get("why_it_matters") or "")}'
                       f'<div class="ask">Ask next: {e(m.get("suggested_question") or "")}</div></div>')
        strengths = ", ".join(fit.get("declared_strengths") or [])
        parts.append(
            f'<h2>JD fit <span class="sub">requirement coverage · separate from the interview score</span></h2>'
            f'<div class="fithead">{score_html}<div><p class="summary">{e(fit.get("summary") or "")}</p>'
            f'<p class="cov">{cov}</p>'
            + (f'<p class="cov">Candidate named as strongest: {e(strengths)}</p>' if strengths else "")
            + f'</div></div><table class="fit">{rows}</table>'
            + (f'<h3>Missed questions</h3>{missed}' if missed else "")
        )

    # v2 report document: competencies, strengths/concerns/probes, comm, trust
    doc = sess.report or {}
    bench = ((doc.get("verdict") or {}).get("benchmark") or {})
    if bench.get("percentile") is not None:
        parts.append(
            f'<div class="bench">Ranked <b>#{bench["rank"]}</b> of {bench["cohort_n"]} completed'
            f' screenings for this requirement (top {100 - bench["percentile"]}%).</div>')

    comps = doc.get("competencies") or []
    if comps:
        rows = ""
        for c in comps:
            sc = float(c.get("score") or 0)
            met = "".join(f'<div class="anch ok">&#10003; {e(a)}</div>' for a in (c.get("anchors_met") or [])[:3])
            miss = "".join(f'<div class="anch no">&#9675; {e(a)}</div>' for a in (c.get("anchors_missed") or [])[:3])
            ev = "".join(f'<div class="quote">&ldquo;{e(q.get("quote", ""))}&rdquo; <span class="mut">(Q{q.get("turn")})</span></div>'
                         for q in (c.get("evidence") or [])[:2])
            rows += f"""
            <div class="comp">
              <div class="rubric-head"><span>{e(str(c.get('key', '')).replace('_', ' ').title())}
                <span class="lvl">observed: {e(str(c.get('level_observed', '')))}</span></span>
                <span><b style="color:{_score_color(sc)}">{sc:g}</b>/10</span></div>
              <div class="bar"><div style="width:{max(3, sc * 10):g}%;background:{_score_color(sc)}"></div></div>
              {met}{miss}{ev}
            </div>"""
        parts.append(f"<h2>Competencies</h2>{rows}")

    def _lst(title: str, items: list, color: str) -> str:
        if not items:
            return ""
        lis = "".join(f'<div class="sline" style="border-color:{color}">{e(x)}</div>' for x in items)
        return f'<h3>{title}</h3>{lis}'

    scp = (_lst("Strengths", doc.get("strengths") or [], "#34c759")
           + _lst("Concerns", doc.get("concerns") or [], "#ff9500")
           + _lst("Probe in the next round", doc.get("next_round_probes") or [], "#7B61FF"))
    if scp:
        parts.append(f'<h2>Assessment highlights</h2>{scp}')

    comm = doc.get("communication") or {}
    integ = doc.get("integrity") or {}
    if comm or integ:
        cells = ""
        for label, val in (
            ("Talk ratio", f"{round((comm.get('talk_ratio') or 0) * 100)}%" if comm.get("talk_ratio") is not None else "—"),
            ("Avg answer", f"{round(comm.get('avg_answer_words') or 0)} words" if comm.get("avg_answer_words") else "—"),
            ("Pace (est.)", f"~{comm.get('est_wpm')} wpm" if comm.get("est_wpm") else "—"),
            ("Filler rate", f"{(comm.get('filler_rate') or 0) * 100:.1f}%" if comm.get("filler_rate") is not None else "—"),
            ("Trust score", f"{integ.get('score', '—')}/100"),
        ):
            cells += f'<span><span class="mut">{label}</span>&nbsp; <b>{val}</b></span>'
        pens = "".join(
            f'<li>&minus;{b["penalty"]} {e(str(b["flag"]).replace("_", " "))}'
            + (f' &times;{b["count"]}' if b.get("count", 1) > 1 else "") + "</li>"
            for b in (integ.get("breakdown") or []))
        cov = integ.get("coverage") or {}
        cov_line = ""
        if cov:
            cov_line = (
                f'<p class="mut" style="font-size:9.5px">Proctoring coverage: '
                f'{cov.get("snapshots_analyzed", 0)} frame checks, '
                f'{cov.get("frames_flagged", 0)} flagged'
                + (" · fullscreen held" if cov.get("fullscreen_held") else " · left fullscreen")
                + (" · <b>second display detected</b>" if cov.get("second_display") else "")
                + ".</p>")
        comp_turns = [t for t in (integ.get("compliance_review_turns") or []) if t]
        comp_line = (
            f'<div class="notice">Compliance review required: the interviewer may have touched'
            f' a protected topic at turn {", ".join(str(t) for t in comp_turns)}.'
            f' Review before using this report in a decision.</div>' if comp_turns else "")
        parts.append(
            f'<h2>Communication &amp; trust</h2><div class="telemetry">{cells}</div>'
            + cov_line
            + (f'<ul class="reasons">{pens}</ul>' if pens else "")
            + comp_line)

    # identity
    idc = sess.identity_check or {}
    if idc or reference or selfie:
        imgs = ""
        for m, cap in ((reference, "Photo on file"), (selfie, "Check-in selfie")):
            if m:
                uri = _img_uri(m.s3_key)
                if uri:
                    imgs += f'<figure><img src="{uri}"/><figcaption>{cap}</figcaption></figure>'
        status_txt = {
            "verified": "Identity verified", "mismatch": "PHOTO DID NOT MATCH",
            "no_reference": "Baseline photo recorded (no reference on file)",
            "no_face": "No clear face in the check-in photo",
            "error": "Verification unavailable", "skipped": "Skipped",
        }.get(idc.get("status"), "Not performed")
        conf = f" · {idc['confidence']}% confidence" if idc.get("confidence") is not None else ""
        parts.append(f"""
        <h2>Identity verification</h2>
        <div class="idrow">{imgs}
          <div class="idtext"><b>{e(status_txt)}</b>{conf}
            {f'<p>{e(idc.get("notes") or "")}</p>' if idc.get("notes") else ''}</div>
        </div>""")

    # rubric
    if sess.topic_scores:
        rows = ""
        for t in sess.topic_scores:
            sc = float(t.get("score") or 0)
            evid = "".join(f'<div class="quote">&ldquo;{e(_ev_text(q))}&rdquo;</div>' for q in (t.get("evidence") or [])[:3])
            rows += f"""
            <div class="rubric-row">
              <div class="rubric-head"><span>{e(t.get('topic', ''))}</span>
                <span class="rubric-score">{e(str(t.get('confidence', '')))} confidence ·
                  <b style="color:{_score_color(sc)}">{sc:g}</b>/10</span></div>
              <div class="bar"><div style="width:{max(3, sc * 10):g}%;background:{_score_color(sc)}"></div></div>
              {evid}
            </div>"""
        parts.append(f"<h2>Rubric</h2>{rows}")

    # integrity signals with photo evidence
    flags = sess.integrity_flags or []
    if flags:
        items = ""
        for f in flags:
            if not isinstance(f, dict):
                f = {"flag": str(f)}
            uri = None
            if f.get("media_id") and f["media_id"] in media:
                uri = _img_uri(media[f["media_id"]].s3_key)
            items += f"""
            <div class="flagcard">
              {f'<img src="{uri}"/>' if uri else ''}
              <div><b>{e(str(f.get('flag', '')).replace('_', ' '))}</b>
                {f"<div class='flagmeta'>turn {f['turn']}</div>" if f.get('turn') else ''}
                {f"<div class='flagmeta'>{e(str(f.get('at', ''))[:16].replace('T', ' '))}</div>" if f.get('at') else ''}
              </div>
            </div>"""
        parts.append(f"""
        <h2>Integrity signals</h2>
        <p class="mut">Evidence for the reviewer's judgement — signals are never used to auto-reject.</p>
        <div class="flaggrid">{items}</div>""")

    # coding round — every submitted exercise (3-exercise rounds) or the legacy single one
    c = sess.coding or {}
    exercises = [x for x in (c.get("challenges") or []) if x.get("submitted_at")] \
        if c.get("challenges") is not None else ([c] if c.get("submitted_at") else [])
    if exercises:
        blocks = []
        for i, ex in enumerate(exercises):
            tel = ex.get("telemetry") or {}
            verdict = ex.get("verdict") or {}
            runs = ex.get("runs") or []
            last = runs[-1] if runs else {}
            meta = ex.get("challenge") or {}
            tests = last.get("tests") or []
            passed = sum(1 for t in tests if t.get("passed"))
            vcol = {"clean": "#1d7a35", "suspect": "#a04d00", "flagged": "#c40012"}.get(verdict.get("suspicion"), "#6e6e73")
            reasons = "".join(f'<li>{e(r)}</li>' for r in (verdict.get("reasons") or []))
            blocks.append(f"""
        <h3>Exercise {i+1}{f" &middot; {e(str(meta.get('kind')))}" if meta.get('kind') else ''}{f" &middot; {e(str(meta.get('difficulty')))}" if meta.get('difficulty') else ''}{f" &middot; {e(str(ex.get('language')))}" if ex.get('language') else ''}</h3>
        <p class="summary">{e(str(meta.get('prompt', '')))}</p>
        <div class="telemetry">
          <span><b style="color:{vcol}">{e(str(verdict.get('suspicion', '')).upper())}</b></span>
          {f'<span>{passed}/{len(tests)} checks passed</span>' if tests else ''}
          <span>{tel.get('keystrokes', 0)} keystrokes</span>
          <span>{tel.get('pasted_chars', 0)} chars pasted</span>
          <span>{tel.get('time_spent_sec', 0)}s spent</span>
          <span>{tel.get('tab_switches', 0)} tab switches</span>
          <span>{len(runs)} runs</span>
          {'<span>hint used</span>' if ex.get('hint') else ''}
        </div>
        {f'<ul class="reasons">{reasons}</ul>' if reasons else ''}
        <pre class="code">{e(str(ex.get('code') or ''))}</pre>
        {f'<div class="runout"><b>Last run</b> &middot; exit {last.get("exit_code")} &middot; {last.get("duration_ms")}ms<pre>{e((last.get("stdout") or "") + (last.get("stderr") or ""))}</pre></div>' if last else ''}""")
        parts.append(f"<h2>Coding round <span class=\"sub\">{len(exercises)} exercise{'s' if len(exercises) != 1 else ''} submitted</span></h2>" + "".join(blocks))

    # candidate experience
    cf = sess.candidate_feedback or {}
    if cf.get("rating"):
        stars = "&#9733;" * int(cf["rating"]) + "&#9734;" * (5 - int(cf["rating"]))
        parts.append(
            f'<h2>Candidate experience</h2><p>{stars} ({cf["rating"]}/5)'
            + (f' &mdash; &ldquo;{e(str(cf.get("comment") or ""))}&rdquo;' if cf.get("comment") else "")
            + "</p>")

    # timeline
    ev: list[tuple] = []
    if sess.invite_sent_at: ev.append((sess.invite_sent_at, "Invite sent"))
    if sess.scheduled_at: ev.append((sess.scheduled_at, "Scheduled slot"))
    if sess.invite_opened_at: ev.append((sess.invite_opened_at, "Link opened"))
    if sess.consent_given_at: ev.append((sess.consent_given_at, "Consent given"))
    if sess.started_at: ev.append((sess.started_at, "Interview started"))
    if sess.ended_at: ev.append((sess.ended_at, "Interview ended"))
    ev.sort(key=lambda x: x[0])
    if ev:
        rows = "".join(
            f'<tr><td class="tl-t">{_fmt(t)}</td><td class="tl-r">{_rel(t, sess.started_at)}</td><td>{e(lbl)}</td></tr>'
            for t, lbl in ev)
        parts.append(f'<h2>Timeline</h2><table class="tl">{rows}</table>')

    # transcript
    if turns:
        qa = ""
        for t in turns:
            sus = ""
            if t.suspicion and t.suspicion != "clean":
                col = "#c40012" if t.suspicion == "flagged" else "#a04d00"
                sus = f'<span class="sus" style="color:{col}" title="{e(t.suspicion_reason or "")}">{e(t.suspicion)}</span>'
            score = (f'<span class="tscore" style="color:{_score_color(t.score)}">{t.score:g}/10</span>'
                     if t.score is not None else "")
            qa += f"""
            <div class="turn">
              <div class="q"><span class="who">Q{t.seq}</span> {e(t.question_text or '')} {score} {sus}</div>
              {f'<div class="a">{e(t.answer_text)}</div>' if t.answer_text else '<div class="a mut">no answer</div>'}
            </div>"""
        parts.append(f"<h2>Transcript</h2>{qa}")

    return _wrap(parts)



def render_report_pdf(db: Session, sess: ScreeningSession) -> bytes:
    html = build_report_html(db, sess)
    # WeasyPrint first: it implements @page margin boxes (the page footer),
    # which Chromium's print pipeline ignores. Chromium is the fallback for
    # hosts missing WeasyPrint's system libraries.
    try:
        from weasyprint import HTML
        return HTML(string=html).write_pdf()
    except Exception:
        log.warning("weasyprint unavailable — falling back to chromium print")
        from app.services.resume_renderer import _render_pdf_chromium
        return _render_pdf_chromium(html)


def _wrap(parts: list[str], footer: str = "Acme One AI Screener · advisory report — every hiring decision is made by a human") -> str:
    body = "".join(parts)
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
  @font-face {{ font-family: "Noto Sans Devanagari"; font-weight: 400; src: url("file://{_FONT_DIR}/NotoSansDevanagari-Regular.ttf"); }}
  @font-face {{ font-family: "Noto Sans Devanagari"; font-weight: 700; src: url("file://{_FONT_DIR}/NotoSansDevanagari-Bold.ttf"); }}
  @page {{ size: A4; margin: 16mm 14mm 18mm;
           @bottom-center {{ content: "{footer} · page " counter(page);
                             font: 8px -apple-system, Arial; color: #98989d; }} }}
  * {{ box-sizing: border-box; }}
  body {{ font: 11px/1.5 -apple-system, "Helvetica Neue", Arial, "Noto Sans Devanagari", sans-serif; color: #1d1d1f; margin: 0; }}
  .fithead {{ display: flex; gap: 16px; align-items: flex-start; margin: 4px 0 8px; }}
  .fitscore {{ font-size: 30px; font-weight: 800; line-height: 1; min-width: 92px; }}
  .fitscore small {{ font-size: 11px; color: #98989d; font-weight: 600; }}
  .cov {{ font-size: 10.5px; color: #6e6e73; margin: 4px 0 0; }}
  h2 .sub {{ font-size: 9.5px; font-weight: 500; color: #98989d; margin-left: 6px; }}
  table.fit {{ width: 100%; border-collapse: collapse; font-size: 10.5px; }}
  table.fit td {{ padding: 5px 6px; border-top: 1px solid #ececef; vertical-align: top; }}
  table.fit .imp {{ width: 44px; font-size: 8.5px; font-weight: 700; color: #6e6e73; letter-spacing: .04em; }}
  table.fit .st {{ width: 92px; font-weight: 600; white-space: nowrap; }}
  table.fit .sc {{ width: 44px; text-align: right; font-weight: 700; }}
  table.fit .why {{ color: #6e6e73; font-size: 9.5px; margin-top: 2px; }}
  .missed {{ border-left: 2px solid #7c3aed; padding: 4px 10px; margin: 6px 0; font-size: 10.5px; }}
  .missed .ask {{ color: #6e6e73; margin-top: 2px; }}
  .band {{ display: flex; justify-content: space-between; align-items: center;
           background: {BRAND_GRAD}; color: #fff; border-radius: 12px; padding: 12px 18px; }}
  .brand {{ font-size: 13px; font-weight: 700; letter-spacing: .02em; }}
  .brand span {{ margin-left: 8px; }}
  .conf {{ font-size: 8px; letter-spacing: .14em; opacity: .85; font-weight: 600; }}
  .hero {{ display: flex; justify-content: space-between; align-items: center; margin: 20px 2px 6px; }}
  .role {{ font-size: 9px; font-weight: 700; letter-spacing: .1em; color: #86868b; }}
  h1 {{ font-size: 24px; margin: 3px 0 5px; letter-spacing: -.02em; }}
  .meta {{ color: #6e6e73; font-size: 10px; }}
  .recpill {{ margin-top: 9px; font-size: 10.5px; }}
  .scorebox {{ border: 3px solid; border-radius: 50%; width: 84px; height: 84px; text-align: center;
               display: flex; flex-direction: column; justify-content: center; flex-shrink: 0; }}
  .scoreval {{ font-size: 22px; font-weight: 800; }}
  .scorecap {{ font-size: 8px; color: #86868b; }}
  h2 {{ font-size: 13px; margin: 22px 0 8px; letter-spacing: -.01em;
        border-bottom: 1.5px solid #ececf0; padding-bottom: 5px; }}
  .summary {{ white-space: pre-wrap; }}
  h3 {{ font-size: 11px; margin: 12px 0 6px; color: #424245; }}
  .bench {{ background: #1d1d1f; color: #fff; display: inline-block; border-radius: 100px;
            padding: 5px 14px; font-size: 10px; font-weight: 600; margin-top: 10px; }}
  .comp {{ margin-bottom: 11px; page-break-inside: avoid; }}
  .lvl {{ font-weight: 400; color: #86868b; font-size: 9px; margin-left: 6px; }}
  .anch {{ font-size: 9.5px; margin-top: 3px; }}
  .anch.ok {{ color: #1d7a35; }}
  .anch.no {{ color: #a04d00; }}
  .sline {{ border-left: 2.5px solid; padding-left: 9px; margin: 4px 0; }}
  .notice {{ background: #fff4e5; border-radius: 8px; padding: 9px 13px; margin-top: 14px;
             color: #8a4b00; font-weight: 600; }}
  .mut {{ color: #86868b; }}
  .idrow {{ display: flex; gap: 14px; align-items: flex-start; }}
  .idrow figure {{ margin: 0; text-align: center; }}
  .idrow img {{ width: 86px; height: 86px; object-fit: cover; border-radius: 10px; }}
  .idrow figcaption {{ font-size: 8px; color: #86868b; margin-top: 3px; }}
  .idtext p {{ color: #6e6e73; margin: 4px 0 0; }}
  .rubric-row {{ margin-bottom: 12px; page-break-inside: avoid; }}
  .rubric-head {{ display: flex; justify-content: space-between; font-weight: 600; margin-bottom: 4px; }}
  .rubric-score {{ font-weight: 400; color: #6e6e73; }}
  .bar {{ height: 5px; border-radius: 3px; background: #f0f0f2; overflow: hidden; }}
  .bar div {{ height: 100%; border-radius: 3px; }}
  .quote {{ font-style: italic; color: #55555a; border-left: 2px solid #e3e3e8;
            padding-left: 9px; margin-top: 5px; }}
  .flaggrid {{ display: flex; flex-wrap: wrap; gap: 10px; }}
  .flagcard {{ border: 1px solid #f2d9b8; background: #fffaf2; border-radius: 10px;
               padding: 8px; width: 158px; page-break-inside: avoid; }}
  .flagcard img {{ width: 100%; height: 92px; object-fit: cover; border-radius: 6px; margin-bottom: 5px; }}
  .flagmeta {{ font-size: 8.5px; color: #a07030; }}
  .telemetry {{ display: flex; gap: 14px; flex-wrap: wrap; color: #6e6e73;
                background: #f7f7f9; border-radius: 8px; padding: 8px 12px; margin: 8px 0; }}
  .reasons {{ color: #c40012; margin: 6px 0; }}
  .code {{ background: #1d1d1f; color: #f5f5f7; border-radius: 10px; padding: 12px 14px;
           font: 9.5px/1.55 "SF Mono", Menlo, monospace; white-space: pre-wrap; word-break: break-word; }}
  .runout {{ background: #f7f7f9; border-radius: 8px; padding: 8px 12px; font-size: 10px; }}
  .runout pre {{ font: 9.5px/1.5 Menlo, monospace; margin: 4px 0 0; white-space: pre-wrap; }}
  .tl {{ border-collapse: collapse; width: 100%; }}
  .tl td {{ padding: 3.5px 10px 3.5px 0; border-bottom: 1px solid #f4f4f6; }}
  .tl-t {{ color: #86868b; white-space: nowrap; width: 118px; }}
  .tl-r {{ color: #0071e3; font-weight: 600; white-space: nowrap; width: 52px; }}
  .turn {{ margin-bottom: 11px; page-break-inside: avoid; }}
  .q {{ font-weight: 600; }}
  .kpis span {{ display:inline-block; margin: 2px 14px 2px 0; color:#3a3a3e; }}
  .obj {{ padding: 7px 0; border-bottom: 1px solid #ececf0; }}
  .say {{ margin: 5px 0 0 20px; padding: 6px 10px; background:#eef0ff; border-radius: 6px; }}
  .say b {{ color:#4f46e5; font-size: 9.5px; letter-spacing:.06em; text-transform: uppercase; margin-right: 6px; }}
  ul.plain {{ list-style: none; padding-left: 0; }} ul.plain li {{ margin: 3px 0; }}
  .turn {{ margin: 4px 0; }}
  .who {{ color: #7B61FF; font-weight: 700; margin-right: 4px; }}
  .a {{ margin: 3px 0 0 20px; color: #3a3a3e; }}
  .tscore {{ font-weight: 700; margin-left: 6px; }}
  .sus {{ font-weight: 700; font-size: 9px; text-transform: uppercase; letter-spacing: .06em; margin-left: 6px; }}
</style></head><body>{body}</body></html>"""
