"""Translate AG Grid filter/sort model into SQLAlchemy queries on Lead."""
from typing import Dict, Any, List, Tuple
from sqlalchemy import or_, and_, asc, desc, func, cast, String, Float
from sqlalchemy.orm import Query, Session
from sqlalchemy.dialects.postgresql import JSONB

from app.models.lead import Lead


# Core columns AG Grid can filter/sort on directly.
CORE_COLUMNS = {
    "full_name": Lead.full_name,
    "primary_email": Lead.primary_email,
    "primary_phone": Lead.primary_phone,
    "source": Lead.source,
    "state": Lead.state,
    "lead_score": Lead.lead_score,
    "parked_until": Lead.parked_until,
    "owner_id": Lead.owner_id,
    "created_at": Lead.created_at,
    "updated_at": Lead.updated_at,
}


def _custom_field_expr(def_id: str, value_type: str):
    """Build a SQL expression to access custom_fields->>def_id, optionally cast."""
    raw = Lead.custom_fields.op("->>")(def_id)
    if value_type == "number":
        return cast(raw, Float)
    return raw


def _apply_text_filter(col, op: str, value: str):
    if value is None:
        return None
    v = str(value)
    if op == "contains":
        return col.ilike(f"%{v}%")
    if op == "notContains":
        return ~col.ilike(f"%{v}%")
    if op == "equals":
        return func.lower(col) == v.lower()
    if op == "notEqual":
        return func.lower(col) != v.lower()
    if op == "startsWith":
        return col.ilike(f"{v}%")
    if op == "endsWith":
        return col.ilike(f"%{v}")
    if op == "blank":
        return col.is_(None)
    if op == "notBlank":
        return col.isnot(None)
    return None


def _apply_number_filter(col, op: str, value, value_to=None):
    if value is None and op not in ("blank", "notBlank"):
        return None
    if op == "equals":
        return col == value
    if op == "notEqual":
        return col != value
    if op == "greaterThan":
        return col > value
    if op == "greaterThanOrEqual":
        return col >= value
    if op == "lessThan":
        return col < value
    if op == "lessThanOrEqual":
        return col <= value
    if op == "inRange":
        return and_(col >= value, col <= value_to)
    if op == "blank":
        return col.is_(None)
    if op == "notBlank":
        return col.isnot(None)
    return None


def _apply_date_filter(col, op: str, value, value_to=None):
    if op == "equals":
        return func.date(col) == value
    if op == "notEqual":
        return func.date(col) != value
    if op == "greaterThan":
        return col > value
    if op == "lessThan":
        return col < value
    if op == "inRange":
        return and_(col >= value, col <= value_to)
    if op == "blank":
        return col.is_(None)
    if op == "notBlank":
        return col.isnot(None)
    return None


def _apply_set_filter(col, values: List[Any]):
    if not values:
        return None
    return col.in_(values)


def apply_filter_model(
    query: Query, filter_model: Dict[str, Any], definitions: List[dict]
) -> Query:
    if not filter_model:
        return query

    by_id = {d["id"]: d for d in definitions}
    conditions = []

    for col_id, f in filter_model.items():
        filter_type = f.get("filterType") if isinstance(f, dict) else f.filterType
        op = f.get("type") if isinstance(f, dict) else f.type
        value = f.get("filter") if isinstance(f, dict) else f.filter
        value_to = f.get("filterTo") if isinstance(f, dict) else f.filterTo
        values = f.get("values") if isinstance(f, dict) else f.values

        # Resolve the column
        if col_id in CORE_COLUMNS:
            col = CORE_COLUMNS[col_id]
            cf_value_type = "text"
        elif col_id in by_id:
            ftype = by_id[col_id]["type"]
            cf_value_type = "number" if ftype in ("number", "currency") else "text"
            col = _custom_field_expr(col_id, cf_value_type)
        else:
            continue  # unknown column — skip

        cond = None
        if filter_type == "text":
            cond = _apply_text_filter(col, op, value)
        elif filter_type == "number":
            cond = _apply_number_filter(col, op, value, value_to)
        elif filter_type == "date":
            cond = _apply_date_filter(col, op, value, value_to)
        elif filter_type == "set":
            cond = _apply_set_filter(col, values or [])

        if cond is not None:
            conditions.append(cond)

    if conditions:
        query = query.filter(and_(*conditions))
    return query


def apply_sort_model(
    query: Query, sort_model: List[Any], definitions: List[dict]
) -> Query:
    by_id = {d["id"]: d for d in definitions}
    if not sort_model:
        return query.order_by(desc(Lead.created_at))

    order_clauses = []
    for s in sort_model:
        col_id = s.colId if hasattr(s, "colId") else s["colId"]
        direction = s.sort if hasattr(s, "sort") else s["sort"]
        if col_id in CORE_COLUMNS:
            col = CORE_COLUMNS[col_id]
        elif col_id in by_id:
            ftype = by_id[col_id]["type"]
            cf_value_type = "number" if ftype in ("number", "currency") else "text"
            col = _custom_field_expr(col_id, cf_value_type)
        else:
            continue
        order_clauses.append(asc(col) if direction == "asc" else desc(col))

    if not order_clauses:
        order_clauses = [desc(Lead.created_at)]
    return query.order_by(*order_clauses)


def apply_quick_search(query: Query, q: str) -> Query:
    if not q:
        return query
    needle = f"%{q.strip()}%"
    return query.filter(
        or_(
            Lead.full_name.ilike(needle),
            Lead.primary_email.ilike(needle),
            Lead.primary_phone.ilike(needle),
        )
    )


def list_leads(
    db: Session,
    *,
    start_row: int,
    end_row: int,
    sort_model: List[Any],
    filter_model: Dict[str, Any],
    quick_search: str | None,
    definitions: List[dict],
    base_query: Query | None = None,
) -> Tuple[List[Lead], int]:
    base = base_query if base_query is not None else db.query(Lead).filter(Lead.deleted_at.is_(None))
    base = apply_filter_model(base, filter_model, definitions)
    base = apply_quick_search(base, quick_search) if quick_search else base

    total = base.with_entities(func.count(Lead.id)).scalar() or 0
    sorted_q = apply_sort_model(base, sort_model, definitions)

    limit = max(1, end_row - start_row)
    rows = sorted_q.offset(start_row).limit(limit).all()
    return rows, total
