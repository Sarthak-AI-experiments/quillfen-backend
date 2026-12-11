from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from typing import Optional
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, filter_by_scope
from app.models.task import Task
from app.services.entity_settings import load_definitions
from app.services.grid_query import list_rows, apply_filter_model, apply_quick_search
from app.services.activity import log as log_activity, diff_payload
from app.services.notifications import notify
from app.services import sequence_engine
from app.services.my_day import assert_next_action, NextActionRequired
from app.schemas.custom_fields import (
    validate_custom_fields_payload,
    validate_partial_custom_fields,
)
from app.schemas.task import (
    TaskCreate,
    TaskUpdate,
    TaskOut,
    TaskListRequest,
    TaskListResponse,
    TaskBulkUpdateRequest,
)


def _task_ctx(t: Task, actor_name: Optional[str]) -> dict:
    """Placeholder values for task_* templates + humanised in-app text."""
    return {
        "task_title": t.title, "actor_name": person(actor_name),
        "due": fmt_time_range(t.due_at, None) if t.due_at else "",
        "description": (t.description or "").strip(),
    }

router = APIRouter(prefix="/tasks", tags=["Tasks"])

ENTITY = "task"

CORE_COLUMNS = {
    "title": Task.title,
    "status": Task.status,
    "priority": Task.priority,
    "due_at": Task.due_at,
    "assignee_id": Task.assignee_id,
    "entity_type": Task.entity_type,
    "entity_id": Task.entity_id,
    "created_at": Task.created_at,
    "updated_at": Task.updated_at,
}


def _to_out(t: Task) -> TaskOut:
    return TaskOut(
        id=t.id,
        title=t.title,
        description=t.description,
        status=t.status,
        priority=t.priority,
        due_at=t.due_at,
        completed_at=t.completed_at,
        entity_type=t.entity_type,
        entity_id=t.entity_id,
        assignee_id=t.assignee_id,
        originator_id=t.originator_id,
        custom_fields=t.custom_fields or {},
        created_at=t.created_at,
        updated_at=t.updated_at,
    )


def _snapshot(t: Task) -> dict:
    return {
        "title": t.title, "status": t.status, "priority": t.priority,
        "due_at": t.due_at.isoformat() if t.due_at else None,
        "assignee_id": t.assignee_id, "entity_type": t.entity_type, "entity_id": t.entity_id,
    }


@router.post("/list", response_model=TaskListResponse)
def list_(
    body: TaskListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("tasks", "view", min_scope="own")),
):
    defs = load_definitions(db, ENTITY)
    base = db.query(Task).filter(Task.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="tasks", action="view", owner_column=Task.assignee_id,
    )
    if body.entity_type and body.entity_id:
        base = base.filter(Task.entity_type == body.entity_type, Task.entity_id == body.entity_id)
    if body.assignee_id == "me":
        base = base.filter(Task.assignee_id == current["id"])
    elif body.assignee_id:
        base = base.filter(Task.assignee_id == body.assignee_id)
    if body.originator_id == "me":
        base = base.filter(Task.originator_id == current["id"])
    elif body.originator_id:
        base = base.filter(Task.originator_id == body.originator_id)
    if body.delegated:
        base = base.filter(
            Task.originator_id == current["id"],
            Task.assignee_id.isnot(None),
            Task.assignee_id != current["id"],
        )
    if body.only_open:
        base = base.filter(Task.status.in_(("todo", "in_progress", "blocked")))

    rows, total = list_rows(
        db,
        base_query=base,
        model=Task,
        start_row=body.start_row,
        end_row=body.end_row,
        sort_model=body.sort_model,
        filter_model=body.filter_model,
        quick_search=body.quick_search,
        definitions=defs,
        core_columns=CORE_COLUMNS,
        search_columns=[Task.title, Task.description],
        default_order_col=Task.created_at,
    )
    return TaskListResponse(rows=[_to_out(r) for r in rows], total=total)


