"""Geofenced presence — pure rules, no DB (brief §11: "T-1 to T-8 are pure
functions and should be unit tests"). Run: pytest tests/test_presence_rules.py
"""
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.presence import (  # noqa: E402
    Crossing, FenceInfo, analyse, discard_reason, effective_decided_by, validate_fence,
    DECIDED_BY_PRECEDENCE,
)

IST = ZoneInfo("Asia/Kolkata")
FENCE = "f1"
FENCES = {FENCE: FenceInfo(timezone="Asia/Kolkata", radius_m=150, name="Indore HQ")}
D = date(2026, 9, 11)
_n = 0


def ev(kind, hhmm, *, day=D, acc=40, mock=False, fence=FENCE):
    global _n
    _n += 1
    h, m = map(int, hhmm.split(":"))
    at = datetime(day.year, day.month, day.day, h, m, tzinfo=IST)
    radius = FENCES[fence].radius_m if fence in FENCES else 150
    return Crossing(id=f"e{_n}", geofence_id=fence, event_type=kind, occurred_at=at,
                    accuracy_m=acc, is_mock=mock, discarded_reason=discard_reason(acc, radius))


def one_day(events, fences=FENCES, updates=None):
    days, notes = analyse(events, fences, updates)
    return days, notes


# T-1 (GF-11/12): 150 m fence, the phone reports a crossing with ±30 m
# accuracy (the "80 m from centre" inside-decision is made on the device;
# the event carries no coordinates — GF-15). Kept and counted.
def test_t1_accurate_event_is_counted():
    e_in, e_out = ev("enter", "09:00", acc=30), ev("exit", "17:00", acc=30)
    days, notes = one_day([e_in, e_out])
    assert e_in.discarded_reason is None
    assert notes[e_in.id]["counted"] is True
    assert days[D].minutes_inside == 480


# T-2 (GF-12): same fence, ±300 m. Stored with discarded_reason, excluded.
def test_t2_poor_accuracy_is_discarded_not_deleted():
    bad = ev("enter", "09:00", acc=300)
    good_in, good_out = ev("enter", "10:00"), ev("exit", "12:00")
    assert bad.discarded_reason and "300" in bad.discarded_reason
    days, notes = one_day([bad, good_in, good_out])
    assert notes[bad.id]["counted"] is False
    assert days[D].minutes_inside == 120      # 09:00 did not extend the day
    assert days[D].crossings == 2             # the discarded fix is not a crossing
    assert days[D].first_enter_at.astimezone(IST).strftime("%H:%M") == "10:00"
    assert any(r["code"] == "discarded" for r in days[D].reasons)


def test_t2_discard_reason_threshold():
    assert discard_reason(150, 150) is None
    assert discard_reason(151, 150) is not None
    assert discard_reason(None, 150) is None


# T-3 (GF-11): enter 09:00, exit 09:03 → interval ignored, 0 minutes.
def test_t3_walk_past_ignored():
    a, b = ev("enter", "09:00"), ev("exit", "09:03")
    days, notes = one_day([a, b])
    assert days[D].minutes_inside == 0
    assert notes[a.id]["counted"] is False and "under 5 min" in notes[a.id]["note"]
    assert days[D].confidence != "high"


# T-4 (GF-11/13): the brief's worked example — 489 min, 4 crossings, high.
def test_t4_worked_example():
    evs = [ev("enter", "09:14", acc=42), ev("exit", "13:02", acc=38),
           ev("enter", "13:41", acc=51), ev("exit", "18:02", acc=45)]
    days, _ = one_day(evs)
    r = days[D]
    assert r.minutes_inside == 489
    assert r.crossings == 4
    assert r.confidence == "high"
    assert r.first_enter_at.astimezone(IST).strftime("%H:%M") == "09:14"
    assert r.last_exit_at.astimezone(IST).strftime("%H:%M") == "18:02"


# T-5 (GF-13): enter with no exit all day → partial, last_exit_at null.
def test_t5_enter_without_exit_is_partial():
    days, _ = one_day([ev("enter", "09:10")])
    r = days[D]
    assert r.confidence == "partial"
    assert r.last_exit_at is None
    assert any(x["text"] == "Arrival recorded, departure missing" for x in r.reasons)


# T-6 (GF-13): 9 crossings in one day → unreliable.
def test_t6_too_many_crossings_unreliable():
    times = ["09:00", "10:00", "10:30", "11:30", "12:00", "13:00", "13:30", "15:00", "15:30"]
    evs = [ev("enter" if i % 2 == 0 else "exit", t) for i, t in enumerate(times)]
    days, _ = one_day(evs)
    assert days[D].crossings == 9
    assert days[D].confidence == "unreliable"
    assert any(r["code"] == "too_many_crossings" for r in days[D].reasons)


# T-7 (GF-13): any is_mock=true → unreliable (and the reason names it).
def test_t7_mock_location_unreliable():
    days, _ = one_day([ev("enter", "09:00", mock=True), ev("exit", "18:00")])
    assert days[D].confidence == "unreliable"
    assert any(r["code"] == "mock_location" for r in days[D].reasons)


