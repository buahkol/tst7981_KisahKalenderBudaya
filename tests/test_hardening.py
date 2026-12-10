# Regresi untuk celah yang ditemukan saat audit (Des 2026). Variabel lingkungan uji ada di conftest.py.
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import ai
from app.config import Settings, check_settings
from app.db import tx
from app.main import app, resume_ai_jobs

OPERATOR = {"X-API-Key": "kunci-operator-uji"}  # API_KEYS di conftest.py

BODY = ("Di Kampung Jelekong ada kisah tentang seorang penabuh kendang yang setiap malam Jumat "
        "memainkan irama untuk menenangkan sawah. Warga percaya iramanya membuat padi tumbuh subur "
        "dan hama menjauh, sehingga sampai kini kendang tua itu masih disimpan di balai kampung.")


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def tok(client):
    r = client.post("/api/auth/register", json={"email": "keras@test.id", "password": "keras-rahasia",
                                                 "display_name": "Uji Keras"})
    cur = client.post("/api/auth/login", json={"email": "kurator@test.id", "password": "kurator-rahasia"}).json()
    return {"u": auth(r.json()["access_token"]), "c": auth(cur["access_token"]), "cur_id": cur["user"]["id"]}


def _ev(**kw):
    return {"region_code": "32.17.01", "name": "Acara Uji", "start_date": "2027-01-10", "end_date": "2027-01-10",
            "lat": -6.81, "lon": 107.61, "location_text": "Lembang", "setting": "outdoor", **kw}


@pytest.mark.parametrize("secret,pw,ok", [
    ("", "password-panjang", False),
    ("dev-secret-ganti-di-env", "password-panjang", False),
    ("ganti-dengan-openssl-rand-hex-32", "password-panjang", False),
    ("x" * 32, "ganti-password-kurator", False),
    ("x" * 32, "pendek", False),
    ("x" * 32, "password-panjang", True),
])
def test_insecure_settings_refused(monkeypatch, secret, pw, ok):
    monkeypatch.setenv("JWT_SECRET", secret)
    monkeypatch.setenv("BOOTSTRAP_CURATOR_EMAIL", "k@x.id")
    monkeypatch.setenv("BOOTSTRAP_CURATOR_PASSWORD", pw)
    if ok:
        check_settings(Settings())
    else:
        with pytest.raises(RuntimeError):
            check_settings(Settings())


@pytest.mark.parametrize("q", ['a"b', '"', '""', '"sangkuriang', 'kendang "tua'])
def test_search_with_quotes_does_not_crash(client, q):
    assert client.get("/api/stories", params={"q": q}).status_code == 200


def test_search_still_finds_words(client):
    assert client.get("/api/stories", params={"q": '"Sangkuriang"'}).json()["total"] >= 1


def test_register_validation(client):
    base = {"password": "password1", "display_name": "Abc"}
    assert client.post("/api/auth/register", json={**base, "email": "aaaaa"}).status_code == 422
    assert client.post("/api/auth/register", json={**base, "email": "z@x.id", "display_name": "   "}).status_code == 422
    r = client.post("/api/auth/register", json={**base, "email": "  Besar@X.ID "})
    assert r.status_code == 201 and r.json()["user"]["email"] == "besar@x.id"


@pytest.mark.parametrize("field", ["title", "type", "body", "oral_knowledge", "sources", "region_code"])
def test_submission_patch_null_is_422(client, tok, field):
    sid = client.post("/api/submissions", headers=tok["u"], json={
        "region_code": "32.73.09", "type": "legenda", "title": "Judul", "body": BODY, "oral_knowledge": True}).json()["id"]
    assert client.patch(f"/api/submissions/{sid}", headers=tok["u"], json={field: None}).status_code == 422
    # lat/lon memang boleh dikosongkan
    assert client.patch(f"/api/submissions/{sid}", headers=tok["u"], json={"lat": None, "lon": None}).status_code == 200


