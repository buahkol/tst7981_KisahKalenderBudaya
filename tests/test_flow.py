# Variabel lingkungan uji diset di tests/conftest.py
import pytest
from fastapi.testclient import TestClient

from app import ai
from app.config import settings
from app.main import app

OPERATOR = {"X-API-Key": "kunci-operator-uji"}  # API_KEYS di conftest.py

BODY = ("Di Kampung Jelekong ada kisah tentang seorang penabuh kendang yang setiap malam Jumat "
        "memainkan irama untuk menenangkan sawah. Warga percaya iramanya membuat padi tumbuh subur "
        "dan hama menjauh, sehingga sampai kini kendang tua itu masih disimpan di balai kampung.")


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def tokens(client):
    r = client.post("/api/auth/register", json={"email": "warga@test.id", "password": "warga-rahasia",
                                                 "display_name": "Warga Jelekong", "home_region_code": "32.04.32"})
    assert r.status_code == 201, r.text
    contrib = r.json()["access_token"]
    cur = client.post("/api/auth/login", json={"email": "kurator@test.id", "password": "kurator-rahasia"}).json()
    return {"contrib": contrib, "curator": cur["access_token"]}


def test_health_and_seed(client):
    h = client.get("/health").json()
    assert h["stories"] >= 15 and h["events"] >= 10
    regs = client.get("/api/regions").json()["items"]
    assert sum(len(r["region_codes"]) for r in regs) == 77


def test_submission_validation(client, tokens):
    r = client.post("/api/submissions?submit=true", headers=auth(tokens["contrib"]),
                    json={"region_code": "32.04.32", "type": "legenda", "title": "Pendek", "body": "terlalu pendek"})
    assert r.status_code == 422
    errors = r.json()["detail"]["errors"]
    assert any("150" in e for e in errors) and any("sumber" in e for e in errors)


def test_full_flow_without_ai(client, tokens):
    r = client.post("/api/submissions?submit=true", headers=auth(tokens["contrib"]),
                    json={"region_code": "32.04.32", "type": "legenda", "title": "Kendang Penenang Sawah",
                          "body": BODY, "oral_knowledge": True, "lat": -7.0, "lon": 107.65})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    sub = client.get(f"/api/submissions/{sid}", headers=auth(tokens["contrib"])).json()
    assert sub["status"] == "in_review"
    assert sub["ai_status"] == "failed" and sub["ai_assist"]["engine"] == "none"  # tetap masuk antrian manual

    # kontributor tidak boleh membuka antrian
    assert client.get("/api/review-queue", headers=auth(tokens["contrib"])).status_code == 403
    queue = client.get("/api/review-queue", headers=auth(tokens["curator"])).json()["items"]
    assert any(i["id"] == sid for i in queue)

    # alasan wajib untuk minta revisi
    r = client.post(f"/api/review-queue/{sid}/decision", headers=auth(tokens["curator"]),
                    json={"decision": "needs_revision"})
    assert r.status_code == 422
    r = client.post(f"/api/review-queue/{sid}/decision", headers=auth(tokens["curator"]),
                    json={"decision": "needs_revision", "reason": "Tambahkan nama narasumber"})
    assert r.json()["status"] == "needs_revision"

    r = client.patch(f"/api/submissions/{sid}", headers=auth(tokens["contrib"]),
                     json={"sources": [{"kind": "wawancara_warga", "url_or_ref": "Abah Odin, 2026"}]})
    assert r.json()["status"] == "draft"
    assert client.post(f"/api/submissions/{sid}/submit", headers=auth(tokens["contrib"])).json()["status"] == "in_review"

    r = client.post(f"/api/review-queue/{sid}/decision", headers=auth(tokens["curator"]),
                    json={"decision": "published", "summary": "Kendang tua penenang sawah di Jelekong."})
    assert r.status_code == 200, r.text
    story_id = r.json()["story_id"]

    story = client.get(f"/api/stories/{story_id}").json()
    assert story["local_label"] is True and story["origin"] == "community"
    assert story["read_count_7d"] == 1

    client.post(f"/api/stories/{story_id}/save", headers=auth(tokens["contrib"]))
    client.post(f"/api/stories/{story_id}/save", headers=auth(tokens["contrib"]))  # idempoten
    story = client.get(f"/api/stories/{story_id}?count_read=false").json()
    assert story["save_count"] == 1 and story["popularity"] == 1 + 3 * 1

    near = client.get("/api/stories/nearby?lat=-7.0&lon=107.65&radius_km=3").json()["items"]
    assert any(i["id"] == story_id for i in near)
    saved = client.get("/api/me/saved", headers=auth(tokens["contrib"])).json()["items"]
    assert saved[0]["id"] == story_id


