"""Drawn polygon geofences (POC): validation, point-in-polygon, enclosing
circle, admin API create/edit/reload, the location check, and crossings
recorded against a polygon fence. DB-backed tests reuse test_presence_api's
fixtures (skip without Postgres)."""
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.presence import (  # noqa: E402
    distance_to_polygon_edge_m, haversine_m, point_in_polygon, polygon_enclosing_circle, validate_polygon,
)
from test_presence_api import (  # noqa: E402,F401  (fixtures + builders)
    Session, db, client, make_user, make_fence, auth, count_events,
)

# An L-shaped campus near Indore (lng, lat) — concave on purpose.
L_SHAPE = [
    [75.8560, 22.7230], [75.8580, 22.7230], [75.8580, 22.7250],
    [75.8570, 22.7250], [75.8570, 22.7240], [75.8560, 22.7240],
]
TRIANGLE = [[75.8560, 22.7230], [75.8580, 22.7230], [75.8570, 22.7248]]


# ── pure geometry ─────────────────────────────────────────────────────────────

def test_point_in_irregular_polygon():
    assert point_in_polygon(22.7235, 75.8565, L_SHAPE)        # bottom-left arm
    assert point_in_polygon(22.7245, 75.8575, L_SHAPE)        # top-right arm
    assert not point_in_polygon(22.7245, 75.8565, L_SHAPE)    # the notch — inside the bbox, outside the shape
    assert not point_in_polygon(22.7300, 75.8570, L_SHAPE)    # clearly outside


def test_three_point_polygon():
    errors, _, cleaned = validate_polygon(TRIANGLE)
    assert errors == [] and len(cleaned) == 3
    assert point_in_polygon(22.7236, 75.8570, TRIANGLE)
    assert not point_in_polygon(22.7247, 75.8562, TRIANGLE)


def test_near_boundary_distance():
    # ~5 m inside the south edge (lat 22.7230): inside, and close to the edge.
    lat = 22.7230 + 5 / 111_195
    assert point_in_polygon(lat, 75.8570, L_SHAPE)
    assert 4 < distance_to_polygon_edge_m(lat, 75.8570, L_SHAPE) < 6
    lat_out = 22.7230 - 5 / 111_195
    assert not point_in_polygon(lat_out, 75.8570, L_SHAPE)


def test_invalid_polygons_rejected():
    assert validate_polygon([[75.856, 22.723], [75.858, 22.723]])[0]                       # 2 points
    assert validate_polygon([[75.856, 22.723], [75.857, 22.723], [75.858, 22.723]])[0]     # collinear
    bowtie = [[75.856, 22.723], [75.858, 22.725], [75.858, 22.723], [75.856, 22.725]]
    assert "crosses itself" in validate_polygon(bowtie)[0][0]
    assert validate_polygon([[0, 0], [1, 1], [1, 0]])[0]                                    # 0,0
    assert validate_polygon([[75.8, 95], [75.9, 22.7], [75.7, 22.7]])[0]                    # out of range
    assert validate_polygon("nope")[0]


def test_closing_point_and_duplicates_are_cleaned():
    closed = TRIANGLE + [TRIANGLE[0]]
    errors, _, cleaned = validate_polygon([TRIANGLE[0], *closed])
    assert errors == [] and cleaned == TRIANGLE


def test_small_polygon_warns_not_rejects():
    tiny = [[75.85700, 22.72400], [75.85720, 22.72400], [75.85720, 22.72415], [75.85700, 22.72415]]
    errors, warnings, _ = validate_polygon(tiny)
    assert errors == [] and warnings and "GPS" in warnings[0]


def test_enclosing_circle_contains_every_vertex():
    lat, lng, r = polygon_enclosing_circle(L_SHAPE)
    assert r >= 100
    assert all(haversine_m(lat, lng, p[1], p[0]) <= r for p in L_SHAPE)


# ── API ───────────────────────────────────────────────────────────────────────

BASE = {"name": "Drawn Campus", "kind": "office", "timezone": "Asia/Kolkata", "geometry_type": "polygon"}


def test_create_polygon_fence_and_reload(client, db):
    admin = make_user(db, "PolyAdmin", profile="Administrator")
    r = client.post("/api/geofences", json={**BASE, "polygon": L_SHAPE}, headers=auth(admin))
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["geometry_type"] == "polygon" and f["polygon"] == L_SHAPE
    assert f["radius_m"] >= 100 and f["latitude"] and f["longitude"]        # enclosing circle filled
    listed = {x["id"]: x for x in client.get("/api/geofences", headers=auth(admin)).json()}
    assert listed[f["id"]]["polygon"] == L_SHAPE                            # survives a reload


def test_create_polygon_invalid_is_400(client, db):
    admin = make_user(db, "PolyAdmin2", profile="Administrator")
    r = client.post("/api/geofences", json={**BASE, "polygon": [[75.856, 22.723], [75.858, 22.725]]}, headers=auth(admin))
    assert r.status_code == 400 and "at least 3" in r.json()["detail"]
    bowtie = [[75.856, 22.723], [75.858, 22.725], [75.858, 22.723], [75.856, 22.725]]
    r = client.post("/api/geofences", json={**BASE, "polygon": bowtie}, headers=auth(admin))
    assert r.status_code == 400 and "crosses itself" in r.json()["detail"]


