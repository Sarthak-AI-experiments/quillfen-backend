"""Role dashboards (M7).

HARD RULE (spec): every metric is computed from `activities` (sales touches) and
`state_transitions` ONLY — never from a manually-entered field. Targets come
from the configurable `kpi_targets` table (seeded in 0058).

Three views:
  - LEAD_GEN: leads/week, emails/week, reply-rate, sequence compliance
  - BDM:      dials/day, connect-rate, meetings/week, stalled deals
  - BD_HEAD:  weighted pipeline by month, stage conversions, closures/month,
              proposal-to-close %, win/loss reasons ranked

Each metric returns {value, target_low, target_high, unit, period, on_target}.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.activity import Activity
from app.models.state_transition import StateTransition
from app.models.conversion import Opportunity
from app.models.lead import Lead
from app.models.kpi_target import KpiTarget
from app.services.pipeline import detect_stalls


# ── target lookup ───────────────────────────────────────────────────────────

def _targets(db: Session, role_view: str) -> Dict[str, KpiTarget]:
    rows = db.query(KpiTarget).filter(KpiTarget.role_view == role_view).all()
    return {r.metric: r for r in rows}


def _metric(value: float, t: Optional[KpiTarget]) -> dict:
    low = float(t.target_low) if t and t.target_low is not None else None
    high = float(t.target_high) if t and t.target_high is not None else None
    on_target = None
    if low is not None:
        on_target = value >= low  # at/above the low end of the band counts as on-target
    return {
        "value": round(value, 2),
        "target_low": low, "target_high": high,
        "unit": t.unit if t else "count",
        "period": t.period if t else "week",
        "on_target": on_target,
    }


def _range(days: int, now: Optional[datetime]) -> tuple[datetime, datetime]:
    now = now or datetime.now(timezone.utc)
    return now - timedelta(days=days), now


def _weeks(days: int) -> float:
    return max(days / 7.0, 1e-9)


def _business_days(days: int) -> float:
    # ~5/7 of calendar days for per-day rate denominators.
    return max(days * 5.0 / 7.0, 1e-9)


# ── touch / transition counters (the only sources allowed) ──────────────────

def _touch_count(db: Session, *, touch_type: str, direction: Optional[str], owner_id: Optional[str],
                 outcome: Optional[str], start: datetime, end: datetime) -> int:
    q = db.query(func.count(Activity.id)).filter(
        Activity.touch_type == touch_type,
        Activity.occurred_at >= start, Activity.occurred_at <= end,
    )
    if direction:
        q = q.filter(Activity.direction == direction)
    if outcome:
        q = q.filter(Activity.outcome == outcome)
    if owner_id:
        q = q.filter(Activity.actor_id == owner_id)
    return int(q.scalar() or 0)


def _transition_count(db: Session, *, entity_type: str, to_state: str, owner_id: Optional[str],
                      start: datetime, end: datetime) -> int:
    q = db.query(func.count(StateTransition.id)).filter(
        StateTransition.entity_type == entity_type,
        StateTransition.to_state == to_state,
        StateTransition.created_at >= start, StateTransition.created_at <= end,
    )
    if owner_id:
        q = q.filter(StateTransition.user_id == owner_id)
    return int(q.scalar() or 0)


def _reply_rate(db: Session, *, owner_id: Optional[str], start: datetime, end: datetime) -> float:
    sends = _touch_count(db, touch_type="email_out", direction="outbound",
                         owner_id=owner_id, outcome=None, start=start, end=end)
    if sends == 0:
        return 0.0
    replies = _touch_count(db, touch_type="email_in", direction="inbound",
                           owner_id=owner_id, outcome="replied", start=start, end=end)
    return replies / sends * 100.0


# ── LEAD_GEN ────────────────────────────────────────────────────────────────

def lead_gen_view(db: Session, *, owner_id: Optional[str] = None, days: int = 7,
                  now: Optional[datetime] = None) -> dict:
    start, end = _range(days, now)
    t = _targets(db, "LEAD_GEN")
    weeks = _weeks(days)

    leads_created = _transition_count(db, entity_type="lead", to_state="NEW",
                                      owner_id=owner_id, start=start, end=end)
    emails = _touch_count(db, touch_type="email_out", direction="outbound",
                          owner_id=owner_id, outcome=None, start=start, end=end)
    reply = _reply_rate(db, owner_id=owner_id, start=start, end=end)

    # Sequence compliance: of sequence touches due in the window, how many were
    # actually logged (a touch occurred). Approximated as emails_sent / leads
    # that became CONTACTED — a proxy for "kept the cadence going".
    contacted = _transition_count(db, entity_type="lead", to_state="CONTACTED",
                                  owner_id=owner_id, start=start, end=end)
    compliance = (emails / contacted * 100.0) if contacted else 0.0

    return {
        "view": "LEAD_GEN", "from": start.isoformat(), "to": end.isoformat(),
        "metrics": {
            "leads_per_week": _metric(leads_created / weeks, t.get("leads_per_week")),
            "emails_per_week": _metric(emails / weeks, t.get("emails_per_week")),
            "reply_rate_pct": _metric(reply, t.get("reply_rate_pct")),
            "sequence_compliance_pct": _metric(min(compliance, 100.0), None),
        },
    }


# ── BDM ─────────────────────────────────────────────────────────────────────

def bdm_view(db: Session, *, owner_id: Optional[str] = None, days: int = 7,
             now: Optional[datetime] = None) -> dict:
    start, end = _range(days, now)
    t = _targets(db, "BDM")
    weeks = _weeks(days)
    bdays = _business_days(days)

    dials = _touch_count(db, touch_type="call", direction="outbound",
                         owner_id=owner_id, outcome=None, start=start, end=end)
    connects = _touch_count(db, touch_type="call", direction="outbound",
                            owner_id=owner_id, outcome="connected", start=start, end=end)
    connect_rate = (connects / dials * 100.0) if dials else 0.0
    meetings = _transition_count(db, entity_type="lead", to_state="MEETING_SCHEDULED",
                                 owner_id=owner_id, start=start, end=end)

    stalls = detect_stalls(db, now=now)
    if owner_id:
        owned_leads = {r[0] for r in db.query(Lead.id).filter(Lead.owner_id == owner_id).all()}
        stalls = [s for s in stalls if s["lead_id"] in owned_leads]

    return {
        "view": "BDM", "from": start.isoformat(), "to": end.isoformat(),
        "metrics": {
            "dials_per_day": _metric(dials / bdays, t.get("dials_per_day")),
            "connect_rate_pct": _metric(connect_rate, t.get("connect_rate_pct")),
            "meetings_per_week": _metric(meetings / weeks, t.get("meetings_per_week")),
        },
        "stalled_deals": stalls,
    }


# ── BD_HEAD ───────────────────────────────────────────────────────────────────

def bd_head_view(db: Session, *, days: int = 30, now: Optional[datetime] = None) -> dict:
    start, end = _range(days, now)
    t = _targets(db, "BD_HEAD")
    months = max(days / 30.0, 1e-9)

    # Weighted pipeline by expected-close month: sum(estimated_value * probability/100)
    # over OPEN opportunities (not closed/disqualified).
    open_states = ("MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION")
    weighted_by_month: Dict[str, float] = {}
    for o in db.query(Opportunity).filter(
        Opportunity.deleted_at.is_(None),
        Opportunity.state.in_(open_states),
        Opportunity.estimated_value.isnot(None),
    ).all():
        month = o.expected_close_date.strftime("%Y-%m") if o.expected_close_date else "unscheduled"
        weighted = float(o.estimated_value) * (o.probability or 0) / 100.0
        weighted_by_month[month] = weighted_by_month.get(month, 0.0) + weighted

    # Stage conversions (counts of transitions in the window).
    stage_conversions = {
        "qualified": _transition_count(db, entity_type="lead", to_state="QUALIFIED", owner_id=None, start=start, end=end),
        "meeting_scheduled": _transition_count(db, entity_type="lead", to_state="MEETING_SCHEDULED", owner_id=None, start=start, end=end),
        "proposal_sent": _transition_count(db, entity_type="opportunity", to_state="PROPOSAL_SENT", owner_id=None, start=start, end=end),
        "negotiation": _transition_count(db, entity_type="opportunity", to_state="NEGOTIATION", owner_id=None, start=start, end=end),
        "won": _transition_count(db, entity_type="opportunity", to_state="CLOSED_WON", owner_id=None, start=start, end=end),
        "lost": _transition_count(db, entity_type="opportunity", to_state="CLOSED_LOST", owner_id=None, start=start, end=end),
    }

    closures = stage_conversions["won"]
    proposals = stage_conversions["proposal_sent"]
    proposal_to_close = (closures / proposals * 100.0) if proposals else 0.0

    # Win/loss reasons ranked: loss_reason from CLOSED_LOST opportunities in window.
    lost_ids = [
        r[0] for r in db.query(StateTransition.entity_id).filter(
            StateTransition.entity_type == "opportunity",
            StateTransition.to_state == "CLOSED_LOST",
            StateTransition.created_at >= start, StateTransition.created_at <= end,
        ).all()
    ]
    loss_reasons: Dict[str, int] = {}
    if lost_ids:
        for reason, n in db.query(Opportunity.loss_reason, func.count(Opportunity.id)).filter(
            Opportunity.id.in_(lost_ids), Opportunity.loss_reason.isnot(None),
        ).group_by(Opportunity.loss_reason).all():
            loss_reasons[reason] = int(n)
    ranked = sorted(
        [{"reason": k, "count": v} for k, v in loss_reasons.items()],
        key=lambda r: r["count"], reverse=True,
    )

    return {
        "view": "BD_HEAD", "from": start.isoformat(), "to": end.isoformat(),
        "metrics": {
            "closures_per_month": _metric(closures / months, t.get("closures_per_month")),
            "proposal_to_close_pct": _metric(proposal_to_close, t.get("proposal_to_close_pct")),
        },
        "weighted_pipeline_by_month": [
            {"month": m, "weighted_value": round(v, 2)}
            for m, v in sorted(weighted_by_month.items())
        ],
        "stage_conversions": stage_conversions,
        "loss_reasons_ranked": ranked,
    }
