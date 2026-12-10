"""Konteks Kalender Budaya + data rujukan wilayah + feed domain event."""
import json
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import current_user, new_id, optional_user, require_api_key, require_curator
from ..db import emit, get_db, now_iso
from ..domain import (ATTENDANCE_MAX, EVENT_MAX_DAYS, EVENT_YEAR_MAX, EVENT_YEAR_MIN, FEATURE_MAX_PER_REGION, PENDING_EVENTS_MAX, bbox, feature_until, haversine_km,
                      is_featured, occurrences, resume_feature, review_urgency, urgency_sort_key, validate_point)
from ..schemas import EventDecisionIn, EventIn, EventPatch, FeatureIn, event_out

router = APIRouter(prefix="/api", tags=["kalender & wilayah"])


def _parse_date(s: str, name: str) -> date:
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{name} harus berformat YYYY-MM-DD")


def _check_event(conn, ev: dict) -> None:
    if not conn.execute("SELECT 1 FROM region_codes WHERE code=?", (ev["region_code"],)).fetchone():
        raise HTTPException(422, "region_code tidak dikenal")
    start, end = _parse_date(ev["start_date"], "start_date"), _parse_date(ev["end_date"], "end_date")
    if end < start:
        raise HTTPException(422, "end_date tidak boleh sebelum start_date")
    if not (EVENT_YEAR_MIN <= start.year <= EVENT_YEAR_MAX and end.year <= EVENT_YEAR_MAX):
        raise HTTPException(422, f"Tahun acara harus di antara {EVENT_YEAR_MIN} dan {EVENT_YEAR_MAX}")
    if (end - start).days + 1 > EVENT_MAX_DAYS:
        raise HTTPException(422, f"Durasi acara maksimal {EVENT_MAX_DAYS} hari")
    validate_point(ev["lat"], ev["lon"], required=True)


@router.get("/events")
def list_events(
    region_code: str | None = None,
    cultural_region: str | None = None,
    from_: str | None = Query(None, alias="from", description="YYYY-MM-DD, default hari ini"),
    to: str | None = Query(None, description="YYYY-MM-DD, default from + 90 hari"),
    lat: float | None = Query(None, ge=-90, le=90),
    lon: float | None = Query(None, ge=-180, le=180),
    radius_km: float | None = Query(None, gt=0, le=100),
    min_attendance: int | None = Query(None, ge=0, le=ATTENDANCE_MAX),
    setting: str | None = Query(None, pattern="^(outdoor|indoor)$"),
    conn=Depends(get_db, scope="function"),
):
    """Dipakai Jelajah Rute (region_code+tanggal), NusaJalur (lat/lon/radius), SIGAP (min_attendance)."""
    frm = _parse_date(from_, "from") if from_ else date.today()
    end = _parse_date(to, "to") if to else None
    # Acara hanya boleh di tahun EVENT_YEAR_MIN..MAX; tanggal ekstrem (0001, 9999) dulu memicu 500
    for d in (frm, end):
        if d is not None and not (EVENT_YEAR_MIN - 1 <= d.year <= EVENT_YEAR_MAX + 1):
            raise HTTPException(422, f"Tanggal harus di antara tahun {EVENT_YEAR_MIN - 1} dan {EVENT_YEAR_MAX + 1}")
    end = end or frm + timedelta(days=90)
    if end < frm or (end - frm).days > 400:
        raise HTTPException(422, "Rentang tanggal tidak valid (maks. 400 hari)")
    where, args = ["e.status='published'"], []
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