@router.post("", response_model=TaskOut)
def create_task(
    data: TaskCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("tasks", "create", min_scope="own")),
):
    defs = load_definitions(db, ENTITY)
    try:
        cf = validate_custom_fields_payload(defs, data.custom_fields, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if (data.entity_type and not data.entity_id) or (data.entity_id and not data.entity_type):
        raise HTTPException(status_code=400, detail="entity_type and entity_id must be set together")

    t = Task(
        title=data.title,
        description=data.description,
        status=data.status,
        priority=data.priority,
        due_at=data.due_at,
        assignee_id=data.assignee_id or current["id"],
        originator_id=current["id"],
        entity_type=data.entity_type,
        entity_id=data.entity_id,
        custom_fields=cf,
    )
    db.add(t)
    db.commit()
    db.refresh(t)

    # Log on the task itself
    log_activity(db, entity_type="task", entity_id=t.id, action="created",
                 actor_id=current["id"], payload=_snapshot(t))
    # Mirror to the linked entity's timeline
    if t.entity_type and t.entity_id:
        log_activity(db, entity_type=t.entity_type, entity_id=t.entity_id,
                     action="task_created",
                     actor_id=current["id"],
                     payload={"task_id": t.id, "title": t.title, "due_at": _snapshot(t)["due_at"]})
    # Notify assignee if it isn't the creator (in-app + email).
    if t.assignee_id:
        ctx = _task_ctx(t, current.get("name"))
        notify(
            db, user_ids=[t.assignee_id], actor_id=current["id"],
            kind="task_assigned", title=f"Task for you: {t.title}",
            body=" · ".join(filter(None, [f"Due {ctx['due']}" if ctx["due"] else "", excerpt(t.description, 140)])) or None,
            entity_type="task", entity_id=t.id,
            also_email=True,
            email_link_path=f"/admin/my-tasks?task={t.id}",
            email_context=ctx, email_note=(t.description or "").strip() or None,
        )
    return _to_out(t)


@router.get("/{task_id}", response_model=TaskOut)
def get_task(
    task_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("tasks", "view", min_scope="own")),
):
    base = db.query(Task).filter(Task.id == task_id, Task.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="tasks", action="view", owner_column=Task.assignee_id,
    )
    t = base.first()
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    return _to_out(t)


