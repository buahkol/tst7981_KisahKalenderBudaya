"""API key per kelompok mitra (Jelajah Rute, NusaJalur, SIGAP, ...). Hanya kurator yang bisa membuat,
melihat, dan mencabut kunci. Kunci utuh hanya muncul sekali di respons pembuatan; database hanya menyimpan hash."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from ..auth import hash_api_key, new_api_key, new_id, require_curator
from ..db import get_db, now_iso
from ..schemas import PartnerKeyIn

router = APIRouter(prefix="/api/partner-keys", tags=["api key mitra"])

ACTIVE_KEYS_MAX = 50  # pengaman: kunci aktif sebanyak ini sudah jauh di atas jumlah kelompok


def _out(r) -> dict:
    return {"id": r["id"], "partner": r["partner"], "note": r["note"], "key_prefix": r["key_prefix"],
            "created_at": r["created_at"], "last_used_at": r["last_used_at"], "revoked_at": r["revoked_at"],
            "active": r["revoked_at"] is None}


@router.post("", status_code=201)
def create_key(body: PartnerKeyIn, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    if conn.execute("SELECT COUNT(*) FROM partner_keys WHERE revoked_at IS NULL").fetchone()[0] >= ACTIVE_KEYS_MAX:
        raise HTTPException(409, f"Sudah ada {ACTIVE_KEYS_MAX} kunci aktif. Cabut kunci yang tidak dipakai dulu.")
    key = new_api_key()
    kid = new_id("pk")
    conn.execute(
        "INSERT INTO partner_keys(id,partner,note,key_hash,key_prefix,created_by,created_at) VALUES (?,?,?,?,?,?,?)",
        (kid, body.partner, body.note or None, hash_api_key(key), key[:10], curator["id"], now_iso()))
    row = conn.execute("SELECT * FROM partner_keys WHERE id=?", (kid,)).fetchone()
    return {**_out(row), "key": key,
            "warning": "Simpan kunci ini sekarang. Kunci tidak bisa ditampilkan lagi; kalau hilang, cabut lalu buat baru."}


@router.get("")
def list_keys(include_revoked: bool = Query(False), curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    sql = "SELECT * FROM partner_keys" + ("" if include_revoked else " WHERE revoked_at IS NULL") + " ORDER BY created_at DESC"
    return {"items": [_out(r) for r in conn.execute(sql).fetchall()]}


@router.delete("/{key_id}", status_code=204)
def revoke_key(key_id: str, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    row = conn.execute("SELECT revoked_at FROM partner_keys WHERE id=?", (key_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Kunci tidak ditemukan")
    if row["revoked_at"] is None:  # idempoten: mencabut dua kali tetap 204
        conn.execute("UPDATE partner_keys SET revoked_at=? WHERE id=?", (now_iso(), key_id))
    return Response(status_code=204)