def test_ai_assist_and_duplicate_rule(client, tokens, monkeypatch):
    async def fake_chat(base_url, model, key, timeout, title, body):
        return {"tidied_body": body.replace("tendang", "menendang"), "summary": "Ringkasan uji.", "flags": []}

    monkeypatch.setattr(settings, "llm_base_url", "http://laptop:8080/v1")
    monkeypatch.setattr(ai, "_chat", fake_chat)
    body = ("Sangkuriang jatuh cinta kepada Dayang Sumbi dan diminta membendung Citarum serta membuat perahu "
            "dalam satu malam. Dayang Sumbi membuat ayam berkokok sehingga Sangkuriang gagal, lalu ia tendang "
            "perahu itu hingga tertelungkup menjadi Gunung Tangkuban Parahu.")
    r = client.post("/api/submissions?submit=true", headers=auth(tokens["contrib"]),
                    json={"region_code": "32.17.02", "type": "legenda", "title": "Asal Tangkuban Parahu",
                          "body": body, "sources": [{"kind": "buku", "url_or_ref": "Cerita Rakyat Priangan"}]})
    sid = r.json()["id"]
    sub = client.get(f"/api/submissions/{sid}", headers=auth(tokens["curator"])).json()
    assert sub["ai_assist"]["engine"] == "local"
    dups = sub["ai_assist"]["duplicate_candidates"]
    assert dups and dups[0]["story_id"] == "sty_seed01"

    r = client.post(f"/api/review-queue/{sid}/decision", headers=auth(tokens["curator"]),
                    json={"decision": "published"})
    assert r.status_code == 422  # duplikat wajib diputuskan
    r = client.post(f"/api/review-queue/{sid}/decision", headers=auth(tokens["curator"]),
                    json={"decision": "published", "reason": "duplikat",
                          "duplicate_resolution": {"kind": "duplicate", "story_id": "sty_seed01"}})
    assert r.json()["status"] == "rejected"


def test_daily_limit(client):
    r = client.post("/api/auth/register", json={"email": "rajin@test.id", "password": "rajin-rahasia",
                                                 "display_name": "Rajin"})
    tok = r.json()["access_token"]
    payload = {"region_code": "32.73.19", "type": "kuliner", "title": "Kisah", "body": BODY, "oral_knowledge": True}
    codes = [client.post("/api/submissions?submit=true", headers=auth(tok), json=payload).status_code
             for _ in range(6)]
    assert codes[:5] == [201] * 5 and codes[5] == 429


def test_events(client, tokens):
    r = client.get("/api/events?from=2027-04-01&to=2027-04-30&region_code=32.73.19").json()
    kaa = [i for i in r["items"] if "Asia Afrika" in i["name"]]
    assert kaa and kaa[0]["start_date"] == "2027-04-24" and kaa[0]["date_confirmed"] is False
    big = client.get("/api/events?from=2026-01-01&to=2026-12-31&min_attendance=20000").json()["items"]
    assert all(i["expected_attendance"] >= 20000 for i in big)

    ev = {"region_code": "32.17.01", "name": "Festival Uji", "start_date": "2026-12-01", "end_date": "2026-12-02",
          "lat": -6.81, "lon": 107.61, "location_text": "Lembang", "setting": "outdoor", "expected_attendance": 100}
    assert client.post("/api/events", headers=auth(tokens["contrib"]), json=ev).status_code == 403
    r = client.post("/api/events", headers=auth(tokens["curator"]), json=ev)
    assert r.status_code == 201
    near = client.get("/api/events?lat=-6.81&lon=107.61&radius_km=2&from=2026-11-25&to=2026-12-31").json()["items"]
    assert near[0]["name"] == "Festival Uji"
    assert any(i["type"] == "EventScheduled" for i in client.get("/api/feed", headers=OPERATOR).json()["items"])


def test_authenticated_requests_survive_thread_switches(client, tokens):
    # Layar Profil memanggil beberapa endpoint sekaligus. get_db, current_user dan endpoint berjalan di
    # thread pool, jadi satu koneksi berpindah thread; dulu ini memicu
    # "SQLite objects created in a thread can only be used in that same thread" -> HTTP 500 acak.
    from concurrent.futures import ThreadPoolExecutor
    h = auth(tokens["curator"])
    paths = ["/api/me/saved", "/api/review-queue", "/api/submissions"] * 20
    with ThreadPoolExecutor(8) as ex:
        codes = list(ex.map(lambda p: client.get(p, headers=h).status_code, paths))
    assert codes == [200] * len(paths)


