"""Autentikasi, profil, dan koleksi simpanan pembaca."""
from fastapi import APIRouter, Depends, HTTPException

from ..auth import current_user, hash_password, make_token, new_id, require_curator, verify_password
from ..db import get_db, now_iso
from ..schemas import LoginIn, RegisterIn, story_out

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


@router.post("/auth/login")
def login(body: LoginIn, conn=Depends(get_db, scope="function")):
    row = conn.execute("SELECT * FROM users WHERE email=?", (body.email.lower().strip(),)).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(401, "Email atau kata sandi salah")
    return {"access_token": make_token(row["id"], row["role"]), "token_type": "bearer", "user": _user_out(dict(row))}


@router.get("/me")
def me(user=Depends(current_user)):
    return _user_out(user)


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
