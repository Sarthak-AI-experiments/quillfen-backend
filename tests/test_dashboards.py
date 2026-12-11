"""Dashboard metric helpers + automation catalogue + integration stubs (M7/M8).

Pure helpers from app.services; DB-backed KPI aggregation is covered against a
live Postgres in Phase 6.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import dashboards as dash  # noqa: E402
from app.services.automation_catalogue import list_rules  # noqa: E402
from app.services.integrations import (  # noqa: E402
    get_telephony, get_calendar, get_document_storage, integration_status,
)


# --- metric envelope ---------------------------------------------------------

class FakeTarget:
    def __init__(self, low, high, unit="count", period="week"):
        self.target_low = low; self.target_high = high
        self.unit = unit; self.period = period


def test_metric_on_target_at_or_above_low():
    m = dash._metric(25.0, FakeTarget(20, 30))
    assert m["on_target"] is True
    assert m["target_low"] == 20.0 and m["target_high"] == 30.0
    assert m["value"] == 25.0


def test_metric_below_low_is_off_target():
    m = dash._metric(15.0, FakeTarget(20, 30))
    assert m["on_target"] is False


def test_metric_without_target_has_none_on_target():
    m = dash._metric(5.0, None)
    assert m["on_target"] is None
    assert m["unit"] == "count"


def test_rate_denominators():
    assert dash._weeks(7) == pytest.approx(1.0)
    assert dash._weeks(14) == pytest.approx(2.0)
    # business days ~ 5/7 of calendar days
    assert dash._business_days(7) == pytest.approx(5.0)


# --- automation catalogue ----------------------------------------------------

def test_catalogue_covers_aut_01_through_12():
    codes = {r["code"] for r in list_rules()}
    expected = {f"AUT-{i:02d}" for i in range(1, 13)}
    assert expected <= codes


def test_catalogue_rules_have_required_fields():
    for r in list_rules():
        assert {"code", "name", "trigger", "effect", "kind", "status"} <= set(r)
        assert r["kind"] in ("event", "scheduled")


def test_scheduled_rules_name_a_beat():
    for r in list_rules():
        if r["kind"] == "scheduled" and r["status"] == "active":
            assert r.get("beat"), f"{r['code']} scheduled but no beat entry"


# --- integration stubs -------------------------------------------------------

def test_telephony_stub_not_available():
    t = get_telephony()
    assert t.available() is False
    res = t.click_to_dial(from_user_id="u1", to_number="+15551234")
    assert res["status"] == "not_configured" and res["call_id"] is None


def test_document_storage_is_s3():
    assert get_document_storage().name == "s3"


def test_integration_status_shape():
    s = integration_status()
    assert set(s) >= {"telephony", "calendar", "email", "document_storage", "linkedin"}
    # LinkedIn is manual-only by policy.
    assert s["linkedin"]["available"] is False
