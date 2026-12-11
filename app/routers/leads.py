from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, filter_by_scope

from app.models.lead import Lead
from app.models.state_transition import StateTransition
from app.services.entity_settings import load_definitions
from app.services.lead_query import (
    list_leads,
    apply_filter_model as lead_apply_filter,
    apply_quick_search as lead_apply_quick,
)
from app.services.activity import log as log_activity, diff_payload
from app.services import state_machine
from app.services.lead_scoring import score_for_lead
from app.services.lead_dedup import find_duplicates, merge_leads
from app.services.notifications import notify
from app.schemas.custom_fields import (
    validate_custom_fields_payload,
    validate_partial_custom_fields,
)
from app.schemas.lead import (
    LeadCreate,
    LeadUpdate,
    LeadOut,
    LeadStateTransitionRequest,
    LeadQualificationUpdate,
    LeadDuplicateMatch,
    LeadMergeRequest,
    LeadImportParseRequest,
    LeadImportParseResponse,
    LeadImportPreviewRequest,
    LeadImportPreviewResponse,
    LeadImportCommitRequest,
    LeadListRequest,
    LeadListResponse,
    LeadBulkUpdateRequest,
    LeadBulkDeleteRequest,
)
from app.services import lead_import
router = APIRouter(prefix="/leads", tags=["Leads"])

MAX_BULK = 5000  # Safety cap when resolving filter -> ids.

ENTITY = "lead"


def _to_out(lead: Lead) -> LeadOut:
    return LeadOut(
        id=lead.id,
        full_name=lead.full_name,
        primary_email=lead.primary_email,
        primary_phone=lead.primary_phone,
        source=lead.source,
        state=lead.state,
        contact_id=lead.contact_id,
        demand_signal=lead.demand_signal,
        qual_need=lead.qual_need,
        qual_authority=lead.qual_authority,
        qual_uses_contract_staffing=lead.qual_uses_contract_staffing,
        lead_score=lead.lead_score,
        parked_until=lead.parked_until,
        disqualify_reason=lead.disqualify_reason,
        notes=lead.notes,
        tags=lead.tags,
        owner_id=lead.owner_id,
        created_by=lead.created_by,
        custom_fields=lead.custom_fields or {},
        created_at=lead.created_at,
        updated_at=lead.updated_at,
    )


@router.get("/distinct/{column}")
def distinct_values(
    column: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    """Distinct non-null values of a core column. Used by AG Grid set filters."""
    allowed = {"source", "state"}
    if column not in allowed:
        raise HTTPException(status_code=400, detail=f"Distinct not allowed for '{column}'")
    col = getattr(Lead, column)
    rows = (
        db.query(col)
        .filter(Lead.deleted_at.is_(None), col.isnot(None))
        .distinct()
        .order_by(col.asc())
        .all()
    )
    return {"values": [r[0] for r in rows]}


@router.post("/list", response_model=LeadListResponse)
def list_(
    body: LeadListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    defs = load_definitions(db, ENTITY)
    base = db.query(Lead).filter(Lead.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="leads", action="view", owner_column=Lead.owner_id,
    )
    if body.owner_id == "me":
        base = base.filter(Lead.owner_id == current["id"])
    elif body.owner_id:
        base = base.filter(Lead.owner_id == body.owner_id)
    rows, total = list_leads(
        db,
        start_row=body.start_row,
        end_row=body.end_row,
        sort_model=body.sort_model,
        filter_model=body.filter_model,
        quick_search=body.quick_search,
        definitions=defs,
        base_query=base,
    )
    return LeadListResponse(rows=[_to_out(r) for r in rows], total=total)


@router.post("", response_model=LeadOut)
def create_lead(
    data: LeadCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "create")),
):
    defs = load_definitions(db, ENTITY)
    try:
        cf = validate_custom_fields_payload(defs, data.custom_fields, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Duplicate detection at entry (M1): block with 409 + matches unless forced.
    if not data.force:
        dupes = find_duplicates(
            db, full_name=data.full_name, primary_email=data.primary_email,
            contact_id=data.contact_id,
        )
        if dupes:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Possible duplicate lead(s) found. "
                               "Resolve by merging, or resubmit with force=true.",
                    "duplicates": [
                        LeadDuplicateMatch(
                            id=d.id, full_name=d.full_name,
                            primary_email=d.primary_email, state=d.state,
                            owner_id=d.owner_id,
                        ).model_dump()
                        for d in dupes
                    ],
                },
            )

    lead = Lead(
        full_name=data.full_name,
        primary_email=data.primary_email,
        primary_phone=data.primary_phone,
        source=data.source,
        state="NEW",  # leads always start at NEW; advance via the transition endpoint
        contact_id=data.contact_id,
        demand_signal=data.demand_signal,
        qual_need=data.qual_need,
        qual_authority=data.qual_authority,
        qual_uses_contract_staffing=data.qual_uses_contract_staffing,
        notes=data.notes,
        tags=data.tags,
        owner_id=data.owner_id or current["id"],
        created_by=current["id"],
        custom_fields=cf,
    )
    db.add(lead)
    db.flush()  # assign id before scoring (scorer reads contact/account)
    lead.lead_score = score_for_lead(db, lead)
    db.commit()
    db.refresh(lead)
    # Seed the immutable state log with the creation row (from_state = NULL).
    db.add(StateTransition(
        entity_type="lead", entity_id=lead.id,
        from_state=None, to_state="NEW", user_id=current["id"], reason="created",
    ))
    db.commit()
    log_activity(db, entity_type="lead", entity_id=lead.id, action="created",
                 actor_id=current["id"],
                 payload={"full_name": lead.full_name, "state": lead.state})

    # If the creator assigned the lead to someone else, notify the new owner.
    # notify() de-dupes actor==recipient, so self-creates are silent.
    if lead.owner_id:
        notify(
            db,
            user_ids=[lead.owner_id],
            actor_id=current["id"],
            kind="lead_assigned",
            title=f"Lead assigned: {lead.full_name}",
            body=f"{person(current.get('name'))} made you the owner.",
            entity_type="lead", entity_id=lead.id,
            also_email=True,
            email_context={"lead_name": lead.full_name, "actor_name": person(current.get("name")), "from_state": "", "to_state": status_label(lead.state)},
            email_link_path=f"/admin/leads?id={lead.id}",
        )
    return _to_out(lead)


