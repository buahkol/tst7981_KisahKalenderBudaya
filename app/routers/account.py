"""Autentikasi, profil, dan koleksi simpanan pembaca."""
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth import current_user, hash_password, make_token, new_id, require_curator, verify_password
from ..db import get_db, now_iso
from ..schemas import LoginIn, PasswordChangeIn, ProfilPatch, RegisterIn, story_out

router = APIRouter(prefix="/api", tags=["akun"])


def _user_out(u: dict) -> dict:
    return {k: u[k] for k in ("id", "email", "display_name", "role", "home_region_code", "published_count")}


@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, conn=Depends(get_db, scope="function")):
    email = body.email  # sudah dirapikan dan divalidasi oleh RegisterIn
    if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        raise HTTPException(409, "Email sudah terdaftar")
    if body.home_region_code and not conn.execute(
        "SELECT 1 FROM region_codes WHERE code=?", (body.home_region_code,)
    ).fetchone():
        raise HTTPException(422, "home_region_code tidak dikenal")
    uid = new_id("usr")
    conn.execute(
        "INSERT INTO users(id,email,password_hash,display_name,role,home_region_code,created_at) "
        "VALUES (?,?,?,?, 'contributor', ?, ?)",
        (uid, email, hash_password(body.password), body.display_name, body.home_region_code, now_iso()),
    )
    return {"access_token": make_token(uid, "contributor"), "token_type": "bearer",
            "user": _user_out(dict(conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()))}


# Batas percobaan login gagal. nginx sudah membatasi laju per IP, tapi itu tidak menghentikan
# tebakan pelan-pelan pada satu akun. Dua lapis:
# - per (email, IP): 10 gagal / 15 menit. Penebak dari satu IP diblok, pemilik akun dari IP lain
#   tetap bisa masuk (dulu per email saja: siapa pun bisa mengunci akun kurator dengan 10 tebakan).
# - per email dari semua IP: 100 gagal / 15 menit, rem untuk penebak yang memakai banyak IP.
#   Untuk mengunci akun orang lain lewat lapis ini butuh 100 tebakan dari >= 10 IP berbeda.
# Disimpan di memori: cukup untuk 1 worker, dan hilang saat restart.
LOGIN_FAIL_MAX = 10
LOGIN_FAIL_MAX_EMAIL = 100
LOGIN_FAIL_WINDOW = 15 * 60
_login_fails: dict[tuple[str, str, str], list[float]] = {}
_login_lock = threading.Lock()


def _recent(key, now: float) -> list[float]:
    fails = [t for t in _login_fails.get(key, []) if now - t < LOGIN_FAIL_WINDOW]
    if fails:
        _login_fails[key] = fails
    else:
        _login_fails.pop(key, None)
    return fails


@router.post("/auth/login")
def login(body: LoginIn, request: Request, conn=Depends(get_db, scope="function")):
    email = body.email.lower().strip()
    ip = request.client.host if request.client else "-"
    by_ip, by_email = ("ip", email, ip), ("email", email, "")
    now = time.monotonic()
    with _login_lock:
        if len(_recent(by_ip, now)) >= LOGIN_FAIL_MAX or len(_recent(by_email, now)) >= LOGIN_FAIL_MAX_EMAIL:
            raise HTTPException(429, "Terlalu banyak percobaan masuk yang gagal. Coba lagi 15 menit lagi.")
    row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        with _login_lock:
            for k in (by_ip, by_email):
                _login_fails.setdefault(k, []).append(now)
            if len(_login_fails) > 20000:  # jangan sampai memori habis oleh email acak
                for k in list(_login_fails)[:10000]:
                    _login_fails.pop(k, None)
        raise HTTPException(401, "Email atau kata sandi salah")
    with _login_lock:
        # Hanya catatan IP ini yang dihapus: login benar dari satu IP tidak menghapus jejak penebak lain
        _login_fails.pop(by_ip, None)
    return {"access_token": make_token(row["id"], row["role"], row["password_changed_at"]), "token_type": "bearer",
            "user": _user_out(dict(row))}


@router.get("/me")
def me(user=Depends(current_user)):
    return _user_out(user)


@router.patch("/me")
def update_me(body: ProfilPatch, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Ubah nama tampilan dan/atau kode wilayah asal. Field yang tidak dikirim tidak berubah.
    Nama di kisah yang sudah terbit tidak ikut berubah (author_display disalin saat terbit)."""
    changes = body.model_dump(exclude_unset=True)
    if "home_region_code" in changes and changes["home_region_code"] and not conn.execute(
        "SELECT 1 FROM region_codes WHERE code=?", (changes["home_region_code"],)
    ).fetchone():
        raise HTTPException(422, "home_region_code tidak dikenal")
    if changes:
        cols = ", ".join(f"{k}=?" for k in changes)  # kunci hanya dari ProfilPatch, aman
        conn.execute(f"UPDATE users SET {cols} WHERE id=?", (*changes.values(), user["id"]))
    return _user_out(dict(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()))


@router.post("/me/password")
def change_password(body: PasswordChangeIn, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Ganti kata sandi; wajib menyertakan kata sandi lama. Semua token lama (sesi di perangkat lain)
    langsung tidak berlaku. Balasannya token baru untuk perangkat yang sedang dipakai."""
    if not verify_password(body.old_password, user["password_hash"]):
        raise HTTPException(403, "Kata sandi lama salah")
    if body.new_password == body.old_password:
        raise HTTPException(422, "Kata sandi baru harus berbeda dari yang lama")
    # Versi kata sandi dalam milidetik, selalu naik walau diganti dua kali di milidetik yang sama
    pwv = max(int(time.time() * 1000), (user["password_changed_at"] or 0) + 1)
    conn.execute("UPDATE users SET password_hash=?, password_changed_at=? WHERE id=?",
                 (hash_password(body.new_password), pwv, user["id"]))
    return {"access_token": make_token(user["id"], user["role"], pwv), "token_type": "bearer"}


@router.get("/me/saved")
def my_saved(user=Depends(current_user), conn=Depends(get_db, scope="function")):
    rows = conn.execute(
        "SELECT s.*, ss.saved_at FROM saved_stories ss JOIN stories s ON s.id=ss.story_id "
        "WHERE ss.user_id=? ORDER BY ss.saved_at DESC", (user["id"],)
    ).fetchall()
    return {"items": [{**story_out(r, full=False), "saved_at": r["saved_at"]} for r in rows]}


@router.post("/users/{user_id}/role", tags=["kurasi"])
def set_role(user_id: str, role: str, admin=Depends(require_curator), conn=Depends(get_db, scope="function")):
    """Kurator mengangkat pengguna lain menjadi kurator (atau menurunkannya).
    Kurator tidak bisa mengubah perannya sendiri, jadi selalu tersisa minimal satu kurator."""
    if user_id == admin["id"]:
        raise HTTPException(409, "Tidak bisa mengubah peran sendiri; minta kurator lain")
    if role not in {"contributor", "curator"}:
        raise HTTPException(422, "role harus contributor atau curator")
    if not conn.execute("UPDATE users SET role=? WHERE id=?", (role, user_id)).rowcount:
        raise HTTPException(404, "Pengguna tidak ditemukan")
    return {"id": user_id, "role": role}
