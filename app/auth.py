"""JWT untuk pengguna aplikasi, X-API-Key untuk antar-server."""
import base64
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, Header, HTTPException

from .config import settings
from .db import get_db


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(9)}"


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, s, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(s), n=2**14, r=8, p=1)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


def make_token(user_id: str, role: str, pwv: int | None = None) -> str:
    """pwv = versi kata sandi (users.password_changed_at saat token dibuat, 0 bila belum pernah diganti)."""
    exp = datetime.now(timezone.utc) + timedelta(hours=settings.jwt_ttl_hours)
    return jwt.encode({"sub": user_id, "role": role, "pwv": pwv or 0, "exp": exp},
                      settings.jwt_secret, algorithm="HS256")


def _user_from_header(authorization: str | None, conn):
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        data = jwt.decode(authorization[7:], settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Token tidak valid atau kedaluwarsa")
    row = conn.execute("SELECT * FROM users WHERE id=?", (data["sub"],)).fetchone()
    if not row:
        raise HTTPException(401, "Pengguna tidak ditemukan")
    # Token dari sebelum kata sandi diganti tidak berlaku lagi (sesi di perangkat lain keluar).
    # Token lama tanpa klaim pwv dianggap versi 0, jadi tetap berlaku sampai sandi pertama kali diganti.
    if (data.get("pwv") or 0) != (row["password_changed_at"] or 0):
        raise HTTPException(401, "Sesi berakhir karena kata sandi diganti. Silakan masuk lagi.")
    return dict(row)


def current_user(authorization: str | None = Header(None), conn=Depends(get_db, scope="function")) -> dict:
    user = _user_from_header(authorization, conn)
    if not user:
        raise HTTPException(401, "Perlu login (Authorization: Bearer <token>)")
    return user


def optional_user(authorization: str | None = Header(None), conn=Depends(get_db, scope="function")) -> dict | None:
    return _user_from_header(authorization, conn)


def require_curator(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "curator":
        raise HTTPException(403, "Khusus kurator budaya")
    return user


def require_api_key(x_api_key: str | None = Header(None)) -> None:
    if not settings.api_keys or x_api_key not in settings.api_keys:
        raise HTTPException(401, "X-API-Key tidak valid")
