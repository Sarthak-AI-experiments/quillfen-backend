"""Geofenced presence — turning boundary crossings into evidence.

Implementation brief: "Geofenced attendance — implementation brief". Rule ids
(GF-nn) and test ids (T-nn) are quoted from it.

Layout:
  * Pure rules (no DB) — fence validation (GF-08), the accuracy discard
    (GF-12), pairing + dwell (GF-11) and confidence (GF-13). Unit-tested
    against T-1…T-8 in tests/test_presence_rules.py.
  * DB helpers — which fences apply to whom (GF-09), batch ingest (GF-10),
    rollup rebuild, read-time flags (GF-14), retention (GF-17).

Presence is EVIDENCE, never a gate and never a verdict (GF-04/GF-05). Nothing
in this module writes attendance_days; the precedence below exists so readers
merging the two can never let presence outrank a real source.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import or_
from sqlalchemy.orm import Session

# ── thresholds (brief §7 — "defensible guesses, not measurements"; §13 step F
#    exists to replace them with real numbers) ────────────────────────────────
MIN_RADIUS_M = 100            # GF-08 floor
WARN_RADIUS_M = 1000          # GF-08: above this is a neighbourhood, not a workplace
DEFAULT_RADIUS_M = 150
MAX_FENCES_PER_USER = 20      # GF-09: iOS monitors at most 20 regions
MAX_BATCH = 200               # GF-10
MAX_FUTURE = timedelta(minutes=5)   # GF-10 clock-skew tolerance
MAX_AGE = timedelta(days=30)        # GF-10: a phone can be offline for a fortnight
MIN_INTERVAL = timedelta(minutes=5) # GF-11: shorter = walking past / boundary flapping
MAX_CROSSINGS_RELIABLE = 6          # GF-13: more than this → unreliable
MIN_MINUTES_WITH_UPDATE = 30        # GF-13: under this with a written update → unreliable
PLAUSIBLE_MIN_MINUTES = 30          # GF-13 "plausible total duration" lower bound
PLAUSIBLE_MAX_MINUTES = 16 * 60     # …and upper bound — longer means an exit was missed
MAX_PAIR_SPAN = timedelta(hours=16) # an enter never pairs with an exit further away than this
RETENTION_MONTHS = 13               # GF-17
BRACKET_DAYS = 14                   # GF-14: silence is a question only between reported days
RATE_LIMIT_PER_HOUR = 60            # brief §5.2

# GF-05: presence is the fifth attendance source and ranks LAST.
DECIDED_BY_PRECEDENCE = ("override", "leave", "calendar", "derived", "presence")


def effective_decided_by(cell_decided_by: Optional[str], has_presence: bool) -> Optional[str]:
    """Which source decides a day, highest precedence first (GF-05). Any
    existing attendance source outranks presence; presence can only be named
    when there is no other source at all — and even then it is reported, not
    written (the brief's §13 step F ships presence read-only)."""
    if cell_decided_by in DECIDED_BY_PRECEDENCE[:-1]:
        return cell_decided_by
    return "presence" if has_presence else cell_decided_by


# ── pure rules ────────────────────────────────────────────────────────────────

def validate_fence(latitude, longitude, radius_m) -> tuple[list[str], list[str]]:
    """GF-07/GF-08 boundary validation. Returns (errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        lat = float(latitude)
        lng = float(longitude)
    except (TypeError, ValueError):
        return (["Latitude and longitude are required numbers."], warnings)
    if not -90 <= lat <= 90:
        errors.append("Latitude must be between -90 and 90.")
    if not -180 <= lng <= 180:
        errors.append("Longitude must be between -180 and 180.")
    if lat == 0 and lng == 0:
        errors.append("0,0 is never a real office — it always means an empty form field. Place the pin on the site.")
    try:
        r = int(radius_m)
    except (TypeError, ValueError):
        errors.append("Radius is required (metres).")
        return errors, warnings
    if r < MIN_RADIUS_M:
        errors.append(
            f"Radius must be at least {MIN_RADIUS_M} m. Indoor GPS drifts 30–100 m; a smaller fence produces "
            "a stream of false crossings while people sit at their desks (GF-08)."
        )
    elif r > WARN_RADIUS_M:
        warnings.append(
            f"Radius {r} m is over {WARN_RADIUS_M} m — that is a neighbourhood, not a workplace. "
            "Crossings will fire far from the site."
        )
    return errors, warnings


# ── polygon geometry (POC) ────────────────────────────────────────────────────
# Polygons are stored as [[lng, lat], …] — one outer ring, GeoJSON order, not
# closed. Containment is exact even-odd ray casting on the vertices; distances
# use a local equirectangular projection (sub-metre error at campus scale).

EARTH_R_M = 6_371_000.0
MIN_POLYGON_POINTS = 3
MAX_POLYGON_POINTS = 100
SMALL_POLYGON_M2 = 3_000   # ≈ a 30 m radius circle — narrower than indoor GPS drift


def _xy(lat: float, lng: float, lat0: float, lng0: float) -> tuple[float, float]:
    import math
    return (math.radians(lng - lng0) * EARTH_R_M * math.cos(math.radians(lat0)),
            math.radians(lat - lat0) * EARTH_R_M)


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    import math
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R_M * math.asin(math.sqrt(h))


def _segments_cross(a, b, c, d) -> bool:
    """Proper intersection of segments ab and cd (points as (x, y))."""
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-9 else (1 if v > 0 else -1)

    def on_seg(p, q, r):
        return min(p[0], r[0]) - 1e-9 <= q[0] <= max(p[0], r[0]) + 1e-9 and min(p[1], r[1]) - 1e-9 <= q[1] <= max(p[1], r[1]) + 1e-9

    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    if o1 != o2 and o3 != o4:
        return True
    return ((o1 == 0 and on_seg(a, c, b)) or (o2 == 0 and on_seg(a, d, b))
            or (o3 == 0 and on_seg(c, a, d)) or (o4 == 0 and on_seg(c, b, d)))


def validate_polygon(points) -> tuple[list[str], list[str], list[list[float]]]:
    """Returns (errors, warnings, cleaned [[lng, lat], …]). A closing vertex
    equal to the first, and repeated consecutive vertices, are dropped."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(points, list):
        return ["polygon must be a list of [longitude, latitude] points."], warnings, []
    cleaned: list[list[float]] = []
    for i, p in enumerate(points):
        if (not isinstance(p, (list, tuple)) or len(p) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p)):
            return [f"Point {i + 1} must be [longitude, latitude]."], warnings, []
        lng, lat = float(p[0]), float(p[1])
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return [f"Point {i + 1} is out of range (latitude ±90, longitude ±180)."], warnings, []
        if lat == 0 and lng == 0:
            return ["0,0 is never a real site — it means an empty field."], warnings, []
        q = [round(lng, 6), round(lat, 6)]
        if not cleaned or cleaned[-1] != q:
            cleaned.append(q)
    if len(cleaned) > 1 and cleaned[0] == cleaned[-1]:
        cleaned.pop()
    if len(cleaned) < MIN_POLYGON_POINTS:
        return [f"Draw at least {MIN_POLYGON_POINTS} distinct points."], warnings, cleaned
    if len(cleaned) > MAX_POLYGON_POINTS:
        return [f"At most {MAX_POLYGON_POINTS} points."], warnings, cleaned
    lat0 = sum(p[1] for p in cleaned) / len(cleaned)
    lng0 = sum(p[0] for p in cleaned) / len(cleaned)
    xy = [_xy(p[1], p[0], lat0, lng0) for p in cleaned]
    n = len(xy)
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue  # adjacent edges share a vertex
            if _segments_cross(xy[i], xy[(i + 1) % n], xy[j], xy[(j + 1) % n]):
                errors.append("The outline crosses itself — redraw it so edges do not overlap.")
                return errors, warnings, cleaned
    area = abs(sum(xy[i][0] * xy[(i + 1) % n][1] - xy[(i + 1) % n][0] * xy[i][1] for i in range(n))) / 2
    if area < 1:
        return ["The points are in a line — the area is empty."], warnings, cleaned
    if area < SMALL_POLYGON_M2:
        warnings.append(f"Area is only ~{int(area):,} m². Indoor GPS drifts 30–100 m, so a phone at a desk "
                        "may read as outside; consider drawing a little wider than the building.")
    _, _, r = polygon_enclosing_circle(cleaned)
    if r > WARN_RADIUS_M:
        warnings.append(f"The area spans ~{2 * r:,} m — that is a neighbourhood, not a workplace.")
    return errors, warnings, cleaned


