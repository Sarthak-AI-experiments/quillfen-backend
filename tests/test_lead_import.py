"""CSV import parsing/preview + column-mapping/validation tests (M1).

`parse_csv` is pure. `preview`'s validation + mapping path is exercised with a
stub session whose duplicate lookup returns nothing (dedup SQL is covered
separately against a live DB in Phase 6).
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import lead_import  # noqa: E402


def test_parse_csv_headers_and_rows():
    text = "Name,Email,Phone\nAda Lovelace,ada@x.com,123\nGrace Hopper,grace@y.com,456\n"
    out = lead_import.parse_csv(text)
    assert out["headers"] == ["Name", "Email", "Phone"]
    assert out["count"] == 2
    assert out["rows"][0]["Name"] == "Ada Lovelace"
    assert out["rows"][1]["Email"] == "grace@y.com"


def test_parse_csv_empty_raises():
    with pytest.raises(ValueError):
        lead_import.parse_csv("")


def test_map_row_applies_mapping_and_ignores_unknown():
    row = {"Name": "Ada", "Email": "ada@x.com", "Junk": "ignore me"}
    mapping = {"Name": "full_name", "Email": "primary_email", "Junk": "not_a_field"}
    mapped = lead_import._map_row(row, mapping)
    assert mapped == {"full_name": "Ada", "primary_email": "ada@x.com"}


class _NoDupeSession:
    """Stub: every duplicate lookup returns empty (no matches)."""
    def query(self, *a, **k):
        return self
    def filter(self, *a, **k):
        return self
    def all(self):
        return []
    def first(self):
        return None


def test_preview_flags_validation_errors_and_ok_rows(monkeypatch):
    # Avoid touching the DB in find_duplicates.
    monkeypatch.setattr(lead_import, "find_duplicates", lambda *a, **k: [])

    rows = [
        {"Name": "Ada Lovelace", "Email": "ada@x.com"},   # ok
        {"Name": "", "Email": "no-name@x.com"},            # error: full_name required
        {"Name": "Bad Email", "Email": "not-an-email"},    # error: bad email
    ]
    mapping = {"Name": "full_name", "Email": "primary_email"}
    report = lead_import.preview(_NoDupeSession(), rows=rows, mapping=mapping)

    assert report["total"] == 3
    assert report["ok"] == 1
    assert report["errors"] == 2
    statuses = [r["status"] for r in report["rows"]]
    assert statuses == ["ok", "error", "error"]
    assert any("primary_email" in e or "email" in e.lower()
               for e in report["rows"][2]["errors"])


def test_preview_flags_duplicates(monkeypatch):
    class _Dupe:
        id = "existing-1"
    monkeypatch.setattr(lead_import, "find_duplicates", lambda *a, **k: [_Dupe()])

    rows = [{"Name": "Ada", "Email": "ada@x.com"}]
    mapping = {"Name": "full_name", "Email": "primary_email"}
    report = lead_import.preview(_NoDupeSession(), rows=rows, mapping=mapping)

    assert report["duplicates"] == 1
    assert report["rows"][0]["status"] == "duplicate"
    assert report["rows"][0]["duplicate_ids"] == ["existing-1"]
