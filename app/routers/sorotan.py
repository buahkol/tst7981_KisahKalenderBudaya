"""Pemesanan Sorotan (listing acara berbayar) oleh penyelenggara.

Alur MVP tanpa payment gateway:
  1. Penyelenggara memesan Sorotan untuk acaranya yang sudah terbit (1-4 minggu).
     Server memberi nominal transfer = harga + kode unik 3 digit, supaya kurator bisa mencocokkan
     mutasi rekening dengan pesanan. Slot wilayah ditahan selama pesanan berjalan.
  2. Penyelenggara transfer, lalu menekan "Saya sudah transfer" (nama pengirim, catatan).
     Pesanan yang tidak dibayar dalam SOROTAN_PAYMENT_HOURS jam kedaluwarsa dan slotnya lepas.
  3. Kurator mencocokkan mutasi, lalu menyetujui (Sorotan aktif / diperpanjang) atau menolak dengan alasan.
"""
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import current_user, new_id, require_curator
from ..config import settings
from ..db import get_db, now_iso
from ..domain import (FEATURE_MAX_PER_REGION, SOROTAN_MAX_WEEKS, SOROTAN_OPEN_ORDERS_MAX, feature_until, is_featured,
                      sorotan_window)
from ..schemas import SorotanDecisionIn, SorotanOrderIn, TransferIn
from .calendar import _get_event, apply_feature, check_sorotan_slot, sorotan_slots_taken

router = APIRouter(prefix="/api", tags=["sorotan"])

OPEN = ("awaiting_payment", "awaiting_verification")


def _expire(conn) -> None:
    """Kedaluwarsa dihitung saat dibaca (tanpa job terjadwal)."""
    conn.execute("UPDATE sorotan_orders SET status='expired', updated_at=? "
                 "WHERE status='awaiting_payment' AND expires_at<?", (now_iso(), now_iso()))


def _payment_info() -> dict:
    return {"bank": settings.sorotan_bank, "account_number": settings.sorotan_account_number,
            "account_name": settings.sorotan_account_name}


def _order_out(o, curator_view: bool = False) -> dict:
    d = {k: o[k] for k in ("id", "event_id", "weeks", "price_per_week", "unique_code", "amount", "status",
                           "sender_name", "transfer_note", "paid_at", "expires_at", "decided_at",
                           "decision_note", "featured_until", "created_at", "updated_at")}
    # event_status juga untuk pemesan: acara yang dihapus kurator tidak muncul lagi di Acara Saya,
    # jadi pesanannya ditampilkan dari daftar ini beserta keputusan kurator
    d.update(event_name=o["event_name"], event_status=o["event_status"])
    if o["status"] == "awaiting_payment":
        d["payment"] = _payment_info()
    if curator_view:
        d.update(user_id=o["user_id"], user_display=o["user_display"], user_email=o["user_email"],
                 event_featured_until=o["event_featured_until"])
        if o["status"] in OPEN and o["event_status"] != "deleted":
            # Masa tayang dihitung sejak diverifikasi, bukan sejak dipesan. Kurator diperlihatkan
            # sampai kapan Sorotan berjalan kalau diaktifkan hari ini dibanding akhir acaranya.
            ev = {"start_date": o["event_start"], "end_date": o["event_end_date"], "recurrence": o["event_recurrence"]}
            _, end = sorotan_window(ev, o["event_featured_until"])
            d.update(event_end=end.isoformat() if end else None,
                     featured_until_if_approved=feature_until(o["event_featured_until"], o["weeks"]))
    return d


_SELECT = ("SELECT o.*, e.name AS event_name, e.status AS event_status, e.featured_until AS event_featured_until, "
           "e.start_date AS event_start, e.end_date AS event_end_date, e.recurrence AS event_recurrence, "
           "u.display_name AS user_display, u.email AS user_email FROM sorotan_orders o "
           "JOIN cultural_events e ON e.id=o.event_id JOIN users u ON u.id=o.user_id")