@router.get("/{lead_id}", response_model=LeadOut)
def get_lead(
    lead_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    base = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="leads", action="view", owner_column=Lead.owner_id,
    )
    lead = base.first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    return _to_out(lead)


@router.patch("/{lead_id}", response_model=LeadOut)
def update_lead(
    lead_id: str,
    data: LeadUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    base = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="leads", action="edit", owner_column=Lead.owner_id,
    )
    lead = base.first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    before = {"owner_id": lead.owner_id, "full_name": lead.full_name}
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)

    # `state` is never patchable here — it advances only through the transition
    # endpoint (state machine). Defensive: ignore it if a client sends it.
    fields.pop("state", None)

    score_relevant = {"contact_id", "demand_signal"} & set(fields)

    for k, v in fields.items():
        setattr(lead, k, v)

    if cf_patch is not None:
        defs = load_definitions(db, ENTITY)
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        existing = dict(lead.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        lead.custom_fields = existing
        flag_modified(lead, "custom_fields")

    # Recompute lead_score when a scoring input changed.
    if score_relevant:
        lead.lead_score = score_for_lead(db, lead)

    db.commit()
    db.refresh(lead)
    after = {"owner_id": lead.owner_id, "full_name": lead.full_name}
    diff = diff_payload(before, after)
    if diff or fields:
        log_activity(db, entity_type="lead", entity_id=lead.id,
                     action="updated", actor_id=current["id"], payload=diff)

    # Notify the new owner about an assignment (state changes are notified by
    # the transition endpoint, not here).
    if "owner_id" in diff and lead.owner_id:
        notify(
            db,
            user_ids=[lead.owner_id],
            actor_id=current["id"],
            kind="lead_assigned",
            title=f"Lead assigned: {lead.full_name}",
            body=f"{person(current.get('name'))} made you the owner.",
            entity_type="lead", entity_id=lead.id,
            also_email=True,
            email_context={"lead_name": lead.full_name, "actor_name": person(current.get("name")), "from_state": "", "to_state": status_label(lead.state)},
            email_link_path=f"/admin/leads?id={lead.id}",
        )
    return _to_out(lead)


@router.post("/{lead_id}/transition", response_model=LeadOut)
def transition_lead(
    lead_id: str,
    data: LeadStateTransitionRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """Drive a single state-machine transition on a lead (server-side validated).

    Illegal transitions / failed guards return 422 with a clear message.
    """
    base = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="leads", action="edit", owner_column=Lead.owner_id,
    )
    lead = base.first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    from_state = lead.state
    try:
        state_machine.transition(
            db, kind="lead", entity=lead, to_state=data.to_state,
            user_id=current["id"], reason=data.reason,
        )
    except state_machine.TransitionError as e:
        raise HTTPException(status_code=422, detail=e.message)

    if lead.owner_id:
        notify(
            db,
            user_ids=[lead.owner_id],
            actor_id=current["id"],
            kind="lead_status_changed",
            title=f"{lead.full_name} → {status_label(lead.state)}",
            body=f"Moved from {status_label(from_state)} to {status_label(lead.state)} by {person(current.get('name'))}.",
            email_context={"lead_name": lead.full_name, "actor_name": person(current.get("name")), "from_state": status_label(from_state), "to_state": status_label(lead.state)},
            entity_type="lead", entity_id=lead.id,
            payload={"from": from_state, "to": lead.state},
            also_email=True,
            email_link_path=f"/admin/leads?id={lead.id}",
        )
    return _to_out(lead)


@router.patch("/{lead_id}/qualification", response_model=LeadOut)
def update_qualification(
    lead_id: str,
    data: LeadQualificationUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    """Set the 3-toggle qualification checklist (M1). Does NOT transition state —
    advancing NEW->QUALIFIED is a separate transition call, gated on all three
    booleans being answered."""
    base = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="leads", action="edit", owner_column=Lead.owner_id,
    )
    lead = base.first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(lead, k, v)
    db.commit()
    db.refresh(lead)
    log_activity(db, entity_type="lead", entity_id=lead.id, action="qualification_updated",
                 actor_id=current["id"],
                 payload={"qual_need": lead.qual_need, "qual_authority": lead.qual_authority,
                          "qual_uses_contract_staffing": lead.qual_uses_contract_staffing})
    return _to_out(lead)


@router.get("/{lead_id}/duplicates", response_model=list[LeadDuplicateMatch])
def lead_duplicates(
    lead_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    """List active leads that look like duplicates of this one."""
    lead = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None)).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    dupes = find_duplicates(
        db, full_name=lead.full_name, primary_email=lead.primary_email,
        contact_id=lead.contact_id, exclude_id=lead.id,
    )
    return [
        LeadDuplicateMatch(id=d.id, full_name=d.full_name, primary_email=d.primary_email,
                           state=d.state, owner_id=d.owner_id)
        for d in dupes
    ]