def polygon_enclosing_circle(points: list) -> tuple[float, float, int]:
    """(lat, lng, radius_m) of a circle around the polygon: centred on the
    vertex mean, radius to the farthest vertex. Fills the legacy circle columns
    (what OS region monitoring can watch, GF-07). Floor of 100 m (GF-08)."""
    import math
    lat0 = sum(p[1] for p in points) / len(points)
    lng0 = sum(p[0] for p in points) / len(points)
    r = max(haversine_m(lat0, lng0, p[1], p[0]) for p in points)
    return round(lat0, 6), round(lng0, 6), max(MIN_RADIUS_M, int(math.ceil(r)))


def point_in_polygon(lat: float, lng: float, points: list) -> bool:
    """Even-odd ray casting against [[lng, lat], …]."""
    inside = False
    n = len(points)
    j = n - 1
    for i in range(n):
        xi, yi = points[i][0], points[i][1]
        xj, yj = points[j][0], points[j][1]
        if (yi > lat) != (yj > lat):
            x_cross = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lng < x_cross:
                inside = not inside
        j = i
    return inside


def distance_to_polygon_edge_m(lat: float, lng: float, points: list) -> float:
    pts = [_xy(p[1], p[0], lat, lng) for p in points]
    best = float("inf")
    n = len(pts)
    for i in range(n):
        (ax, ay), (bx, by) = pts[i], pts[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, (-ax * dx - ay * dy) / L))
        px, py = ax + t * dx, ay + t * dy
        best = min(best, (px * px + py * py) ** 0.5)
    return best


def locate_in_fence(f, lat: float, lng: float) -> dict:
    """Inside/outside for one fence, circle or polygon, plus the distance to
    its boundary. Evaluated on request only — the location is never stored
    (GF-15: crossings, not trails)."""
    if getattr(f, "geometry_type", "circle") == "polygon" and f.polygon:
        inside = point_in_polygon(lat, lng, f.polygon)
        edge = distance_to_polygon_edge_m(lat, lng, f.polygon)
    else:
        d = haversine_m(float(f.latitude), float(f.longitude), lat, lng)
        inside = d <= f.radius_m
        edge = abs(f.radius_m - d)
    return {"inside": inside, "distance_to_edge_m": round(edge, 1)}


def validate_timezone(tz: str) -> bool:
    try:
        ZoneInfo(tz)
        return True
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return False


def discard_reason(accuracy_m: Optional[int], radius_m: int) -> Optional[str]:
    """GF-12: a fix whose stated accuracy exceeds the fence radius carries no
    information about whether the person was inside. Keep the row, say why."""
    if accuracy_m is not None and accuracy_m > radius_m:
        return f"accuracy ±{accuracy_m} m exceeds fence radius {radius_m} m (GF-12)"
    return None


@dataclass
class Crossing:
    """The rollup's view of one presence event (DB rows are adapted to this)."""
    id: str
    geofence_id: str
    event_type: str            # enter | exit
    occurred_at: datetime      # tz-aware
    accuracy_m: Optional[int] = None
    is_mock: Optional[bool] = None
    discarded_reason: Optional[str] = None


@dataclass
class FenceInfo:
    timezone: str
    radius_m: int
    name: str = ""


@dataclass
class DayResult:
    day: date
    geofence_id: str
    first_enter_at: Optional[datetime]
    last_exit_at: Optional[datetime]
    minutes_inside: int
    crossings: int
    confidence: str
    reasons: list = field(default_factory=list)
    other_fences: dict = field(default_factory=dict)  # geofence_id -> minutes (§8 overlap)


def _local_date(dt: datetime, tz: str) -> date:
    return dt.astimezone(ZoneInfo(tz)).date()


