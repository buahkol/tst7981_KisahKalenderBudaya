# Perbaikan dari docs/SKENARIO-UJI.md (repo aplikasi): foto kiriman (T1), Sorotan dijeda saat acara
# ditinjau ulang (T2), hapus lunak acara (T3, S7), dan batas minggu Sorotan sampai akhir acara (T4).
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import tx
from app.domain import resume_feature, review_urgency, sorotan_window, urgency_sort_key
from app.main import app

BODY = ("Di Kampung Jelekong ada kisah tentang seorang penabuh kendang yang setiap malam Jumat "
        "memainkan irama untuk menenangkan sawah. Warga percaya iramanya membuat padi tumbuh subur "
        "dan hama menjauh, sehingga sampai kini kendang tua itu masih disimpan di balai kampung.")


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
def tok(client):
    def user(email):
        r = client.post("/api/auth/register", json={"email": email, "password": "rahasia-uji",
                                                     "display_name": "Uji Perbaikan"})
        return auth(r.json()["access_token"])
    cur = client.post("/api/auth/login", json={"email": "kurator@test.id", "password": "kurator-rahasia"}).json()
    # Modul tes sebelumnya bisa sudah memenuhi slot Sorotan wilayah Bandung Kota (32.73.xx) yang dipakai di sini
    with tx() as conn:
        conn.execute("UPDATE cultural_events SET featured_until=NULL WHERE region_code LIKE '32.73.%'")
        conn.execute("UPDATE sorotan_orders SET status='cancelled' WHERE status IN "
                     "('awaiting_payment','awaiting_verification')")
    return {"w": user("warga-perbaikan@test.id"), "eo": user("eo-perbaikan@test.id"), "c": auth(cur["access_token"])}


def _published(client, tok, name, region, days=10, duration=0):
    start = date.today() + timedelta(days=days)
    ev = client.post("/api/events/submit", headers=tok["eo"], json={
        "region_code": region, "name": name, "start_date": start.isoformat(),
        "end_date": (start + timedelta(days=duration)).isoformat(),
        "lat": -7.0, "lon": 107.6, "location_text": "Balai Desa", "setting": "outdoor"}).json()
    r = client.post(f"/api/event-queue/{ev['id']}/decision", headers=tok["c"], json={"decision": "published"})
    assert r.status_code == 200, r.text
    return ev["id"]


def _sorot(client, tok, eid, weeks):
    o = client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": weeks})
    assert o.status_code == 201, o.text
    oid = o.json()["id"]
    client.post(f"/api/sorotan-orders/{oid}/paid", headers=tok["eo"], json={"sender_name": "Sanggar Uji"})
    r = client.post(f"/api/sorotan-queue/{oid}/decision", headers=tok["c"], json={"decision": "approved"})
    assert r.status_code == 200, r.text
    return oid


# ---------- T1: foto di kiriman ----------
def test_submission_photo_is_copied_to_story(client, tok):
    base = {"region_code": "32.04.32", "type": "tradisi", "title": "Kendang Berfoto", "body": BODY,
            "oral_knowledge": True}
    # foto harus https dan wajib menyebut pemilik/pembuatnya
    r = client.post("/api/submissions", headers=tok["w"], json={**base, "image_url": "http://contoh.id/a.jpg"})
    assert r.status_code == 422
    r = client.post("/api/submissions?submit=true", headers=tok["w"],
                    json={**base, "image_url": "https://contoh.id/kendang.jpg", "image_credit": "  "})
    assert r.status_code == 422 and any("foto" in e for e in r.json()["detail"]["errors"])

    r = client.post("/api/submissions?submit=true", headers=tok["w"], json={
        **base, "image_url": "https://contoh.id/kendang.jpg", "image_credit": "Warga Jelekong",
        "image_license": "Milik pengirim"})
    assert r.status_code == 201, r.text
    sub = r.json()
    assert sub["image_url"] == "https://contoh.id/kendang.jpg" and sub["image_credit"] == "Warga Jelekong"

    # teks uji sama dengan kisah dari tes lain, jadi kandidat duplikat dinyatakan berbeda
    r = client.post(f"/api/review-queue/{sub['id']}/decision", headers=tok["c"],
                    json={"decision": "published", "duplicate_resolution": {"kind": "distinct"}})
    assert r.status_code == 200, r.text
    story = client.get(f"/api/stories/{r.json()['story_id']}").json()
    assert story["image_url"] == "https://contoh.id/kendang.jpg"
    assert story["image_credit"] == "Warga Jelekong" and story["image_license"] == "Milik pengirim"


