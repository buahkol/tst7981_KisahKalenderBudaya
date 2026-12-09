# Variabel lingkungan uji diset di tests/conftest.py
import base64

import pytest
from fastapi.testclient import TestClient

from app.avatar import strip_metadata
from app.main import app


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def seg(marker, payload):
    return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


# JPEG tiruan: SOI, APP0 (JFIF), APP1 (EXIF berisi "GPS"), COM, DQT, SOS + data, EOI
JFIF = seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
EXIF = seg(0xE1, b"Exif\x00\x00GPS-6.9175,107.6093" + b"\x00" * 60)
KOMEN = seg(0xFE, b"kamera rahasia")
DQT = seg(0xDB, b"\x00" + bytes(range(64)))
SOS = seg(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\x34\xff\x00\x56" * 20 + b"\xff\xd9"
JPEG = b"\xff\xd8" + JFIF + EXIF + KOMEN + DQT + SOS


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def tok(client):
    r = client.post("/api/auth/register", json={"email": "foto@test.id", "password": "rahasia-uji-1",
                                                 "display_name": "Pemilik Foto"})
    return r.json()


def test_strip_metadata_keeps_image():
    out = strip_metadata(JPEG)
    assert b"GPS" not in out and b"kamera rahasia" not in out
    assert out == b"\xff\xd8" + JFIF + DQT + SOS


def test_upload_get_and_delete(client, tok):
    h, uid = auth(tok["access_token"]), tok["user"]["id"]
    assert tok["user"]["avatar_url"] is None
    r = client.put("/api/me/avatar", headers=h, json={"image_base64": base64.b64encode(JPEG).decode()})
    assert r.status_code == 200, r.text
    url = r.json()["avatar_url"]
    assert url.startswith(f"/api/users/{uid}/avatar?v=")
    assert client.get("/api/me", headers=h).json()["avatar_url"] == url
    assert client.get(f"/api/users/{uid}").json()["avatar_url"] == url

    img = client.get(url)
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    assert "immutable" in img.headers["cache-control"] and b"GPS" not in img.content

    # awalan data URI juga diterima
    r = client.put("/api/me/avatar", headers=h,
                   json={"image_base64": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()})
    assert r.status_code == 200

    assert client.delete("/api/me/avatar", headers=h).json() == {"avatar_url": None}
    assert client.get(f"/api/users/{uid}/avatar").status_code == 404
    assert client.get("/api/me", headers=h).json()["avatar_url"] is None


def test_upload_rejects_bad_input(client, tok):
    h = auth(tok["access_token"])
    put = lambda raw: client.put("/api/me/avatar", headers=h, json={"image_base64": base64.b64encode(raw).decode()})
    assert client.put("/api/me/avatar", json={"image_base64": "x" * 200}).status_code == 401
    assert put(b"\x89PNG\r\n\x1a\n" + b"\x00" * 200).status_code == 422          # bukan JPEG
    assert put(b"<html>" + b"a" * 200).status_code == 422
    besar = b"\xff\xd8" + JFIF + seg(0xDB, b"\x00" * 60000) * 9 + SOS          # ~540 KB
    assert put(besar).status_code == 413
    rusak = b"\xff\xd8" + b"\xff\xe1\xff\xff" + b"\x00" * 200 + b"\xff\xd9"      # panjang segmen palsu
    assert put(rusak).status_code == 422
    r = client.put("/api/me/avatar", headers=h, json={"image_base64": "bukan base64!!" * 20})
    assert r.status_code == 422
