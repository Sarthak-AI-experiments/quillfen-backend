"""The living sheet — routes.

Cell-level PATCH is the whole API surface for editing: the frontend grid sends
one changed field at a time, exactly like typing in a cell. Every change lands
one BdLeadEvent, which is how remark history and any future timeline exist
without a single "log activity" gesture.
"""
from datetime import date, datetime
from io import BytesIO
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.auth.permissions import filter_by_scope, get_scope, require
from app.database import get_db
from app.models.bd_lead import CHANNEL_STATUSES, CHANNELS, HIGHLIGHTS, BdLead, BdLeadEvent
from app.models.user import User
from app.services.bd_leads import export_workbook, parse_follow_up, parse_workbook

router = APIRouter(prefix="/bd-leads", tags=["BD Leads"])

_EDITABLE = {
    "added_on", "name", "designation", "company", "location", "phone", "email",
    "linkedin_url", "call_status", "email_status", "linkedin_status",
    "whatsapp_status", "follow_up_raw", "remarks", "highlight", "owner_id",
    "source", "notes",
}
_NO_EVENT = {"notes"}   # a page, not a touch — edits are not logged


def _out(l: BdLead) -> dict:
    return {
        "id": l.id, "owner_id": l.owner_id,
        "added_on": l.added_on.isoformat() if l.added_on else None,
        "name": l.name, "designation": l.designation, "company": l.company,
        "location": l.location, "phone": l.phone, "email": l.email,
        "linkedin_url": l.linkedin_url,
        "call_status": l.call_status, "email_status": l.email_status,
        "linkedin_status": l.linkedin_status, "whatsapp_status": l.whatsapp_status,
        "follow_up_raw": l.follow_up_raw,
        "follow_up_on": l.follow_up_on.isoformat() if l.follow_up_on else None,
        "remarks": l.remarks, "highlight": l.highlight, "source": l.source,
        "archived_at": l.deleted_at.isoformat() if l.deleted_at else None,
        "converted_company_id": l.converted_company_id,
        "notes": l.notes,
        "updated_at": l.updated_at.isoformat() if l.updated_at else None,
    }


def _visible_user_ids(db: Session, user_id: str) -> Optional[set[str]]:
    """Whose leads this user may see — None means everyone (all scope).

    Mirrors filter_by_scope's team definition: self plus everyone whose
    manager OR secondary manager is you. Juniors get exactly themselves;
    hidden means hidden — tabs, members and summary all shrink to this set.
    """
    scope = get_scope(db, user_id, "leads", "view")
    if scope == "all":
        return None
    if scope in ("team", "department"):
        from sqlalchemy import or_ as _or
        reports = db.query(User.id).filter(
            _or(User.manager_id == user_id, User.secondary_manager_id == user_id)).all()
        return {user_id, *[r[0] for r in reports]}
    return {user_id}


def _shared_ids(db: Session, user_id: str) -> set[str]:
    from app.models.bd_lead import BdLeadShare
    return {lid for (lid,) in db.query(BdLeadShare.lead_id).filter(BdLeadShare.user_id == user_id).all()}


def _lead_in_scope(db: Session, current: dict, lead_id: str, action: str = "edit",
                   allow_shared: bool = True) -> BdLead:
    q = db.query(BdLead).filter(BdLead.id == lead_id, BdLead.deleted_at.is_(None))
    q = filter_by_scope(q, db=db, user_id=current["id"], module="leads",
                        action=action, owner_column=BdLead.owner_id)
    l = q.first()
    if not l and allow_shared and lead_id in _shared_ids(db, current["id"]):
        # A share grants view + edit; owner-only actions pass allow_shared=False.
        l = db.query(BdLead).filter(BdLead.id == lead_id, BdLead.deleted_at.is_(None)).first()
    if not l:
        # 404, not 403: outside your scope, the row does not exist.
        raise HTTPException(status_code=404, detail="Lead not found")
    return l


def _leads_for(db: Session, current: dict, ids: list[str], action: str = "edit") -> list[BdLead]:
    """Scope rows plus rows shared with you — for batch actions a shared
    colleague may take (outreach, follow-up)."""
    q = db.query(BdLead).filter(BdLead.id.in_(ids), BdLead.deleted_at.is_(None))
    rows = filter_by_scope(q, db=db, user_id=current["id"], module="leads",
                           action=action, owner_column=BdLead.owner_id).all()
    have = {r.id for r in rows}
    shared = _shared_ids(db, current["id"]) & set(ids) - have
    if shared:
        rows += db.query(BdLead).filter(BdLead.id.in_(shared), BdLead.deleted_at.is_(None)).all()
    return rows


def _shares_for(db: Session, lead_ids: list[str]) -> dict[str, list[dict]]:
    """lead_id -> [{id, name, shared_by, note, at}] for every share on those leads."""
    from app.models.bd_lead import BdLeadShare
    if not lead_ids:
        return {}
    rows = db.query(BdLeadShare).filter(BdLeadShare.lead_id.in_(lead_ids)).all()
    uids = {r.user_id for r in rows} | {r.shared_by for r in rows if r.shared_by}
    names = dict(db.query(User.id, User.name).filter(User.id.in_(uids)).all()) if uids else {}
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r.lead_id, []).append({
            "id": r.user_id, "name": names.get(r.user_id), "shared_by": names.get(r.shared_by),
            "note": r.note, "at": r.created_at.isoformat() if r.created_at else None})
    return out


def _bd_members(db: Session, extra_ids: set[str]) -> list[dict]:
    """The people the sheet shows tabs for: the explicit Lead Team list
    (managed on its page, seeded from the BD department), plus anyone who
    happens to own leads — removing a member never hides their leads."""
    from app.models.bd_lead import BdTeamMember
    team_ids = {m.user_id for m in db.query(BdTeamMember).all()}
    users = db.query(User).filter(User.active.is_(True),
                                  User.id.in_(team_ids | extra_ids)).all()
    return [{"id": u.id, "name": u.name, "on_team": u.id in team_ids}
            for u in sorted(users, key=lambda u: (u.name or "").lower())]