def _ev(name, region_code="32.17.01", **kw):
    return {"region_code": region_code, "name": name, "start_date": "2026-12-20", "end_date": "2026-12-20",
            "lat": -6.81, "lon": 107.61, "location_text": "Lembang", "setting": "outdoor",
            "expected_attendance": 50000, **kw}


def test_event_listing_by_user(client, tokens):
    u, c = auth(tokens["contrib"]), auth(tokens["curator"])
    r = client.post("/api/events/submit", headers=u, json=_ev("Gelar Seni Lembang"))
    assert r.status_code == 201, r.text
    ev = r.json()
    assert ev["status"] == "in_review" and ev["featured"] is False

    # belum disetujui: tidak tampil di kalender, detail, maupun feed mitra
    win = "from=2026-12-01&to=2026-12-31"
    assert all(i["id"] != ev["id"] for i in client.get(f"/api/events?{win}").json()["items"])
    assert client.get(f"/api/events/{ev['id']}").status_code == 404
    assert client.get(f"/api/events/{ev['id']}", headers=u).json()["status"] == "in_review"
    feed = client.get("/api/feed?limit=200", headers=OPERATOR).json()["items"]
    assert all(i["payload"].get("event_id") != ev["id"] for i in feed)

    # hanya kurator yang memutuskan; alasan wajib saat menolak
    assert client.get("/api/event-queue", headers=u).status_code == 403
    assert any(i["id"] == ev["id"] for i in client.get("/api/event-queue", headers=c).json()["items"])
    dec = f"/api/event-queue/{ev['id']}/decision"
    assert client.post(dec, headers=c, json={"decision": "rejected"}).status_code == 422

    # kurator menetapkan angka pengunjung yang dipakai SIGAP
    r = client.post(dec, headers=c, json={"decision": "published", "expected_attendance": 2000})
    assert r.status_code == 200 and r.json()["expected_attendance"] == 2000
    assert client.post(dec, headers=c, json={"decision": "published"}).status_code == 409
    items = client.get(f"/api/events?{win}").json()["items"]
    assert any(i["id"] == ev["id"] and i["featured"] is False for i in items)
    feed = client.get("/api/feed?limit=200", headers=OPERATOR).json()["items"]
    assert any(i["payload"].get("event_id") == ev["id"] for i in feed)

    mine = client.get("/api/events/mine", headers=u).json()["items"]
    assert mine[0]["id"] == ev["id"] and mine[0]["status"] == "published"


def test_event_rejected_and_pending_limit(client):
    r = client.post("/api/auth/register", json={"email": "eo@test.id", "password": "eo-rahasia1",
                                                 "display_name": "EO Uji"})
    u = auth(r.json()["access_token"])
    cur = auth(client.post("/api/auth/login", json={"email": "kurator@test.id",
                                                    "password": "kurator-rahasia"}).json()["access_token"])
    ids = [client.post("/api/events/submit", headers=u, json=_ev(f"Acara {i}")).json()["id"] for i in range(5)]
    assert client.post("/api/events/submit", headers=u, json=_ev("Acara 6")).status_code == 429
    r = client.post(f"/api/event-queue/{ids[0]}/decision", headers=cur,
                    json={"decision": "rejected", "reason": "Tanggal acara tidak bisa dipastikan"})
    assert r.json()["status"] == "rejected" and r.json()["review_note"].startswith("Tanggal")
    assert client.post("/api/events/submit", headers=u, json=_ev("Acara 6")).status_code == 201
    # bersihkan antrean supaya tes lain tidak terpengaruh
    for i in ids[1:]:
        client.post(f"/api/event-queue/{i}/decision", headers=cur, json={"decision": "rejected", "reason": "uji"})


