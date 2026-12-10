"""Konteks Arsip Kisah: baca kisah, simpan, skor populer, API untuk layanan lain."""
import json
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..auth import current_user, optional_user, require_curator
from ..db import emit, get_db, now_iso
from ..domain import (VOTE_WEIGHT, author_boost_sql, bbox, check_can_vote, haversine_km, recompute_popularity,
                      recount_votes)
from ..schemas import TakedownIn, VoteIn, story_out

router = APIRouter(prefix="/api/stories", tags=["kisah"])


def fts_query(q: str) -> str | None:
    """Ubah teks bebas jadi query FTS5 yang aman: tiap kata dijadikan frasa berkutip, tanda kutip
    di dalam kata digandakan. Tanpa ini input seperti a"b atau "" memicu syntax error -> HTTP 500."""
    # Karakter kontrol (mis. \x00) memotong string query di SQLite -> "unterminated string" -> 500
    q = "".join(ch if ch.isprintable() else " " for ch in q)
    words = [w.replace('"', '""') for w in q.split() if w.replace('"', '').strip()]
    return " ".join(f'"{w}"' for w in words) or None


# Satu pembaca dihitung sekali per kisah per hari, supaya skor populer tidak bisa digelembungkan
# hanya dengan me-refresh halaman. Disimpan di memori (1 worker), dikosongkan setiap ganti hari.
_reads_seen: dict[str, set[tuple[str, str]]] = {}


def _first_read_today(story_id: str, reader: str) -> bool:
    day = date.today().isoformat()
    if day not in _reads_seen:
        _reads_seen.clear()
        _reads_seen[day] = set()
    seen = _reads_seen[day]
    if (story_id, reader) in seen:
        return False
    seen.add((story_id, reader))
    return True


@router.get("")
def list_stories(
    region_code: str | None = None,
    cultural_region: str | None = Query(None, description="id wilayah budaya, mis. reg_bandung_kota"),
    type: str | None = None,
    q: str | None = Query(None, description="pencarian teks (FTS5)"),
    origin: str | None = Query(None, pattern="^(community|seed)$",
                               description="community = tulisan warga, seed = kisah awal dari tim"),
    local_only: bool = Query(False, description="hanya kisah berlabel warga lokal"),
    sort: str = Query("popular", pattern="^(popular|newest|top)$",
                      description="popular = skor populer (dibaca, disimpan, suara) + dorongan tingkat penulis, "
                                  "newest = terbaru, top = suara naik dikurangi turun + dorongan tingkat penulis"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=1_000_000),
    conn=Depends(get_db, scope="function"),
):
    where, args = ["1=1"], []
    if region_code:
        where.append("s.region_code=?"); args.append(region_code)
    if cultural_region:
        where.append("rc.cultural_region_id=?"); args.append(cultural_region)
    if type:
        where.append("s.type=?"); args.append(type)
    if origin == "community":
        where.append("s.origin='community'")
    elif origin == "seed":
        where.append("s.origin<>'community'")
    if local_only:
        where.append("s.local_label=1")
    match = fts_query(q) if q else None
    if match:
        where.append("s.id IN (SELECT story_id FROM stories_fts WHERE stories_fts MATCH ?)")
        args.append(match)
    sql = f"FROM stories s JOIN region_codes rc ON rc.code=s.region_code WHERE {' AND '.join(where)}"
    total = conn.execute(f"SELECT COUNT(*) {sql}", args).fetchone()[0]
    # Dorongan tingkat penulis (lihat TIER_BOOST): di Teratas setara n suara naik, di Populer setara
    # n x VOTE_WEIGHT poin popularitas, supaya bobotnya sama di kedua urutan.
    boost_join, boost = author_boost_sql("s")
    order = {"popular": f"s.popularity + {VOTE_WEIGHT} * {boost} DESC, s.published_at DESC",
             "top": f"(s.upvotes - s.downvotes) + {boost} DESC, s.published_at DESC"}.get(sort, "s.published_at DESC")
    rows = conn.execute(
        f"SELECT s.* FROM stories s JOIN region_codes rc ON rc.code=s.region_code {boost_join if sort != 'newest' else ''} "
        f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset),
    ).fetchall()
    return {"total": total, "items": [story_out(r, full=False) for r in rows]}