@router.get("")
def list_leads(
    owner_id: Optional[str] = None,
    archived: bool = False,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    # deleted_at IS the archive (2026-09-01): Remove never destroyed data —
    # now the archived section is visible, restorable, and the only place a
    # true hard delete exists.
    q = db.query(BdLead).filter(
        BdLead.deleted_at.isnot(None) if archived else BdLead.deleted_at.is_(None))
    if owner_id:
        q = q.filter(BdLead.owner_id == owner_id)
    q = filter_by_scope(q, db=db, user_id=current["id"], module="leads",
                        action="view", owner_column=BdLead.owner_id)
    rows = q.order_by(BdLead.created_at.desc()).all()
    if not archived:
        # Leads shared with you ride along — they belong on your sheet even
        # when the owner is outside your scope. That is the point of sharing.
        have = {r.id for r in rows}
        shared = _shared_ids(db, current["id"]) - have
        if shared:
            extra = db.query(BdLead).filter(BdLead.id.in_(shared), BdLead.deleted_at.is_(None))
            if owner_id:
                extra = extra.filter(BdLead.owner_id == owner_id)
            rows += extra.order_by(BdLead.created_at.desc()).all()
    owner_ids = {r.owner_id for r in rows} | {current["id"]}
    members = _bd_members(db, owner_ids)
    visible = _visible_user_ids(db, current["id"])
    if visible is not None:
        # Hidden means hidden: a junior's tab bar shows only their own book.
        members = [m for m in members if m["id"] in visible]
    owners = {m["id"]: m["name"] for m in members}
    # Owner names for shared rows whose owner has no tab here.
    missing = {r.owner_id for r in rows} - set(owners)
    if missing:
        owners.update(dict(db.query(User.id, User.name).filter(User.id.in_(missing)).all()))
    shares = _shares_for(db, [r.id for r in rows])
    out_rows = []
    for r in rows:
        d = _out(r)
        sh = shares.get(r.id, [])
        d["shared_with"] = [{"id": x["id"], "name": x["name"]} for x in sh]
        mine = next((x for x in sh if x["id"] == current["id"]), None)
        d["shared_by"] = mine["shared_by"] if mine else None
        d["share_note"] = mine["note"] if mine else None
        out_rows.append(d)
    return {"rows": out_rows, "owners": owners, "members": members}


@router.post("")
def create_lead(
    body: dict | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """A new row — empty is fine, like Enter on a fresh Excel line."""
    body = body or {}
    l = BdLead(owner_id=body.get("owner_id") or current["id"], added_on=date.today())
    for f, v in body.items():
        if f in _EDITABLE and f != "owner_id":
            setattr(l, f, v or None)
    if l.follow_up_raw:
        l.follow_up_on = parse_follow_up(l.follow_up_raw)
    db.add(l)
    db.commit()
    return _out(l)


class CellPatch(BaseModel):
    field: str
    value: Optional[str] = None


@router.patch("/{lead_id}")
def patch_cell(
    lead_id: str, body: CellPatch,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    f, v = body.field, (body.value or None)
    if f not in _EDITABLE:
        raise HTTPException(status_code=400, detail=f"Unknown field {f!r}")
    # Re-assignment is the owner's (and their managers') call — a share can't move a lead.
    l = _lead_in_scope(db, current, lead_id, allow_shared=(f != "owner_id"))
    if f in CHANNELS and v is not None and v not in CHANNEL_STATUSES:
        raise HTTPException(status_code=400, detail="Unknown status")
    if f == "highlight" and v is not None and v not in HIGHLIGHTS:
        raise HTTPException(status_code=400, detail="Unknown highlight")
    if f == "added_on":
        try:
            parsed_add = date.fromisoformat(v) if v else None
        except ValueError:
            raise HTTPException(status_code=400, detail="Bad date")
    old = l.added_on.isoformat() if f == "added_on" and l.added_on else (getattr(l, f) if f != "added_on" else None)
    if f not in _NO_EVENT and str(old or "") != str(v or ""):
        db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field=f,
                           old_value=str(old) if old is not None else None,
                           new_value=str(v) if v is not None else None))
    if f == "added_on":
        l.added_on = parsed_add
    else:
        setattr(l, f, v)
    if f == "follow_up_raw":
        l.follow_up_on = parse_follow_up(v)
    db.commit()
    return _out(l)


@router.delete("/{lead_id}")
def delete_lead(
    lead_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    l = _lead_in_scope(db, current, lead_id, allow_shared=False)
    l.deleted_at = func.now()
    db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="deleted",
                       old_value=l.name, new_value=None))
    db.commit()
    return {"ok": True}


class IdsBody(BaseModel):
    ids: list[str]


@router.post("/restore")
def restore_leads(
    body: IdsBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    rows = db.query(BdLead).filter(BdLead.id.in_(body.ids), BdLead.deleted_at.isnot(None)).all()
    for l in rows:
        l.deleted_at = None
        db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="restored",
                           old_value=None, new_value=l.name))
    db.commit()
    return {"restored": len(rows)}


@router.post("/hard-delete")
def hard_delete_leads(
    body: IdsBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """Permanent. Only rows ALREADY archived can die — the two-step rule."""
    rows = db.query(BdLead).filter(BdLead.id.in_(body.ids)).all()
    live = [l for l in rows if l.deleted_at is None]
    if live:
        raise HTTPException(400, "Archive first — hard delete lives in the archived section only")
    for l in rows:
        db.query(BdLeadEvent).filter(BdLeadEvent.lead_id == l.id).delete()
        db.delete(l)
    db.commit()
    return {"deleted": len(rows)}


class BulkAssign(BaseModel):
    ids: list[str]
    owner_id: str


@router.post("/bulk-assign")
def bulk_assign(
    body: BulkAssign,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    rows = db.query(BdLead).filter(BdLead.id.in_(body.ids), BdLead.deleted_at.is_(None)).all()
    for l in rows:
        if l.owner_id != body.owner_id:
            db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="owner_id",
                               old_value=l.owner_id, new_value=body.owner_id))
            l.owner_id = body.owner_id
    db.commit()
    return {"assigned": len(rows)}


class BulkFollowUp(BaseModel):
    ids: list[str]
    follow_up_raw: str


@router.post("/bulk-followup")
def bulk_followup(
    body: BulkFollowUp,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """Snooze five leads to next Monday in one gesture."""
    parsed = parse_follow_up(body.follow_up_raw)
    rows = db.query(BdLead).filter(BdLead.id.in_(body.ids), BdLead.deleted_at.is_(None)).all()
    for l in rows:
        db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="follow_up_raw",
                           old_value=l.follow_up_raw, new_value=body.follow_up_raw))
        l.follow_up_raw = body.follow_up_raw
        l.follow_up_on = parsed
    db.commit()
    return {"updated": len(rows)}


@router.get("/{lead_id}/history")
def lead_history(
    lead_id: str, field: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    _lead_in_scope(db, current, lead_id, action="view")
    q = db.query(BdLeadEvent).filter(BdLeadEvent.lead_id == lead_id)
    if field:
        q = q.filter(BdLeadEvent.field == field)
    rows = q.order_by(BdLeadEvent.created_at.desc()).limit(50).all()
    users = dict(db.query(User.id, User.name).filter(
        User.id.in_([r.user_id for r in rows if r.user_id])).all())
    return [{
        "field": r.field, "old_value": r.old_value, "new_value": r.new_value,
        "by": users.get(r.user_id), "at": r.created_at.isoformat(),
    } for r in rows]


@router.get("/duplicate-check")
def duplicate_check(
    email: Optional[str] = None, phone: Optional[str] = None,
    exclude: Optional[str] = None,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "view")),
):
    """The whisper: informs, never blocks. Email exact (case-folded), phone by
    last 10 digits — the candidate-duplicates recipe."""
    conds = []
    if email and email.strip():
        conds.append(func.lower(BdLead.email) == email.strip().lower())
    if phone:
        digits = "".join(ch for ch in phone if ch.isdigit())[-10:]
        if len(digits) >= 7:
            conds.append(func.right(
                func.regexp_replace(func.coalesce(BdLead.phone, ""), r"\D", "", "g"), 10
            ) == digits)
    if not conds:
        return {"matches": []}
    q = db.query(BdLead).filter(BdLead.deleted_at.is_(None), or_(*conds))
    if exclude:
        q = q.filter(BdLead.id != exclude)
    rows = q.limit(3).all()
    owners = dict(db.query(User.id, User.name).filter(
        User.id.in_([r.owner_id for r in rows])).all())
    return {"matches": [{
        "id": r.id, "name": r.name, "company": r.company,
        "owner": owners.get(r.owner_id),
        "last_touch": max(filter(None, [getattr(r, c) and r.updated_at for c in CHANNELS]),
                          default=r.updated_at).isoformat() if r.updated_at else None,
    } for r in rows]}