def test_photo_can_be_removed_in_revision(client, tok):
    r = client.post("/api/submissions", headers=tok["w"], json={
        "region_code": "32.04.32", "type": "tradisi", "title": "Draf Berfoto", "body": BODY,
        "oral_knowledge": True, "image_url": "https://contoh.id/b.jpg", "image_credit": "Saya"})
    sid = r.json()["id"]
    r = client.patch(f"/api/submissions/{sid}", headers=tok["w"],
                     json={"image_url": None, "image_credit": None, "lat": -6.9, "lon": 107.6})
    assert r.status_code == 200, r.text
    assert r.json()["image_url"] is None and r.json()["location"] == {"lat": -6.9, "lon": 107.6}


# ---------- T4: Sorotan tidak melewati akhir acara ----------
def test_sorotan_weeks_limited_to_event_end(client, tok):
    eid = _published(client, tok, "Acara Singkat", "32.73.01", days=2)
    s = client.get(f"/api/events/{eid}/sorotan", headers=tok["eo"]).json()
    assert s["max_weeks"] == 1 and s["event_end"] == (date.today() + timedelta(days=2)).isoformat()
    r = client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": 4})
    assert r.status_code == 422 and "paling lama 1 minggu" in r.json()["detail"]

    eid2 = _published(client, tok, "Acara Tiga Minggu", "32.73.01", days=15, duration=3)
    assert client.get(f"/api/events/{eid2}/sorotan", headers=tok["eo"]).json()["max_weeks"] == 3


def test_sorotan_window_rules():
    today = date(2026, 12, 9)
    once = {"start_date": "2026-12-11", "end_date": "2026-12-11", "recurrence": "once"}
    assert sorotan_window(once, None, today) == (1, date(2026, 12, 11))
    ended = {"start_date": "2026-12-01", "end_date": "2026-12-05", "recurrence": "once"}
    assert sorotan_window(ended, None, today) == (0, None)
    # sudah disorot sampai 20 Des: perpanjangan mulai 21 Des, acara 11 Des sudah lewat
    assert sorotan_window(once, "2026-12-20", today) == (0, None)
    # acara tahunan yang tahun ini sudah lewat: kemunculan berikutnya tahun depan, dibatasi 4 minggu
    annual = {"start_date": "2025-08-17", "end_date": "2025-08-17", "recurrence": "annual"}
    weeks, end = sorotan_window(annual, None, today)
    assert weeks == 4 and end == date(2027, 8, 17)


# ---------- T2: Sorotan tetap tampil (data lama) selama perubahan ditinjau ----------
def test_sorotan_keeps_showing_while_organizer_edit_is_reviewed(client, tok):
    eid = _published(client, tok, "Acara Diubah", "32.73.02", days=40)
    _sorot(client, tok, eid, 2)
    until = client.get(f"/api/events/{eid}", headers=tok["eo"]).json()["featured_until"]

    r = client.patch(f"/api/events/{eid}", headers=tok["eo"], json={"description": "Deskripsi baru"})
    assert r.status_code == 200, r.text
    ev = r.json()
    assert ev["status"] == "published" and ev["featured"] is True and ev["featured_paused_since"] is None
    feat = {i["id"]: i for i in client.get("/api/events/featured").json()["items"]}
    assert eid in feat and feat[eid]["description"] != "Deskripsi baru"  # versi lama yang tampil

    r = client.post(f"/api/event-queue/{eid}/decision", headers=tok["c"], json={"decision": "published"})
    assert r.status_code == 200, r.text
    ev = client.get(f"/api/events/{eid}", headers=tok["eo"]).json()
    assert ev["description"] == "Deskripsi baru" and ev["featured_until"] == until  # masa Sorotan tidak berubah