def test_event_url_scheme_and_patch_nulls(client, tok):
    for bad in ("javascript:alert(document.domain)", "intent://x#Intent;end", "ftp://x"):
        assert client.post("/api/events/submit", headers=tok["u"], json=_ev(source_url=bad)).status_code == 422
    r = client.post("/api/events", headers=tok["c"], json=_ev(source_url="https://contoh.id/acara"))
    assert r.status_code == 201
    eid = r.json()["id"]
    for field in ("name", "start_date", "setting", "lat"):
        assert client.patch(f"/api/events/{eid}", headers=tok["c"], json={field: None}).status_code == 422
    assert client.patch(f"/api/events/{eid}", headers=tok["c"], json={"source_url": "javascript:x"}).status_code == 422
    assert client.patch(f"/api/events/{eid}", headers=tok["c"], json={"source_url": None}).json()["source_url"] is None
    assert client.delete(f"/api/events/{eid}", headers=tok["c"]).status_code == 204
    assert client.delete(f"/api/events/{eid}", headers=tok["c"]).status_code == 404


def test_event_date_sanity(client, tok):
    for kw in ({"start_date": "1900-01-01", "end_date": "1900-01-01"},
               {"start_date": "2027-01-01", "end_date": "9999-12-31"},
               {"start_date": "2027-01-01", "end_date": "2027-06-01", "recurrence": "annual"}):
        assert client.post("/api/events/submit", headers=tok["u"], json=_ev(**kw)).status_code == 422


def test_curator_cannot_change_own_role(client, tok):
    r = client.post(f"/api/users/{tok['cur_id']}/role", params={"role": "contributor"}, headers=tok["c"])
    assert r.status_code == 409
    assert client.get("/api/me", headers=tok["c"]).json()["role"] == "curator"


def test_health_hides_engine_error(client):
    ai.last_engine_status.update(engine="local", at="x", error="ConnectError: http://100.1.2.3:8090/v1 refused")
    last = client.get("/health").json()["ai"]["last"]
    assert last == {"engine": "local", "at": "x", "ok": False}


def test_read_counted_once_per_reader_per_day(client, tok):
    sid = client.get("/api/stories?limit=1").json()["items"][0]["id"]
    before = client.get(f"/api/stories/{sid}", headers=tok["u"]).json()["read_count_7d"]
    for _ in range(3):
        again = client.get(f"/api/stories/{sid}", headers=tok["u"]).json()["read_count_7d"]
    assert again == before


def test_get_db_commits_before_response():
    # Dengan scope bawaan "request", FastAPI menjalankan commit di get_db SETELAH respons terkirim.
    # TestClient menunggu seluruh siklus selesai sehingga tidak bisa melihat bedanya, jadi yang dicek
    # di sini strukturnya: setiap pemakaian get_db di semua route harus scope="function".
    from fastapi.routing import APIRoute

    from app.db import get_db
    from app.routers import account, archive, calendar, curation, sorotan

    def walk(dep, path):
        for sub in dep.dependencies:
            if sub.call is get_db:
                yield path, sub.scope
            yield from walk(sub, path)

    routes = [r for m in (account, archive, calendar, curation, sorotan) for r in m.router.routes if isinstance(r, APIRoute)]
    found = [x for r in routes for x in walk(r.dependant, r.path)]
    assert found, "tidak ada route yang memakai get_db?"
    wrong = sorted({p for p, scope in found if scope != "function"})
    assert not wrong, f"get_db tanpa scope='function' di: {wrong}"