@router.get("/summary")
def summary(
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "view")),
):
    """The Summary tab, computed — the numbers the workbook's broken COUNTIFs
    were supposed to report, plus the due/overdue counts Excel never could."""
    rows = filter_by_scope(
        db.query(BdLead).filter(BdLead.deleted_at.is_(None)),
        db=db, user_id=_["id"], module="leads", action="view",
        owner_column=BdLead.owner_id).all()
    owners = dict(db.query(User.id, User.name).filter(
        User.id.in_({r.owner_id for r in rows})).all())
    today = date.today()
    out = {}
    for r in rows:
        m = out.setdefault(r.owner_id, {
            "owner_id": r.owner_id,
            "member": owners.get(r.owner_id, "—"), "total": 0,
            "connected": {c: 0 for c in CHANNELS},
            "due_today": 0, "overdue": 0, "rejected": 0, "converted": 0,
        })
        m["total"] += 1
        for c in CHANNELS:
            if getattr(r, c) == "Connected":
                m["connected"][c] += 1
        if any(getattr(r, c) == "Rejected" for c in CHANNELS):
            m["rejected"] += 1
        if r.converted_company_id:
            m["converted"] += 1
        if r.follow_up_on:
            if r.follow_up_on == today: m["due_today"] += 1
            elif r.follow_up_on < today: m["overdue"] += 1
    return {"members": list(out.values()), "as_of": today.isoformat()}


@router.post("/import")
def import_workbook(
    file: UploadFile = File(...),
    commit: bool = Query(False),
    owners_json: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """Preview by default; commit=true writes. Tab names map to users by first
    name — an unmatched tab lands on the importer, flagged in the preview."""
    blob = file.file.read()
    try:
        parsed = parse_workbook(blob)
    except Exception:
        raise HTTPException(status_code=400, detail="Could not read that file as an .xlsx workbook")
    users = db.query(User).filter(User.active.is_(True)).all()

    def _dist(a: str, b: str) -> int:
        # Small edit distance — enough to bridge Meynesh/Maynesh-grade
        # spelling drift between a tab name and an account.
        if abs(len(a) - len(b)) > 2:
            return 3
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            for j, cb in enumerate(b, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
            prev = cur
        return prev[-1]

    def match_owner(tab: str) -> Optional[str]:
        t = tab.strip().lower()
        firsts = [((u.name or "").strip().lower().split(" ")[0], u.id) for u in users]
        for first, uid in firsts:
            if first == t:
                return uid
        best = min(((first, uid) for first, uid in firsts if first),
                   key=lambda x: _dist(x[0], t), default=None)
        if best and _dist(best[0], t) <= 2:
            return best[1]
        return None

    existing_emails = {e.lower() for (e,) in db.query(BdLead.email).filter(
        BdLead.email.isnot(None), BdLead.deleted_at.is_(None)).all()}
    overrides: dict = {}
    if owners_json:
        import json
        try:
            overrides = json.loads(owners_json)
        except ValueError:
            raise HTTPException(status_code=400, detail="Bad owners mapping")
    visible = _visible_user_ids(db, current["id"])
    report, to_insert = [], []
    for tab in parsed["tabs"]:
        owner = overrides.get(tab["tab"]) or match_owner(tab["tab"])
        if owner and visible is not None and owner not in visible:
            owner = None   # can't import onto someone outside your scope
        dupes = 0
        for r in tab["rows"]:
            if r.get("email") and r["email"].lower() in existing_emails:
                dupes += 1
                continue
            l = BdLead(owner_id=owner or current["id"])
            for f, v in r.items():
                if f == "added_on":
                    try: l.added_on = date.fromisoformat(v)
                    except (ValueError, TypeError): l.added_on = None
                elif f in _EDITABLE:
                    setattr(l, f, v)
            if l.follow_up_raw:
                l.follow_up_on = parse_follow_up(l.follow_up_raw)
            if l.email: existing_emails.add(l.email.lower())
            to_insert.append(l)
        owner_name = next((u.name for u in users if u.id == owner), None)
        report.append({"tab": tab["tab"], "rows": len(tab["rows"]),
                       "owner_matched": bool(owner), "owner_id": owner,
                       "owner_name": owner_name, "duplicates_skipped": dupes})
    if commit:
        db.add_all(to_insert)
        db.commit()
    return {"tabs": report, "total": len(to_insert),
            "skipped_samples": parsed["skipped_samples"], "committed": commit}


@router.get("/export")
def export_leads(
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "view")),
):
    owners = dict(db.query(User.id, User.name).all())
    blob = export_workbook(db, owners)
    return StreamingResponse(
        BytesIO(blob),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f'attachment; filename="Lead_Tracker_{datetime.now():%Y-%m-%d}.xlsx"'},
    )


# ── Outreach: email from the row ─────────────────────────────────────────────
# Cold email that looks written, not designed: plain paragraphs, the BD's
# name, a one-line unsubscribe footer. Sent as the BD via the product identity
# (one@) with replies to the team inbox (bd@) — Satish's call, 2026-08-31.

_DAILY_CAP = 50
_RESEND_DAYS = 14
_MERGE = ("first_name", "name", "company", "designation", "location")


STAGES = ("cold", "followup", "warm", "dormant")
STAGE_ORDER = {s: i for i, s in enumerate(STAGES)}

_DEFAULT_OUTREACH = {
    # own = From/Reply-To are the BD (priyam.jain@…); shared = one@ with the BD's
    # name and replies to bd@ (Satish, 2026-09-03: "BDs own address").
    "sender_policy": "own",
    "cc_bd": True,
    "daily_cap": 50,
    "resend_days": 14,
    "default_followup_days": 5,      # working days; scheduling itself lands in P2
    "footer": {
        "tagline": "Empowering vision · AI-driven software solutions",
        "website": "https://example.com",
        "linkedin": "https://www.linkedin.com/company/acme-software",
        "badges": ["CMMI Level 5", "ISO 27001", "ISO 9001"],
    },
}


def _outreach_settings(db: Session) -> dict:
    import json
    from app.models.bd_lead import BdSetting
    cfg = json.loads(json.dumps(_DEFAULT_OUTREACH))
    row = db.query(BdSetting).filter(BdSetting.key == "outreach").first()
    if row:
        try:
            saved = json.loads(row.value)
            footer = {**cfg["footer"], **(saved.pop("footer", None) or {})}
            cfg.update({k: v for k, v in saved.items() if k in cfg})
            cfg["footer"] = footer
        except ValueError:
            pass
    return cfg


def _sender(db: Session, current: dict, cfg: dict) -> dict:
    """Who the mail is from, and whether their signature is complete."""
    from app.config import get_settings
    settings = get_settings()
    u = db.query(User).filter(User.id == current["id"]).first()
    name = (current.get("name") or "Acme BD").strip()
    own_ok = bool(u and u.email and u.email.lower().endswith("@example.com"))
    own = cfg.get("sender_policy") == "own" and own_ok
    from_email = u.email if own else settings.outreach_from_email
    reply_to = u.email if own else settings.outreach_reply_to
    cc = [settings.outreach_reply_to] if cfg.get("cc_bd") and settings.outreach_reply_to.lower() != from_email.lower() else []
    missing = [f for f, v in (("phone", u.phone if u else None), ("LinkedIn", u.linkedin_url if u else None)) if not v]
    return {
        "name": name, "first_name": name.split(" ")[0],
        "title": (u.designation if u else None) or "",
        "phone": (u.phone if u else None) or "", "linkedin": (u.linkedin_url if u else None) or "",
        "from_email": from_email, "reply_to": reply_to, "cc": cc, "policy": "own" if own else "shared",
        "signature_complete": not missing, "missing": missing,
    }