@router.patch("/{task_id}", response_model=TaskOut)
def update_task(
    task_id: str,
    data: TaskUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("tasks", "edit", min_scope="own")),
):
    base = db.query(Task).filter(Task.id == task_id, Task.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="tasks", action="edit", owner_column=Task.assignee_id,
    )
    t = base.first()
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")

    before = _snapshot(t)
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)
    force_complete = fields.pop("force_complete", False)

    # Status auto-completed_at
    new_status = fields.get("status")
    completing = new_status == "done" and t.status != "done"
    if new_status is not None:
        if completing:
            t.completed_at = datetime.now(timezone.utc)
            # M5 invariant: block completing the last open action on a live
            # lead/opportunity unless forced or moving the entity to terminal.
            if not force_complete:
                try:
                    assert_next_action(db, completed_task=t)
                except NextActionRequired as e:
                    raise HTTPException(status_code=422, detail=e.message)
        elif new_status != "done":
            t.completed_at = None

    for k, v in fields.items():
        setattr(t, k, v)

    if cf_patch is not None:
        defs = load_definitions(db, ENTITY)
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        existing = dict(t.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        t.custom_fields = existing
        flag_modified(t, "custom_fields")

    db.commit()
    db.refresh(t)

    # Advance the outreach sequence when its current task is completed (M3).
    if completing:
        sequence_engine.advance_on_task_complete(db, task=t, actor_id=current["id"])

    after = _snapshot(t)
    diff = diff_payload(before, after)
    if diff:
        log_activity(db, entity_type="task", entity_id=t.id,
                     action="status_changed" if "status" in diff else "updated",
                     actor_id=current["id"], payload=diff)
        if t.entity_type and t.entity_id and "status" in diff:
            log_activity(db, entity_type=t.entity_type, entity_id=t.entity_id,
                         action="task_status_changed",
                         actor_id=current["id"],
                         payload={"task_id": t.id, "title": t.title, **diff["status"]})
    if "assignee_id" in diff:
        prev_assignee = diff["assignee_id"].get("before")
        if prev_assignee:
            ctx = _task_ctx(t, current.get("name"))
            notify(
                db, user_ids=[prev_assignee], actor_id=current["id"],
                kind="task_unassigned", title=f"No longer yours: {t.title}",
                body=f"Reassigned by {ctx['actor_name']}.",
                email_context=ctx,
                entity_type="task", entity_id=t.id,
                also_email=True,
                email_link_path=f"/admin/my-tasks?task={t.id}",
            )
        if t.assignee_id:
            ctx = _task_ctx(t, current.get("name"))
            notify(
                db, user_ids=[t.assignee_id], actor_id=current["id"],
                kind="task_assigned", title=f"Task for you: {t.title}",
                body=" · ".join(filter(None, [f"Due {ctx['due']}" if ctx["due"] else "", excerpt(t.description, 140)])) or None,
                entity_type="task", entity_id=t.id,
                also_email=True,
                email_link_path=f"/admin/my-tasks?task={t.id}",
                email_context=ctx, email_note=(t.description or "").strip() or None,
            )
    # Notify the originator when the task gets marked done.
    if "status" in diff and t.status == "done" and t.originator_id:
        ctx = _task_ctx(t, current.get("name"))
        notify(
            db, user_ids=[t.originator_id], actor_id=current["id"],
            kind="task_completed", title=f"Done: {t.title}",
            body=f"Completed by {ctx['actor_name']}.",
            email_context=ctx,
            entity_type="task", entity_id=t.id,
            also_email=True,
            email_link_path=f"/admin/task-reports?task={t.id}",
        )
    return _to_out(t)


def _apply_task_patch(t: Task, fields: dict, cf_patch: dict | None, defs: list):
    for k, v in fields.items():
        setattr(t, k, v)
    if cf_patch is not None:
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"{t.id}: {e}")
        existing = dict(t.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        t.custom_fields = existing
        flag_modified(t, "custom_fields")


@router.post("/bulk-update")
def bulk_update(
    data: TaskBulkUpdateRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("tasks", "edit", min_scope="team")),
):
    defs = load_definitions(db, ENTITY)
    updated = 0
    pending_diffs: list[tuple[Task, dict]] = []

    if data.items is None:
        if not data.patch or data.filter_model is None:
            raise HTTPException(status_code=400, detail="Provide either `items` or `filter_model` + `patch`")
        base = db.query(Task).filter(Task.deleted_at.is_(None))
        base = apply_filter_model(
            base, model=Task, filter_model=data.filter_model,
            core_columns=CORE_COLUMNS, definitions=defs,
        )
        if data.quick_search:
            base = apply_quick_search(
                base, data.quick_search,
                search_columns=[Task.title, Task.description],
            )
        rows = base.limit(5000).all()
        fields = data.patch.model_dump(exclude_unset=True)
        cf_patch = fields.pop("custom_fields", None)
        for t in rows:
            before = _snapshot(t)
            _apply_task_patch(t, dict(fields), cf_patch, defs)
            pending_diffs.append((t, diff_payload(before, _snapshot(t))))
            updated += 1
    else:
        for item in data.items:
            t = db.query(Task).filter(Task.id == item.id, Task.deleted_at.is_(None)).first()
            if not t:
                continue
            before = _snapshot(t)
            fields = item.patch.model_dump(exclude_unset=True)
            cf_patch = fields.pop("custom_fields", None)
            _apply_task_patch(t, fields, cf_patch, defs)
            updated += 1
            pending_diffs.append((t, diff_payload(before, _snapshot(t))))

    db.commit()
    for t, diff in pending_diffs:
        if not diff:
            continue
        log_activity(db, entity_type="task", entity_id=t.id,
                     action="status_changed" if "status" in diff else "updated",
                     actor_id=current["id"], payload={**diff, "via": "bulk"})
        if t.entity_type and t.entity_id and "status" in diff:
            log_activity(db, entity_type=t.entity_type, entity_id=t.entity_id,
                         action="task_status_changed", actor_id=current["id"],
                         payload={"task_id": t.id, "title": t.title, **diff["status"], "via": "bulk"})
        if "assignee_id" in diff:
            prev_assignee = diff["assignee_id"].get("before")
            if prev_assignee:
                ctx = _task_ctx(t, current.get("name"))
                notify(
                    db, user_ids=[prev_assignee], actor_id=current["id"],
                    kind="task_unassigned", title=f"No longer yours: {t.title}",
                    body=f"Reassigned by {ctx['actor_name']}.",
                    email_context=ctx,
                    entity_type="task", entity_id=t.id,
                    also_email=True,
                    email_link_path=f"/admin/my-tasks?task={t.id}",
                )
            if t.assignee_id:
                ctx = _task_ctx(t, current.get("name"))
                notify(
                    db, user_ids=[t.assignee_id], actor_id=current["id"],
                    kind="task_assigned", title=f"Task for you: {t.title}",
                    body=" · ".join(filter(None, [f"Due {ctx['due']}" if ctx["due"] else "", excerpt(t.description, 140)])) or None,
                    entity_type="task", entity_id=t.id,
                    also_email=True,
                    email_link_path=f"/admin/my-tasks?task={t.id}",
                    email_context=ctx, email_note=(t.description or "").strip() or None,
                )
        if "status" in diff and t.status == "done" and t.originator_id:
            ctx = _task_ctx(t, current.get("name"))
            notify(
                db, user_ids=[t.originator_id], actor_id=current["id"],
                kind="task_completed", title=f"Done: {t.title}",
                body=f"Completed by {ctx['actor_name']}.",
                email_context=ctx,
                entity_type="task", entity_id=t.id,
                also_email=True,
                email_link_path=f"/admin/task-reports?task={t.id}",
            )
    return {"updated": updated}