def test_linked_requires_existing_story_and_takedown(client, tok, monkeypatch):
    sub = client.post("/api/submissions?submit=true", headers=tok["u"], json={
        "region_code": "32.04.32", "type": "legenda", "title": "Kendang Penjaga Sawah Versi Lain",
        "body": BODY, "oral_knowledge": True}).json()
    with tx() as conn:  # paksa ada kandidat duplikat supaya duplicate_resolution wajib
        conn.execute("UPDATE story_submissions SET ai_assist=? WHERE id=?",
                     ('{"duplicate_candidates": [{"story_id": "x"}]}', sub["id"]))
    dec = f"/api/review-queue/{sub['id']}/decision"
    bad = {"decision": "published", "duplicate_resolution": {"kind": "linked", "story_id": "sty_tidak_ada"}}
    assert client.post(dec, headers=tok["c"], json=bad).status_code == 422
    linked = client.get("/api/stories?limit=1").json()["items"][0]["id"]
    r = client.post(dec, headers=tok["c"], json={"decision": "published",
                                                 "duplicate_resolution": {"kind": "linked", "story_id": linked}})
    assert r.status_code == 200, r.text
    story_id = r.json()["story_id"]

    assert client.post(f"/api/stories/{story_id}/takedown", headers=tok["u"], json={"reason": "uji"}).status_code == 403
    r = client.post(f"/api/stories/{story_id}/takedown", headers=tok["c"], json={"reason": "Memuat alamat rumah"})
    assert r.status_code == 200
    assert client.get(f"/api/stories/{story_id}").status_code == 404
    mine = client.get(f"/api/submissions/{sub['id']}", headers=tok["u"]).json()
    assert mine["status"] == "rejected" and "alamat rumah" in mine["review"]["reason"]
    assert any(i["type"] == "StoryUnpublished" for i in client.get("/api/feed?limit=200", headers=OPERATOR).json()["items"])


def test_stuck_ai_jobs_resume_after_restart(client, tok):
    sub = client.post("/api/submissions?submit=true", headers=tok["u"], json={
        "region_code": "32.73.09", "type": "tradisi", "title": "Kiriman Macet", "body": BODY,
        "oral_knowledge": True}).json()
    with tx() as conn:  # seolah server mati saat AI sedang berjalan
        conn.execute("UPDATE story_submissions SET ai_status='running', ai_assist=NULL WHERE id=?", (sub["id"],))
    asyncio.run(resume_ai_jobs())
    got = client.get(f"/api/submissions/{sub['id']}", headers=tok["c"]).json()
    assert got["ai_status"] in {"done", "failed"} and got["ai_assist"] is not None


def test_ai_crash_marks_failed(client, tok, monkeypatch):
    sub = client.post("/api/submissions", headers=tok["u"], json={
        "region_code": "32.73.09", "type": "tradisi", "title": "AI Crash", "body": BODY, "oral_knowledge": True}).json()
    with tx() as conn:
        conn.execute("UPDATE story_submissions SET status='in_review', ai_status='queued' WHERE id=?", (sub["id"],))

    def boom(*a, **k):
        raise RuntimeError("db rusak")
    monkeypatch.setattr(ai, "find_duplicates", boom)
    asyncio.run(ai.run_assist(sub["id"]))
    assert client.get(f"/api/submissions/{sub['id']}", headers=tok["c"]).json()["ai_status"] == "failed"


