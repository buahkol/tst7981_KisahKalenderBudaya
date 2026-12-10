# Perbaikan putaran kedua dari docs/SKENARIO-UJI.md (repo aplikasi, bagian 11):
# T6 pesanan Sorotan untuk acara yang dihapus, T7 pesanan saat acara diubah atau ditolak,
# T8 cek duplikat tanpa menunggu AI, S9 perkiraan masa tayang untuk kurator,
# S11 tautan versi lain dua arah, R6 kurator tidak memesan Sorotan.
import itertools
import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import tx
from app.main import app

BODY = ("Di Kampung Jelekong ada kisah tentang seorang penabuh kendang yang setiap malam Jumat "
        "memainkan irama untuk menenangkan sawah. Warga percaya iramanya membuat padi tumbuh subur "
        "dan hama menjauh, sehingga sampai kini kendang tua itu masih disimpan di balai kampung.")
_n = itertools.count()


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


@pytest.fixture(scope="module")
def kurator(client):
    with tx() as conn:  # slot Sorotan Bandung Kota bisa sudah terisi oleh modul tes lain
        conn.execute("UPDATE cultural_events SET featured_until=NULL WHERE region_code LIKE '32.73.%'")
        conn.execute("UPDATE sorotan_orders SET status='cancelled' WHERE status IN "
                     "('awaiting_payment','awaiting_verification')")
    r = client.post("/api/auth/login", json={"email": "kurator@test.id", "password": "kurator-rahasia"})
    yield auth(r.json()["access_token"])
    with tx() as conn:  # jangan tinggalkan pesanan terbuka yang menahan slot wilayah untuk modul berikutnya
        conn.execute("UPDATE sorotan_orders SET status='cancelled' WHERE status IN "
                     "('awaiting_payment','awaiting_verification')")


def _user(client):
    r = client.post("/api/auth/register", json={"email": f"putaran2-{next(_n)}@test.id",
                                                 "password": "rahasia-uji", "display_name": "Uji Putaran 2"})
    return auth(r.json()["access_token"])


def _published(client, eo, kur, days=10, duration=0):
    start = date.today() + timedelta(days=days)
    ev = client.post("/api/events/submit", headers=eo, json={
        "region_code": "32.73.09", "name": f"Acara {next(_n)}", "start_date": start.isoformat(),
        "end_date": (start + timedelta(days=duration)).isoformat(),
        "lat": -6.9, "lon": 107.6, "location_text": "Balai", "setting": "outdoor"}).json()
    assert client.post(f"/api/event-queue/{ev['id']}/decision", headers=kur,
                       json={"decision": "published"}).status_code == 200
    return ev["id"]


def _paid_order(client, eo, eid, weeks=1):
    o = client.post(f"/api/events/{eid}/sorotan-orders", headers=eo, json={"weeks": weeks})
    assert o.status_code == 201, o.text
    oid = o.json()["id"]
    assert client.post(f"/api/sorotan-orders/{oid}/paid", headers=eo,
                       json={"sender_name": "Sanggar"}).status_code == 200
    return oid


def _queue_item(client, kur, oid):
    return next(o for o in client.get("/api/sorotan-queue", headers=kur).json()["items"] if o["id"] == oid)


# ---------- T6 ----------
def test_order_for_deleted_event(client, kurator):
    eo = _user(client)
    eid = _published(client, eo, kurator)
    oid = _paid_order(client, eo, eid)
    client.delete(f"/api/events/{eid}", headers=kurator)

    assert _queue_item(client, kurator, oid)["event_status"] == "deleted"
    r = client.post(f"/api/sorotan-queue/{oid}/decision", headers=kurator, json={"decision": "approved"})
    assert r.status_code == 409 and "dihapus" in r.json()["detail"]
    # Pemesan tetap melihat pesanan dan keputusan kurator walau acaranya sudah hilang
    client.post(f"/api/sorotan-queue/{oid}/decision", headers=kurator,
                json={"decision": "rejected", "reason": "Acara dihapus, dana dikembalikan"})
    mine = next(o for o in client.get("/api/me/sorotan-orders", headers=eo).json()["items"] if o["id"] == oid)
    assert (mine["event_status"], mine["status"], mine["decision_note"]) == (
        "deleted", "rejected", "Acara dihapus, dana dikembalikan")


# ---------- T7 ----------
def test_order_while_event_changed_or_rejected(client, kurator):
    eo = _user(client)
    eid = _published(client, eo, kurator)
    oid = client.post(f"/api/events/{eid}/sorotan-orders", headers=eo, json={"weeks": 1}).json()["id"]
    client.patch(f"/api/events/{eid}", headers=eo, json={"description": "Diubah"})
    # Selama perubahan ditinjau, acara tetap terbit (data lama), jadi pesanan tetap jalan seperti biasa
    st = client.get(f"/api/events/{eid}/sorotan", headers=eo).json()
    assert st["event_status"] == "published" and st["open_order"]["id"] == oid
    assert client.post(f"/api/sorotan-orders/{oid}/paid", headers=eo,
                       json={"sender_name": "Sanggar"}).status_code == 200
    r = client.post(f"/api/sorotan-queue/{oid}/decision", headers=kurator, json={"decision": "approved"})
    assert r.status_code == 200, r.text

    # Acara yang ditolak: pesanannya tidak bisa disetujui
    eid = _published(client, eo, kurator)
    oid = client.post(f"/api/events/{eid}/sorotan-orders", headers=eo, json={"weeks": 1}).json()["id"]
    client.post(f"/api/sorotan-orders/{oid}/paid", headers=eo, json={"sender_name": "Sanggar"})
    with tx() as conn:
        conn.execute("UPDATE cultural_events SET status='rejected' WHERE id=?", (eid,))
    r = client.post(f"/api/sorotan-queue/{oid}/decision", headers=kurator, json={"decision": "approved"})
    assert r.status_code == 409 and "ditolak" in r.json()["detail"]
    assert _queue_item(client, kurator, oid)["event_status"] == "rejected"


