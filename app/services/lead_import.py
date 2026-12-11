"""Bulk CSV lead import (M1).

Flow:
  1. parse_csv(text) -> headers + rows (list of dicts keyed by header).
  2. preview(...) — DRY RUN: apply the column mapping, validate every row, detect
     duplicates, and return a per-row report (ok | error | duplicate). Nothing is
     written.
  3. commit(...) — create the rows that previewed cleanly (optionally including
     duplicates if the caller chose to force them).

Column mapping is {csv_header -> lead_field}. Supported target fields:
  full_name (required), primary_email, primary_phone, source, demand_signal.
Unmapped headers are ignored. Rows missing full_name error out.
"""
from __future__ import annotations

import csv
import io
from typing import Dict, List, Optional

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.state_transition import StateTransition
from app.schemas.lead import LeadCreate
from app.services.lead_dedup import find_duplicates
from app.services.lead_scoring import score_for_lead


IMPORTABLE_FIELDS = (
    "full_name", "primary_email", "primary_phone", "source", "demand_signal",
)


def parse_csv(text: str) -> Dict:
    """Parse CSV text into headers + row dicts. Raises ValueError on empty input."""
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValueError("CSV has no header row.")
    headers = [h.strip() for h in reader.fieldnames]
    rows = []
    for raw in reader:
        rows.append({(k.strip() if k else k): (v.strip() if isinstance(v, str) else v)
                     for k, v in raw.items()})
    return {"headers": headers, "rows": rows, "count": len(rows)}


def _map_row(row: dict, mapping: Dict[str, str]) -> dict:
    """Apply {csv_header -> lead_field} mapping to one CSV row."""
    out: dict = {}
    for header, field in mapping.items():
        if field not in IMPORTABLE_FIELDS:
            continue
        val = row.get(header)
        if val not in (None, ""):
            out[field] = val
    return out


def preview(
    db: Session,
    *,
    rows: List[dict],
    mapping: Dict[str, str],
) -> Dict:
    """DRY RUN. Validate + dedup every row; write nothing. Returns a report:

        { total, ok, errors, duplicates, rows: [ {index, status, data, errors,
          duplicate_ids} ] }
    """
    report_rows = []
    n_ok = n_err = n_dup = 0

    for i, raw in enumerate(rows):
        mapped = _map_row(raw, mapping)
        entry = {"index": i, "data": mapped, "status": "ok",
                 "errors": [], "duplicate_ids": []}

        # Validate via the LeadCreate schema (catches bad email, missing name).
        try:
            LeadCreate(**mapped)
        except ValidationError as e:
            entry["status"] = "error"
            entry["errors"] = [
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
                for err in e.errors()
            ]
            n_err += 1
            report_rows.append(entry)
            continue

        dupes = find_duplicates(
            db, full_name=mapped.get("full_name"),
            primary_email=mapped.get("primary_email"), contact_id=None,
        )
        if dupes:
            entry["status"] = "duplicate"
            entry["duplicate_ids"] = [d.id for d in dupes]
            n_dup += 1
        else:
            n_ok += 1
        report_rows.append(entry)

    return {
        "total": len(rows),
        "ok": n_ok,
        "errors": n_err,
        "duplicates": n_dup,
        "rows": report_rows,
    }


def commit(
    db: Session,
    *,
    rows: List[dict],
    mapping: Dict[str, str],
    actor_id: str,
    owner_id: Optional[str] = None,
    include_duplicates: bool = False,
) -> Dict:
    """Create leads for rows that validate. Skips error rows; skips duplicates
    unless include_duplicates=True. Returns counts + per-row outcomes."""
    created = 0
    skipped_errors = 0
    skipped_dupes = 0
    outcomes = []

    for i, raw in enumerate(rows):
        mapped = _map_row(raw, mapping)
        try:
            payload = LeadCreate(**mapped)
        except ValidationError as e:
            skipped_errors += 1
            outcomes.append({"index": i, "status": "error",
                             "errors": [err["msg"] for err in e.errors()]})
            continue

        if not include_duplicates:
            dupes = find_duplicates(
                db, full_name=mapped.get("full_name"),
                primary_email=mapped.get("primary_email"), contact_id=None,
            )
            if dupes:
                skipped_dupes += 1
                outcomes.append({"index": i, "status": "duplicate",
                                 "duplicate_ids": [d.id for d in dupes]})
                continue

        lead = Lead(
            full_name=payload.full_name,
            primary_email=payload.primary_email,
            primary_phone=payload.primary_phone,
            source=payload.source,
            demand_signal=payload.demand_signal,
            state="NEW",
            owner_id=owner_id or actor_id,
            created_by=actor_id,
            custom_fields={},
        )
        db.add(lead)
        db.flush()
        lead.lead_score = score_for_lead(db, lead)
        db.add(StateTransition(
            entity_type="lead", entity_id=lead.id, from_state=None,
            to_state="NEW", user_id=actor_id, reason="csv import",
        ))
        created += 1
        outcomes.append({"index": i, "status": "created", "lead_id": lead.id})

    db.commit()
    return {
        "created": created,
        "skipped_errors": skipped_errors,
        "skipped_duplicates": skipped_dupes,
        "rows": outcomes,
    }
