"""Sales-cycle state machine — the single server-side authority on state.

Enforces the permitted-transition graph for both Leads (Stages 1–4 + the
MEETING_SCHEDULED hand-off) and Opportunities (Stages 5–6). Every accepted
transition writes one immutable `state_transitions` row. Illegal transitions
raise `TransitionError`, which routers map to HTTP 422 with a clear message.

This module is intentionally framework-free (no FastAPI imports) so it can be
unit-tested directly against the transition matrix. The router layer catches
TransitionError and converts it to an HTTPException(422).

Key rules encoded (from the spec STATE MACHINE):
  - NEW -> QUALIFIED requires all three qual_* booleans answered (non-null).
  - NEW/ENGAGED -> DISQUALIFIED requires a reason.
  - IN_FOLLOW_UP -> PARKED sets parked_until = today + 30.
  - PARKED -> CONTACTED only when parked_until has been reached (today >= parked_until).
  - CLOSED_LOST -> CONTACTED only after 60 days.
  - PROPOSAL_SENT/NEGOTIATION -> CLOSED_LOST requires loss_reason.
  - requirement_summary required before PROPOSAL_SENT.
  - Probability auto-set by opportunity state.
  - MEETING_SCHEDULED is the lead state from which conversion to an opportunity
    happens; the opportunity then starts at MEETING_SCHEDULED.
  - CLOSED_WON, DISQUALIFIED are terminal.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Dict, Optional, Set, Tuple

from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.conversion import Opportunity, PROBABILITY_BY_STATE
from app.models.state_transition import StateTransition
from app.services import activity as activity_svc


PARK_DAYS = 30
CLOSED_LOST_REENGAGE_DAYS = 60


class TransitionError(Exception):
    """Raised when a state transition is not permitted or fails a guard.

    Routers catch this and return HTTP 422 with `.message`.
    """

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# ---------------------------------------------------------------------------
# Transition graphs. Keys are entity kinds; values map from_state -> {to_states}.
# A guard (optional) further validates a specific (from, to) edge.
# ---------------------------------------------------------------------------

LEAD_TRANSITIONS: Dict[str, Set[str]] = {
    "NEW": {"QUALIFIED", "DISQUALIFIED"},
    "QUALIFIED": {"CONTACTED"},
    "CONTACTED": {"ENGAGED", "IN_FOLLOW_UP"},
    "IN_FOLLOW_UP": {"ENGAGED", "PARKED"},
    "ENGAGED": {"MEETING_SCHEDULED", "PARKED", "DISQUALIFIED"},
    # MEETING_SCHEDULED converts the lead into an opportunity. The lead can also
    # be disqualified at this point (meeting fell through before a deal formed).
    "MEETING_SCHEDULED": {"DISQUALIFIED"},
    "PARKED": {"CONTACTED"},
    "CLOSED_LOST": {"CONTACTED"},  # re-engage after 60 days (lost lead)
    # terminal
    "CLOSED_WON": set(),
    "DISQUALIFIED": set(),
}

OPPORTUNITY_TRANSITIONS: Dict[str, Set[str]] = {
    "MEETING_SCHEDULED": {"PROPOSAL_SENT", "DISQUALIFIED"},
    "PROPOSAL_SENT": {"NEGOTIATION", "CLOSED_LOST"},
    "NEGOTIATION": {"CLOSED_WON", "CLOSED_LOST"},
    "CLOSED_LOST": {"CONTACTED"},  # re-engage after 60 days
    "CONTACTED": {"PROPOSAL_SENT"},  # back into the deal flow after re-engage
    # terminal
    "CLOSED_WON": set(),
    "DISQUALIFIED": set(),
}


# ---------------------------------------------------------------------------
# Guards. Each takes (entity, to_state, ctx) and raises TransitionError if the
# edge-specific precondition is not met. ctx carries request-supplied data such
# as `reason`, `loss_reason`, and `today` (injectable for tests).
# ---------------------------------------------------------------------------

def _today(ctx: dict) -> date:
    return ctx.get("today") or date.today()


def _guard_lead_qualify(lead: Lead, to: str, ctx: dict) -> None:
    if any(
        getattr(lead, f) is None
        for f in ("qual_need", "qual_authority", "qual_uses_contract_staffing")
    ):
        raise TransitionError(
            "Cannot move to QUALIFIED: all three qualification questions "
            "(need, authority, uses contract staffing) must be answered."
        )


def _guard_disqualify(entity, to: str, ctx: dict) -> None:
    if not (ctx.get("reason") or "").strip():
        raise TransitionError("A disqualify_reason is required to DISQUALIFY.")


def _guard_park(lead: Lead, to: str, ctx: dict) -> None:
    # Setting parked_until is an effect, applied in _apply_effects; nothing to
    # block here. Kept as a hook for clarity.
    return None


def _guard_unpark(lead: Lead, to: str, ctx: dict) -> None:
    if lead.parked_until is None:
        raise TransitionError("Lead has no parked_until set; cannot un-park.")
    if _today(ctx) < lead.parked_until:
        raise TransitionError(
            f"PARKED lead cannot re-engage until {lead.parked_until.isoformat()}."
        )


def _guard_closed_lost_reengage(entity, to: str, ctx: dict) -> None:
    # Find the most recent CLOSED_LOST transition timestamp for this entity.
    last = ctx.get("closed_lost_at")
    if last is None:
        raise TransitionError(
            "Cannot determine when the deal was lost; re-engage blocked."
        )
    if _today(ctx) < (last + timedelta(days=CLOSED_LOST_REENGAGE_DAYS)):
        raise TransitionError(
            f"A lost deal can only be re-engaged after {CLOSED_LOST_REENGAGE_DAYS} days."
        )


def _guard_proposal_sent(opp: Opportunity, to: str, ctx: dict) -> None:
    summary = ctx.get("requirement_summary", opp.requirement_summary)
    if not (summary or "").strip():
        raise TransitionError(
            "requirement_summary is mandatory before moving to PROPOSAL_SENT."
        )


def _guard_opp_closed_lost(opp: Opportunity, to: str, ctx: dict) -> None:
    if not (ctx.get("loss_reason") or "").strip():
        raise TransitionError("loss_reason is mandatory when moving to CLOSED_LOST.")


# (entity_kind, from_state, to_state) -> guard
GUARDS: Dict[Tuple[str, str, str], Callable] = {
    ("lead", "NEW", "QUALIFIED"): _guard_lead_qualify,
    ("lead", "NEW", "DISQUALIFIED"): _guard_disqualify,
    ("lead", "ENGAGED", "DISQUALIFIED"): _guard_disqualify,
    ("lead", "MEETING_SCHEDULED", "DISQUALIFIED"): _guard_disqualify,
    ("lead", "IN_FOLLOW_UP", "PARKED"): _guard_park,
    ("lead", "ENGAGED", "PARKED"): _guard_park,
    ("lead", "PARKED", "CONTACTED"): _guard_unpark,
    ("lead", "CLOSED_LOST", "CONTACTED"): _guard_closed_lost_reengage,
    ("opportunity", "MEETING_SCHEDULED", "PROPOSAL_SENT"): _guard_proposal_sent,
    ("opportunity", "CONTACTED", "PROPOSAL_SENT"): _guard_proposal_sent,
    ("opportunity", "PROPOSAL_SENT", "CLOSED_LOST"): _guard_opp_closed_lost,
    ("opportunity", "NEGOTIATION", "CLOSED_LOST"): _guard_opp_closed_lost,
    ("opportunity", "CLOSED_LOST", "CONTACTED"): _guard_closed_lost_reengage,
}


def _graph_for(kind: str) -> Dict[str, Set[str]]:
    if kind == "lead":
        return LEAD_TRANSITIONS
    if kind == "opportunity":
        return OPPORTUNITY_TRANSITIONS
    raise TransitionError(f"Unknown entity kind '{kind}'.")


def can_transition(kind: str, from_state: str, to_state: str) -> bool:
    """Pure graph check (ignores guards). Useful for UI hints and tests."""
    return to_state in _graph_for(kind).get(from_state, set())


def _apply_effects(kind: str, entity, to_state: str, ctx: dict) -> None:
    """Mutate the entity for state-driven side effects (probability, parked_until,
    reasons). Does not commit — the caller's session handles that.
    """
    if kind == "lead":
        if to_state == "PARKED":
            entity.parked_until = _today(ctx) + timedelta(days=PARK_DAYS)
        if to_state == "DISQUALIFIED":
            entity.disqualify_reason = ctx.get("reason")
        if to_state == "CONTACTED":
            # leaving PARKED clears the timer
            entity.parked_until = None
    elif kind == "opportunity":
        # Probability auto-set by state.
        if to_state in PROBABILITY_BY_STATE:
            entity.probability = PROBABILITY_BY_STATE[to_state]
        if to_state == "CLOSED_LOST":
            entity.loss_reason = ctx.get("loss_reason")
        if to_state == "PROPOSAL_SENT" and ctx.get("requirement_summary"):
            entity.requirement_summary = ctx["requirement_summary"]


def transition(
    db: Session,
    *,
    kind: str,
    entity,
    to_state: str,
    user_id: Optional[str],
    reason: Optional[str] = None,
    ctx: Optional[dict] = None,
    commit: bool = True,
) -> StateTransition:
    """Validate and apply a state transition, writing the immutable log row.

    Raises TransitionError (router -> 422) on an illegal edge or failed guard.
    `ctx` carries request data the guards/effects need: reason, loss_reason,
    requirement_summary, closed_lost_at, today (test injection).
    """
    ctx = dict(ctx or {})
    if reason is not None:
        ctx.setdefault("reason", reason)

    from_state = entity.state
    graph = _graph_for(kind)

    if from_state not in graph:
        raise TransitionError(f"Unknown {kind} state '{from_state}'.")

    if to_state == from_state:
        raise TransitionError(f"{kind.capitalize()} is already in state '{to_state}'.")

    if to_state not in graph[from_state]:
        allowed = sorted(graph[from_state])
        allowed_msg = ", ".join(allowed) if allowed else "none (terminal state)"
        raise TransitionError(
            f"Illegal transition {from_state} → {to_state}. "
            f"Allowed from {from_state}: {allowed_msg}."
        )

    guard = GUARDS.get((kind, from_state, to_state))
    if guard is not None:
        guard(entity, to_state, ctx)

    # All checks passed — apply effects + new state, log immutably.
    _apply_effects(kind, entity, to_state, ctx)
    entity.state = to_state

    log_row = StateTransition(
        entity_type=kind,
        entity_id=entity.id,
        from_state=from_state,
        to_state=to_state,
        user_id=user_id,
        reason=ctx.get("reason") or ctx.get("loss_reason"),
    )
    db.add(log_row)

    if commit:
        db.commit()
        db.refresh(entity)
        db.refresh(log_row)

    # Also write a human-facing activity log entry (best-effort, separate concern).
    try:
        activity_svc.log(
            db,
            entity_type=kind,
            entity_id=entity.id,
            action="state_changed",
            actor_id=user_id,
            payload={"from": from_state, "to": to_state,
                     "reason": ctx.get("reason") or ctx.get("loss_reason")},
        )
    except Exception:
        # Activity logging must never break the transition; state_transitions
        # is the authoritative record.
        pass

    return log_row
