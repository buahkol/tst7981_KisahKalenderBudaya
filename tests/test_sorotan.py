# Pemesanan Sorotan oleh penyelenggara: pesan -> transfer -> verifikasi kurator.
from datetime import date, timedelta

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


@pytest.fixture(autouse=True)
def rekening(monkeypatch):
    monkeypatch.setattr(settings, "sorotan_bank", "Bank Uji")
    monkeypatch.setattr(settings, "sorotan_account_number", "1234567890")
    monkeypatch.setattr(settings, "sorotan_account_name", "Tim KKB")


def _user(client, email):
    r = client.post("/api/auth/register", json={"email": email, "password": "rahasia-uji", "display_name": "EO Uji"})
    return auth(r.json()["access_token"])


@pytest.fixture(scope="module")
def tok(client):
    cur = client.post("/api/auth/login", json={"email": "kurator@test.id", "password": "kurator-rahasia"}).json()
    return {"eo": _user(client, "eo-sorotan@test.id"), "lain": _user(client, "lain-sorotan@test.id"),
            "c": auth(cur["access_token"])}


def _published(client, tok, name, region="32.04.05", who="eo", days=10):
    start = (date.today() + timedelta(days=days)).isoformat()
    ev = client.post("/api/events/submit", headers=tok[who], json={
        "region_code": region, "name": name, "start_date": start, "end_date": start,
        "lat": -7.0, "lon": 107.6, "location_text": "Balai Desa", "setting": "outdoor"}).json()
    r = client.post(f"/api/event-queue/{ev['id']}/decision", headers=tok["c"], json={"decision": "published"})
    assert r.status_code == 200, r.text
    return ev["id"]


def test_info_closed_without_account(client, monkeypatch, tok):
    monkeypatch.setattr(settings, "sorotan_account_number", "")
    info = client.get("/api/sorotan/info").json()
    assert info["open"] is False and info["payment"] is None
    eid = _published(client, tok, "Acara Tutup")
    assert client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).status_code == 409


