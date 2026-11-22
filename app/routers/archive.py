"""Konteks Arsip Kisah: baca kisah, simpan, skor populer, API untuk layanan lain."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import current_user, optional_user
from ..db import get_db, now_iso
from ..domain import bbox, haversine_km, recompute_popularity
from ..schemas import story_out

router = APIRouter(prefix="/api/stories", tags=["kisah"])


@router.get("")
def list_stories(
    region_code: str | None = None,
    cultural_region: str | None = Query(None, description="id wilayah budaya, mis. reg_bandung_kota"),
    type: str | None = None,
    q: str | None = Query(None, description="pencarian teks (FTS5)"),
    sort: str = Query("popular", pattern="^(popular|newest)$"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    conn=Depends(get_db),
):
    where, args = ["1=1"], []
    if region_code:
        where.append("s.region_code=?"); args.append(region_code)
    if cultural_region:
        where.append("rc.cultural_region_id=?"); args.append(cultural_region)
    if type:
        where.append("s.type=?"); args.append(type)
    if q:
        where.append("s.id IN (SELECT story_id FROM stories_fts WHERE stories_fts MATCH ?)")
        args.append(" ".join(f'"{w}"' for w in q.split() if w.strip('"')))
    order = "s.popularity DESC, s.published_at DESC" if sort == "popular" else "s.published_at DESC"
    sql = f"FROM stories s JOIN region_codes rc ON rc.code=s.region_code WHERE {' AND '.join(where)}"
    total = conn.execute(f"SELECT COUNT(*) {sql}", args).fetchone()[0]
    rows = conn.execute(f"SELECT s.* {sql} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    return {"total": total, "items": [story_out(r, full=False) for r in rows]}


@router.get("/summaries")
def summaries(
    region_codes: str = Query(..., description="kode wilayah dipisah koma, mis. 32.73.09,32.17.01"),
    limit_per_region: int = Query(3, ge=1, le=10),
    conn=Depends(get_db),
):
    """Untuk Jelajah Rute: ringkasan kisah terpopuler per kode wilayah."""
    out = {}
    for code in [c.strip() for c in region_codes.split(",") if c.strip()][:30]:
        rows = conn.execute(
            "SELECT * FROM stories WHERE region_code=? ORDER BY popularity DESC, published_at DESC LIMIT ?",
            (code, limit_per_region),
        ).fetchall()
        out[code] = [{"id": r["id"], "title": r["title"], "summary": r["summary"], "type": r["type"],
                      "popularity": r["popularity"]} for r in rows]
    return {"regions": out}


@router.get("/nearby")
def nearby(lat: float, lon: float, radius_km: float = Query(2.0, gt=0, le=50),
           limit: int = Query(20, ge=1, le=100), conn=Depends(get_db)):
    """Untuk NusaJalur: kisah bertitik lokasi di sekitar koordinat."""
    a, b, c, d = bbox(lat, lon, radius_km)
    rows = conn.execute(
        "SELECT * FROM stories WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?", (a, b, c, d)
    ).fetchall()
    items = []
    for r in rows:
        dist = haversine_km(lat, lon, r["lat"], r["lon"])
        if dist <= radius_km:
            items.append({**story_out(r, full=False), "distance_km": round(dist, 2)})
    items.sort(key=lambda x: x["distance_km"])
    return {"items": items[:limit]}


@router.get("/{story_id}")
def get_story(story_id: str, count_read: bool = True, conn=Depends(get_db), user=Depends(optional_user)):
    row = conn.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Kisah tidak ditemukan")
    if count_read:
        conn.execute(
            "INSERT INTO story_reads_daily(story_id, day, n) VALUES (?,?,1) "
            "ON CONFLICT(story_id, day) DO UPDATE SET n=n+1", (story_id, date.today().isoformat()),
        )
        recompute_popularity(conn, story_id)
        row = conn.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
    out = story_out(row)
    if user:
        out["saved_by_me"] = bool(conn.execute(
            "SELECT 1 FROM saved_stories WHERE user_id=? AND story_id=?", (user["id"], story_id)).fetchone())
    return out


@router.post("/{story_id}/save")
def save_story(story_id: str, user=Depends(current_user), conn=Depends(get_db)):
    if not conn.execute("SELECT 1 FROM stories WHERE id=?", (story_id,)).fetchone():
        raise HTTPException(404, "Kisah tidak ditemukan")
    conn.execute("INSERT OR IGNORE INTO saved_stories(user_id, story_id, saved_at) VALUES (?,?,?)",
                 (user["id"], story_id, now_iso()))
    recompute_popularity(conn, story_id)
    return {"story_id": story_id, "saved": True}


@router.delete("/{story_id}/save")
def unsave_story(story_id: str, user=Depends(current_user), conn=Depends(get_db)):
    conn.execute("DELETE FROM saved_stories WHERE user_id=? AND story_id=?", (user["id"], story_id))
    recompute_popularity(conn, story_id)
    return {"story_id": story_id, "saved": False}