def _get_event(conn, event_id: str):
    # Acara yang dihapus kurator disimpan dengan status 'deleted' (pesanan Sorotan tetap tercatat),
    # tapi bagi semua endpoint acara itu sudah tidak ada.
    row = conn.execute("SELECT * FROM cultural_events WHERE id=? AND status!='deleted'", (event_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Acara tidak ditemukan")
    return row


def _insert_event(conn, ev: dict, user: dict, status: str) -> str:
    _check_event(conn, ev)
    eid = new_id("evt")
    conn.execute(
        "INSERT INTO cultural_events(id,region_code,name,description,start_date,end_date,lat,lon,location_text,"
        "setting,expected_attendance,recurrence,source_url,image_url,created_by,updated_at,status,review_requested_at) "
        "VALUES (:id,:region_code,:name,:description,:start_date,:end_date,:lat,:lon,:location_text,:setting,"
        ":expected_attendance,:recurrence,:source_url,:image_url,:created_by,:updated_at,:status,:review_requested_at)",
        {**ev, "id": eid, "created_by": user["id"], "updated_at": now_iso(), "status": status,
         "review_requested_at": now_iso() if status == "in_review" else None},
    )
    return eid


def _emit_scheduled(conn, row) -> None:
    emit(conn, "EventScheduled", {"event_id": row["id"], "region_code": row["region_code"],
                                  "start_date": row["start_date"]})


# Acara yang menunggu kurator: ajuan baru/ulang (in_review) atau acara terbit dengan perubahan tertunda
AWAITING_REVIEW = "(status='in_review' OR (status='published' AND pending_changes IS NOT NULL))"


def _check_pending_limit(conn, user_id: str, exclude_id: str | None = None) -> None:
    pending = conn.execute(
        f"SELECT COUNT(*) FROM cultural_events WHERE created_by=? AND {AWAITING_REVIEW} AND id IS NOT ?",
        (user_id, exclude_id)).fetchone()[0]
    if pending >= PENDING_EVENTS_MAX:
        raise HTTPException(429, f"Maksimal {PENDING_EVENTS_MAX} acara menunggu tinjauan")


# ---------- Pengajuan acara oleh pengguna (penyelenggara) ----------
@router.post("/events/submit", status_code=201, tags=["listing acara"])
def submit_event(body: EventIn, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Pengguna mana pun bisa mengajukan acara; acara baru tampil setelah disetujui kurator."""
    _check_pending_limit(conn, user["id"])
    eid = _insert_event(conn, body.model_dump(), user, "in_review")
    return event_out(_get_event(conn, eid), owner_view=True)


@router.get("/events/mine", tags=["listing acara"])
def my_events(user=Depends(current_user), conn=Depends(get_db, scope="function")):
    rows = conn.execute("SELECT * FROM cultural_events WHERE created_by=? AND status!='deleted' "
                        "ORDER BY updated_at DESC", (user["id"],)).fetchall()
    return {"items": [event_out(r, owner_view=True) for r in rows]}


@router.get("/event-queue", tags=["listing acara"])
def event_queue(curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    """Acara baru dan perubahan acara terbit yang menunggu keputusan, paling mendesak dulu:
    acara bersorotan, lalu yang berlangsung dalam 14 hari (terdekat dulu), lalu yang paling lama menunggu."""
    items = []
    for r in conn.execute(f"SELECT * FROM cultural_events WHERE {AWAITING_REVIEW}").fetchall():
        pending = json.loads(r["pending_changes"]) if r["status"] == "published" and r["pending_changes"] else None
        items.append({**event_out(r, owner_view=True), "review_kind": "edit" if pending else "new",
                      "urgency": review_urgency(dict(r), pending)})
    items.sort(key=lambda i: urgency_sort_key(i["urgency"]))
    return {"items": items}


@router.post("/event-queue/{event_id}/decision", tags=["listing acara"])
def decide_event(event_id: str, body: EventDecisionIn, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    row = _get_event(conn, event_id)
    is_edit = row["status"] == "published" and bool(row["pending_changes"])
    if row["status"] != "in_review" and not is_edit:
        raise HTTPException(409, "Acara tidak sedang menunggu tinjauan")
    if row["created_by"] == curator["id"]:
        raise HTTPException(403, "Kurator tidak bisa meninjau acara yang ia ajukan sendiri")
    reason = (body.reason or "").strip() or None
    if body.decision == "rejected" and not reason:
        raise HTTPException(422, "Alasan wajib diisi saat menolak")
    if is_edit:
        return _decide_edit(conn, row, body, reason)
    attendance = row["expected_attendance"] if body.expected_attendance is None else body.expected_attendance
    until, paused = row["featured_until"], row["featured_paused_since"]
    if body.decision == "published" and paused:
        # Sorotan dijeda selama acara ditinjau ulang: sisa masanya dihitung lagi mulai hari ini
        until, paused = resume_feature(until, paused), None
    conn.execute("UPDATE cultural_events SET status=?, review_note=?, expected_attendance=?, featured_until=?, "
                 "featured_paused_since=?, updated_at=? WHERE id=?",
                 (body.decision, reason, attendance, until, paused, now_iso(), event_id))
    row = _get_event(conn, event_id)
    if body.decision == "published":
        _emit_scheduled(conn, row)
    return event_out(row, owner_view=True)


def _decide_edit(conn, row, body: EventDecisionIn, reason: str | None) -> dict:
    """Perubahan acara terbit: disetujui = diterapkan; ditolak = dibuang, acara tetap dengan data lama.
    Sorotan tidak disentuh karena acaranya tampil terus selama ditinjau."""
    changes = json.loads(row["pending_changes"])
    if body.decision == "published":
        if body.expected_attendance is not None:
            changes["expected_attendance"] = body.expected_attendance
        _check_event(conn, {**dict(row), **changes})  # data acara lain (mis. kode wilayah) bisa berubah sejak diajukan
        changes.update(review_note=None)
    else:
        changes = {"review_note": reason}  # catatan untuk penyelenggara: kenapa perubahannya ditolak
    changes.update(pending_changes=None, pending_since=None, updated_at=now_iso())
    conn.execute(f"UPDATE cultural_events SET {', '.join(f'{k}=?' for k in changes)} WHERE id=?",
                 (*changes.values(), row["id"]))
    if body.decision == "published":
        emit(conn, "EventScheduled", {"event_id": row["id"], "updated": True})
    return event_out(_get_event(conn, row["id"]), owner_view=True)


@router.post("/events/{event_id}/feature", tags=["listing acara"])
def feature_event(event_id: str, body: FeatureIn, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    """Jadikan Sorotan setelah pembayaran diterima (MVP: transfer manual, dicek kurator)."""
    row = _get_event(conn, event_id)
    apply_feature(conn, row, body.weeks)
    return event_out(_get_event(conn, event_id), owner_view=True)


def sorotan_slots_taken(conn, row, exclude_order_id: str | None = None) -> int:
    """Slot Sorotan terpakai di wilayah budaya acara ini: Sorotan yang aktif, ditambah pesanan Sorotan
    yang belum selesai untuk acara yang belum disorot (slotnya ditahan selama penyelenggara membayar,
    supaya tidak ada yang sudah transfer lalu ditolak karena slotnya diambil orang lain)."""
    region = conn.execute("SELECT cultural_region_id FROM region_codes WHERE code=?",
                          (row["region_code"],)).fetchone()[0]
    # Sorotan yang dijeda karena acaranya sedang ditinjau ulang tetap memegang slotnya,
    # supaya saat disetujui lagi wilayahnya tidak tiba-tiba berisi lebih dari batas.
    events = conn.execute(
        "SELECT e.id, e.featured_until FROM cultural_events e JOIN region_codes rc ON rc.code=e.region_code "
        "WHERE rc.cultural_region_id=? AND (e.status='published' "
        "OR (e.status='in_review' AND e.featured_paused_since IS NOT NULL))", (region,)).fetchall()
    featured = {e["id"] for e in events if is_featured(e["featured_until"])}
    held = conn.execute(
        "SELECT DISTINCT o.event_id FROM sorotan_orders o JOIN cultural_events e ON e.id=o.event_id "
        "JOIN region_codes rc ON rc.code=e.region_code WHERE rc.cultural_region_id=? "
        "AND o.status IN ('awaiting_payment','awaiting_verification') AND o.id IS NOT ?",
        (region, exclude_order_id)).fetchall()
    return len(featured | {h[0] for h in held})


def check_sorotan_slot(conn, row, exclude_order_id: str | None = None) -> None:
    """Memperpanjang Sorotan yang masih aktif selalu boleh; Sorotan baru butuh slot kosong."""
    if is_featured(row["featured_until"]):
        return
    if sorotan_slots_taken(conn, row, exclude_order_id) >= FEATURE_MAX_PER_REGION:
        raise HTTPException(409, f"Slot Sorotan wilayah ini penuh (maks. {FEATURE_MAX_PER_REGION})")


def apply_feature(conn, row, weeks: int, exclude_order_id: str | None = None) -> str:
    if row["status"] != "published":
        raise HTTPException(409, "Hanya acara yang sudah terbit yang bisa dijadikan Sorotan")
    check_sorotan_slot(conn, row, exclude_order_id)
    until = feature_until(row["featured_until"], weeks)
    conn.execute("UPDATE cultural_events SET featured_until=?, updated_at=? WHERE id=?", (until, now_iso(), row["id"]))
    return until


@router.get("/events/featured", tags=["listing acara"])
def featured_events(limit: int = Query(10, ge=1, le=30), conn=Depends(get_db, scope="function")):
    """Acara Sorotan yang sedang aktif, untuk Beranda app. Tiap acara muncul sekali dengan kemunculan
    terdekat dalam 90 hari ke depan; acara yang sudah lewat tidak ditampilkan walau Sorotannya masih jalan."""
    today = date.today()
    rows = conn.execute("SELECT * FROM cultural_events WHERE status='published' AND featured_until>=?",
                        (today.isoformat(),)).fetchall()
    items = []
    for r in rows:
        occ = next(iter(occurrences(dict(r), today, today + timedelta(days=90))), None)
        if occ:
            items.append(event_out(r, occ))
    items.sort(key=lambda x: x["start_date"])
    return {"items": items[:limit]}


@router.get("/events/{event_id}")
def get_event(event_id: str, conn=Depends(get_db, scope="function"), user=Depends(optional_user)):
    row = _get_event(conn, event_id)
    is_owner = user is not None and (user["id"] == row["created_by"] or user["role"] == "curator")
    if row["status"] != "published" and not is_owner:
        raise HTTPException(404, "Acara tidak ditemukan")
    return event_out(row, owner_view=is_owner)


@router.post("/events", status_code=201)
def create_event(body: EventIn, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    eid = _insert_event(conn, body.model_dump(), curator, "published")
    row = _get_event(conn, eid)
    _emit_scheduled(conn, row)
    return event_out(row)


@router.patch("/events/{event_id}")
def update_event(event_id: str, body: EventPatch, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Kurator boleh mengubah acara mana pun; statusnya tetap dan perubahan langsung berlaku.
    Penyelenggara boleh mengubah acara yang ia ajukan sendiri:
    - acara terbit: perubahan disimpan sebagai pending_changes. Acara (dan Sorotannya) tetap tampil
      dengan data lama sampai kurator menyetujui; mengubah lagi menggabungkan perubahan yang tertunda.
    - acara ditolak: kembali in_review. Acara in_review: langsung diubah, tetap in_review."""
    row = _get_event(conn, event_id)
    is_curator = user["role"] == "curator"
    if not is_curator and row["created_by"] != user["id"]:
        # 404, bukan 403: acara orang lain yang belum terbit tidak boleh ketahuan ada
        if row["status"] != "published":
            raise HTTPException(404, "Acara tidak ditemukan")
        raise HTTPException(403, "Hanya penyelenggara acara ini atau kurator yang boleh mengubahnya")
    changes = body.model_dump(exclude_unset=True)
    if not is_curator and row["status"] == "published":
        return _propose_edit(conn, row, changes, user)
    _check_event(conn, {**dict(row), **changes})
    if not changes:
        return event_out(row, owner_view=True)
    if not is_curator and row["status"] == "rejected":
        _check_pending_limit(conn, user["id"], exclude_id=event_id)
        changes.update(status="in_review", review_note=None, review_requested_at=now_iso())
    changes["updated_at"] = now_iso()
    conn.execute(f"UPDATE cultural_events SET {', '.join(f'{k}=?' for k in changes)} WHERE id=?",
                 (*changes.values(), event_id))
    if row["status"] == "published":  # acara yang belum disetujui jangan muncul di feed mitra
        emit(conn, "EventScheduled", {"event_id": event_id, "updated": True})
    return event_out(_get_event(conn, event_id), owner_view=True)


def _propose_edit(conn, row, changes: dict, user: dict) -> dict:
    """Simpan perubahan penyelenggara atas acara terbit tanpa menyentuh data yang sedang tampil."""
    previous = json.loads(row["pending_changes"]) if row["pending_changes"] else {}
    merged = {**previous, **changes}
    # kolom yang dikembalikan ke nilai yang sedang tampil tidak perlu ditinjau
    merged = {k: v for k, v in merged.items() if v != row[k]}
    _check_event(conn, {**dict(row), **merged})
    if merged == previous:
        return event_out(row, owner_view=True)
    if not previous:
        _check_pending_limit(conn, user["id"], exclude_id=row["id"])
    conn.execute(
        "UPDATE cultural_events SET pending_changes=?, pending_since=?, review_note=NULL WHERE id=?",
        (json.dumps(merged, ensure_ascii=False) if merged else None,
         (row["pending_since"] or now_iso()) if merged else None, row["id"]),
    )
    return event_out(_get_event(conn, row["id"]), owner_view=True)


@router.delete("/events/{event_id}", status_code=204)
def delete_event(event_id: str, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    """Hapus lunak: acara hilang dari semua daftar dan endpoint, tapi barisnya disimpan dengan status
    'deleted' supaya pesanan Sorotan dan bukti pembayarannya tidak ikut terhapus. Pesanan yang belum
    dibayar dibatalkan; pesanan yang menunggu verifikasi tetap diputuskan kurator (mis. ditolak + refund)."""
    row = _get_event(conn, event_id)
    conn.execute("UPDATE cultural_events SET status='deleted', updated_at=? WHERE id=?", (now_iso(), event_id))
    conn.execute("UPDATE sorotan_orders SET status='cancelled', updated_at=? "
                 "WHERE event_id=? AND status='awaiting_payment'", (now_iso(), event_id))
    if row["status"] == "published":  # mitra yang membaca /api/feed perlu tahu acara ini hilang
        emit(conn, "EventUnpublished", {"event_id": event_id, "region_code": row["region_code"],
                                        "reason": "deleted"})


@router.get("/regions")
def regions(conn=Depends(get_db, scope="function")):
    regs = conn.execute("SELECT * FROM cultural_regions ORDER BY name").fetchall()
    codes = conn.execute("SELECT * FROM region_codes ORDER BY code").fetchall()
    by = {}
    for c in codes:
        by.setdefault(c["cultural_region_id"], []).append({"code": c["code"], "name": c["name"], "kabkota": c["kabkota"]})
    return {"items": [{"id": r["id"], "name": r["name"], "parent": r["parent"], "summary": r["summary"],
                       "region_codes": by.get(r["id"], [])} for r in regs]}


@router.get("/regions/codes")
def region_codes(q: str | None = None, conn=Depends(get_db, scope="function")):
    sql, args = "SELECT * FROM region_codes", []
    if q:
        sql += " WHERE name LIKE ? OR kabkota LIKE ? OR code LIKE ?"
        args = [f"%{q}%"] * 3
    rows = conn.execute(sql + " ORDER BY code", args).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/feed", tags=["feed"])
def feed(since: int = Query(0, ge=0, le=2**62), limit: int = Query(50, ge=1, le=200),
         partner: dict = Depends(require_api_key), conn=Depends(get_db, scope="function")):
    """Domain event untuk layanan mitra: StoryPublished, EventScheduled, dll. Ambil berkala dengan ?since=<seq>.
    Wajib header X-API-Key (satu kunci per kelompok, minta ke kurator). Tanpa kunci atau kunci dicabut: 401."""
    rows = conn.execute(
        "SELECT * FROM domain_events WHERE seq>? AND type IN ('StoryPublished','StoryUnpublished','EventScheduled','EventUnpublished') "
        "ORDER BY seq LIMIT ?", (since, limit)
    ).fetchall()
    return {"items": [{"seq": r["seq"], "type": r["type"], "payload": json.loads(r["payload"]),
                       "created_at": r["created_at"]} for r in rows]}