def test_organizer_edit_waits_for_review_while_old_version_stays(client, tok):
    other = auth(client.post("/api/auth/register", json={"email": "eo2@test.id", "password": "eo2-rahasia",
                                                          "display_name": "EO Lain"}).json()["access_token"])
    ev = client.post("/api/events/submit", headers=tok["u"], json=_ev(name="Pentas Milik EO")).json()
    eid = ev["id"]
    assert ev["created_by"]

    # masih in_review: boleh diubah, tetap in_review; orang lain tidak boleh tahu acaranya ada
    r = client.patch(f"/api/events/{eid}", headers=tok["u"], json={"location_text": "Gedung A"})
    assert r.status_code == 200 and r.json()["status"] == "in_review"
    assert client.patch(f"/api/events/{eid}", headers=other, json={"name": "Dibajak"}).status_code == 404

    client.post(f"/api/event-queue/{eid}/decision", headers=tok["c"],
                json={"decision": "published", "expected_attendance": 300})
    assert client.patch(f"/api/events/{eid}", headers=other, json={"name": "Dibajak"}).status_code == 403

    # sudah terbit: perubahan dari penyelenggara disimpan terpisah, versi lama tetap tampil
    lama = client.get(f"/api/events/{eid}").json()
    r = client.patch(f"/api/events/{eid}", headers=tok["u"], json={"start_date": "2027-01-11",
                                                                    "end_date": "2027-01-11"})
    assert r.status_code == 200 and r.json()["status"] == "published"
    assert r.json()["pending_changes"] == {"start_date": "2027-01-11", "end_date": "2027-01-11"}
    publik = client.get(f"/api/events/{eid}").json()
    assert publik["start_date"] == lama["start_date"] and "pending_changes" not in publik
    assert not any(i["type"] == "EventUnpublished" and i["payload"]["event_id"] == eid
                   for i in client.get("/api/feed?limit=200", headers=OPERATOR).json()["items"])
    q = {i["id"]: i for i in client.get("/api/event-queue", headers=tok["c"]).json()["items"]}
    assert q[eid]["review_kind"] == "edit"

    # mengubah lagi menggabungkan perubahan; mengembalikan ke nilai lama menghapusnya dari daftar
    r = client.patch(f"/api/events/{eid}", headers=tok["u"], json={"location_text": "Gedung C"})
    assert set(r.json()["pending_changes"]) == {"start_date", "end_date", "location_text"}
    r = client.patch(f"/api/events/{eid}", headers=tok["u"], json={"location_text": lama["location_text"]})
    assert set(r.json()["pending_changes"]) == {"start_date", "end_date"}

    # disetujui -> perubahan diterapkan; perubahan oleh kurator langsung berlaku tanpa tinjauan
    client.post(f"/api/event-queue/{eid}/decision", headers=tok["c"], json={"decision": "published"})
    ev = client.get(f"/api/events/{eid}", headers=tok["u"]).json()
    assert ev["start_date"] == "2027-01-11" and ev["pending_changes"] is None
    r = client.patch(f"/api/events/{eid}", headers=tok["c"], json={"location_text": "Gedung B"})
    assert r.json()["status"] == "published" and r.json()["location_text"] == "Gedung B"
    win = "from=2027-01-01&to=2027-01-31"
    assert any(i["id"] == eid for i in client.get(f"/api/events?{win}").json()["items"])

    # ditolak -> perubahan dibuang, acara tetap dengan data lama, alasan sampai ke penyelenggara
    client.patch(f"/api/events/{eid}", headers=tok["u"], json={"name": "Nama Asal-asalan"})
    r = client.post(f"/api/event-queue/{eid}/decision", headers=tok["c"],
                    json={"decision": "rejected", "reason": "Nama tidak sesuai"})
    assert r.status_code == 200, r.text
    ev = client.get(f"/api/events/{eid}", headers=tok["u"]).json()
    assert ev["status"] == "published" and ev["name"] == "Pentas Milik EO" and ev["pending_changes"] is None
    assert ev["review_note"] == "Nama tidak sesuai"
    assert client.post(f"/api/event-queue/{eid}/decision", headers=tok["c"],
                       json={"decision": "published"}).status_code == 409

    # acara yang ditolak bisa diperbaiki dan otomatis diajukan ulang
    ev2 = client.post("/api/events/submit", headers=tok["u"], json=_ev(name="Acara Ditolak")).json()["id"]
    client.post(f"/api/event-queue/{ev2}/decision", headers=tok["c"], json={"decision": "rejected", "reason": "x"})
    r = client.patch(f"/api/events/{ev2}", headers=tok["u"], json={"name": "Acara Diperbaiki"})
    assert r.json()["status"] == "in_review"
    client.post(f"/api/event-queue/{ev2}/decision", headers=tok["c"], json={"decision": "rejected", "reason": "x"})


def test_deleted_seed_not_reloaded_on_restart(client, tok):
    from app.seed import load_seed
    h = client.get("/health").json()
    assert client.post("/api/stories/sty_wf3c84d0d/takedown", headers=tok["c"], json={"reason": "uji"}).status_code == 200
    assert client.delete("/api/events/evt_demo01", headers=tok["c"]).status_code == 204
    load_seed()  # sama dengan restart
    assert client.get("/api/stories/sty_wf3c84d0d").status_code == 404
    assert client.get("/api/events/evt_demo01").status_code == 404
    h2 = client.get("/health").json()
    assert (h2["stories"], h2["events"]) == (h["stories"] - 1, h["events"] - 1)


