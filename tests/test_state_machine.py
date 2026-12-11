"""State-machine transition matrix + lead-scoring unit tests.

Pure logic — no DB. Run with: pytest tests/test_state_machine.py
(Full DB-backed transition/effect tests come in Phase 6.)
"""
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.state_machine import (  # noqa: E402
    LEAD_TRANSITIONS, OPPORTUNITY_TRANSITIONS, can_transition,
    transition, TransitionError, PARK_DAYS, CLOSED_LOST_REENGAGE_DAYS,
)
from app.services.lead_scoring import compute_lead_score  # noqa: E402


# --- lightweight stand-ins so we don't need a DB session ----------------------

class FakeLead:
    def __init__(self, **kw):
        self.id = "lead-1"
        self.state = "NEW"
        self.qual_need = None
        self.qual_authority = None
        self.qual_uses_contract_staffing = None
        self.parked_until = None
        self.disqualify_reason = None
        self.__dict__.update(kw)


class FakeOpp:
    def __init__(self, **kw):
        self.id = "opp-1"
        self.state = "MEETING_SCHEDULED"
        self.probability = 30
        self.requirement_summary = None
        self.loss_reason = None
        self.__dict__.update(kw)


class FakeSession:
    """Records added rows; no-op commit/refresh."""
    def __init__(self):
        self.added = []
    def add(self, obj):
        self.added.append(obj)
    def commit(self):
        pass
    def refresh(self, obj):
        pass


def do(db, kind, entity, to, **ctx):
    return transition(db, kind=kind, entity=entity, to_state=to,
                      user_id="u1", commit=False, ctx=ctx)


# --- pure graph: every legal edge accepted, sampled illegal edges rejected ----

def test_can_transition_matches_graph():
    for frm, tos in LEAD_TRANSITIONS.items():
        for to in tos:
            assert can_transition("lead", frm, to)
    for frm, tos in OPPORTUNITY_TRANSITIONS.items():
        for to in tos:
            assert can_transition("opportunity", frm, to)


@pytest.mark.parametrize("frm,to", [
    ("NEW", "CONTACTED"),        # must qualify first
    ("NEW", "ENGAGED"),
    ("QUALIFIED", "ENGAGED"),    # must go via CONTACTED
    ("CLOSED_WON", "CONTACTED"), # terminal
    ("DISQUALIFIED", "NEW"),     # terminal
])
def test_illegal_lead_edges_rejected(frm, to):
    assert not can_transition("lead", frm, to)
    with pytest.raises(TransitionError):
        do(FakeSession(), "lead", FakeLead(state=frm), to)


# --- guards ------------------------------------------------------------------

def test_qualify_requires_all_three_booleans():
    db = FakeSession()
    lead = FakeLead(state="NEW", qual_need=True, qual_authority=True)  # missing third
    with pytest.raises(TransitionError):
        do(db, "lead", lead, "QUALIFIED")
    lead.qual_uses_contract_staffing = False  # answered (False is a valid answer)
    do(db, "lead", lead, "QUALIFIED")
    assert lead.state == "QUALIFIED"


def test_disqualify_requires_reason():
    db = FakeSession()
    with pytest.raises(TransitionError):
        do(db, "lead", FakeLead(state="NEW"), "DISQUALIFIED")
    lead = FakeLead(state="NEW")
    do(db, "lead", lead, "DISQUALIFIED", reason="no budget")
    assert lead.state == "DISQUALIFIED"
    assert lead.disqualify_reason == "no budget"


def test_park_sets_parked_until_today_plus_30():
    db = FakeSession()
    lead = FakeLead(state="IN_FOLLOW_UP")
    today = date(2026, 6, 15)
    do(db, "lead", lead, "PARKED", today=today)
    assert lead.parked_until == today + timedelta(days=PARK_DAYS)


def test_unpark_blocked_until_parked_until_reached():
    db = FakeSession()
    pu = date(2026, 7, 1)
    lead = FakeLead(state="PARKED", parked_until=pu)
    with pytest.raises(TransitionError):
        do(db, "lead", lead, "CONTACTED", today=date(2026, 6, 30))
    do(db, "lead", lead, "CONTACTED", today=pu)
    assert lead.state == "CONTACTED"
    assert lead.parked_until is None


def test_closed_lost_reengage_only_after_60_days():
    db = FakeSession()
    lost = date(2026, 1, 1)
    opp = FakeOpp(state="CLOSED_LOST")
    with pytest.raises(TransitionError):
        do(db, "opportunity", opp, "CONTACTED",
           closed_lost_at=lost, today=lost + timedelta(days=CLOSED_LOST_REENGAGE_DAYS - 1))
    do(db, "opportunity", opp, "CONTACTED",
       closed_lost_at=lost, today=lost + timedelta(days=CLOSED_LOST_REENGAGE_DAYS))
    assert opp.state == "CONTACTED"


def test_proposal_sent_requires_requirement_summary():
    db = FakeSession()
    opp = FakeOpp(state="MEETING_SCHEDULED")
    with pytest.raises(TransitionError):
        do(db, "opportunity", opp, "PROPOSAL_SENT")
    do(db, "opportunity", opp, "PROPOSAL_SENT", requirement_summary="4 data engineers, 6mo")
    assert opp.state == "PROPOSAL_SENT"


def test_closed_lost_requires_loss_reason_and_sets_probability():
    db = FakeSession()
    opp = FakeOpp(state="NEGOTIATION", requirement_summary="x")
    with pytest.raises(TransitionError):
        do(db, "opportunity", opp, "CLOSED_LOST")
    do(db, "opportunity", opp, "CLOSED_LOST", loss_reason="price")
    assert opp.state == "CLOSED_LOST"
    assert opp.loss_reason == "price"
    assert opp.probability == 0


def test_probability_auto_set_by_state():
    db = FakeSession()
    opp = FakeOpp(state="MEETING_SCHEDULED", requirement_summary="x")
    do(db, "opportunity", opp, "PROPOSAL_SENT")
    assert opp.probability == 50
    do(db, "opportunity", opp, "NEGOTIATION")
    assert opp.probability == 70
    do(db, "opportunity", opp, "CLOSED_WON")
    assert opp.probability == 100


def test_transition_writes_immutable_log_row():
    db = FakeSession()
    lead = FakeLead(state="NEW", qual_need=True, qual_authority=True,
                    qual_uses_contract_staffing=True)
    do(db, "lead", lead, "QUALIFIED")
    logs = [o for o in db.added if getattr(o, "to_state", None) == "QUALIFIED"]
    assert len(logs) == 1
    assert logs[0].from_state == "NEW" and logs[0].entity_type == "lead"


# --- lead scoring ------------------------------------------------------------

@pytest.mark.parametrize("designation,segment,signal,expected", [
    ("VP Engineering", "MNC", "hiring 4 data engineers", 30 + 30 + 20),  # 80
    ("CTO", "GCC", None, 30 + 30),                                       # 60
    ("Head of Data", "Enterprise", "post", 20 + 20 + 20),               # 60
    ("Sr Manager", "MidMarket", None, 20 + 10),                          # 30
    ("Manager", "MidMarket", "", 10 + 10),                               # 20 (empty signal = absent)
    ("Engineer", None, None, 0),                                         # 0
])
def test_lead_score(designation, segment, signal, expected):
    assert compute_lead_score(
        designation=designation, segment=segment, demand_signal=signal
    ) == expected