def _merge_fields(l: BdLead, sender: Optional[dict] = None, opener: str = "") -> dict:
    name = (l.name or "").replace("(sample)", "").strip()
    f = {
        "first_name": name.split(" ")[0] if name else "there",
        "name": name or "there",
        "company": l.company or "your team",
        "designation": l.designation or "",
        "location": l.location or "",
        "opener": (opener or "").strip(),
    }
    if sender:
        f.update({"sender_first_name": sender["first_name"], "sender_name": sender["name"],
                  "sender_title": sender["title"], "sender_phone": sender["phone"]})
    return f


def _needs_opener(tpl, subject_t: str, body_t: str) -> bool:
    return bool(tpl and getattr(tpl, "requires_opener", False)) or "{{opener}}" in (body_t or "") or "{{opener}}" in (subject_t or "")


def _fill(tmpl: str, fields: dict) -> str:
    out = tmpl or ""
    for k, v in fields.items():
        out = out.replace("{{" + k + "}}", v).replace("{{ " + k + " }}", v)
    # An unfilled opener slot never reaches a prospect as literal braces.
    import re as _re
    return _re.sub(r"\n{3,}", "\n\n", out.replace("{{opener}}", ""))


def _outreach_text(body: str, sender: dict, footer: dict, unsub: str) -> str:
    sig = [sender["name"]]
    if sender.get("title"): sig.append(sender["title"])
    if sender.get("phone"): sig.append(f"M: {sender['phone']}")
    links = " · ".join(x for x in (footer.get("website"), sender.get("linkedin")) if x)
    if links: sig.append(links)
    sig.append("Acme Software" + (f" — {footer['tagline']}" if footer.get("tagline") else ""))
    if footer.get("badges"): sig.append(" · ".join(footer["badges"]))
    return f"{body}\n\nRegards,\n" + "\n".join(sig) + f"\n\nUnsubscribe: {unsub}"


def _outreach_html(body: str, sender: dict, footer: dict, unsub: str) -> str:
    from markupsafe import escape
    from app.config import get_settings
    base = get_settings().frontend_url.rstrip("/")
    paras = "".join(
        f'<p style="margin:0 0 14px;font-size:14px;line-height:1.65;color:#222;">{escape(p).replace(chr(10), "<br>")}</p>'
        for p in (body or "").split("\n\n") if p.strip()
    )
    line = lambda txt, color="#222", weight="400": f'<div style="font-size:13px;line-height:1.5;color:{color};font-weight:{weight};">{txt}</div>'
    a = lambda href, txt: f'<a href="{escape(href)}" style="color:#1a56db;text-decoration:none;">{escape(txt)}</a>'
    sig = line("Regards,") + line(escape(sender["name"]), weight="600")
    if sender.get("title"): sig += line(escape(sender["title"]))
    if sender.get("phone"): sig += line("M: " + a("tel:" + sender["phone"].replace(" ", ""), sender["phone"]))
    links = []
    if footer.get("website"): links.append(a(footer["website"], "Acme Software"))
    if sender.get("linkedin"): links.append(a(sender["linkedin"], "LinkedIn"))
    if links: sig += line(" · ".join(links))
    badges = "".join(
        f'<span style="display:inline-block;margin:0 6px 0 0;padding:1px 6px;border:1px solid #cbd5e1;border-radius:3px;'
        f'font-size:10px;font-weight:600;color:#475569;letter-spacing:.02em;">{escape(b)}</span>'
        for b in (footer.get("badges") or []))
    logo = f'<img src="{base}/brand-lockup.png" alt="Acme Software" height="22" style="height:22px;display:block;margin:0 0 6px;">'
    tagline = f'<div style="font-size:11px;color:#475569;letter-spacing:.02em;">{escape(footer["tagline"])}</div>' if footer.get("tagline") else ""
    return (
        '<!doctype html><html><body style="margin:0;padding:24px;background:#ffffff;'
        'font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;">'
        f'<div style="max-width:620px;">{paras}'
        f'<div style="margin:22px 0 0;">{sig}</div>'
        f'<div style="margin:14px 0 0;padding-top:12px;border-top:1px solid #e5e7eb;">{logo}{tagline}'
        f'<div style="margin-top:8px;">{badges}</div></div>'
        f'<p style="margin:22px 0 0;font-size:11px;color:#999;">Don\'t want these emails? '
        f'<a href="{escape(unsub)}" style="color:#999;">Unsubscribe</a>.</p>'
        "</div></body></html>"
    )


def _outreach_guards(db: Session, leads: list[BdLead], family_id: Optional[str],
                     user_id: str, cfg: Optional[dict] = None) -> tuple[list[BdLead], list[dict], int]:
    cfg = cfg or _outreach_settings(db)
    cap, resend_days = int(cfg["daily_cap"]), int(cfg["resend_days"])
    from datetime import timedelta
    from app.models.bd_lead import BdOutreachSend
    from app.models.email_suppression import EmailSuppression

    now = datetime.utcnow()
    sent_today = db.query(BdOutreachSend).filter(
        BdOutreachSend.user_id == user_id,
        BdOutreachSend.created_at >= now.replace(hour=0, minute=0, second=0)).count()
    remaining = max(0, cap - sent_today)

    suppressed = {e.lower() for (e,) in db.query(EmailSuppression.email).all()}
    recent = set()
    if family_id:
        recent = {lid for (lid,) in db.query(BdOutreachSend.lead_id).filter(
            BdOutreachSend.template_family_id == family_id,
            BdOutreachSend.created_at >= now - timedelta(days=resend_days)).all()}

    ok, blocked = [], []
    for l in leads:
        if not l.email:
            blocked.append({"lead_id": l.id, "name": l.name, "reason": "no email address"})
        elif l.email.lower() in suppressed:
            blocked.append({"lead_id": l.id, "name": l.name, "reason": "unsubscribed"})
        elif l.id in recent:
            blocked.append({"lead_id": l.id, "name": l.name,
                            "reason": f"got this template in the last {resend_days} days"})
        else:
            ok.append(l)
    return ok, blocked, remaining


@router.get("/outreach-templates")
def outreach_templates(
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "view")),
):
    from app.models.template import Template
    rows = (db.query(Template)
              .filter(Template.kind == "email", Template.status == "approved",
                      Template.deleted_at.is_(None))
              .order_by(Template.name, Template.version.desc()).all())
    seen, out = set(), []
    for t in rows:                       # latest approved version per family
        if t.family_id in seen:
            continue
        seen.add(t.family_id)
        out.append({"id": t.id, "family_id": t.family_id, "name": t.name,
                    "subject": t.subject, "body": t.body,
                    "stage": t.stage or "cold", "requires_opener": bool(t.requires_opener)})
    out.sort(key=lambda x: (STAGE_ORDER.get(x["stage"], 9), x["name"].lower()))
    return out


class OutreachBody(BaseModel):
    lead_ids: list[str] = []
    template_id: Optional[str] = None
    subject: Optional[str] = None      # override (or free compose)
    body: Optional[str] = None
    openers: dict[str, str] = {}       # lead_id -> the personal line for {{opener}}
    sample: bool = False               # preview against a sample lead (template editor)