@router.post("/{lead_id}/merge", response_model=LeadOut)
def merge_lead(
    lead_id: str,
    data: LeadMergeRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit", min_scope="team")),
):
    """Merge `loser_id` into the path lead (survivor). Keeps all activities."""
    # Caller must be able to edit both leads.
    for lid in (lead_id, data.loser_id):
        q = db.query(Lead.id).filter(Lead.id == lid, Lead.deleted_at.is_(None))
        q = filter_by_scope(q, db=db, user_id=current["id"],
                            module="leads", action="edit", owner_column=Lead.owner_id)
        if not q.first():
            raise HTTPException(status_code=404, detail=f"Lead not found or not permitted: {lid}")
    try:
        survivor = merge_leads(db, survivor_id=lead_id, loser_id=data.loser_id,
                               actor_id=current["id"])
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _to_out(survivor)


# ── CSV import (M1) ─────────────────────────────────────────────────────────

@router.post("/import/parse", response_model=LeadImportParseResponse)
def import_parse(
    data: LeadImportParseRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "create")),
):
    """Parse CSV text into headers + rows so the UI can build a column mapping."""
    try:
        result = lead_import.parse_csv(data.csv_text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return LeadImportParseResponse(**result)


@router.post("/import/preview", response_model=LeadImportPreviewResponse)
def import_preview(
    data: LeadImportPreviewRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "create")),
):
    """DRY RUN: validate + dedup-check every row; write nothing."""
    try:
        parsed = lead_import.parse_csv(data.csv_text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    report = lead_import.preview(db, rows=parsed["rows"], mapping=data.mapping)
    return LeadImportPreviewResponse(**report)


@router.post("/import/commit")
def import_commit(
    data: LeadImportCommitRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "create")),
):
    """Create the rows that validate (skips errors; skips duplicates unless
    include_duplicates=true). Returns per-row outcomes."""
    try:
        parsed = lead_import.parse_csv(data.csv_text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return lead_import.commit(
        db, rows=parsed["rows"], mapping=data.mapping,
        actor_id=current["id"], owner_id=data.owner_id,
        include_duplicates=data.include_duplicates,
    )


def _resolve_filter_to_leads(
    db: Session,
    filter_model: dict | None,
    quick_search: str | None,
    *,
    user_id: str,
    action: str,
) -> list[Lead]:
    """Resolve an AG-Grid filter spec into a capped list of Lead rows.
    Applies the caller's effective scope on `leads.{action}`."""
    defs = load_definitions(db, ENTITY)
    base = db.query(Lead).filter(Lead.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=user_id,
        module="leads", action=action, owner_column=Lead.owner_id,
    )
    if filter_model:
        base = lead_apply_filter(base, filter_model, defs)
    if quick_search:
        base = lead_apply_quick(base, quick_search)
    return base.limit(MAX_BULK).all()


@router.post("/bulk-update")
def bulk_update(
    data: LeadBulkUpdateRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit", min_scope="team")),
):
    defs = load_definitions(db, ENTITY)
    updated = 0
    owner_transitions: list[tuple[str, str, str | None]] = []  # (lead_id, full_name, new_owner_id)

    def apply_one(lead: Lead, fields: dict, cf_patch: dict | None) -> None:
        nonlocal updated
        # `state` is never bulk-patchable — transitions go through the state
        # machine one lead at a time.
        fields = {k: v for k, v in fields.items() if k != "state"}
        before_owner = lead.owner_id
        for k, v in fields.items():
            setattr(lead, k, v)
        if cf_patch is not None:
            try:
                normalized = validate_partial_custom_fields(defs, cf_patch)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=f"{lead.id}: {e}")
            existing = dict(lead.custom_fields or {})
            for def_id, val in normalized.items():
                if val is None:
                    existing.pop(def_id, None)
                else:
                    existing[def_id] = val
            lead.custom_fields = existing
            flag_modified(lead, "custom_fields")
        if {"contact_id", "demand_signal"} & set(fields):
            lead.lead_score = score_for_lead(db, lead)
        if before_owner != lead.owner_id and lead.owner_id:
            owner_transitions.append((lead.id, lead.full_name, lead.owner_id))
        updated += 1

    # Mode A: filter + single patch
    if data.items is None:
        if not data.patch or data.filter_model is None:
            raise HTTPException(
                status_code=400,
                detail="Provide either `items` or `filter_model` + `patch`",
            )
        leads = _resolve_filter_to_leads(
            db, data.filter_model, data.quick_search,
            user_id=current["id"], action="edit",
        )
        fields = data.patch.model_dump(exclude_unset=True)
        cf_patch = fields.pop("custom_fields", None)
        for lead in leads:
            apply_one(lead, fields, cf_patch)
    else:
        # Mode B: per-row items
        for item in data.items:
            base = db.query(Lead).filter(Lead.id == item.id, Lead.deleted_at.is_(None))
            base = filter_by_scope(
                base, db=db, user_id=current["id"],
                module="leads", action="edit", owner_column=Lead.owner_id,
            )
            lead = base.first()
            if not lead:
                continue
            fields = item.patch.model_dump(exclude_unset=True)
            cf_patch = fields.pop("custom_fields", None)
            apply_one(lead, fields, cf_patch)

    db.commit()

    # In-app notifications only on bulk paths (avoid 1k synchronous emails).
    # Per-lead notify() ensures the row exists for the assignee / owner.
    for lead_id, full_name, new_owner_id in owner_transitions:
        notify(
            db,
            user_ids=[new_owner_id],
            actor_id=current["id"],
            kind="lead_assigned",
            title=f"Lead assigned: {full_name}",
            body=f"{person(current.get('name'))} made you the owner.",
            email_context={"lead_name": full_name, "actor_name": person(current.get("name")), "from_state": "", "to_state": ""},
            entity_type="lead", entity_id=lead_id,
            also_email=False,
        )
    return {"updated": updated}