def _split_by_local_day(start: datetime, end: datetime, tz: str) -> list[tuple[date, float]]:
    """Seconds of [start, end) that fall on each fence-local date (T-8)."""
    z = ZoneInfo(tz)
    out = []
    cur = start.astimezone(z)
    stop = end.astimezone(z)
    while cur < stop:
        nxt_midnight = datetime.combine(cur.date() + timedelta(days=1), time.min, tzinfo=z)
        seg_end = min(nxt_midnight, stop)
        out.append((cur.date(), (seg_end - cur).total_seconds()))
        cur = seg_end
    return out


def _reason(code: str, level: str, text: str) -> dict:
    return {"code": code, "level": level, "text": text}


def analyse(
    crossings: Iterable[Crossing],
    fences: dict[str, FenceInfo],
    update_days: Optional[set] = None,
) -> tuple[dict[date, DayResult], dict[str, dict]]:
    """Pair crossings and derive per-day presence (GF-11/12/13).

    Returns (days, annotations): one DayResult per fence-local date, plus a
    per-event annotation {counted, paired_with, interval_minutes, note} that
    the manager day-detail uses to show WHY a day reads the way it does.
    `update_days` = dates on which the person wrote a daily update (GF-13's
    "under 30 minutes on a day with a written update" rule).
    """
    update_days = update_days or set()
    all_events = sorted(crossings, key=lambda c: (c.occurred_at, 0 if c.event_type == "enter" else 1))
    notes: dict[str, dict] = {}
    discarded_by_day: dict[date, int] = {}
    live: dict[str, list[Crossing]] = {}
    for c in all_events:
        f = fences.get(c.geofence_id)
        if f is None:
            continue
        if c.discarded_reason:
            # GF-12 — stored, visible, excluded from the rollup entirely.
            notes[c.id] = {"counted": False, "note": c.discarded_reason}
            d = _local_date(c.occurred_at, f.timezone)
            discarded_by_day[d] = discarded_by_day.get(d, 0) + 1
            continue
        live.setdefault(c.geofence_id, []).append(c)

    # per (day, fence) accumulators
    acc: dict[tuple[date, str], dict] = {}

    def slot(d: date, fid: str) -> dict:
        return acc.setdefault((d, fid), {
            "seconds": 0.0, "crossings": 0, "first_enter": None, "last_exit": None,
            "open": False, "orphan_exit": False, "missed_exit": False, "short": 0,
            "mock": False, "events": [],
        })

    for fid, evs in live.items():
        tz = fences[fid].timezone
        for c in evs:
            s = slot(_local_date(c.occurred_at, tz), fid)
            s["crossings"] += 1
            s["events"].append(c)
            if c.is_mock:
                s["mock"] = True

        # GF-11: pair each enter with the NEXT exit for the same fence.
        open_enter: Optional[Crossing] = None
        for c in evs:
            if c.event_type == "enter":
                if open_enter is not None:
                    # Two arrivals, no departure between: the exit was missed.
                    # The earlier arrival stays unpaired (conservative — we do
                    # not know when they left), a new stay starts here.
                    prev = slot(_local_date(open_enter.occurred_at, tz), fid)
                    if _local_date(open_enter.occurred_at, tz) == _local_date(c.occurred_at, tz):
                        prev["missed_exit"] = True
                        notes[open_enter.id] = {"counted": False, "note": "arrival with no departure before the next arrival"}
                    else:
                        prev["open"] = True
                        notes[open_enter.id] = {"counted": False, "note": "arrival recorded, departure missing"}
                open_enter = c
                s = slot(_local_date(c.occurred_at, tz), fid)
                if s["first_enter"] is None or c.occurred_at < s["first_enter"]:
                    s["first_enter"] = c.occurred_at
                continue
            # exit
            if open_enter is None:
                s = slot(_local_date(c.occurred_at, tz), fid)
                s["orphan_exit"] = True
                if s["last_exit"] is None or c.occurred_at > s["last_exit"]:
                    s["last_exit"] = c.occurred_at
                notes[c.id] = {"counted": False, "note": "departure with no matching arrival"}
                continue
            if c.occurred_at - open_enter.occurred_at > MAX_PAIR_SPAN:
                # Too far apart to be one stay — the phone missed crossings in
                # between. Never invent a 30-hour day: both ends stay unpaired.
                slot(_local_date(open_enter.occurred_at, tz), fid)["open"] = True
                notes[open_enter.id] = {"counted": False, "note": "arrival recorded, departure missing"}
                s = slot(_local_date(c.occurred_at, tz), fid)
                s["orphan_exit"] = True
                if s["last_exit"] is None or c.occurred_at > s["last_exit"]:
                    s["last_exit"] = c.occurred_at
                notes[c.id] = {"counted": False, "note": "departure with no matching arrival"}
                open_enter = None
                continue
            enter, open_enter = open_enter, None
            interval = c.occurred_at - enter.occurred_at
            mins = int(interval.total_seconds() // 60)
            enter_day = _local_date(enter.occurred_at, tz)
            if interval < MIN_INTERVAL:
                slot(enter_day, fid)["short"] += 1
                note = f"{mins} min interval — under 5 min, ignored (GF-11)"
                notes[enter.id] = {"counted": False, "paired_with": c.id, "interval_minutes": mins, "note": note}
                notes[c.id] = {"counted": False, "paired_with": enter.id, "interval_minutes": mins, "note": note}
            else:
                for d, secs in _split_by_local_day(enter.occurred_at, c.occurred_at, tz):
                    s = slot(d, fid)
                    s["seconds"] += secs
                    # A stay that spans midnight belongs to both dates (T-8):
                    # each shows the real arrival and departure times.
                    if s["first_enter"] is None or enter.occurred_at < s["first_enter"]:
                        s["first_enter"] = enter.occurred_at
                split = len(_split_by_local_day(enter.occurred_at, c.occurred_at, tz)) > 1
                note = f"paired · {mins} min inside" + (" · split across fence-local dates" if split else "")
                notes[enter.id] = {"counted": True, "paired_with": c.id, "interval_minutes": mins, "note": note}
                notes[c.id] = {"counted": True, "paired_with": enter.id, "interval_minutes": mins, "note": note}
            for d in {enter_day, _local_date(c.occurred_at, tz)}:
                s = slot(d, fid)
                if s["last_exit"] is None or c.occurred_at > s["last_exit"]:
                    s["last_exit"] = c.occurred_at
        if open_enter is not None:
            s = slot(_local_date(open_enter.occurred_at, tz), fid)
            s["open"] = True
            notes.setdefault(open_enter.id, {"counted": False, "note": "arrival recorded, departure missing"})

    # Choose the fence per day (§8, T-25): most time inside, then most crossings.
    by_day: dict[date, list[tuple[str, dict]]] = {}
    for (d, fid), s in acc.items():
        by_day.setdefault(d, []).append((fid, s))

    days: dict[date, DayResult] = {}
    for d, cands in by_day.items():
        cands.sort(key=lambda x: (-x[1]["seconds"], -x[1]["crossings"], x[0]))
        fid, s = cands[0]
        minutes = int(s["seconds"] // 60)
        any_mock = any(x[1]["mock"] for x in cands)  # GF-13: ANY contributing event
        conf, reasons = _confidence(
            minutes=minutes, crossings=s["crossings"], open_=s["open"], orphan_exit=s["orphan_exit"],
            missed_exit=s["missed_exit"], short=s["short"], mock=any_mock, has_update=d in update_days,
        )
        if discarded_by_day.get(d):
            n = discarded_by_day[d]
            reasons.append(_reason("discarded", "info",
                                   f"{n} crossing{'s' if n != 1 else ''} discarded for poor accuracy — kept, not counted (GF-12)"))
        days[d] = DayResult(
            day=d, geofence_id=fid,
            first_enter_at=s["first_enter"],
            last_exit_at=None if s["open"] else s["last_exit"],
            minutes_inside=minutes, crossings=s["crossings"],
            confidence=conf, reasons=reasons,
            other_fences={f2: int(s2["seconds"] // 60) for f2, s2 in cands[1:]},
        )
    # Days that only have discarded events still exist in day-detail (via the
    # annotations) but produce no presence day — there is nothing to roll up.
    return days, notes


def _confidence(*, minutes: int, crossings: int, open_: bool, orphan_exit: bool, missed_exit: bool,
                short: int, mock: bool, has_update: bool) -> tuple[str, list]:
    """GF-13. Honest rather than reassuring: `high` only when nothing is off."""
    unreliable, partial = [], []
    if crossings > MAX_CROSSINGS_RELIABLE:
        unreliable.append(_reason("too_many_crossings", "unreliable",
                                  f"{crossings} crossings — more than {MAX_CROSSINGS_RELIABLE} suggests the fence is too small "
                                  "or a desk sits near the boundary"))
    if mock:
        unreliable.append(_reason("mock_location", "unreliable",
                                  "A crossing carried the mock-location flag. Not an accusation — decide from other evidence"))
    # Only a CLOSED stay has a known duration — an open one says nothing about
    # how long they stayed, so it reads partial ("departure missing"), not short.
    if has_update and minutes < MIN_MINUTES_WITH_UPDATE and not open_ and not orphan_exit:
        unreliable.append(_reason("short_with_update", "unreliable",
                                  f"Only {minutes} min inside on a day with a written update"))
    if open_:
        partial.append(_reason("departure_missing", "partial", "Arrival recorded, departure missing"))
    if missed_exit:
        partial.append(_reason("missed_exit", "partial",
                               "Two arrivals with no departure between them — a crossing was missed"))
    if orphan_exit:
        partial.append(_reason("arrival_missing", "partial", "Departure recorded without a matching arrival"))
    if not open_ and not orphan_exit and not has_update and minutes < PLAUSIBLE_MIN_MINUTES:
        partial.append(_reason("short_day", "partial",
                               f"Only {minutes} min inside" + (f" ({short} walk-past interval{'s' if short != 1 else ''} under 5 min ignored)" if short else "")))
    if minutes > PLAUSIBLE_MAX_MINUTES:
        partial.append(_reason("implausibly_long", "partial",
                               f"{minutes} min inside — longer than any plausible day; a departure was probably missed"))
    if unreliable:
        return "unreliable", unreliable + partial
    if partial:
        return "partial", partial
    return "high", [_reason("ok", "high", "Paired crossings, accuracy within radius, plausible duration")]


# ── DB helpers ────────────────────────────────────────────────────────────────

class UnauthorizedFences(Exception):
    """A batch names fences that are not the caller's own (→ 403)."""

    def __init__(self, event_ids: list[str]):
        self.event_ids = event_ids
        super().__init__("geofence_id not among the caller's own fences")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _deployment_client_ids(db: Session, user_id: str) -> list[str]:
    """Client companies of the person's ACTIVE deployments, most recent start
    first. Deployments hang off candidates; the candidate row links the user.
    The counterparty is the deployment's company on Acme payroll, else the
    requirement's client (services.deployments)."""
    from app.models.candidate import Candidate
    from app.models.deployment import Deployment
    from app.models.jd import JobDescription

    rows = (
        db.query(Deployment, JobDescription.client_company_id)
        .join(Candidate, Deployment.candidate_id == Candidate.id)
        .outerjoin(JobDescription, Deployment.jd_id == JobDescription.id)
        .filter(
            Candidate.user_id == user_id,
            Deployment.status == "active",
            Deployment.deleted_at.is_(None),
        )
        .all()
    )

    def start(dep):
        return dep.billing_start or dep.onboarding_date or (dep.created_at.date() if dep.created_at else date.min)

    rows.sort(key=lambda r: start(r[0]), reverse=True)
    out: list[str] = []
    for dep, jd_client in rows:
        cid = dep.vendor_company_id if dep.payroll == "in_house" else (jd_client or None)
        if cid and cid not in out:
            out.append(cid)
    return out


def applicable_fences(db: Session, user_id: str, *, active_only: bool = True) -> list:
    """GF-09: the caller's office fence, then client-site fences for their
    active deployments (most recent deployment first). Never the org list.
    Capped at 20 — iOS monitors no more."""
    from app.models.geofence import Geofence
    from app.models.user import User

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return []
    out = []
    seen = set()
    if user.office_geofence_id:
        f = db.query(Geofence).filter(Geofence.id == user.office_geofence_id).first()
        if f and (f.active or not active_only):
            out.append((f, "assigned_office"))
            seen.add(f.id)
    client_ids = _deployment_client_ids(db, user_id)
    if client_ids:
        q = db.query(Geofence).filter(Geofence.kind == "client_site", Geofence.client_id.in_(client_ids))
        if active_only:
            q = q.filter(Geofence.active.is_(True))
        rank = {cid: i for i, cid in enumerate(client_ids)}
        for f in sorted(q.all(), key=lambda g: (rank.get(g.client_id, 99), g.name)):
            if f.id not in seen:
                out.append((f, "active_deployment"))
                seen.add(f.id)
    return out[:MAX_FENCES_PER_USER]


def fence_out(f, relevance: Optional[str] = None) -> dict:
    d = {
        "id": f.id, "name": f.name, "kind": f.kind,
        "latitude": float(f.latitude), "longitude": float(f.longitude),
        "radius_m": f.radius_m, "timezone": f.timezone,
        # circle → the three fields above ARE the fence; polygon → they are its
        # enclosing circle and `polygon` ([[lng, lat], …]) is the fence.
        "geometry_type": getattr(f, "geometry_type", None) or "circle",
        "polygon": f.polygon if getattr(f, "geometry_type", None) == "polygon" else None,
    }
    if relevance:
        d["relevance"] = relevance
    return d


def _parse_ts(v) -> Optional[datetime]:
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt


def ingest_events(db: Session, user_id: str, events: list, now: Optional[datetime] = None) -> dict:
    """GF-10: batched, idempotent, tolerant of old news. Per-event outcomes —
    one bad row never fails the batch (the phone cannot fix a rejected event
    and would retry forever). Raises UnauthorizedFences for fences that are not
    the caller's own; the caller turns that into a 403."""
    from app.models.geofence import PresenceEvent

    now = now or _utcnow()
    accepted, duplicates, rejected, discarded, late = [], [], [], [], []

    # Idempotency first: ids we already hold for this caller are duplicates
    # regardless of anything else — a retried batch is always a no-op, even if
    # a fence was reassigned since it was queued.
    ids = [e.get("id") for e in events if isinstance(e, dict) and isinstance(e.get("id"), str)]
    existing = {
        r.id: r.user_id
        for r in db.query(PresenceEvent.id, PresenceEvent.user_id).filter(PresenceEvent.id.in_(ids)).all()
    } if ids else {}

    allowed = {f.id: f for f, _ in applicable_fences(db, user_id, active_only=False)}
    def _mine_already(e: dict) -> bool:
        eid = e.get("id")
        return isinstance(eid, str) and existing.get(eid) == user_id

    unauthorized = [
        str(e.get("id") or "?")
        for e in events
        if isinstance(e, dict) and not _mine_already(e)
        and isinstance(e.get("geofence_id"), str) and e["geofence_id"] not in allowed
    ]
    if unauthorized:
        raise UnauthorizedFences(unauthorized)

    from app.services.attendance_close import month_state
    closed_cache: dict[str, bool] = {}

    def month_closed(d: date) -> bool:
        m = d.strftime("%Y-%m")
        if m not in closed_cache:
            st = month_state(db, m)
            closed_cache[m] = bool(st and st.status == "closed")
        return closed_cache[m]

    seen_in_batch: set = set()
    new_rows: list = []
    for e in events:
        if not isinstance(e, dict):
            rejected.append({"id": None, "reason": "event must be an object"})
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not eid.strip():
            rejected.append({"id": None, "reason": "id is required (client-generated UUID)"})
            continue
        try:
            uuid.UUID(eid)
        except ValueError:
            rejected.append({"id": eid, "reason": "id must be a UUID"})
            continue
        if eid in existing:
            if existing[eid] == user_id:
                duplicates.append(eid)
            else:
                rejected.append({"id": eid, "reason": "id already used"})
            continue
        if eid in seen_in_batch:
            duplicates.append(eid)
            continue
        fence = allowed.get(e.get("geofence_id")) if isinstance(e.get("geofence_id"), str) else None
        if fence is None:
            rejected.append({"id": eid, "reason": "geofence_id is required"})
            continue
        etype = e.get("event_type")
        if etype not in ("enter", "exit"):
            rejected.append({"id": eid, "reason": "event_type must be enter or exit"})
            continue
        occurred = _parse_ts(e.get("occurred_at"))
        if occurred is None:
            rejected.append({"id": eid, "reason": "occurred_at must be an ISO-8601 timestamp"})
            continue
        if occurred.tzinfo is None:
            rejected.append({"id": eid, "reason": "occurred_at must include a timezone offset"})
            continue
        if occurred > now + MAX_FUTURE:
            rejected.append({"id": eid, "reason": "occurred_at more than 5 min in the future"})
            continue
        if occurred < now - MAX_AGE:
            rejected.append({"id": eid, "reason": "occurred_at older than 30d"})
            continue
        acc = e.get("accuracy_m")
        if acc is not None:
            if isinstance(acc, bool) or not isinstance(acc, (int, float)) or acc < 0:
                rejected.append({"id": eid, "reason": "accuracy_m must be a non-negative number"})
                continue
            acc = int(round(acc))
        source = e.get("source") or "auto"
        if source not in ("auto", "manual"):
            rejected.append({"id": eid, "reason": "source must be auto or manual"})
            continue
        is_mock = e.get("is_mock")
        if is_mock is not None and not isinstance(is_mock, bool):
            rejected.append({"id": eid, "reason": "is_mock must be true, false or null"})
            continue

        reason = discard_reason(acc, fence.radius_m)
        seen_in_batch.add(eid)
        new_rows.append(PresenceEvent(
            id=eid, user_id=user_id, geofence_id=fence.id, event_type=etype,
            occurred_at=occurred, received_at=now, accuracy_m=acc, source=source,
            is_mock=is_mock, discarded_reason=reason,
            device_id=(str(e.get("device_id"))[:128] if e.get("device_id") else None),
            app_version=(str(e.get("app_version"))[:32] if e.get("app_version") else None),
        ))
        accepted.append(eid)
        if reason:
            discarded.append({"id": eid, "reason": reason})
        # GF-06: a closed month keeps the event as evidence; the frozen
        # attendance cell is never touched (nothing here writes it anyway).
        if month_closed(_local_date(occurred, fence.timezone)):
            late.append({"id": eid, "reason": "month already closed — stored as late evidence, attendance unchanged (GF-06)"})

    if new_rows:
        from sqlalchemy.dialects.postgresql import insert
        from sqlalchemy.exc import IntegrityError
        for row in new_rows:
            vals = {c.name: getattr(row, c.name) for c in PresenceEvent.__table__.columns}
            res = db.execute(
                insert(PresenceEvent.__table__).values(**vals).on_conflict_do_nothing(index_elements=["id"])
            )
            if res.rowcount == 0:
                # Lost a race with a concurrent retry of the same batch.
                accepted.remove(row.id)
                duplicates.append(row.id)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise
        affected = set()
        for row in new_rows:
            tz = allowed[row.geofence_id].timezone
            affected.add(_local_date(row.occurred_at, tz))
        rebuild_presence_days(db, user_id, min(affected) - timedelta(days=1), max(affected) + timedelta(days=1))

    out = {"accepted": accepted, "duplicates": duplicates, "rejected": rejected}
    # Informational extras — the brief's three lists above are the contract.
    if discarded:
        out["discarded"] = discarded
    if late:
        out["late"] = late
    return out


def _update_days(db: Session, user_id: str, start: date, end: date) -> set:
    """Days on which the person wrote a daily update — the same signal the
    derived attendance verdict uses."""
    from app.services.attendance import _noted_ids_by_day
    return {d for d, uids in _noted_ids_by_day(db, start, end).items() if user_id in uids}


def _load_crossings(db: Session, user_id: str, start: date, end: date):
    """Events that could touch fence-local dates start..end (±1 day of UTC
    slack for timezones, plus a day either side for midnight-spanning stays)."""
    from app.models.geofence import Geofence, PresenceEvent

    lo = datetime.combine(start - timedelta(days=2), time.min, tzinfo=timezone.utc)
    hi = datetime.combine(end + timedelta(days=3), time.min, tzinfo=timezone.utc)
    rows = (
        db.query(PresenceEvent)
        .filter(PresenceEvent.user_id == user_id, PresenceEvent.occurred_at >= lo, PresenceEvent.occurred_at < hi)
        .all()
    )
    fence_ids = {r.geofence_id for r in rows}
    fences = {
        f.id: FenceInfo(timezone=f.timezone, radius_m=f.radius_m, name=f.name)
        for f in db.query(Geofence).filter(Geofence.id.in_(fence_ids)).all()
    } if fence_ids else {}
    crossings = [
        Crossing(id=r.id, geofence_id=r.geofence_id, event_type=r.event_type, occurred_at=r.occurred_at,
                 accuracy_m=r.accuracy_m, is_mock=r.is_mock, discarded_reason=r.discarded_reason)
        for r in rows
    ]
    return rows, crossings, fences


def rebuild_presence_days(db: Session, user_id: Optional[str] = None,
                          start: Optional[date] = None, end: Optional[date] = None) -> dict:
    """Recompute presence_days from presence_events — the rollup is never the
    source of truth, so this is always safe to run. With no user, every user
    with events in the window; with no dates, the whole retained history."""
    from app.models.geofence import PresenceDay, PresenceEvent
    from sqlalchemy import func as sfunc

    if start is None or end is None:
        q = db.query(sfunc.min(PresenceEvent.occurred_at), sfunc.max(PresenceEvent.occurred_at))
        if user_id:
            q = q.filter(PresenceEvent.user_id == user_id)
        lo, hi = q.one()
        if lo is None:
            return {"users": 0, "days": 0}
        start = start or (lo.date() - timedelta(days=1))
        end = end or (hi.date() + timedelta(days=1))
    if user_id:
        users = [user_id]
    else:
        users = [u[0] for u in db.query(PresenceEvent.user_id).filter(
            PresenceEvent.occurred_at >= datetime.combine(start - timedelta(days=2), time.min, tzinfo=timezone.utc),
            PresenceEvent.occurred_at < datetime.combine(end + timedelta(days=3), time.min, tzinfo=timezone.utc),
        ).distinct().all()]
    written = 0
    now = _utcnow()
    for uid in users:
        _rows, crossings, fences = _load_crossings(db, uid, start, end)
        results, _notes = analyse(crossings, fences, _update_days(db, uid, start, end))
        existing = {
            r.day: r for r in db.query(PresenceDay).filter(
                PresenceDay.user_id == uid, PresenceDay.day >= start, PresenceDay.day <= end).all()
        }
        for d in list(existing):
            if d not in results:
                db.delete(existing.pop(d))
        for d, res in results.items():
            if not (start <= d <= end):
                continue
            row = existing.get(d) or PresenceDay(user_id=uid, day=d)
            row.geofence_id = res.geofence_id
            row.first_enter_at = res.first_enter_at
            row.last_exit_at = res.last_exit_at
            row.minutes_inside = res.minutes_inside
            row.crossings = res.crossings
            row.confidence = res.confidence
            row.confidence_reasons = res.reasons
            row.computed_at = now
            if d not in existing:
                db.add(row)
            written += 1
    db.commit()
    return {"users": len(users), "days": written, "window": [start.isoformat(), end.isoformat()]}


def _hhmm(dt: Optional[datetime], tz: str) -> Optional[str]:
    return dt.astimezone(ZoneInfo(tz)).strftime("%H:%M") if dt else None


def presence_day_out(row, fence) -> dict:
    tz = fence.timezone if fence else "Asia/Kolkata"
    return {
        "geofence_id": row.geofence_id,
        "geofence_name": fence.name if fence else None,
        "geofence_kind": fence.kind if fence else None,
        "timezone": tz,
        "first_enter_at": row.first_enter_at.isoformat() if row.first_enter_at else None,
        "last_exit_at": row.last_exit_at.isoformat() if row.last_exit_at else None,
        "first_enter_local": _hhmm(row.first_enter_at, tz),
        "last_exit_local": _hhmm(row.last_exit_at, tz),
        "minutes_inside": row.minutes_inside,
        "crossings": row.crossings,
        "confidence": row.confidence,
        "confidence_reasons": row.confidence_reasons or [],
        "computed_at": row.computed_at.isoformat() if row.computed_at else None,
    }


def my_month(db: Session, user_id: str, month_start: date) -> dict:
    """GET /presence/me — mirrors /attendance-days/me ({month, days, cells})
    so the two merge client-side by date with no reconciliation logic."""
    from app.models.attendance import AttendanceDay
    from app.models.geofence import Geofence, PresenceDay
    from app.services.attendance import _day_scaffold, _month_end

    end = _month_end(month_start)
    rows = db.query(PresenceDay).filter(
        PresenceDay.user_id == user_id, PresenceDay.day >= month_start, PresenceDay.day <= end).all()
    fences = {f.id: f for f in db.query(Geofence).filter(
        Geofence.id.in_({r.geofence_id for r in rows})).all()} if rows else {}
    att = {
        r.day: r.decided_by for r in db.query(AttendanceDay).filter(
            AttendanceDay.user_id == user_id, AttendanceDay.day >= month_start, AttendanceDay.day <= end).all()
    }
    cells = {}
    for r in rows:
        c = presence_day_out(r, fences.get(r.geofence_id))
        # GF-05: the attendance source for the day is unchanged by presence.
        c["attendance_decided_by"] = effective_decided_by(att.get(r.day), True)
        cells[r.day.isoformat()] = c
    return {"month": month_start.strftime("%Y-%m"), "days": _day_scaffold(db, month_start), "cells": cells}


def visible_user_ids(db: Session, viewer_id: str) -> Optional[set]:
    """Who the viewer may see at the existing `leaves` view scope. None = all."""
    from app.auth.permissions import get_scope
    from app.models.user import User

    scope = get_scope(db, viewer_id, "leaves", "view")
    if scope == "all":
        return None
    if scope == "department":
        me = db.query(User).filter(User.id == viewer_id).first()
        if me is not None and me.department_id:
            return {u[0] for u in db.query(User.id).filter(User.department_id == me.department_id).all()} | {viewer_id}
        scope = "team"
    if scope == "team":
        return {viewer_id} | {u[0] for u in db.query(User.id).filter(
            or_(User.manager_id == viewer_id, User.secondary_manager_id == viewer_id)).all()}
    return {viewer_id}


def _approved_leave(db: Session, user_id: str, start: date, end: date) -> dict:
    from app.services.attendance import _leave_by_user_day
    return {d: v for (uid, d), v in _leave_by_user_day(db, start, end).items() if uid == user_id}


def day_flags(db: Session, user_id: str, days: list[date]) -> dict[date, list[dict]]:
    """GF-14: disagreement is a FLAG, never a verdict. Computed at read time
    from the current attendance sources — nothing is reclassified.

    - written update, no presence — only when the phone was demonstrably
      reporting around that day (crossings within 14 days BEFORE and AFTER
      it). A declined or revoked permission, or a phone that stopped, must
      never read as a flag every day (GF-18, §3.3: absence of evidence is not
      evidence of absence).
    - presence on an approved leave day — leave stays authoritative.
    - a mock-location crossing.
    - late evidence — crossings for a closed month (GF-06).
    """
    from app.models.geofence import PresenceDay, PresenceEvent
    from app.services.attendance_close import month_state

    if not days:
        return {}
    start, end = min(days), max(days)
    pdays = {r.day: r for r in db.query(PresenceDay).filter(
        PresenceDay.user_id == user_id, PresenceDay.day >= start, PresenceDay.day <= end).all()}
    updates = _update_days(db, user_id, start, end)
    leave = _approved_leave(db, user_id, start, end)
    reported_on = sorted({
        r[0].date() for r in db.query(PresenceEvent.occurred_at).filter(
            PresenceEvent.user_id == user_id,
            PresenceEvent.occurred_at >= datetime.combine(start - timedelta(days=BRACKET_DAYS + 1), time.min, tzinfo=timezone.utc),
            PresenceEvent.occurred_at < datetime.combine(end + timedelta(days=BRACKET_DAYS + 2), time.min, tzinfo=timezone.utc),
        ).all()
    })

    def bracketed(d: date) -> bool:
        before = any(d - timedelta(days=BRACKET_DAYS) <= x < d for x in reported_on)
        after = any(d < x <= d + timedelta(days=BRACKET_DAYS) for x in reported_on)
        return before and after
    states: dict[str, object] = {}

    def state_for(d: date):
        m = d.strftime("%Y-%m")
        if m not in states:
            states[m] = month_state(db, m)
        return states[m]

    out: dict[date, list[dict]] = {}
    for d in days:
        flags = []
        p = pdays.get(d)
        if d in updates and p is None and d.weekday() < 5 and bracketed(d):
            flags.append({"code": "update_no_presence", "text":
                          "Written update, but no presence recorded. Many innocent reasons — permission off, dead phone, "
                          "client visit. A question, not an accusation."})
        hit = leave.get(d)
        if p is not None and hit is not None and hit[1].kind != "wfh":
            flags.append({"code": "presence_on_leave", "text":
                          f"Presence recorded on approved {hit[1].name} — leave stays authoritative; worth a glance."})
        if p is not None and any(r.get("code") == "mock_location" for r in (p.confidence_reasons or [])):
            flags.append({"code": "mock_location", "text": "Mock-location flag on a crossing — day is unreliable."})
        st = state_for(d)
        if p is not None and st and st.status == "closed" and st.closed_at:
            n_late = db.query(PresenceEvent).filter(
                PresenceEvent.user_id == user_id,
                PresenceEvent.received_at > st.closed_at,
                PresenceEvent.occurred_at >= datetime.combine(d - timedelta(days=1), time.min, tzinfo=timezone.utc),
                PresenceEvent.occurred_at < datetime.combine(d + timedelta(days=2), time.min, tzinfo=timezone.utc),
            ).count()
            if n_late:
                flags.append({"code": "late_evidence", "text":
                              f"{d.strftime('%B')} was closed before these crossings arrived — stored as late evidence; "
                              "the frozen day is unchanged. Changing it still requires re-open (GF-06)."})
        if flags:
            out[d] = flags
    return out


def day_detail(db: Session, user_id: str, day: date) -> dict:
    """The crossings behind one day, for the manager deciding an override
    (brief §5.4): every crossing with its accuracy, what was discarded and
    why, the mock flag, the pairing, and WHY confidence is what it is."""
    from app.models.attendance import AttendanceDay
    from app.models.geofence import Geofence, PresenceDay
    from app.services.attendance_close import month_state

    rows, crossings, fences = _load_crossings(db, user_id, day, day)
    _res, notes = analyse(crossings, fences, _update_days(db, user_id, day - timedelta(days=1), day + timedelta(days=1)))
    fence_rows = {f.id: f for f in db.query(Geofence).filter(Geofence.id.in_(set(fences))).all()} if fences else {}
    st = month_state(db, day.strftime("%Y-%m"))
    closed_at = st.closed_at if st and st.status == "closed" else None

    events = []
    for r in sorted(rows, key=lambda r: r.occurred_at):
        f = fence_rows.get(r.geofence_id)
        if not f or _local_date(r.occurred_at, f.timezone) != day:
            continue
        n = notes.get(r.id, {})
        events.append({
            "id": r.id,
            "geofence_id": r.geofence_id,
            "geofence_name": f.name,
            "radius_m": f.radius_m,
            "event_type": r.event_type,
            "occurred_at": r.occurred_at.isoformat(),
            "occurred_local": _hhmm(r.occurred_at, f.timezone),
            "received_at": r.received_at.isoformat() if r.received_at else None,
            "delay_minutes": int((r.received_at - r.occurred_at).total_seconds() // 60) if r.received_at else None,
            "accuracy_m": r.accuracy_m,
            "source": r.source,
            "is_mock": r.is_mock,
            "device_id": r.device_id,
            "app_version": r.app_version,
            "discarded_reason": r.discarded_reason,
            "counted": bool(n.get("counted")),
            "paired_with": n.get("paired_with"),
            "interval_minutes": n.get("interval_minutes"),
            "note": n.get("note"),
            "late_evidence": bool(closed_at and r.received_at and r.received_at > closed_at),
        })
    p = db.query(PresenceDay).filter(PresenceDay.user_id == user_id, PresenceDay.day == day).first()
    att = db.query(AttendanceDay).filter(AttendanceDay.user_id == user_id, AttendanceDay.day == day).first()
    pf = fence_rows.get(p.geofence_id) if p else None
    if p and pf is None:
        pf = db.query(Geofence).filter(Geofence.id == p.geofence_id).first()
    return {
        "user_id": user_id,
        "day": day.isoformat(),
        "presence": presence_day_out(p, pf) if p else None,
        "events": events,
        "flags": day_flags(db, user_id, [day]).get(day, []),
        "month_closed": bool(closed_at),
        # GF-05: shown for context; presence never changes it.
        "attendance": {
            "status": att.status, "decided_by": att.decided_by,
            "provisional": att.provisional, "finalized": att.finalized,
        } if att else None,
    }


def team_month(db: Session, month_start: date, user_ids: Optional[set]) -> dict:
    """Confidence + flags per person per day, for markers on the HR grid."""
    from app.models.geofence import PresenceDay
    from app.services.attendance import _month_end

    end = _month_end(month_start)
    q = db.query(PresenceDay).filter(PresenceDay.day >= month_start, PresenceDay.day <= end)
    if user_ids is not None:
        q = q.filter(PresenceDay.user_id.in_(user_ids))
    out: dict = {}
    for r in q.all():
        out.setdefault(r.user_id, {})[r.day.isoformat()] = {
            "confidence": r.confidence, "minutes_inside": r.minutes_inside, "flags": [],
        }
    days = []
    d = month_start
    while d <= end:
        days.append(d)
        d += timedelta(days=1)
    for uid in list(out):
        for d, flags in day_flags(db, uid, days).items():
            out[uid].setdefault(d.isoformat(), {"confidence": None, "minutes_inside": 0, "flags": []})["flags"] = [
                f["code"] for f in flags]
    return {"month": month_start.strftime("%Y-%m"), "people": out}


def purge_expired_events(db: Session, now: Optional[datetime] = None) -> dict:
    """GF-17: presence_events are deleted after 13 months. presence_days stay
    as attendance history — by then they are a status, not a location."""
    from app.models.geofence import PresenceEvent

    now = now or _utcnow()
    y, m = now.year, now.month - RETENTION_MONTHS
    while m <= 0:
        m += 12
        y -= 1
    import calendar
    cutoff = now.replace(year=y, month=m, day=min(now.day, calendar.monthrange(y, m)[1]))
    n = db.query(PresenceEvent).filter(PresenceEvent.occurred_at < cutoff).delete(synchronize_session=False)
    db.commit()
    return {"purged_events": n, "cutoff": cutoff.isoformat()}


def export_user(db: Session, user_id: str) -> dict:
    """§9.2 data-subject request: everything held about one person."""
    from app.models.geofence import PresenceDay, PresenceEvent

    ev = db.query(PresenceEvent).filter(PresenceEvent.user_id == user_id).order_by(PresenceEvent.occurred_at).all()
    days = db.query(PresenceDay).filter(PresenceDay.user_id == user_id).order_by(PresenceDay.day).all()
    return {
        "user_id": user_id,
        "presence_events": [{
            "id": e.id, "geofence_id": e.geofence_id, "event_type": e.event_type,
            "occurred_at": e.occurred_at.isoformat(), "received_at": e.received_at.isoformat() if e.received_at else None,
            "accuracy_m": e.accuracy_m, "source": e.source, "is_mock": e.is_mock,
            "discarded_reason": e.discarded_reason, "device_id": e.device_id, "app_version": e.app_version,
        } for e in ev],
        "presence_days": [{
            "day": d.day.isoformat(), "geofence_id": d.geofence_id,
            "first_enter_at": d.first_enter_at.isoformat() if d.first_enter_at else None,
            "last_exit_at": d.last_exit_at.isoformat() if d.last_exit_at else None,
            "minutes_inside": d.minutes_inside, "crossings": d.crossings, "confidence": d.confidence,
        } for d in days],
    }