@router.post("/outreach/preview")
def outreach_preview(
    body: OutreachBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    from app.models.template import Template
    leads = _leads_for(db, current, body.lead_ids, action="edit")
    tpl = db.query(Template).filter(Template.id == body.template_id).first() if body.template_id else None
    subject_t = body.subject or (tpl.subject if tpl else "")
    body_t = body.body or (tpl.body if tpl else "")
    cfg = _outreach_settings(db)
    sender = _sender(db, current, cfg)
    footer = cfg["footer"]
    ok, blocked, remaining = _outreach_guards(db, leads, tpl.family_id if tpl else None, current["id"], cfg)
    needs_opener = _needs_opener(tpl, subject_t, body_t)
    if body.sample and not leads:
        ok = [BdLead(id="sample", name="Curt Hutchins", designation="VP Engineering", company="Sonny",
                     location="Pune", email="curt@sonny.example", owner_id=current["id"])]
        blocked = []
    items = []
    for l in ok:
        opener = (body.openers or {}).get(l.id, "") or (
            "Congratulations on Sonny's new office at WTC Kharadi! It's exciting to see how quickly the India team is expanding in Pune."
            if body.sample and needs_opener else "")
        f = _merge_fields(l, sender, opener)
        rendered = _fill(body_t, f)
        items.append({
            "lead_id": l.id, "to": l.email, "name": l.name, "company": l.company,
            "subject": _fill(subject_t, f), "body": rendered,
            "html": _outreach_html(rendered, sender, footer, "#unsubscribe"),
            "opener_missing": needs_opener and not (body.openers or {}).get(l.id, "").strip() and not body.sample,
        })
    first = items[0] if items else None
    sample = {"to": first["to"], "subject": first["subject"], "body": first["body"]} if first else None
    return {"sendable": len([i for i in items if not i["opener_missing"]]), "blocked": blocked,
            "remaining_today": remaining, "cap": int(cfg["daily_cap"]), "sample": sample,
            "items": items, "needs_opener": needs_opener,
            "sender": {k: sender[k] for k in ("name", "from_email", "reply_to", "cc", "policy", "signature_complete", "missing")},
            "default_followup_days": int(cfg["default_followup_days"])}

@router.post("/outreach/send")
def outreach_send(
    body: OutreachBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    from app.models.bd_lead import BdOutreachSend
    from app.models.template import Template
    from app.services.email_outbox import queue_email
    from app.services.unsubscribe import unsubscribe_url

    tpl = db.query(Template).filter(Template.id == body.template_id).first() if body.template_id else None
    subject_t = body.subject or (tpl.subject if tpl else None)
    body_t = body.body or (tpl.body if tpl else None)
    if not subject_t or not body_t:
        raise HTTPException(status_code=400, detail="Subject and body are required")

    leads = _leads_for(db, current, body.lead_ids, action="edit")
    cfg = _outreach_settings(db)
    sender = _sender(db, current, cfg)
    footer = cfg["footer"]
    ok, blocked, remaining = _outreach_guards(db, leads, tpl.family_id if tpl else None, current["id"], cfg)
    needs_opener = _needs_opener(tpl, subject_t, body_t)
    if needs_opener:
        # A template with a personal slot never goes out with the slot empty.
        still = []
        for l in ok:
            if (body.openers or {}).get(l.id, "").strip():
                still.append(l)
            else:
                blocked.append({"lead_id": l.id, "name": l.name, "reason": "opener not written"})
        ok = still
    if len(ok) > remaining:
        raise HTTPException(
            status_code=429,
            detail=f"Daily cap: {remaining} of {cfg['daily_cap']} sends left today — asked for {len(ok)}.")

    sent = 0
    for l in ok:
        f = _merge_fields(l, sender, (body.openers or {}).get(l.id, ""))
        subj = _fill(subject_t, f)
        rendered = _fill(body_t, f)
        unsub = unsubscribe_url(l.email)
        queue_email(
            db, kind="bd_outreach", to_email=l.email,
            subject=subj,
            html=_outreach_html(rendered, sender, footer, unsub),
            text=_outreach_text(rendered, sender, footer, unsub),
            audience="prospect",
            from_name=sender["name"], from_email=sender["from_email"],
            reply_to=sender["reply_to"], cc=sender["cc"] or None,
            entity_type="bd_lead", entity_id=l.id,
        )
        db.add(BdOutreachSend(lead_id=l.id, user_id=current["id"],
                              template_family_id=tpl.family_id if tpl else None, subject=subj))
        # The send is a touch: the row updates itself.
        if l.email_status in (None, "", "Not Started"):
            db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="email_status",
                               old_value=l.email_status, new_value="Attempted"))
            l.email_status = "Attempted"
        stamp = f"[{date.today().strftime('%b %-d')}] sent “{subj[:48]}”"
        db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="remarks",
                           old_value=l.remarks, new_value=stamp))
        l.remarks = stamp if not l.remarks else f"{l.remarks} · {stamp}"
        sent += 1
    db.commit()
    return {"sent": sent, "blocked": blocked, "remaining_today": remaining - sent}


# ── The lead file (drawer) ───────────────────────────────────────────────────

_TOUCH_FIELDS = set(CHANNELS) | {"remarks"}
_FIELD_LABEL = {
    "name": "Name", "designation": "Designation", "company": "Company", "location": "Location",
    "phone": "Phone", "email": "Email", "linkedin_url": "LinkedIn", "source": "Source",
    "highlight": "Highlight", "owner_id": "Owner", "added_on": "Added on", "follow_up_raw": "Follow-up",
    "remarks": "Remark", "call_status": "Call", "email_status": "Email", "linkedin_status": "LinkedIn",
    "whatsapp_status": "WhatsApp", "shared_with": "Shared", "converted": "Converted to client",
    "deleted": "Archived", "restored": "Restored", "document": "Document",
}


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


