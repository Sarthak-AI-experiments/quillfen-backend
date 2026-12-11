"""Generic AG Grid filter/sort translator for any entity with a custom_fields JSONB column.

Caller passes the model class, a map of {col_id: SQLA column} for core columns,
the list of definitions, and a list of columns to apply quick-search across.
"""
from typing import Dict, Any, List, Tuple, Type
from sqlalchemy import or_, and_, asc, desc, func, cast, Float
from sqlalchemy.orm import Query, Session


def _custom_field_expr(model: Type, def_id: str, value_type: str):
    raw = model.custom_fields.op("->>")(def_id)
    if value_type == "number":
        return cast(raw, Float)
    return raw


def _apply_text_filter(col, op: str, value):
    if value is None and op not in ("blank", "notBlank"):
        return None
    v = "" if value is None else str(value)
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
    query: Query,
    *,
    model: Type,
    filter_model: Dict[str, Any],
    core_columns: Dict[str, Any],
    definitions: List[dict],
) -> Query:
    if not filter_model:
        return query
    by_id = {d["id"]: d for d in definitions}
    conditions = []
    for col_id, f in filter_model.items():
        ft = f.get("filterType") if isinstance(f, dict) else f.filterType
        op = f.get("type") if isinstance(f, dict) else f.type
        value = f.get("filter") if isinstance(f, dict) else f.filter
        value_to = f.get("filterTo") if isinstance(f, dict) else f.filterTo
        values = f.get("values") if isinstance(f, dict) else f.values

        if col_id in core_columns:
            col = core_columns[col_id]
        elif col_id in by_id:
            ftype = by_id[col_id]["type"]
            col = _custom_field_expr(model, col_id, "number" if ftype in ("number", "currency") else "text")
        else:
            continue

        cond = None
        if ft == "text":
            cond = _apply_text_filter(col, op, value)
        elif ft == "number":
            cond = _apply_number_filter(col, op, value, value_to)
        elif ft == "date":
            cond = _apply_date_filter(col, op, value, value_to)
        elif ft == "set":
            cond = _apply_set_filter(col, values or [])
        if cond is not None:
            conditions.append(cond)
    if conditions:
        query = query.filter(and_(*conditions))
    return query


def apply_sort_model(
    query: Query,
    *,
    model: Type,
    sort_model: List[Any],
    core_columns: Dict[str, Any],
    definitions: List[dict],
    default_order_col,
) -> Query:
    by_id = {d["id"]: d for d in definitions}
    if not sort_model:
        return query.order_by(desc(default_order_col))
    order_clauses = []
    for s in sort_model:
        col_id = s.colId if hasattr(s, "colId") else s["colId"]
        direction = s.sort if hasattr(s, "sort") else s["sort"]
        if col_id in core_columns:
            col = core_columns[col_id]
        elif col_id in by_id:
            ftype = by_id[col_id]["type"]
            col = _custom_field_expr(model, col_id, "number" if ftype in ("number", "currency") else "text")
        else:
            continue
        order_clauses.append(asc(col) if direction == "asc" else desc(col))
    if not order_clauses:
        order_clauses = [desc(default_order_col)]
    return query.order_by(*order_clauses)


def apply_quick_search(query: Query, q: str, *, search_columns: List[Any]) -> Query:
    if not q or not search_columns:
        return query
    needle = f"%{q.strip()}%"
    return query.filter(or_(*[c.ilike(needle) for c in search_columns]))


def list_rows(
    db: Session,
    *,
    base_query: Query,
    model: Type,
    start_row: int,
    end_row: int,
    sort_model: List[Any],
    filter_model: Dict[str, Any],
    quick_search: str | None,
    definitions: List[dict],
    core_columns: Dict[str, Any],
    search_columns: List[Any],
    default_order_col,
) -> Tuple[List[Any], int]:
    q = apply_filter_model(
        base_query,
        model=model,
        filter_model=filter_model,
        core_columns=core_columns,
        definitions=definitions,
    )
    if quick_search:
        q = apply_quick_search(q, quick_search, search_columns=search_columns)

    total = q.with_entities(func.count(model.id)).scalar() or 0
    sorted_q = apply_sort_model(
        q,
        model=model,
        sort_model=sort_model,
        core_columns=core_columns,
        definitions=definitions,
        default_order_col=default_order_col,
    )
    limit = max(1, end_row - start_row)
    rows = sorted_q.offset(start_row).limit(limit).all()
    return rows, total