def test_full_flow(client, tok):
    info = client.get("/api/sorotan/info").json()
    assert info["open"] and info["payment"]["account_number"] == "1234567890" and info["max_weeks"] == 4

    # Acara 60 hari lagi: cukup jauh untuk Sorotan 2 minggu lalu diperpanjang
    eid = _published(client, tok, "Festival Sorotan", days=60)
    # orang lain tidak bisa memesan, durasi dibatasi
    assert client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["lain"], json={"weeks": 1}).status_code == 403
    assert client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": 5}).status_code == 422
    assert client.get(f"/api/events/{eid}/sorotan", headers=tok["lain"]).status_code == 404

    r = client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": 2})
    assert r.status_code == 201, r.text
    o = r.json()
    assert o["status"] == "awaiting_payment" and 1 <= o["unique_code"] <= 999
    assert o["amount"] == 2 * info["price_per_week"] + o["unique_code"]
    assert o["payment"]["bank"] == "Bank Uji"
    # satu pesanan berjalan per acara
    assert client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).status_code == 409

    st = client.get(f"/api/events/{eid}/sorotan", headers=tok["eo"]).json()
    assert st["open_order"]["id"] == o["id"] and st["featured"] is False and st["slot_available"]

    # verifikasi belum bisa sebelum konfirmasi transfer; orang lain tidak bisa konfirmasi
    assert client.post(f"/api/sorotan-queue/{o['id']}/decision", headers=tok["c"],
                       json={"decision": "approved"}).status_code == 409
    assert client.post(f"/api/sorotan-orders/{o['id']}/paid", headers=tok["lain"],
                       json={"sender_name": "Bukan Saya"}).status_code == 404
    assert client.post(f"/api/sorotan-orders/{o['id']}/paid", headers=tok["eo"],
                       json={"sender_name": " "}).status_code == 422
    r = client.post(f"/api/sorotan-orders/{o['id']}/paid", headers=tok["eo"],
                    json={"sender_name": "  Sanggar Uji  ", "note": "BCA mobile"})
    assert r.json()["status"] == "awaiting_verification" and r.json()["sender_name"] == "Sanggar Uji"
    assert "payment" not in r.json()
    # sudah transfer: tidak bisa dibatalkan sendiri
    assert client.post(f"/api/sorotan-orders/{o['id']}/cancel", headers=tok["eo"]).status_code == 409

    q = client.get("/api/sorotan-queue", headers=tok["c"]).json()["items"]
    mine = next(i for i in q if i["id"] == o["id"])
    assert mine["user_display"] == "EO Uji" and mine["event_name"] == "Festival Sorotan"
    assert client.get("/api/sorotan-queue", headers=tok["eo"]).status_code == 403
    assert client.post(f"/api/sorotan-queue/{o['id']}/decision", headers=tok["c"],
                       json={"decision": "rejected"}).status_code == 422

    r = client.post(f"/api/sorotan-queue/{o['id']}/decision", headers=tok["c"], json={"decision": "approved"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert r.json()["featured_until"] == (date.today() + timedelta(days=13)).isoformat()
    st = client.get(f"/api/events/{eid}/sorotan", headers=tok["eo"]).json()
    assert st["featured"] and st["open_order"] is None and st["history"][0]["status"] == "approved"

    # tampil di Beranda
    feat = client.get("/api/events/featured").json()["items"]
    assert any(i["id"] == eid and i["featured"] for i in feat)
    assert [i["start_date"] for i in feat] == sorted(i["start_date"] for i in feat)

    # pesanan lain ditolak kurator dengan alasan, Sorotan tidak berubah
    o2 = client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).json()
    client.post(f"/api/sorotan-orders/{o2['id']}/paid", headers=tok["eo"], json={"sender_name": "Sanggar Uji"})
    r = client.post(f"/api/sorotan-queue/{o2['id']}/decision", headers=tok["c"],
                    json={"decision": "rejected", "reason": "Dana belum masuk"})
    assert r.json()["status"] == "rejected" and r.json()["decision_note"] == "Dana belum masuk"
    assert client.get(f"/api/events/{eid}/sorotan", headers=tok["eo"]).json()["featured_until"] == \
        (date.today() + timedelta(days=13)).isoformat()
    mine = client.get("/api/me/sorotan-orders", headers=tok["eo"]).json()["items"]
    assert {m["id"] for m in mine} >= {o["id"], o2["id"]}


def test_cancel_and_expiry_release_slot(client, tok):
    # tiap tes memakai wilayah budaya sendiri (32.17.04 = Bandung Barat) supaya slotnya tidak tercampur
    ids = [_published(client, tok, f"Slot {i}", region="32.17.04") for i in range(4)]
    for i in ids[:3]:
        client.post(f"/api/events/{i}/feature", headers=tok["c"], json={"weeks": 1})
    # 3 Sorotan aktif: slot penuh
    st = client.get(f"/api/events/{ids[3]}/sorotan", headers=tok["eo"]).json()
    assert st["slot_available"] is False
    assert client.post(f"/api/events/{ids[3]}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).status_code == 409
    # memperpanjang yang aktif tetap boleh
    assert client.post(f"/api/events/{ids[0]}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).status_code == 201

    # wilayah baru: pesanan menahan slot; batal/kedaluwarsa melepasnya
    ev = [_published(client, tok, f"Tahan {i}", region="32.04.08") for i in range(3)]  # Bandung Selatan
    orders = [client.post(f"/api/events/{e}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).json()
              for e in ev[:2]]
    assert len({o["unique_code"] for o in orders}) == 2
    # pengguna dibatasi 3 pesanan berjalan (sudah ada 1 perpanjangan + 2 ini)
    r = client.post(f"/api/events/{ev[2]}/sorotan-orders", headers=tok["eo"], json={"weeks": 1})
    assert r.status_code == 429
    client.post(f"/api/sorotan-orders/{orders[0]['id']}/cancel", headers=tok["eo"])
    assert client.post(f"/api/events/{ev[2]}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).status_code == 201

    with tx() as conn:
        conn.execute("UPDATE sorotan_orders SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (orders[1]["id"],))
    o = client.get(f"/api/sorotan-orders/{orders[1]['id']}", headers=tok["eo"]).json()
    assert o["status"] == "expired"
    assert client.post(f"/api/sorotan-orders/{o['id']}/paid", headers=tok["eo"],
                       json={"sender_name": "Telat"}).status_code == 409


def test_curator_cannot_verify_own_order(client, tok):
    start = (date.today() + timedelta(days=5)).isoformat()
    ev = client.post("/api/events", headers=tok["c"], json={
        "region_code": "32.04.25", "name": "Acara Kurator", "start_date": start, "end_date": start,
        "lat": -7.0, "lon": 107.6, "location_text": "Aula", "setting": "indoor"}).json()
    o = client.post(f"/api/events/{ev['id']}/sorotan-orders", headers=tok["c"], json={"weeks": 1}).json()
    client.post(f"/api/sorotan-orders/{o['id']}/paid", headers=tok["c"], json={"sender_name": "Kurator"})
    assert client.post(f"/api/sorotan-queue/{o['id']}/decision", headers=tok["c"],
                       json={"decision": "approved"}).status_code == 403


def test_sorotan_demo_seed(client):
    from app.seed import load_sorotan_demo
    with tx() as conn:  # kosongkan Sorotan dari tes lain supaya slot wilayah tersedia
        conn.execute("UPDATE cultural_events SET featured_until=NULL")
    load_sorotan_demo()
    ids = {i["id"] for i in client.get("/api/events/featured").json()["items"]}
    assert {"evt_seed09", "evt_seed10"} <= ids

    # masa tayang habis -> tidak dihidupkan lagi saat restart berikutnya
    with tx() as conn:
        conn.execute("UPDATE cultural_events SET featured_until='2000-01-01' WHERE id IN ('evt_seed09','evt_seed10')")
    load_sorotan_demo()
    ids = {i["id"] for i in client.get("/api/events/featured").json()["items"]}
    assert not ({"evt_seed09", "evt_seed10"} & ids)