@router.get("/{lead_id}/file")
def lead_file(
    lead_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    """Everything behind a row, assembled once: activity, follow-up trail with
    outcomes, documents, others at the company, notes."""
    from datetime import timedelta
    from app.models.bd_lead import BdLeadShare, BdOutreachSend
    from app.models.document import Document
    l = _lead_in_scope(db, current, lead_id, action="view")
    events = db.query(BdLeadEvent).filter(BdLeadEvent.lead_id == l.id).order_by(BdLeadEvent.created_at.asc()).all()
    sends = db.query(BdOutreachSend).filter(BdOutreachSend.lead_id == l.id).order_by(BdOutreachSend.created_at.asc()).all()
    shares = db.query(BdLeadShare).filter(BdLeadShare.lead_id == l.id).all()
    uids = {e.user_id for e in events if e.user_id} | {x.user_id for x in sends if x.user_id} | \
           {x.user_id for x in shares} | {x.shared_by for x in shares if x.shared_by} | {l.owner_id}
    names = dict(db.query(User.id, User.name).filter(User.id.in_(uids)).all()) if uids else {}
    owner_map = {m["id"]: m["name"] for m in _bd_members(db, {l.owner_id})}
    owner_map.update(names)

    # ── activity ──
    activity: list[dict] = []
    for e in events:
        f = e.field
        kind = ("touch" if f in CHANNELS else "remark" if f == "remarks" else "followup" if f == "follow_up_raw"
                else "share" if f == "shared_with" else "convert" if f == "converted" else "edit")
        if f in CHANNELS:
            title = f"{_FIELD_LABEL[f]} → {e.new_value or 'cleared'}"
        elif f == "remarks":
            title = "Remark"
        elif f == "follow_up_raw":
            title = f"Follow-up → {e.new_value or 'cleared'}"
        elif f == "shared_with":
            title = f"Shared with {e.new_value}" if e.new_value else f"Un-shared {e.old_value or ''}".strip()
        elif f == "owner_id":
            title = f"Owner → {owner_map.get(e.new_value or '', e.new_value or '—')}"
        elif f == "converted":
            title = "Converted to client"
        else:
            title = f"{_FIELD_LABEL.get(f, f)} → {e.new_value or 'cleared'}"
        activity.append({
            "id": e.id, "at": _iso(e.created_at), "by": names.get(e.user_id), "kind": kind, "field": f,
            "title": title, "detail": (f"was {e.old_value}" if e.old_value and f not in ("remarks", "shared_with") else None),
            "quote": e.new_value if f == "remarks" else None,
        })
    for x in sends:
        activity.append({
            "id": x.id, "at": _iso(x.created_at), "by": names.get(x.user_id), "kind": "email", "field": "outreach",
            "title": f"Email sent — “{x.subject}”" if x.subject else "Email sent", "detail": None, "quote": None,
        })
    activity.append({"id": f"created-{l.id}", "at": _iso(l.created_at), "by": names.get(l.owner_id), "kind": "created",
                     "field": "created", "title": "Lead created", "detail": f"Source: {l.source}" if l.source else None, "quote": None})
    activity.sort(key=lambda a: a["at"] or "", reverse=True)

    # ── follow-up trail with outcomes ──
    fu_events = [e for e in events if e.field == "follow_up_raw" and e.new_value]
    touches = [(e.created_at, ("email sent" if False else f"{_FIELD_LABEL[e.field]} {e.new_value}") if e.field in CHANNELS else "remark")
               for e in events if e.field in _TOUCH_FIELDS] + [(x.created_at, "email sent") for x in sends]
    trail = []
    today = date.today()
    for idx, e in enumerate(fu_events):
        parsed = parse_follow_up(e.new_value)
        nxt = fu_events[idx + 1] if idx + 1 < len(fu_events) else None
        outcome, what = "upcoming", None
        if parsed:
            replaced_before = nxt is not None and nxt.created_at.date() < parsed
            hit = next(((t, w) for (t, w) in touches if t.date() >= parsed and (nxt is None or t <= nxt.created_at)), None)
            if hit:
                outcome, what = "done", f"{hit[1]} · {hit[0].date().strftime('%b %-d')}"
            elif replaced_before:
                outcome, what = "moved", f"→ {nxt.new_value}"
            elif nxt is not None:
                outcome = "missed"
            elif parsed < today:
                outcome = "overdue"
        elif nxt is not None:
            outcome = "moved"; what = f"→ {nxt.new_value}"
        trail.append({"raw": e.new_value, "on": parsed.isoformat() if parsed else None, "set_by": names.get(e.user_id),
                      "set_at": _iso(e.created_at), "outcome": outcome, "what": what, "current": nxt is None})
    trail.reverse()

    # ── documents ──
    docs = db.query(Document).filter(Document.entity_type == "bd_lead", Document.entity_id == l.id,
                                     Document.deleted_at.is_(None)).order_by(Document.created_at.desc()).all()
    doc_users = dict(db.query(User.id, User.name).filter(User.id.in_([d.uploaded_by for d in docs if d.uploaded_by])).all()) if docs else {}
    documents = [{"id": d.id, "name": d.name, "doc_type": d.doc_type, "size_bytes": d.size_bytes,
                  "content_type": d.content_type, "by": doc_users.get(d.uploaded_by), "at": _iso(d.created_at)} for d in docs]

    # ── others at the company (only what you can see) ──
    others = []
    if l.company:
        q = db.query(BdLead).filter(func.lower(BdLead.company) == l.company.strip().lower(),
                                    BdLead.id != l.id, BdLead.deleted_at.is_(None))
        rows = filter_by_scope(q, db=db, user_id=current["id"], module="leads", action="view",
                               owner_column=BdLead.owner_id).all()
        have = {r.id for r in rows}
        shared_ids = _shared_ids(db, current["id"])
        rows += [r for r in db.query(BdLead).filter(BdLead.id.in_(shared_ids - have), BdLead.deleted_at.is_(None)).all()
                 if (r.company or "").strip().lower() == l.company.strip().lower()] if shared_ids - have else []
        onames = dict(db.query(User.id, User.name).filter(User.id.in_({r.owner_id for r in rows})).all()) if rows else {}
        for r in rows:
            state = next((f"{_FIELD_LABEL[c]} {getattr(r, c)}" for c in CHANNELS if getattr(r, c) == "Connected"), None) \
                or next((f"{_FIELD_LABEL[c]} {getattr(r, c)}" for c in CHANNELS if getattr(r, c)), "untouched")
            others.append({"id": r.id, "name": r.name, "designation": r.designation, "owner": onames.get(r.owner_id),
                           "state": state, "added_on": r.added_on.isoformat() if r.added_on else None})

    shares_out = [{"id": x.user_id, "name": names.get(x.user_id), "shared_by": names.get(x.shared_by), "note": x.note,
                   "at": _iso(x.created_at)} for x in shares]
    return {"lead": {**_out(l), "owner_name": owner_map.get(l.owner_id), "shared_with": shares_out},
            "activity": activity, "followups": trail, "documents": documents, "others": others,
            "days_in_book": (today - l.added_on).days if l.added_on else None}


class FollowupDoneBody(BaseModel):
    note: Optional[str] = None


@router.post("/{lead_id}/followup-done")
def followup_done(
    lead_id: str, body: FollowupDoneBody | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """Press Done: the follow-up is stamped into the remark trail and the cell clears."""
    l = _lead_in_scope(db, current, lead_id)
    stamp = f"[{date.today().strftime('%b %-d')}] follow-up done" + (f" — {body.note.strip()}" if body and body.note and body.note.strip() else "")
    db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="remarks", old_value=l.remarks, new_value=stamp))
    l.remarks = stamp if not l.remarks else f"{l.remarks} · {stamp}"
    if l.follow_up_raw:
        db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="follow_up_raw", old_value=l.follow_up_raw, new_value=None))
    l.follow_up_raw, l.follow_up_on = None, None
    db.commit()
    return _out(l)


_DOC_TYPES = ("deck", "proposal", "nda", "rfp", "call_notes", "other")


@router.post("/{lead_id}/documents")
def lead_document_upload(
    lead_id: str,
    file: UploadFile = File(...),
    doc_type: str = Form("other"),
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    from app.models.document import Document
    from app.services import s3 as s3svc
    l = _lead_in_scope(db, current, lead_id)
    blob = file.file.read()
    if not blob:
        raise HTTPException(status_code=400, detail="That file is empty")
    if len(blob) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Keep files under 25 MB")
    filename = file.filename or "document"
    key = s3svc.make_key("bd_lead", l.id, filename)
    try:
        s3svc.put_object_bytes(key, blob, file.content_type)
    except Exception:
        raise HTTPException(status_code=500, detail="Could not store the file")
    d = Document(entity_type="bd_lead", entity_id=l.id, name=filename, s3_key=key,
                 content_type=file.content_type or "application/octet-stream", size_bytes=len(blob),
                 doc_type=doc_type if doc_type in _DOC_TYPES else "other", uploaded_by=current["id"])
    db.add(d)
    db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="document", old_value=None, new_value=filename))
    db.commit()
    return {"id": d.id, "name": d.name, "doc_type": d.doc_type, "size_bytes": d.size_bytes,
            "content_type": d.content_type, "by": current.get("name"), "at": _iso(d.created_at)}