def test_legacy_paused_sorotan_still_resumes(client, tok):
    """Acara yang dijeda dengan aturan lama (sebelum pending_changes) tetap dilanjutkan saat disetujui."""
    eid = _published(client, tok, "Acara Jeda Lama", "32.04.08", days=40)
    _sorot(client, tok, eid, 2)
    until = client.get(f"/api/events/{eid}", headers=tok["eo"]).json()["featured_until"]
    paused = (date.today() - timedelta(days=5)).isoformat()
    with tx() as conn:
        conn.execute("UPDATE cultural_events SET status='in_review', featured_paused_since=? WHERE id=?", (paused, eid))
    r = client.post(f"/api/event-queue/{eid}/decision", headers=tok["c"], json={"decision": "published"})
    assert r.status_code == 200, r.text
    ev = client.get(f"/api/events/{eid}", headers=tok["eo"]).json()
    assert ev["featured_paused_since"] is None and ev["featured"] is True
    assert ev["featured_until"] == (date.fromisoformat(until) + timedelta(days=5)).isoformat()


# ---------- Antrean acara: paling mendesak dulu ----------
def _baris(start, end=None, recurrence="once", featured_until=None, paused=None, waiting="2026-12-01T00:00:00+00:00"):
    return {"start_date": start, "end_date": end or start, "recurrence": recurrence, "featured_until": featured_until,
            "featured_paused_since": paused, "pending_since": None, "review_requested_at": waiting,
            "updated_at": waiting}


def test_review_urgency_rules():
    today = date(2026, 12, 10)
    assert review_urgency(_baris("2026-12-13"), None, today)["days_until"] == 3
    assert review_urgency(_baris("2026-12-08", "2026-12-12"), None, today)["days_until"] == 0  # berlangsung
    assert review_urgency(_baris("2026-12-01"), None, today)["days_until"] is None  # sudah lewat
    assert review_urgency(_baris("2025-12-20", recurrence="annual"), None, today)["days_until"] == 10
    # perubahan: diambil yang lebih dekat antara tanggal lama dan baru
    u = review_urgency(_baris("2027-03-01"), {"start_date": "2026-12-15", "end_date": "2026-12-15"}, today)
    assert u["days_until"] == 5
    assert review_urgency(_baris("2027-03-01", featured_until="2026-12-20"), None, today)["featured"] is True
    assert review_urgency(_baris("2027-03-01", featured_until="2026-12-01", paused="2026-11-28"), None,
                          today)["featured"] is True  # dijeda aturan lama

    k = lambda b: urgency_sort_key(review_urgency(b, None, today))
    sorotan = k(_baris("2027-05-01", featured_until="2026-12-30", waiting="2026-12-09T00:00:00+00:00"))
    dekat = k(_baris("2026-12-12", waiting="2026-12-09T00:00:00+00:00"))
    agak_dekat = k(_baris("2026-12-20", waiting="2026-12-01T00:00:00+00:00"))
    jauh_lama = k(_baris("2027-05-01", waiting="2026-11-01T00:00:00+00:00"))
    jauh_baru = k(_baris("2027-04-01", waiting="2026-12-05T00:00:00+00:00"))
    assert sorted([jauh_baru, jauh_lama, agak_dekat, dekat, sorotan]) == [sorotan, dekat, agak_dekat, jauh_lama, jauh_baru]