@router.post("/bulk-delete")
def bulk_delete(
    data: LeadBulkDeleteRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "delete", min_scope="team")),
):
    if data.ids is None and data.filter_model is None and not data.quick_search:
        raise HTTPException(status_code=400, detail="Provide ids or filter_model/quick_search")
    if data.ids is not None:
        base = (
            db.query(Lead)
            .filter(Lead.id.in_(data.ids), Lead.deleted_at.is_(None))
        )
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module="leads", action="delete", owner_column=Lead.owner_id,
        )
        leads = base.limit(MAX_BULK).all()
    else:
        leads = _resolve_filter_to_leads(
            db, data.filter_model, data.quick_search,
            user_id=current["id"], action="delete",
        )
    now = datetime.now(timezone.utc)
    for lead in leads:
        lead.deleted_at = now
    db.commit()
    for lead in leads:
        log_activity(db, entity_type="lead", entity_id=lead.id,
                     action="deleted", actor_id=current["id"], payload={"via": "bulk"})
    return {"deleted": len(leads)}


@router.delete("/{lead_id}")
def delete_lead(
    lead_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "delete")),
):
    base = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="leads", action="delete", owner_column=Lead.owner_id,
    )
    lead = base.first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    lead.deleted_at = datetime.now(timezone.utc)
    db.commit()
    log_activity(db, entity_type="lead", entity_id=lead.id, action="deleted", actor_id=current["id"])
    return {"ok": True}