# T-8 (GF-11): fence tz Asia/Kolkata, enter 23:50, exit 00:40 IST → split
# across two presence days by FENCE-LOCAL date (not server/UTC date).
def test_t8_midnight_split_by_fence_local_date():
    nxt = date(2026, 9, 12)
    days, _ = one_day([ev("enter", "23:50"), ev("exit", "00:40", day=nxt)])
    assert set(days) == {D, nxt}
    assert days[D].minutes_inside == 10
    assert days[nxt].minutes_inside == 40
    assert days[D].crossings == 1 and days[nxt].crossings == 1


def test_t8_uses_fence_timezone_not_utc():
    # 18:20 UTC on the 11th is 23:50 IST on the 11th; 19:10 UTC is 00:40 IST on the 12th.
    from datetime import timezone as tzmod
    a = Crossing("a", FENCE, "enter", datetime(2026, 9, 11, 18, 20, tzinfo=tzmod.utc), 40)
    b = Crossing("b", FENCE, "exit", datetime(2026, 9, 11, 19, 10, tzinfo=tzmod.utc), 40)
    days, _ = analyse([a, b], FENCES)
    assert days[D].minutes_inside == 10
    assert days[date(2026, 9, 12)].minutes_inside == 40


# GF-13: under 30 minutes on a day with a written update → unreliable.
def test_short_day_with_written_update_unreliable():
    days, _ = one_day([ev("enter", "09:00"), ev("exit", "09:20")], updates={D})
    assert days[D].confidence == "unreliable"
    assert any(r["code"] == "short_with_update" for r in days[D].reasons)


# GF-13 partial: a departure without an arrival (gap mid-day).
def test_orphan_exit_is_partial():
    days, _ = one_day([ev("exit", "09:00"), ev("enter", "10:00"), ev("exit", "18:00")])
    assert days[D].confidence == "partial"
    assert any(r["code"] == "arrival_missing" for r in days[D].reasons)


def test_double_enter_is_partial_and_conservative():
    days, notes = one_day([ev("enter", "09:00"), ev("enter", "13:00"), ev("exit", "18:00")])
    r = days[D]
    assert r.confidence == "partial"
    assert r.minutes_inside == 300                       # only the paired 13:00–18:00 stay
    assert r.last_exit_at is not None                    # a departure WAS seen
    assert any(x["code"] == "missed_exit" for x in r.reasons)


# §8 / T-25: two overlapping fences → the day goes to the fence with most time.
def test_t25_overlapping_fences_most_time_wins():
    fences = {**FENCES, "f2": FenceInfo(timezone="Asia/Kolkata", radius_m=200, name="Client")}
    evs = [ev("enter", "09:00"), ev("exit", "10:00"),
           ev("enter", "10:05", fence="f2"), ev("exit", "17:00", fence="f2")]
    days, _ = analyse(evs, fences)
    assert days[D].geofence_id == "f2"
    assert days[D].other_fences == {"f1": 60}


# GF-07/GF-08 — the admin boundary (T-12 and friends).
def test_t12_radius_under_100_rejected():
    errors, _ = validate_fence(22.7241, 75.8573, 25)
    assert errors and "at least 100" in errors[0]


def test_radius_over_1000_warns_but_allowed():
    errors, warnings = validate_fence(22.7241, 75.8573, 1500)
    assert not errors and warnings


def test_zero_zero_rejected():
    errors, _ = validate_fence(0, 0, 150)
    assert any("0,0" in e for e in errors)


def test_out_of_range_coordinates_rejected():
    assert validate_fence(91, 10, 150)[0]
    assert validate_fence(10, 181, 150)[0]
    assert validate_fence(22.7241, 75.8573, 150) == ([], [])


# GF-05: presence is the fifth source and ranks last.
def test_gf05_presence_never_outranks_existing_sources():
    assert DECIDED_BY_PRECEDENCE[-1] == "presence"
    for src in ("override", "leave", "calendar", "derived"):
        assert effective_decided_by(src, True) == src
    assert effective_decided_by(None, True) == "presence"
    assert effective_decided_by(None, False) is None


# T-5 again, on a day WITH a written update: still partial — an open stay has
# no known duration, so the "<30 min with an update" rule must not fire.
def test_t5_enter_without_exit_with_update_is_partial():
    days, _ = one_day([ev("enter", "09:10")], updates={D})
    assert days[D].confidence == "partial"
    assert days[D].last_exit_at is None


def test_enter_then_next_day_enter_is_departure_missing():
    nxt = date(2026, 9, 12)
    days, _ = one_day([ev("enter", "09:10"), ev("enter", "09:00", day=nxt), ev("exit", "17:00", day=nxt)])
    assert days[D].confidence == "partial" and days[D].last_exit_at is None
    assert any(r["code"] == "departure_missing" for r in days[D].reasons)
    assert days[nxt].minutes_inside == 480 and days[nxt].confidence == "high"


def test_pair_never_spans_more_than_16h():
    nxt = date(2026, 9, 12)
    days, _ = one_day([ev("enter", "09:00"), ev("exit", "18:00", day=nxt)])
    assert days[D].minutes_inside == 0 and days[D].confidence == "partial"
    assert days[nxt].minutes_inside == 0
    assert any(r["code"] == "arrival_missing" for r in days[nxt].reasons)