def _get_order(conn, order_id: str):
    row = conn.execute(f"{_SELECT} WHERE o.id=?", (order_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Pesanan Sorotan tidak ditemukan")
    return row


def _own_order(conn, order_id: str, user) -> dict:
    row = _get_order(conn, order_id)
    if row["user_id"] != user["id"] and user["role"] != "curator":
        raise HTTPException(404, "Pesanan Sorotan tidak ditemukan")
    return row


def _unique_code(conn) -> int:
    """Kode unik 1-999 yang belum dipakai pesanan lain yang masih berjalan."""
    used = {r[0] for r in conn.execute(
        "SELECT unique_code FROM sorotan_orders WHERE status IN (?,?)", OPEN).fetchall()}
    free = [c for c in range(1, 1000) if c not in used]
    if not free:
        raise HTTPException(503, "Terlalu banyak pesanan Sorotan berjalan, coba lagi nanti")
    return free[secrets.randbelow(len(free))]


@router.get("/sorotan/info")
def sorotan_info():
    """Harga dan rekening tujuan. open=false: rekening belum diatur, pemesanan belum dibuka."""
    return {"open": settings.sorotan_open, "price_per_week": settings.sorotan_price_per_week,
            "max_weeks": SOROTAN_MAX_WEEKS, "payment_hours": settings.sorotan_payment_hours,
            "max_per_region": FEATURE_MAX_PER_REGION, "payment": _payment_info() if settings.sorotan_open else None}


@router.get("/events/{event_id}/sorotan")
def event_sorotan(event_id: str, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Status Sorotan sebuah acara untuk penyelenggaranya: masa aktif, slot, pesanan yang berjalan."""
    _expire(conn)
    ev = _get_event(conn, event_id)
    if ev["created_by"] != user["id"] and user["role"] != "curator":
        raise HTTPException(404, "Acara tidak ditemukan")
    orders = conn.execute(f"{_SELECT} WHERE o.event_id=? ORDER BY o.created_at DESC LIMIT 10", (event_id,)).fetchall()
    active = is_featured(ev["featured_until"])
    open_order = next((o for o in orders if o["status"] in OPEN), None)
    taken = sorotan_slots_taken(conn, ev, open_order["id"] if open_order else None)
    max_weeks, event_end = sorotan_window(dict(ev), ev["featured_until"])
    return {
        "event_id": event_id, "event_status": ev["status"], "featured": active and not ev["featured_paused_since"],
        "featured_until": ev["featured_until"] if active else None,
        "featured_paused_since": ev["featured_paused_since"],
        # Minggu Sorotan yang masih berguna: tidak melewati akhir (kemunculan berikutnya) acara
        "max_weeks": max_weeks, "event_end": event_end.isoformat() if event_end else None,
        "slot_available": active or taken < FEATURE_MAX_PER_REGION,
        "open_order": _order_out(open_order) if open_order else None,
        "history": [_order_out(o) for o in orders if o["status"] not in OPEN],
    }


@router.post("/events/{event_id}/sorotan-orders", status_code=201)
def create_order(event_id: str, body: SorotanOrderIn, user=Depends(current_user),
                 conn=Depends(get_db, scope="function")):
    if not settings.sorotan_open:
        raise HTTPException(409, "Pembayaran Sorotan belum dibuka")
    _expire(conn)
    ev = _get_event(conn, event_id)
    if user["role"] == "curator":
        # Kurator yang memverifikasi pembayaran, jadi tidak ikut memesan (menghindari benturan kepentingan)
        raise HTTPException(403, "Kurator tidak bisa memesan Sorotan")
    if ev["created_by"] != user["id"]:
        # Kurator memakai POST /events/{id}/feature; acara orang lain tidak bisa dipesankan
        raise HTTPException(403 if ev["status"] == "published" else 404,
                            "Sorotan hanya bisa dipesan oleh penyelenggara acara ini")
    if ev["status"] != "published":
        raise HTTPException(409, "Acara harus sudah tampil di Kalender sebelum dipasang Sorotan")
    if conn.execute("SELECT 1 FROM sorotan_orders WHERE event_id=? AND status IN (?,?)", (event_id, *OPEN)).fetchone():
        raise HTTPException(409, "Acara ini sudah punya pesanan Sorotan yang berjalan")
    n_open = conn.execute("SELECT COUNT(*) FROM sorotan_orders WHERE user_id=? AND status IN (?,?)",
                          (user["id"], *OPEN)).fetchone()[0]
    if n_open >= SOROTAN_OPEN_ORDERS_MAX:
        raise HTTPException(429, f"Maksimal {SOROTAN_OPEN_ORDERS_MAX} pesanan Sorotan berjalan sekaligus")
    max_weeks, event_end = sorotan_window(dict(ev), ev["featured_until"])
    if not max_weeks:
        raise HTTPException(409, "Acara sudah selesai, Sorotan tidak bisa dipasang")
    if body.weeks > max_weeks:
        raise HTTPException(422, f"Acara selesai {event_end.isoformat()}, jadi Sorotan paling lama {max_weeks} minggu")
    check_sorotan_slot(conn, ev)
    price = settings.sorotan_price_per_week
    code = _unique_code(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    oid = new_id("srt")
    conn.execute(
        "INSERT INTO sorotan_orders(id,event_id,user_id,weeks,price_per_week,unique_code,amount,status,"
        "expires_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,'awaiting_payment',?,?,?)",
        (oid, event_id, user["id"], body.weeks, price, code, price * body.weeks + code,
         (now + timedelta(hours=settings.sorotan_payment_hours)).isoformat(), now.isoformat(), now.isoformat()))
    return _order_out(_get_order(conn, oid))


@router.get("/me/sorotan-orders")
def my_orders(user=Depends(current_user), conn=Depends(get_db, scope="function")):
    _expire(conn)
    rows = conn.execute(f"{_SELECT} WHERE o.user_id=? ORDER BY o.created_at DESC LIMIT 50", (user["id"],)).fetchall()
    return {"items": [_order_out(r) for r in rows]}


@router.get("/sorotan-orders/{order_id}")
def get_order(order_id: str, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    _expire(conn)
    return _order_out(_own_order(conn, order_id, user), curator_view=user["role"] == "curator")


@router.post("/sorotan-orders/{order_id}/paid")
def confirm_transfer(order_id: str, body: TransferIn, user=Depends(current_user),
                     conn=Depends(get_db, scope="function")):
    """Penyelenggara menyatakan sudah transfer. Kurator yang memastikan dananya benar masuk."""
    _expire(conn)
    o = _own_order(conn, order_id, user)
    if o["user_id"] != user["id"]:
        raise HTTPException(403, "Hanya pemesan yang bisa mengonfirmasi transfer")
    if o["status"] != "awaiting_payment":
        raise HTTPException(409, "Pesanan ini tidak sedang menunggu pembayaran")
    conn.execute("UPDATE sorotan_orders SET status='awaiting_verification', sender_name=?, transfer_note=?, "
                 "paid_at=?, updated_at=? WHERE id=?", (body.sender_name, body.note or None, now_iso(), now_iso(), order_id))
    return _order_out(_get_order(conn, order_id))


@router.post("/sorotan-orders/{order_id}/cancel")
def cancel_order(order_id: str, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Batal hanya sebelum konfirmasi transfer; setelah itu uang sudah dikirim, jadi kurator yang memutuskan."""
    _expire(conn)
    o = _own_order(conn, order_id, user)
    if o["user_id"] != user["id"]:
        raise HTTPException(403, "Hanya pemesan yang bisa membatalkan")
    if o["status"] != "awaiting_payment":
        raise HTTPException(409, "Pesanan yang sudah dikonfirmasi transfer tidak bisa dibatalkan")
    conn.execute("UPDATE sorotan_orders SET status='cancelled', updated_at=? WHERE id=?", (now_iso(), order_id))
    return _order_out(_get_order(conn, order_id))


@router.get("/sorotan-queue")
def sorotan_queue(status: str = Query("awaiting_verification", pattern="^(awaiting_verification|awaiting_payment)$"),
                  curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    _expire(conn)
    rows = conn.execute(f"{_SELECT} WHERE o.status=? ORDER BY o.updated_at", (status,)).fetchall()
    return {"items": [_order_out(r, curator_view=True) for r in rows]}


@router.post("/sorotan-queue/{order_id}/decision")
def decide_order(order_id: str, body: SorotanDecisionIn, curator=Depends(require_curator),
                 conn=Depends(get_db, scope="function")):
    _expire(conn)
    o = _get_order(conn, order_id)
    if o["status"] != "awaiting_verification":
        raise HTTPException(409, "Pesanan ini tidak sedang menunggu verifikasi")
    if o["user_id"] == curator["id"]:
        raise HTTPException(403, "Kurator tidak bisa memverifikasi pesanan Sorotan miliknya sendiri")
    reason = (body.reason or "").strip() or None
    until = None
    if body.decision == "rejected":
        if not reason:
            raise HTTPException(422, "Alasan wajib diisi saat menolak (mis. dana belum masuk)")
    else:
        ev = conn.execute("SELECT * FROM cultural_events WHERE id=?", (o["event_id"],)).fetchone()
        blocked = {
            "deleted": "Acara sudah dihapus. Tolak pesanan ini dan kembalikan dananya.",
            "rejected": "Perubahan acara ditolak, jadi Sorotan belum bisa diaktifkan. Tunggu acaranya diajukan "
                        "ulang dan disetujui, atau tolak pesanan ini dan kembalikan dananya.",
            "in_review": "Acara sedang dicek ulang setelah diubah penyelenggara. Setujui acaranya dulu di Antrean Acara.",
        }
        if ev["status"] in blocked:
            raise HTTPException(409, blocked[ev["status"]])
        until = apply_feature(conn, ev, o["weeks"], exclude_order_id=order_id)
    conn.execute("UPDATE sorotan_orders SET status=?, decision_note=?, decided_by=?, decided_at=?, featured_until=?, "
                 "updated_at=? WHERE id=?", (body.decision, reason, curator["id"], now_iso(), until, now_iso(), order_id))
    return _order_out(_get_order(conn, order_id), curator_view=True)