def test_featured_slots(client, tokens):
    from datetime import date, timedelta
    c = auth(tokens["curator"])
    # Kecamatan 32.73.01 (Sukasari) ada di wilayah budaya Bandung Kota
    ids = [client.post("/api/events", headers=c, json=_ev(f"Sorotan {i}", "32.73.01")).json()["id"] for i in range(4)]

    pending = client.post("/api/events/submit", headers=auth(tokens["contrib"]), json=_ev("Belum Terbit")).json()
    assert client.post(f"/api/events/{pending['id']}/feature", headers=c, json={"weeks": 1}).status_code == 409
    assert client.post(f"/api/events/{ids[0]}/feature", headers=auth(tokens["contrib"]),
                       json={"weeks": 1}).status_code == 403

    r = client.post(f"/api/events/{ids[0]}/feature", headers=c, json={"weeks": 1})
    assert r.status_code == 200
    first_until = date.fromisoformat(r.json()["featured_until"])
    assert r.json()["featured"] is True and first_until == date.today() + timedelta(days=6)
    for i in ids[1:3]:
        assert client.post(f"/api/events/{i}/feature", headers=c, json={"weeks": 1}).status_code == 200
    # slot ke-4 di wilayah yang sama ditolak, tapi memperpanjang Sorotan yang aktif tetap boleh
    assert client.post(f"/api/events/{ids[3]}/feature", headers=c, json={"weeks": 1}).status_code == 409
    r = client.post(f"/api/events/{ids[0]}/feature", headers=c, json={"weeks": 2})
    assert date.fromisoformat(r.json()["featured_until"]) == first_until + timedelta(days=14)

    items = client.get("/api/events?from=2026-12-01&to=2026-12-31&region_code=32.73.01").json()["items"]
    assert sum(i["featured"] for i in items) == 3
    assert [i["start_date"] for i in items] == sorted(i["start_date"] for i in items)  # urutan API tetap netral


def test_edit_profile(client):
    r = client.post("/api/auth/register", json={"email": "profil@test.id", "password": "profil-rahasia",
                                                 "display_name": "Nama Lama"})
    assert r.status_code == 201, r.text
    h = auth(r.json()["access_token"])

    assert client.patch("/api/me", json={"display_name": "Baru"}).status_code == 401
    r = client.patch("/api/me", headers=h, json={"display_name": "  Nama Baru  ", "home_region_code": "32.04.32"})
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "Nama Baru" and r.json()["home_region_code"] == "32.04.32"
    assert client.get("/api/me", headers=h).json()["display_name"] == "Nama Baru"

    # field yang tidak dikirim tidak berubah; null menghapus wilayah, tapi tidak untuk nama
    r = client.patch("/api/me", headers=h, json={"home_region_code": None})
    assert r.json()["home_region_code"] is None and r.json()["display_name"] == "Nama Baru"
    assert client.patch("/api/me", headers=h, json={"display_name": None}).status_code == 422
    assert client.patch("/api/me", headers=h, json={"display_name": " a "}).status_code == 422
    assert client.patch("/api/me", headers=h, json={"home_region_code": "99.99.99"}).status_code == 422
    # peran dan email tidak bisa diubah lewat endpoint ini
    r = client.patch("/api/me", headers=h, json={"role": "curator", "email": "x@test.id"})
    assert r.status_code == 200 and r.json()["role"] == "contributor" and r.json()["email"] == "profil@test.id"


def test_change_password(client):
    r = client.post("/api/auth/register", json={"email": "sandi@test.id", "password": "sandi-lama-1",
                                                 "display_name": "Ganti Sandi"})
    h = auth(r.json()["access_token"])

    body = {"old_password": "salah-sekali", "new_password": "sandi-baru-1"}
    assert client.post("/api/me/password", headers=h, json=body).status_code == 403
    body = {"old_password": "sandi-lama-1", "new_password": "pendek"}
    assert client.post("/api/me/password", headers=h, json=body).status_code == 422
    body = {"old_password": "sandi-lama-1", "new_password": "sandi-lama-1"}
    assert client.post("/api/me/password", headers=h, json=body).status_code == 422
    body = {"old_password": "sandi-lama-1", "new_password": "sandi-baru-1"}
    r = client.post("/api/me/password", headers=h, json=body)
    assert r.status_code == 200, r.text
    h_baru = auth(r.json()["access_token"])  # token baru untuk perangkat yang sedang dipakai

    login = lambda pw: client.post("/api/auth/login", json={"email": "sandi@test.id", "password": pw})
    assert login("sandi-lama-1").status_code == 401
    assert login("sandi-baru-1").status_code == 200
    assert client.get("/api/me", headers=h_baru).status_code == 200
    # token lama (sesi di perangkat lain) tidak berlaku lagi
    r = client.get("/api/me", headers=h)
    assert r.status_code == 401 and "kata sandi diganti" in r.json()["detail"]
    # token dari login sesudah ganti sandi tetap berlaku; ganti lagi mencabutnya juga
    h_login = auth(login("sandi-baru-1").json()["access_token"])
    assert client.get("/api/me", headers=h_login).status_code == 200
    body = {"old_password": "sandi-baru-1", "new_password": "sandi-baru-2"}
    assert client.post("/api/me/password", headers=h_baru, json=body).status_code == 200
    assert client.get("/api/me", headers=h_login).status_code == 401