def test_legacy_db_backfill_keeps_old_deletions_and_adds_new_seeds(client):
    """Database lama (sebelum seed_applied): sty_seed*/evt_seed* yang sudah dihapus tetap hilang,
    seed baru tetap masuk."""
    from app.seed import load_seed
    with tx() as conn:
        conn.execute("DELETE FROM seed_applied")
        conn.execute("DELETE FROM stories_fts WHERE story_id='sty_seed02'")
        conn.execute("DELETE FROM stories WHERE id='sty_seed02'")
        conn.execute("DELETE FROM cultural_events WHERE id IN ('evt_seed02','evt_demo02')")
    load_seed()
    assert client.get("/api/stories/sty_seed02").status_code == 404
    assert client.get("/api/events/evt_seed02").status_code == 404
    assert client.get("/api/events/evt_demo02").status_code == 200  # seed baru: dimuat


def test_event_image_url_https_only(client, tok):
    # Foto dimuat langsung oleh app: hanya https; http polos, javascript:, dll. ditolak
    for bad in ("http://contoh.id/foto.jpg", "javascript:alert(1)", "data:image/png;base64,xx"):
        assert client.post("/api/events/submit", headers=tok["u"], json=_ev(image_url=bad)).status_code == 422
    r = client.post("/api/events", headers=tok["c"], json=_ev(image_url="https://contoh.id/foto.jpg"))
    assert r.status_code == 201 and r.json()["image_url"] == "https://contoh.id/foto.jpg"
    eid = r.json()["id"]
    assert client.get(f"/api/events/{eid}").json()["image_url"] == "https://contoh.id/foto.jpg"
    assert client.patch(f"/api/events/{eid}", headers=tok["c"], json={"image_url": "http://x.id/a.jpg"}).status_code == 422
    # Dikosongkan: kartu kembali ke warna polos
    assert client.patch(f"/api/events/{eid}", headers=tok["c"], json={"image_url": ""}).json()["image_url"] is None
    # Acara tanpa foto tetap punya kuncinya (null), supaya app cukup mengecek nilainya
    r = client.post("/api/events", headers=tok["c"], json=_ev())
    assert r.json()["image_url"] is None