@router.get("/{lead_id}/documents/{doc_id}/url")
def lead_document_url(
    lead_id: str, doc_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    from app.models.document import Document
    from app.services import s3 as s3svc
    l = _lead_in_scope(db, current, lead_id, action="view")
    d = db.query(Document).filter(Document.id == doc_id, Document.entity_type == "bd_lead",
                                  Document.entity_id == l.id, Document.deleted_at.is_(None)).first()
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"url": s3svc.presign_get(d.s3_key, d.name, inline=True), "filename": d.name}


@router.delete("/{lead_id}/documents/{doc_id}")
def lead_document_delete(
    lead_id: str, doc_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    from app.models.document import Document
    l = _lead_in_scope(db, current, lead_id)
    d = db.query(Document).filter(Document.id == doc_id, Document.entity_type == "bd_lead",
                                  Document.entity_id == l.id, Document.deleted_at.is_(None)).first()
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    d.deleted_at = func.now()
    db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="document", old_value=d.name, new_value=None))
    db.commit()
    return {"ok": True}


# ── Share (parallel work; ownership stays) ──────────────────────────────────

class ShareBody(BaseModel):
    user_ids: list[str]
    note: Optional[str] = None


class BulkShareBody(ShareBody):
    ids: list[str]


def _share(db: Session, current: dict, leads: list[BdLead], user_ids: list[str], note: Optional[str]) -> int:
    from app.models.bd_lead import BdLeadShare
    from app.services.notifications import notify
    people = db.query(User).filter(User.id.in_(user_ids), User.active.is_(True)).all()
    people = [u for u in people if u.id != current["id"]]
    if not people:
        raise HTTPException(status_code=400, detail="Pick at least one colleague")
    existing = {(r.lead_id, r.user_id) for r in db.query(BdLeadShare).filter(
        BdLeadShare.lead_id.in_([l.id for l in leads])).all()}
    made = 0
    for l in leads:
        for u in people:
            if u.id == l.owner_id or (l.id, u.id) in existing:
                continue
            db.add(BdLeadShare(lead_id=l.id, user_id=u.id, shared_by=current["id"], note=(note or "").strip() or None))
            db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="shared_with",
                               old_value=None, new_value=u.name))
            made += 1
    db.flush()
    for u in people:
        theirs = [l for l in leads if l.owner_id != u.id]
        if not theirs:
            continue
        first = theirs[0]
        label = (first.name or "a lead") + (f" +{len(theirs) - 1} more" if len(theirs) > 1 else "")
        notify(
            db, user_ids=[], actor_id=current["id"], kind="lead_shared",
            title=f"{current.get('name') or 'A colleague'} shared {label} with you",
            body=(note or "").strip() or None,
            entity_type="bd_lead", entity_id=first.id,
            also_email=True, email_link_path="/admin/leads?quick=shared",
            email_note=(note or "").strip() or None, email_note_label="Their note",
            email_details=[(l.name or "—", l.company or "") for l in theirs[:8]],
            party_targets={"recipient": [u.id]},
            email_context={"actor_name": current.get("name") or "A colleague", "lead": label,
                           "company": first.company or "", "note": (note or "").strip()},
            bd_copy=False,
        )
    db.commit()
    return made


@router.post("/bulk-share")
def bulk_share(
    body: BulkShareBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    leads = _leads_for(db, current, body.ids, action="edit")
    if not leads:
        raise HTTPException(status_code=404, detail="No leads in scope")
    return {"shared": _share(db, current, leads, body.user_ids, body.note)}


@router.post("/{lead_id}/share")
def share_lead(
    lead_id: str, body: ShareBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    l = _lead_in_scope(db, current, lead_id)
    return {"shared": _share(db, current, [l], body.user_ids, body.note)}


@router.delete("/{lead_id}/share/{user_id}")
def unshare_lead(
    lead_id: str, user_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """The owner (or their managers) un-shares; a shared colleague may drop themselves."""
    from app.models.bd_lead import BdLeadShare
    if user_id == current["id"]:
        l = _lead_in_scope(db, current, lead_id)
    else:
        l = _lead_in_scope(db, current, lead_id, allow_shared=False)
    row = db.query(BdLeadShare).filter(BdLeadShare.lead_id == l.id, BdLeadShare.user_id == user_id).first()
    if row:
        name = db.query(User.name).filter(User.id == user_id).scalar()
        db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="shared_with", old_value=name, new_value=None))
        db.delete(row)
        db.commit()
    return {"ok": True}


# ── Convert to client, team management, settings ─────────────────────────────

@router.get("/{lead_id}/convert-check")
def convert_check(
    lead_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    """Existing clients this lead may already be — offer 'link' before a twin
    gets created. Name match, or the email domain owning the company's email."""
    from app.models.company import Company
    l = _lead_in_scope(db, current, lead_id, action="view", allow_shared=False)
    conds = []
    if l.company:
        conds.append(func.lower(Company.name) == l.company.strip().lower())
    if l.email and "@" in l.email:
        domain = l.email.split("@", 1)[1].lower()
        if domain not in ("gmail.com", "outlook.com", "yahoo.com", "hotmail.com"):
            conds.append(func.lower(Company.primary_email).like(f"%@{domain}"))
    if not conds:
        return {"matches": []}
    rows = (db.query(Company)
              .filter(Company.deleted_at.is_(None), Company.company_type == "client", or_(*conds))
              .limit(3).all())
    return {"matches": [{"id": c.id, "name": c.name} for c in rows]}


class ConvertBody(BaseModel):
    company_id: Optional[str] = None    # link to an existing client instead


@router.post("/{lead_id}/convert")
def convert_lead(
    lead_id: str, body: ConvertBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """The funnel's end: the lead becomes (or links to) a Client company. The
    row stays on the sheet — the sheet is the history — carrying the link."""
    from app.models.company import Company, CompanyContact
    l = _lead_in_scope(db, current, lead_id, allow_shared=False)
    if l.converted_company_id:
        raise HTTPException(status_code=409, detail="Already converted")

    if body.company_id:
        c = db.query(Company).filter(Company.id == body.company_id,
                                     Company.deleted_at.is_(None)).first()
        if not c:
            raise HTTPException(status_code=404, detail="Company not found")
    else:
        if not (l.company or l.name):
            raise HTTPException(status_code=400, detail="Nothing to name the client after")
        # A client of that name already on the books is THE client — link to
        # it rather than minting a duplicate (the Appinventiv lesson, 2026-09-16).
        from app.services.company_names import find_same_name
        wanted = " ".join((l.company or l.name).split())
        c = find_same_name(db, "client", wanted)
        if c is None:
            c = Company(company_type="client", name=wanted,
                        primary_email=l.email, primary_phone=l.phone,
                        owner_id=l.owner_id, status="active")
            db.add(c)
            db.flush()
            if l.name:
                db.add(CompanyContact(company_id=c.id, level="L1", name=l.name,
                                      full_name=l.name, email=l.email, phone=l.phone,
                                      designation=l.designation, linkedin_url=l.linkedin_url))
    l.converted_company_id = c.id
    # The file goes with the lead: documents re-home to the client, notes seed
    # the client's notes when it has none yet.
    from app.models.document import Document
    for d in db.query(Document).filter(Document.entity_type == "bd_lead", Document.entity_id == l.id,
                                       Document.deleted_at.is_(None)).all():
        d.entity_type, d.entity_id = "company", c.id
    if l.notes and not (c.notes or "").strip():
        c.notes = l.notes
    db.add(BdLeadEvent(lead_id=l.id, user_id=current["id"], field="converted",
                       old_value=None, new_value=c.name))
    db.commit()
    return {"company_id": c.id, "company_name": c.name,
            "created": not bool(body.company_id)}


@router.get("/team")
def team_list(
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "view")),
):
    from app.models.bd_lead import BdTeamMember
    members = {m.user_id for m in db.query(BdTeamMember).all()}
    users = db.query(User).filter(User.active.is_(True)).order_by(User.name).all()
    return {"members": [{"id": u.id, "name": u.name, "email": u.email,
                         "designation": u.designation, "phone": u.phone, "linkedin_url": u.linkedin_url,
                         "signature_complete": bool(u.phone and u.linkedin_url)}
                        for u in users if u.id in members],
            "candidates": [{"id": u.id, "name": u.name}
                           for u in users if u.id not in members]}


@router.post("/team/{user_id}")
def team_add(
    user_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit", min_scope="all")),
):
    from app.models.bd_lead import BdTeamMember
    if not db.query(User).filter(User.id == user_id, User.active.is_(True)).first():
        raise HTTPException(status_code=404, detail="User not found")
    if not db.query(BdTeamMember).filter(BdTeamMember.user_id == user_id).first():
        db.add(BdTeamMember(user_id=user_id, added_by=current["id"]))
    # One gesture, both effects: the tab AND own-scope access. Without the
    # grant, a new BD gets a tab pointing at a section they cannot open
    # (exactly what happened to Priyam, 2026-09-01).
    from app.models.permission import PermissionSet, UserPermissionSet
    grant = db.query(PermissionSet).filter(PermissionSet.id == "bd-member-own-leads").first()
    if grant and not db.query(UserPermissionSet).filter(
            UserPermissionSet.user_id == user_id,
            UserPermissionSet.set_id == grant.id).first():
        db.add(UserPermissionSet(user_id=user_id, set_id=grant.id))
    db.commit()
    return {"ok": True}


@router.delete("/team/{user_id}")
def team_remove(
    user_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "edit", min_scope="all")),
):
    from app.models.bd_lead import BdTeamMember
    db.query(BdTeamMember).filter(BdTeamMember.user_id == user_id).delete()
    from app.models.permission import UserPermissionSet
    db.query(UserPermissionSet).filter(
        UserPermissionSet.user_id == user_id,
        UserPermissionSet.set_id == "bd-member-own-leads").delete()
    db.commit()
    return {"ok": True}


