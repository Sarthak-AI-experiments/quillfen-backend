"""Pipeline document-status flow + profile-pack SLA + stall-SLA config (M4/M6).

Pure logic from app.services.pipeline (no FastAPI/router import). DB-backed
board + stall queries are covered against a live Postgres in Phase 6.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.pipeline import (  # noqa: E402
    DOC_FLOW, STALL_SLA_DAYS, PROFILE_SLA_SOON_HOURS, PROFILE_SLA_BREACH_HOURS,
    profile_pack_sla,
)


# --- document status flow ----------------------------------------------------

def test_doc_flow_forward_paths():
    assert "sent" in DOC_FLOW["draft"]
    assert {"viewed", "signed", "declined"} <= DOC_FLOW["sent"]
    assert "signed" in DOC_FLOW["viewed"]


def test_doc_flow_terminal_states_have_no_exits():
    assert DOC_FLOW["signed"] == set()
    assert DOC_FLOW["declined"] == set()


def test_doc_flow_rejects_skipping_draft_to_signed():
    assert "signed" not in DOC_FLOW["draft"]


# --- profile-pack SLA computation --------------------------------------------

NOW = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)


def test_sla_due_soon_between_24_and_48h():
    elapsed, soon, breached = profile_pack_sla(
        discovery_meeting_at=NOW - timedelta(hours=30), feedback_at=None, now=NOW)
    assert (elapsed, soon, breached) == (30.0, True, False)


def test_sla_breached_after_48h():
    elapsed, soon, breached = profile_pack_sla(
        discovery_meeting_at=NOW - timedelta(hours=50), feedback_at=None, now=NOW)
    assert soon is False and breached is True


def test_sla_clear_under_24h():
    elapsed, soon, breached = profile_pack_sla(
        discovery_meeting_at=NOW - timedelta(hours=10), feedback_at=None, now=NOW)
    assert soon is False and breached is False and elapsed == 10.0


def test_sla_cleared_once_feedback_received():
    elapsed, soon, breached = profile_pack_sla(
        discovery_meeting_at=NOW - timedelta(hours=72),
        feedback_at=NOW - timedelta(hours=1), now=NOW)
    assert (elapsed, soon, breached) == (None, False, False)


def test_sla_no_discovery_meeting_is_noop():
    assert profile_pack_sla(discovery_meeting_at=None, feedback_at=None, now=NOW) == (None, False, False)


def test_sla_thresholds_match_spec():
    assert PROFILE_SLA_SOON_HOURS == 24
    assert PROFILE_SLA_BREACH_HOURS == 48


# --- stall SLA config --------------------------------------------------------

def test_stall_sla_days_match_spec():
    assert STALL_SLA_DAYS["PROPOSAL_SENT"] == 5
    assert STALL_SLA_DAYS["NEGOTIATION"] == 7