def test_concurrent_publish_creates_one_story(client, tok, monkeypatch):
    """Dua kurator menerbitkan kiriman yang sama bersamaan: hanya satu yang berhasil.
    Dulu keduanya lolos pengecekan status (dibaca sebelum ada yang menulis) dan terbit dua kisah."""
    import threading
    import time
    from app.routers import curation

    other = client.post("/api/auth/register", json={"email": "kurator2@contoh.id", "password": "katasandi-123",
                                                     "display_name": "Kurator Dua"}).json()
    client.post(f"/api/users/{other['user']['id']}/role", params={"role": "curator"}, headers=tok["c"])
    k2 = {"Authorization": f"Bearer {other['access_token']}"}
    sid = client.post("/api/submissions?submit=true", headers=tok["u"], json={
        "region_code": "32.73.09", "type": "legenda", "title": "Balapan", "body": BODY,
        "oral_knowledge": True}).json()["id"]

    real = curation.curation_check

    def slow_check(*a, **kw):  # perlebar jendela antara baca status dan tulis
        real(*a, **kw)
        time.sleep(0.3)
    monkeypatch.setattr(curation, "curation_check", slow_check)

    codes = []
    def decide(h):
        r = client.post(f"/api/review-queue/{sid}/decision", headers=h, json={"decision": "published"})
        codes.append(r.status_code)
    ts = [threading.Thread(target=decide, args=(h,)) for h in (tok["c"], k2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(codes) == [200, 409]
    assert client.get("/api/stories", params={"q": "Balapan"}).json()["total"] == 1


def test_submission_size_and_draft_caps(client, tok):
    # Akun baru: tes lain sudah membuat draft dengan akun tok["u"]
    fresh = client.post("/api/auth/register", json={"email": "draft@contoh.id", "password": "katasandi-123",
                                                     "display_name": "Draft"}).json()["access_token"]
    tok = {**tok, "u": {"Authorization": f"Bearer {fresh}"}}
    base = {"region_code": "32.73.09", "type": "legenda", "title": "Draft", "body": "isi"}
    many = [{"kind": "lainnya", "url_or_ref": "abc"}] * 11
    assert client.post("/api/submissions", headers=tok["u"], json={**base, "sources": many}).status_code == 422
    long_lic = [{"kind": "lainnya", "url_or_ref": "abc", "license": "L" * 101}]
    assert client.post("/api/submissions", headers=tok["u"], json={**base, "sources": long_lic}).status_code == 422
    from app.domain import DRAFTS_MAX
    for _ in range(DRAFTS_MAX):
        assert client.post("/api/submissions", headers=tok["u"], json=base).status_code == 201
    assert client.post("/api/submissions", headers=tok["u"], json=base).status_code == 429


def _dari_ip(ip: str) -> TestClient:
    # Tanpa "with": startup app (seed) tidak dijalankan ulang, database sudah disiapkan fixture client
    return TestClient(app, client=(ip, 40000))


def test_login_throttled_per_account(client):
    from app.routers import account
    account._login_fails.clear()
    client.post("/api/auth/register", json={"email": "tebak@contoh.id", "password": "katasandi-benar-1",
                                            "display_name": "Tebak"})
    benar = {"email": "tebak@contoh.id", "password": "katasandi-benar-1"}
    salah = {"email": "tebak@contoh.id", "password": "salah-salah"}
    for _ in range(account.LOGIN_FAIL_MAX):
        assert client.post("/api/auth/login", json=salah).status_code == 401
    # Setelah batas, kata sandi yang benar pun ditolak sementara dari IP penebak
    # (penebak tidak bisa tahu kapan tebakannya benar)
    assert client.post("/api/auth/login", json=benar).status_code == 429
    # Akun lain tidak terpengaruh
    assert client.post("/api/auth/login", json={"email": "lain@contoh.id", "password": "x"}).status_code == 401
    # Pemilik akun dari IP lain tetap bisa masuk: penebak tidak bisa mengunci akun orang lain
    assert _dari_ip("203.0.113.7").post("/api/auth/login", json=benar).status_code == 200
    account._login_fails.clear()
    assert client.post("/api/auth/login", json=benar).status_code == 200


def test_login_throttled_across_many_ips(client, monkeypatch):
    """Penebak yang berganti-ganti IP tetap direm oleh batas per email."""
    from app.routers import account
    monkeypatch.setattr(account, "LOGIN_FAIL_MAX_EMAIL", 25)  # tiap tebakan = 1 hash kata sandi (lambat)
    account._login_fails.clear()
    client.post("/api/auth/register", json={"email": "sebar@contoh.id", "password": "katasandi-benar-2",
                                            "display_name": "Sebar"})
    salah = {"email": "sebar@contoh.id", "password": "salah-salah"}
    per_ip = account.LOGIN_FAIL_MAX - 1  # tiap IP di bawah batas per IP
    n_ip = -(-account.LOGIN_FAIL_MAX_EMAIL // per_ip)
    for i in range(n_ip):
        c = _dari_ip(f"198.51.100.{i + 1}")
        for _ in range(per_ip):
            c.post("/api/auth/login", json=salah)
    assert _dari_ip("192.0.2.99").post("/api/auth/login", json={"email": "sebar@contoh.id",
                                                               "password": "katasandi-benar-2"}).status_code == 429
    account._login_fails.clear()


BIG = 10 ** 30


def _raw(client, method, url, body: str, headers=None):
    """Kirim JSON mentah: json= di httpx menolak NaN, padahal klien nakal bisa mengirimnya."""
    return client.request(method, url, content=body, headers={"content-type": "application/json", **(headers or {})})


@pytest.mark.parametrize("url,params", [
    ("/api/stories", {"offset": BIG}),
    ("/api/feed", {"since": BIG}),
    ("/api/events", {"min_attendance": BIG}),
    ("/api/events", {"lat": "inf", "lon": "107.6"}),
    ("/api/events", {"from": "0001-01-01"}),
    ("/api/events", {"from": "9999-12-31"}),
    ("/api/events", {"to": "9999-12-31"}),
    ("/api/stories/nearby", {"lat": "inf", "lon": "107.6"}),
    ("/api/stories/nearby", {"lat": "nan", "lon": "107.6"}),
])
def test_extreme_query_params_are_422(client, url, params):
    # Dulu: overflow INTEGER SQLite, math.cos(inf), atau tahun 0 -> 500
    assert client.get(url, params=params, headers=OPERATOR).status_code == 422


def test_search_with_control_chars(client):
    assert client.get("/api/stories", params={"q": "\x00"}).status_code == 200
    assert client.get("/api/stories", params={"q": "sang\x00kuriang"}).status_code == 200


def test_nan_and_huge_numbers_in_body_are_422(client, tok):
    # NaN di body: 422-nya dulu gagal diserialisasi (JSON tidak punya NaN) dan berubah jadi 500
    r = _raw(client, "POST", "/api/auth/login", '{"email": NaN, "password": NaN}')
    assert r.status_code == 422 and all("input" not in e for e in r.json()["detail"])
    assert _raw(client, "POST", "/api/auth/register",
                '{"email": NaN, "password": "katasandi-123", "display_name": "Uu"}').status_code == 422
    assert _raw(client, "POST", "/api/events/submit",
                json.dumps(_ev(lat=float("nan"))), tok["u"]).status_code == 422
    assert client.post("/api/events/submit", headers=tok["u"],
                       json=_ev(expected_attendance=BIG)).status_code == 422
    r = client.post("/api/events", headers=tok["c"], json=_ev())
    eid = r.json()["id"]
    assert client.patch(f"/api/events/{eid}", headers=tok["c"], json={"expected_attendance": BIG}).status_code == 422
    assert client.post(f"/api/events/{eid}/feature", headers=tok["c"], json={"weeks": BIG}).status_code == 422
    assert _raw(client, "POST", f"/api/events/{eid}/feature", '{"weeks": Infinity}', tok["c"]).status_code == 422


def test_deeply_nested_json_is_not_500(client):
    # jsonable_encoder dulu kehabisan rekursi saat menyalin input bersarang ke pesan 422
    body = '{"email": ' + "[" * 5000 + "]" * 5000 + "}"
    assert _raw(client, "POST", "/api/auth/login", body).status_code in (400, 422)


def test_seed_story_images_backfilled_on_old_db(client):
    """Database di STB sudah berisi kisah seed tanpa foto: restart mengisi fotonya, tanpa menimpa foto yang ada."""
    import json
    from pathlib import Path
    from app.seed import load_seed
    seeds = json.loads((Path(__file__).parent.parent / "app" / "seed" / "stories.json").read_text(encoding="utf-8"))
    s = next((x for x in seeds if x.get("image_url") and x["id"] != "sty_wf3c84d0d"), None)
    if s is None:
        pytest.skip("stories.json belum berisi foto")
    with tx() as conn:
        conn.execute("UPDATE stories SET image_url=NULL, image_credit=NULL, image_license=NULL, image_page=NULL "
                     "WHERE id=?", (s["id"],))
    assert client.get(f"/api/stories/{s['id']}").json()["image_url"] is None
    load_seed()
    got = client.get(f"/api/stories/{s['id']}").json()
    assert (got["image_url"], got["image_credit"], got["image_license"]) == \
        (s["image_url"], s["image_credit"], s["image_license"])


def test_seed_placeholder_points_cleared_on_old_db(client):
    """Database lama memuat kisah kuliner/seni dengan titik cadangan pusat kota; stories.json kini tanpa titik.
    Restart mengosongkan titiknya, Jalan Braga (titik asli yang kebetulan sama) tidak tersentuh."""
    from app.seed import load_seed
    with tx() as conn:
        conn.execute("UPDATE stories SET lat=-6.9175, lon=107.6093 WHERE id='sty_wd0b6269f'")  # Cireng
    assert client.get("/api/stories/sty_wd0b6269f").json()["location"] is not None
    load_seed()
    assert client.get("/api/stories/sty_wd0b6269f").json()["location"] is None
    assert client.get("/api/stories/sty_seed09").json()["location"] == {"lat": -6.9175, "lon": 107.6093}
    near = client.get("/api/stories/nearby", params={"lat": -6.9175, "lon": 107.6093, "radius_km": 0.1}).json()["items"]
    assert [k["id"] for k in near] == ["sty_seed09"]