_DEFAULT_HIGHLIGHTS = {"yellow": "#fef9c3", "green": "#dcfce7", "blue": "#dbeafe"}


@router.get("/settings")
def bd_settings_get(
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "view")),
):
    import json
    from app.models.bd_lead import BdSetting
    row = db.query(BdSetting).filter(BdSetting.key == "highlight_colors").first()
    colors = dict(_DEFAULT_HIGHLIGHTS)
    if row:
        try:
            colors.update(json.loads(row.value))
        except ValueError:
            pass
    return {"highlight_colors": colors, "outreach": _outreach_settings(db)}


class SettingsBody(BaseModel):
    highlight_colors: Optional[dict] = None
    outreach: Optional[dict] = None


@router.put("/settings")
def bd_settings_put(
    body: SettingsBody,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "edit", min_scope="all")),
):
    import json
    import re as _re
    from app.models.bd_lead import BdSetting
    if body.highlight_colors is not None:
        colors = {k: v for k, v in body.highlight_colors.items()
                  if k in _DEFAULT_HIGHLIGHTS and isinstance(v, str)
                  and _re.fullmatch(r"#[0-9a-fA-F]{6}", v)}
        row = db.query(BdSetting).filter(BdSetting.key == "highlight_colors").first()
        if row is None:
            row = BdSetting(key="highlight_colors", value="{}")
            db.add(row)
        row.value = json.dumps({**_DEFAULT_HIGHLIGHTS, **colors})
    if body.outreach is not None:
        o = body.outreach
        cur = _outreach_settings(db)
        nxt = {
            "sender_policy": o.get("sender_policy") if o.get("sender_policy") in ("own", "shared") else cur["sender_policy"],
            "cc_bd": bool(o.get("cc_bd", cur["cc_bd"])),
            "daily_cap": max(1, min(500, int(o.get("daily_cap", cur["daily_cap"]) or cur["daily_cap"]))),
            "resend_days": max(0, min(90, int(o.get("resend_days", cur["resend_days"]) or 0))),
            "default_followup_days": max(1, min(30, int(o.get("default_followup_days", cur["default_followup_days"]) or 5))),
            "footer": {
                "tagline": str((o.get("footer") or {}).get("tagline", cur["footer"]["tagline"]) or "")[:120],
                "website": str((o.get("footer") or {}).get("website", cur["footer"]["website"]) or "")[:200],
                "linkedin": str((o.get("footer") or {}).get("linkedin", cur["footer"]["linkedin"]) or "")[:200],
                "badges": [str(b)[:40] for b in ((o.get("footer") or {}).get("badges", cur["footer"]["badges"]) or [])][:6],
            },
        }
        row = db.query(BdSetting).filter(BdSetting.key == "outreach").first()
        if row is None:
            row = BdSetting(key="outreach", value="{}")
            db.add(row)
        row.value = json.dumps(nxt)
    db.commit()
    return bd_settings_get(db=db, _=_)


# ── Outreach template management ─────────────────────────────────────────────
# The old Templates page carried families, versions and approval gates — right
# for a big sales org, ceremony for a three-person BD team. Lead Settings gets
# a minimal editor instead: rows are created approved, edited in place.

class TemplateBody(BaseModel):
    name: str
    subject: str
    body: str
    stage: str = "cold"
    requires_opener: bool = False


@router.post("/outreach-templates")
def outreach_template_create(
    data: TemplateBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit", min_scope="all")),
):
    import uuid as _uuid
    from app.models.template import Template
    stage = data.stage if data.stage in STAGES else "cold"
    t = Template(name=data.name.strip(), kind="email", family_id=str(_uuid.uuid4()),
                 version=1, status="approved", subject=data.subject, body=data.body,
                 stage=stage, requires_opener=data.requires_opener or "{{opener}}" in data.body,
                 created_by=current["id"], approved_by=current["id"])
    db.add(t)
    db.commit()
    return {"id": t.id, "name": t.name, "subject": t.subject, "body": t.body,
            "stage": t.stage, "requires_opener": t.requires_opener}


@router.put("/outreach-templates/{template_id}")
def outreach_template_update(
    template_id: str, data: TemplateBody,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "edit", min_scope="all")),
):
    from app.models.template import Template
    t = db.query(Template).filter(Template.id == template_id, Template.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    t.name, t.subject, t.body = data.name.strip(), data.subject, data.body
    t.stage = data.stage if data.stage in STAGES else (t.stage or "cold")
    t.requires_opener = data.requires_opener or "{{opener}}" in data.body
    db.commit()
    return {"id": t.id, "name": t.name, "subject": t.subject, "body": t.body,
            "stage": t.stage, "requires_opener": t.requires_opener}


@router.delete("/outreach-templates/{template_id}")
def outreach_template_delete(
    template_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leads", "edit", min_scope="all")),
):
    from app.models.template import Template
    t = db.query(Template).filter(Template.id == template_id, Template.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    t.deleted_at = func.now()
    db.commit()
    return {"ok": True}
