"""Konteks Kalender Budaya + data rujukan wilayah + feed domain event."""
import json
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import new_id, require_curator
from ..db import emit, get_db, now_iso
from ..domain import bbox, haversine_km, occurrences, validate_point
from ..schemas import EventIn, EventPatch, event_out

router = APIRouter(prefix="/api", tags=["kalender & wilayah"])


def _parse_date(s: str, name: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HTTPException(422, f"{name} harus berformat YYYY-MM-DD")


def _check_event(conn, ev: dict) -> None:
    if not conn.execute("SELECT 1 FROM region_codes WHERE code=?", (ev["region_code"],)).fetchone():
        raise HTTPException(422, "region_code tidak dikenal")
    if _parse_date(ev["end_date"], "end_date") < _parse_date(ev["start_date"], "start_date"):
        raise HTTPException(422, "end_date tidak boleh sebelum start_date")
    validate_point(ev["lat"], ev["lon"], required=True)


@router.get("/events")
def list_events(
    region_code: str | None = None,
    cultural_region: str | None = None,
    from_: str | None = Query(None, alias="from", description="YYYY-MM-DD, default hari ini"),
    to: str | None = Query(None, description="YYYY-MM-DD, default from + 90 hari"),
    lat: float | None = None,
    lon: float | None = None,
    radius_km: float | None = Query(None, gt=0, le=100),
    min_attendance: int | None = Query(None, ge=0),
    setting: str | None = Query(None, pattern="^(outdoor|indoor)$"),
    conn=Depends(get_db),
):
    """Dipakai Jelajah Rute (region_code+tanggal), NusaJalur (lat/lon/radius), SIGAP (min_attendance)."""
    frm = _parse_date(from_, "from") if from_ else date.today()
    end = _parse_date(to, "to") if to else frm + timedelta(days=90)
    if end < frm or (end - frm).days > 400:
        raise HTTPException(422, "Rentang tanggal tidak valid (maks. 400 hari)")
    where, args = ["1=1"], []
    if region_code:
        where.append("e.region_code=?"); args.append(region_code)
    if cultural_region:
        where.append("rc.cultural_region_id=?"); args.append(cultural_region)
    if min_attendance is not None:
        where.append("e.expected_attendance>=?"); args.append(min_attendance)
    if setting:
        where.append("e.setting=?"); args.append(setting)
    if lat is not None and lon is not None:
        a, b, c, d = bbox(lat, lon, radius_km or 5)
        where.append("e.lat BETWEEN ? AND ? AND e.lon BETWEEN ? AND ?"); args += [a, b, c, d]
    rows = conn.execute(
        f"SELECT e.* FROM cultural_events e JOIN region_codes rc ON rc.code=e.region_code WHERE {' AND '.join(where)}",
        args,
    ).fetchall()
    items = []
    for r in rows:
        dist = None
        if lat is not None and lon is not None:
            dist = haversine_km(lat, lon, r["lat"], r["lon"])
            if dist > (radius_km or 5):
                continue
        for occ in occurrences(dict(r), frm, end):
            it = event_out(r, occ)
            if dist is not None:
                it["distance_km"] = round(dist, 2)
            items.append(it)
    items.sort(key=lambda x: x["start_date"])
    return {"from": frm.isoformat(), "to": end.isoformat(), "items": items}


@router.get("/events/{event_id}")
def get_event(event_id: str, conn=Depends(get_db)):
    row = conn.execute("SELECT * FROM cultural_events WHERE id=?", (event_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Acara tidak ditemukan")
    return event_out(row)


@router.post("/events", status_code=201)
def create_event(body: EventIn, curator=Depends(require_curator), conn=Depends(get_db)):
    ev = body.model_dump()
    _check_event(conn, ev)
    eid = new_id("evt")
    conn.execute(
        "INSERT INTO cultural_events(id,region_code,name,description,start_date,end_date,lat,lon,location_text,"
        "setting,expected_attendance,recurrence,source_url,created_by,updated_at) "
        "VALUES (:id,:region_code,:name,:description,:start_date,:end_date,:lat,:lon,:location_text,:setting,"
        ":expected_attendance,:recurrence,:source_url,:created_by,:updated_at)",
        {**ev, "id": eid, "created_by": curator["id"], "updated_at": now_iso()},
    )
    emit(conn, "EventScheduled", {"event_id": eid, "region_code": ev["region_code"], "start_date": ev["start_date"]})
    return event_out(conn.execute("SELECT * FROM cultural_events WHERE id=?", (eid,)).fetchone())


@router.patch("/events/{event_id}")
def update_event(event_id: str, body: EventPatch, curator=Depends(require_curator), conn=Depends(get_db)):
    row = conn.execute("SELECT * FROM cultural_events WHERE id=?", (event_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Acara tidak ditemukan")
    changes = body.model_dump(exclude_unset=True)
    _check_event(conn, {**dict(row), **changes})
    changes["updated_at"] = now_iso()
    conn.execute(f"UPDATE cultural_events SET {', '.join(f'{k}=?' for k in changes)} WHERE id=?",
                 (*changes.values(), event_id))
    emit(conn, "EventScheduled", {"event_id": event_id, "updated": True})
    return event_out(conn.execute("SELECT * FROM cultural_events WHERE id=?", (event_id,)).fetchone())


@router.delete("/events/{event_id}", status_code=204)
def delete_event(event_id: str, curator=Depends(require_curator), conn=Depends(get_db)):
    conn.execute("DELETE FROM cultural_events WHERE id=?", (event_id,))


@router.get("/regions")
def regions(conn=Depends(get_db)):
    regs = conn.execute("SELECT * FROM cultural_regions ORDER BY name").fetchall()
    codes = conn.execute("SELECT * FROM region_codes ORDER BY code").fetchall()
    by = {}
    for c in codes:
        by.setdefault(c["cultural_region_id"], []).append({"code": c["code"], "name": c["name"], "kabkota": c["kabkota"]})
    return {"items": [{"id": r["id"], "name": r["name"], "parent": r["parent"], "summary": r["summary"],
                       "region_codes": by.get(r["id"], [])} for r in regs]}


@router.get("/regions/codes")
def region_codes(q: str | None = None, conn=Depends(get_db)):
    sql, args = "SELECT * FROM region_codes", []
    if q:
        sql += " WHERE name LIKE ? OR kabkota LIKE ? OR code LIKE ?"
        args = [f"%{q}%"] * 3
    rows = conn.execute(sql + " ORDER BY code", args).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/feed", tags=["feed"])
def feed(since: int = 0, limit: int = Query(50, ge=1, le=200), conn=Depends(get_db)):
    """Domain event (opsional): StoryPublished, EventScheduled, dll. Ambil berkala dengan ?since=<seq>."""
    rows = conn.execute(
        "SELECT * FROM domain_events WHERE seq>? AND type IN ('StoryPublished','EventScheduled') "
        "ORDER BY seq LIMIT ?", (since, limit)
    ).fetchall()
    return {"items": [{"seq": r["seq"], "type": r["type"], "payload": json.loads(r["payload"]),
                       "created_at": r["created_at"]} for r in rows]}