def test_edit_polygon_and_convert_circle(client, db):
    admin = make_user(db, "PolyAdmin3", profile="Administrator")
    circle = make_fence(db, "Old circle")
    r = client.patch(f"/api/geofences/{circle.id}", json={"geometry_type": "polygon", "polygon": TRIANGLE},
                     headers=auth(admin))
    assert r.status_code == 200 and r.json()["geometry_type"] == "polygon" and r.json()["polygon"] == TRIANGLE
    r = client.patch(f"/api/geofences/{circle.id}", json={"polygon": L_SHAPE}, headers=auth(admin))
    assert r.json()["polygon"] == L_SHAPE
    r = client.patch(f"/api/geofences/{circle.id}", json={"name": "Renamed only"}, headers=auth(admin))
    assert r.json()["polygon"] == L_SHAPE and r.json()["name"] == "Renamed only"


def test_existing_circle_fence_unchanged(client, db):
    admin = make_user(db, "PolyAdmin4", profile="Administrator")
    circle = make_fence(db, "Legacy circle")
    got = {x["id"]: x for x in client.get("/api/geofences", headers=auth(admin)).json()}[circle.id]
    assert got["geometry_type"] == "circle" and got["polygon"] is None and got["radius_m"] == 150


def _polygon_fence_for(client, db, user):
    admin = make_user(db, f"A{uuid.uuid4().hex[:4]}", profile="Administrator")
    f = client.post("/api/geofences", json={**BASE, "polygon": L_SHAPE}, headers=auth(admin)).json()
    client.put(f"/api/geofences/{f['id']}/assignees", json={"user_ids": [user.id]}, headers=auth(admin))
    return f


def test_check_location_inside_outside_and_notch(client, db):
    u = make_user(db, "PolyEmp")
    f = _polygon_fence_for(client, db, u)
    def check(lat, lng):
        r = client.post("/api/geofences/check-location", json={"latitude": lat, "longitude": lng, "geofence_id": f["id"]},
                        headers=auth(u))
        assert r.status_code == 200, r.text
        return r.json()["results"][0]
    assert check(22.7235, 75.8565)["inside"] is True
    assert check(22.7245, 75.8565)["inside"] is False     # concave notch: a radius check would say inside
    assert check(22.7300, 75.8570)["inside"] is False
    r = client.post("/api/geofences/check-location", json={"latitude": 0, "longitude": 0}, headers=auth(u))
    assert r.status_code == 400


def test_check_location_user_without_fence(client, db):
    u = make_user(db, "NoFence")
    r = client.post("/api/geofences/check-location", json={"latitude": 22.72, "longitude": 75.85}, headers=auth(u))
    assert r.status_code == 200 and r.json() == {**r.json(), "results": [], "inside_any": False}
    r = client.post("/api/geofences/check-location",
                    json={"latitude": 22.72, "longitude": 75.85, "geofence_id": str(uuid.uuid4())}, headers=auth(u))
    assert r.status_code == 404


def test_crossings_on_polygon_fence_roll_up(client, db):
    u = make_user(db, "PolyWalker")
    f = _polygon_fence_for(client, db, u)
    mine = client.get("/api/geofences/mine", headers=auth(u)).json()
    assert mine[0]["geometry_type"] == "polygon" and mine[0]["polygon"] == L_SHAPE
    t0 = datetime.now(timezone.utc) - timedelta(hours=9)
    evs = [{"id": str(uuid.uuid4()), "geofence_id": f["id"], "event_type": k, "occurred_at": t.isoformat(),
            "accuracy_m": 20, "source": "auto", "is_mock": False}
           for k, t in (("enter", t0), ("exit", t0 + timedelta(hours=8)))]
    r = client.post("/api/presence/events", json={"events": evs}, headers=auth(u))
    assert r.status_code == 200 and len(r.json()["accepted"]) == 2
    cells = client.get(f"/api/presence/me?month={t0:%Y-%m}", headers=auth(u)).json()["cells"]
    assert any(c["minutes_inside"] == 480 and c["confidence"] == "high" for c in cells.values())


def test_mine_follows_reassignment_to_drawn_fence(client, db):
    """The 'Vansh Test' flow: an employee on a circle office is assigned a newly
    drawn fence → /geofences/mine returns exactly the drawn fence (with its
    polygon); an admin with no assignment gets an empty list."""
    admin = make_user(db, "MineAdmin", profile="Administrator")
    emp = make_user(db, "Employee Two")
    circle = make_fence(db, "Circle office")
    emp.office_geofence_id = circle.id
    db.commit()
    assert [f["name"] for f in client.get("/api/geofences/mine", headers=auth(emp)).json()] == ["Circle office"]
    drawn = client.post("/api/geofences", json={**BASE, "name": "Vansh Test", "polygon": TRIANGLE}, headers=auth(admin)).json()
    client.put(f"/api/geofences/{drawn['id']}/assignees", json={"user_ids": [emp.id]}, headers=auth(admin))
    mine = client.get("/api/geofences/mine", headers=auth(emp)).json()
    assert [(f["name"], f["geometry_type"], f["relevance"]) for f in mine] == [("Vansh Test", "polygon", "assigned_office")]
    assert mine[0]["polygon"] == TRIANGLE
    assert client.get("/api/geofences/mine", headers=auth(admin)).json() == []