@router.get("/summaries")
def summaries(
    region_codes: str = Query(..., description="kode wilayah dipisah koma, mis. 32.73.09,32.17.01"),
    limit_per_region: int = Query(3, ge=1, le=10),
    conn=Depends(get_db, scope="function"),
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
def nearby(lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180), radius_km: float = Query(2.0, gt=0, le=50),
           limit: int = Query(20, ge=1, le=100), conn=Depends(get_db, scope="function")):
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
def get_story(story_id: str, request: Request, count_read: bool = True,
              conn=Depends(get_db, scope="function"), user=Depends(optional_user)):
    row = conn.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Kisah tidak ditemukan")
    reader = f"u:{user['id']}" if user else f"ip:{request.client.host if request.client else '-'}"
    if count_read and _first_read_today(story_id, reader):
        conn.execute(
            "INSERT INTO story_reads_daily(story_id, day, n) VALUES (?,?,1) "
            "ON CONFLICT(story_id, day) DO UPDATE SET n=n+1", (story_id, date.today().isoformat()),
        )
        recompute_popularity(conn, story_id)
        row = conn.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
    out = story_out(row)
    # Versi lain dari kisah ini (ditautkan kurator), dengan judul supaya app tidak perlu memuat satu per satu
    ids = out["related_story_ids"]
    if ids:
        found = {r["id"]: r for r in conn.execute(
            f"SELECT id, title, type FROM stories WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()}
        out["related"] = [{"id": i, "title": found[i]["title"], "type": found[i]["type"]} for i in ids if i in found]
    else:
        out["related"] = []
    if user:
        out["saved_by_me"] = bool(conn.execute(
            "SELECT 1 FROM saved_stories WHERE user_id=? AND story_id=?", (user["id"], story_id)).fetchone())
        v = conn.execute("SELECT value FROM story_votes WHERE user_id=? AND story_id=?",
                         (user["id"], story_id)).fetchone()
        out["my_vote"] = v["value"] if v else 0
    return out


@router.put("/{story_id}/vote")
def vote_story(story_id: str, body: VoteIn, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Beri suara naik (1), turun (-1), atau cabut suara (0). Satu suara per pengguna per kisah;
    suara baru menggantikan yang lama. Suara memengaruhi Euy Points penulis kisah.
    Akun harus berumur minimal 14 hari (403 account_too_new) supaya akun palsu tidak langsung dipakai."""
    row = conn.execute("SELECT author_id FROM stories WHERE id=?", (story_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Kisah tidak ditemukan")
    if row["author_id"] == user["id"]:
        raise HTTPException(403, "Tidak bisa memberi suara pada kisah sendiri")
    if body.value != 0:  # mencabut suara selalu boleh
        check_can_vote(user)
    if body.value == 0:
        conn.execute("DELETE FROM story_votes WHERE user_id=? AND story_id=?", (user["id"], story_id))
    else:
        conn.execute(
            "INSERT INTO story_votes(user_id, story_id, value, voted_at) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id, story_id) DO UPDATE SET value=excluded.value, voted_at=excluded.voted_at",
            (user["id"], story_id, body.value, now_iso()),
        )
    recount_votes(conn, story_id)
    recompute_popularity(conn, story_id)  # suara ikut menentukan popularitas
    r = conn.execute("SELECT upvotes, downvotes FROM stories WHERE id=?", (story_id,)).fetchone()
    return {"story_id": story_id, "my_vote": body.value, "upvotes": r["upvotes"], "downvotes": r["downvotes"],
            "score": r["upvotes"] - r["downvotes"]}


@router.post("/{story_id}/save")
def save_story(story_id: str, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    if not conn.execute("SELECT 1 FROM stories WHERE id=?", (story_id,)).fetchone():
        raise HTTPException(404, "Kisah tidak ditemukan")
    conn.execute("INSERT OR IGNORE INTO saved_stories(user_id, story_id, saved_at) VALUES (?,?,?)",
                 (user["id"], story_id, now_iso()))
    recompute_popularity(conn, story_id)
    return {"story_id": story_id, "saved": True}


@router.delete("/{story_id}/save")
def unsave_story(story_id: str, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    conn.execute("DELETE FROM saved_stories WHERE user_id=? AND story_id=?", (user["id"], story_id))
    recompute_popularity(conn, story_id)
    return {"story_id": story_id, "saved": False}


@router.post("/{story_id}/takedown", tags=["kurasi"])
def takedown_story(story_id: str, body: TakedownIn, curator=Depends(require_curator),
                   conn=Depends(get_db, scope="function")):
    """Turunkan kisah yang sudah terbit (mis. ternyata memuat data pribadi atau SARA).
    Kiriman asalnya ditandai rejected dengan alasan, supaya penulis tahu."""
    row = conn.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Kisah tidak ditemukan")
    for sql in ("DELETE FROM stories_fts WHERE story_id=?", "DELETE FROM saved_stories WHERE story_id=?",
                "DELETE FROM story_votes WHERE story_id=?",
                "DELETE FROM story_reads_daily WHERE story_id=?", "DELETE FROM stories WHERE id=?"):
        conn.execute(sql, (story_id,))
    # Lepaskan tautan "versi lain" yang menunjuk ke kisah ini
    for other in conn.execute("SELECT id, related_story_ids FROM stories WHERE related_story_ids LIKE ?",
                              (f'%"{story_id}"%',)).fetchall():
        ids = [i for i in json.loads(other["related_story_ids"]) if i != story_id]
        conn.execute("UPDATE stories SET related_story_ids=? WHERE id=?", (json.dumps(ids), other["id"]))
    if row["author_id"]:
        conn.execute("UPDATE users SET published_count=MAX(published_count-1, 0) WHERE id=?", (row["author_id"],))
    if row["submission_id"]:
        review = {"decision": "rejected", "reason": f"Diturunkan kurator setelah terbit: {body.reason.strip()}",
                  "curator_id": curator["id"], "duplicate_resolution": None, "decided_at": now_iso()}
        conn.execute("UPDATE story_submissions SET status='rejected', review=?, story_id=NULL, updated_at=? "
                     "WHERE id=?", (json.dumps(review, ensure_ascii=False), now_iso(), row["submission_id"]))
    emit(conn, "StoryUnpublished", {"story_id": story_id, "region_code": row["region_code"]})
    return {"story_id": story_id, "unpublished": True}