# ---------- S9 ----------
def test_queue_shows_run_until_vs_event_end(client, kurator):
    eo = _user(client)
    eid = _published(client, eo, kurator, days=1, duration=6)
    oid = _paid_order(client, eo, eid, weeks=2)
    item = _queue_item(client, kurator, oid)
    assert item["event_end"] == (date.today() + timedelta(days=7)).isoformat()
    assert item["featured_until_if_approved"] == (date.today() + timedelta(days=13)).isoformat()


# ---------- R6 ----------
def test_curator_cannot_order(client, kurator):
    start = (date.today() + timedelta(days=5)).isoformat()
    ev = client.post("/api/events", headers=kurator, json={
        "region_code": "32.73.09", "name": "Acara Kurator", "start_date": start, "end_date": start,
        "lat": -6.9, "lon": 107.6, "location_text": "Aula", "setting": "indoor"}).json()
    assert client.post(f"/api/events/{ev['id']}/sorotan-orders", headers=kurator,
                       json={"weeks": 1}).status_code == 403


# ---------- T8 ----------
def _copy_of_published(client):
    s = client.get("/api/stories", params={"limit": 1}).json()["items"][0]
    full = client.get(f"/api/stories/{s['id']}", params={"count_read": "false"}).json()
    return full, {"region_code": full["region_code"], "type": full["type"], "title": full["title"],
                  "body": full["body"][:2900], "oral_knowledge": True}


def test_duplicates_known_at_submit(client, kurator):
    full, body = _copy_of_published(client)
    sub = client.post("/api/submissions", params={"submit": "true"}, headers=_user(client), json=body).json()
    # Simulasikan AI yang belum selesai: hanya hasil cek duplikat saat kirim yang ada
    with tx() as conn:
        row = conn.execute("SELECT ai_assist FROM story_submissions WHERE id=?", (sub["id"],)).fetchone()
        cands = json.loads(row["ai_assist"])["duplicate_candidates"]
        conn.execute("UPDATE story_submissions SET ai_status='queued', ai_assist=? WHERE id=?",
                     (json.dumps({"duplicate_candidates": cands}), sub["id"]))
    assert full["id"] in [c["story_id"] for c in cands]
    r = client.post(f"/api/review-queue/{sub['id']}/decision", headers=kurator,
                    json={"decision": "published", "reason": ""})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "duplicate_unresolved"


def test_duplicates_checked_for_old_queued_submission(client, kurator):
    _, body = _copy_of_published(client)
    sub = client.post("/api/submissions", params={"submit": "true"}, headers=_user(client), json=body).json()
    with tx() as conn:  # kiriman yang masuk sebelum perbaikan: belum ada hasil cek duplikat sama sekali
        conn.execute("UPDATE story_submissions SET ai_status='queued', ai_assist=NULL WHERE id=?", (sub["id"],))
    r = client.post(f"/api/review-queue/{sub['id']}/decision", headers=kurator,
                    json={"decision": "published", "reason": ""})
    assert r.status_code == 422
    # Kandidatnya tersimpan, jadi kurator bisa melihatnya setelah memuat ulang
    again = client.get(f"/api/submissions/{sub['id']}", headers=kurator).json()
    assert again["ai_assist"]["duplicate_candidates"]


# ---------- S11 ----------
def test_linked_versions_are_two_way_and_cleaned_on_takedown(client, kurator):
    full, body = _copy_of_published(client)
    sub = client.post("/api/submissions", params={"submit": "true"}, headers=_user(client), json=body).json()
    r = client.post(f"/api/review-queue/{sub['id']}/decision", headers=kurator, json={
        "decision": "published", "reason": "",
        "duplicate_resolution": {"kind": "linked", "story_id": full["id"]}})
    assert r.status_code == 200, r.text
    new_id = r.json()["story_id"]

    get = lambda sid: client.get(f"/api/stories/{sid}", params={"count_read": "false"}).json()  # noqa: E731
    assert get(new_id)["related"] == [{"id": full["id"], "title": full["title"], "type": full["type"]}]
    assert new_id in [x["id"] for x in get(full["id"])["related"]]

    client.post(f"/api/stories/{new_id}/takedown", headers=kurator, json={"reason": "uji"})
    assert new_id not in get(full["id"])["related_story_ids"]


def test_duplicate_choice_keeps_needs_revision(client, kurator):
    full, body = _copy_of_published(client)
    sub = client.post("/api/submissions", params={"submit": "true"}, headers=_user(client), json=body).json()
    r = client.post(f"/api/review-queue/{sub['id']}/decision", headers=kurator, json={
        "decision": "needs_revision", "reason": "Tambahkan bagian yang belum ada di kisah terbit",
        "duplicate_resolution": {"kind": "duplicate", "story_id": full["id"]}})
    assert r.status_code == 200 and r.json()["status"] == "needs_revision"