def test_event_queue_sorted_by_urgency(client, tok):
    def ajukan(name, days):
        start = (date.today() + timedelta(days=days)).isoformat()
        return client.post("/api/events/submit", headers=tok["eo"], json={
            "region_code": "32.17.04", "name": name, "start_date": start, "end_date": start,
            "lat": -7.0, "lon": 107.6, "location_text": "Balai Desa", "setting": "outdoor"}).json()["id"]
    sorot = _published(client, tok, "Urut Sorotan", "32.17.04", days=60)
    _sorot(client, tok, sorot, 1)
    jauh, dekat = ajukan("Urut Jauh", 90), ajukan("Urut Dekat", 3)
    client.patch(f"/api/events/{sorot}", headers=tok["eo"], json={"description": "Ubah sedikit"})
    try:
        items = client.get("/api/event-queue", headers=tok["c"]).json()["items"]
        urut = [i["id"] for i in items if i["id"] in {sorot, jauh, dekat}]
        assert urut == [sorot, dekat, jauh]
        by = {i["id"]: i for i in items}
        assert by[sorot]["review_kind"] == "edit" and by[sorot]["urgency"]["featured"] is True
        assert by[dekat]["review_kind"] == "new" and by[dekat]["urgency"]["days_until"] == 3
        # mengubah acara yang sedang menunggu tidak melemparnya ke belakang antrean
        sebelum = by[jauh]["urgency"]["waiting_since"]
        client.patch(f"/api/events/{jauh}", headers=tok["eo"], json={"location_text": "Balai Desa Baru"})
        q = {i["id"]: i for i in client.get("/api/event-queue", headers=tok["c"]).json()["items"]}
        assert q[jauh]["urgency"]["waiting_since"] == sebelum
    finally:
        for eid in (jauh, dekat):
            client.post(f"/api/event-queue/{eid}/decision", headers=tok["c"], json={"decision": "rejected", "reason": "uji"})
        client.post(f"/api/event-queue/{sorot}/decision", headers=tok["c"], json={"decision": "rejected", "reason": "uji"})


def test_resume_feature_rules():
    today = date(2026, 12, 20)
    # dijeda 10 Des dengan sisa sampai 16 Des (7 hari): lanjut 20-26 Des
    assert resume_feature("2026-12-16", "2026-12-10", today) == "2026-12-26"
    # Sorotan sudah habis sebelum dijeda: tidak ada yang dikembalikan
    assert resume_feature("2026-12-05", "2026-12-10", today) == "2026-12-05"
    # disetujui di hari yang sama: masa tidak berubah
    assert resume_feature("2026-12-26", "2026-12-20", today) == "2026-12-26"
    assert resume_feature(None, None, today) is None


# ---------- T3 + S7: hapus lunak ----------
def test_soft_delete_keeps_orders_and_tells_partners(client, tok):
    eid = _published(client, tok, "Acara Dihapus", "32.73.03", days=30)
    paid = _sorot(client, tok, eid, 1)
    pending = client.post(f"/api/events/{eid}/sorotan-orders", headers=tok["eo"], json={"weeks": 1}).json()
    mitra = {"X-API-Key": client.post("/api/partner-keys", headers=tok["c"], json={"partner": "Mitra Uji"}).json()["key"]}
    seq = max([0] + [e["seq"] for e in client.get("/api/feed?limit=200", headers=mitra).json()["items"]])

    assert client.delete(f"/api/events/{eid}", headers=tok["c"]).status_code == 204
    # acara hilang di mana-mana
    assert client.get(f"/api/events/{eid}", headers=tok["c"]).status_code == 404
    assert client.delete(f"/api/events/{eid}", headers=tok["c"]).status_code == 404
    assert all(e["id"] != eid for e in client.get("/api/events/mine", headers=tok["eo"]).json()["items"])
    # pesanan dan bukti bayar tetap ada; yang belum dibayar dibatalkan
    orders = {o["id"]: o for o in client.get("/api/me/sorotan-orders", headers=tok["eo"]).json()["items"]}
    assert orders[paid]["status"] == "approved" and orders[paid]["amount"] > 0
    assert orders[pending["id"]]["status"] == "cancelled"
    # mitra diberi tahu lewat feed
    new = client.get(f"/api/feed?since={seq}", headers=mitra).json()["items"]
    assert any(e["type"] == "EventUnpublished" and e["payload"] == {
        "event_id": eid, "region_code": "32.73.03", "reason": "deleted"} for e in new)