from pydantic import BaseModel
from typing import List


class TaskBulkDeleteRequest(BaseModel):
    ids: Optional[List[str]] = None
    filter_model: Optional[dict] = None
    quick_search: Optional[str] = None


@router.post("/bulk-delete")
def bulk_delete_tasks(
    data: TaskBulkDeleteRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("tasks", "delete", min_scope="own")),
):
    if not data.ids and data.filter_model is None and not data.quick_search:
        raise HTTPException(status_code=400, detail="Provide ids or filter_model/quick_search")
    if data.ids is not None:
        rows = (
            db.query(Task)
            .filter(Task.id.in_(data.ids), Task.deleted_at.is_(None))
            .limit(5000)
            .all()
        )
    else:
        defs = load_definitions(db, ENTITY)
        base = db.query(Task).filter(Task.deleted_at.is_(None))
        if data.filter_model:
            base = apply_filter_model(
                base, model=Task, filter_model=data.filter_model,
                core_columns=CORE_COLUMNS, definitions=defs,
            )
        if data.quick_search:
            base = apply_quick_search(
                base, data.quick_search,
                search_columns=[Task.title, Task.description],
            )
        rows = base.limit(5000).all()
    now = datetime.now(timezone.utc)
    for t in rows:
        t.deleted_at = now
    db.commit()
    for t in rows:
        log_activity(db, entity_type="task", entity_id=t.id,
                     action="deleted", actor_id=current["id"], payload={"via": "bulk"})
        if t.entity_type and t.entity_id:
            log_activity(db, entity_type=t.entity_type, entity_id=t.entity_id,
                         action="task_deleted", actor_id=current["id"],
                         payload={"task_id": t.id, "title": t.title, "via": "bulk"})
    return {"deleted": len(rows)}


@router.delete("/{task_id}")
def delete_task(
    task_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("tasks", "delete", min_scope="own")),
):
    base = db.query(Task).filter(Task.id == task_id, Task.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="tasks", action="delete", owner_column=Task.assignee_id,
    )
    t = base.first()
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    t.deleted_at = datetime.now(timezone.utc)
    db.commit()
    log_activity(db, entity_type="task", entity_id=t.id, action="deleted", actor_id=current["id"])
    if t.entity_type and t.entity_id:
        log_activity(db, entity_type=t.entity_type, entity_id=t.entity_id,
                     action="task_deleted", actor_id=current["id"],
                     payload={"task_id": t.id, "title": t.title})
    return {"ok": True}
