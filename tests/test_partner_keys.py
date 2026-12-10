# API key per kelompok mitra: dibuat dan dicabut kurator, wajib untuk GET /api/feed.
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import tx
from app.main import app


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def tok(client):
    cur = client.post("/api/auth/login", json={"email": "kurator@test.id", "password": "kurator-rahasia"}).json()
    warga = client.post("/api/auth/register", json={"email": "warga-key@test.id", "password": "rahasia-uji",
                                                     "display_name": "Warga"}).json()
    return {"c": auth(cur["access_token"]), "w": auth(warga["access_token"])}


def _key(client, tok, partner):
    r = client.post("/api/partner-keys", headers=tok["c"], json={"partner": partner, "note": "uji"})
    assert r.status_code == 201, r.text
    return r.json()


def test_feed_requires_key(client):
    r = client.get("/api/feed")
    assert r.status_code == 401 and "X-API-Key" in r.json()["detail"]
    assert client.get("/api/feed", headers={"X-API-Key": "kkb_ngawur"}).status_code == 401


def test_feed_public_switch(client, monkeypatch):
    monkeypatch.setattr(settings, "feed_public", True)
    assert client.get("/api/feed").status_code == 200
    assert client.get("/api/feed", headers={"X-API-Key": "kkb_ngawur"}).status_code == 200
    monkeypatch.setattr(settings, "feed_public", False)
    assert client.get("/api/feed").status_code == 401


def test_create_list_and_use(client, tok):
    k = _key(client, tok, "Jelajah Rute")
    assert k["key"].startswith("kkb_") and k["key_prefix"] == k["key"][:10] and k["active"] is True
    # hanya hash yang disimpan
    with tx() as conn:
        row = conn.execute("SELECT * FROM partner_keys WHERE id=?", (k["id"],)).fetchone()
    assert k["key"] not in tuple(str(v) for v in dict(row).values())

    r = client.get("/api/feed?since=0&limit=5", headers={"X-API-Key": k["key"]})
    assert r.status_code == 200 and isinstance(r.json()["items"], list)

    items = client.get("/api/partner-keys", headers=tok["c"]).json()["items"]
    mine = next(i for i in items if i["id"] == k["id"])
    assert mine["partner"] == "Jelajah Rute" and mine["last_used_at"] is not None
    assert "key" not in mine  # kunci utuh tidak pernah ditampilkan lagi


def test_revoke_only_affects_that_partner(client, tok):
    a, b = _key(client, tok, "NusaJalur"), _key(client, tok, "SIGAP")
    assert client.delete(f"/api/partner-keys/{a['id']}", headers=tok["c"]).status_code == 204
    assert client.delete(f"/api/partner-keys/{a['id']}", headers=tok["c"]).status_code == 204  # idempoten
    assert client.get("/api/feed", headers={"X-API-Key": a["key"]}).status_code == 401
    assert client.get("/api/feed", headers={"X-API-Key": b["key"]}).status_code == 200

    aktif = {i["id"] for i in client.get("/api/partner-keys", headers=tok["c"]).json()["items"]}
    semua = {i["id"]: i for i in client.get("/api/partner-keys?include_revoked=true", headers=tok["c"]).json()["items"]}
    assert a["id"] not in aktif and b["id"] in aktif
    assert semua[a["id"]]["active"] is False and semua[a["id"]]["revoked_at"]
    assert client.delete("/api/partner-keys/pk_tidakada", headers=tok["c"]).status_code == 404


def test_only_curator_manages_keys(client, tok):
    assert client.get("/api/partner-keys").status_code == 401
    assert client.post("/api/partner-keys", json={"partner": "X"}).status_code == 401
    assert client.get("/api/partner-keys", headers=tok["w"]).status_code == 403
    assert client.post("/api/partner-keys", headers=tok["w"], json={"partner": "Iseng"}).status_code == 403
    k = _key(client, tok, "Korban")
    assert client.delete(f"/api/partner-keys/{k['id']}", headers=tok["w"]).status_code == 403
    assert client.get("/api/feed", headers={"X-API-Key": k["key"]}).status_code == 200


def test_partner_name_validated(client, tok):
    assert client.post("/api/partner-keys", headers=tok["c"], json={"partner": " "}).status_code == 422
    assert client.post("/api/partner-keys", headers=tok["c"], json={"partner": "x" * 61}).status_code == 422


def test_operator_key_from_env(client, monkeypatch):
    monkeypatch.setattr(settings, "api_keys", {"kunci-operator-uji"})
    assert client.get("/api/feed", headers={"X-API-Key": "kunci-operator-uji"}).status_code == 200


def test_public_endpoints_stay_public(client):
    for path in ("/api/stories?limit=1", "/api/stories/summaries?region_codes=32.73.19",
                 "/api/stories/nearby?lat=-6.92&lon=107.61&radius_km=2", "/api/events", "/api/regions"):
        assert client.get(path).status_code == 200, path
