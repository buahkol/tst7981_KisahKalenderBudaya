# Variabel lingkungan uji diset di tests/conftest.py
import pytest
from fastapi.testclient import TestClient

from datetime import datetime, timedelta, timezone

from app.db import tx
from app.domain import trust_level
from app.main import app

BODY = ("Di Kampung Cibiru ada kisah tentang sumur tua yang airnya tidak pernah kering walau kemarau panjang. "
        "Warga percaya sumur itu digali bersama oleh para leluhur kampung, sehingga setiap tahun mereka "
        "membersihkannya bersama sambil membawa nasi tumpeng dan berdoa untuk keselamatan kampung.")


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def daftar(client, email, nama, umur_hari=30):
    r = client.post("/api/auth/register", json={"email": email, "password": "rahasia-uji-1", "display_name": nama})
    assert r.status_code == 201, r.text
    if umur_hari:  # mundurkan tanggal daftar supaya akun boleh memberi suara
        set_umur(email, timedelta(days=umur_hari))
    return r.json()


def set_umur(email, umur):
    t = (datetime.now(timezone.utc) - umur).replace(microsecond=0).isoformat()
    with tx() as conn:
        conn.execute("UPDATE users SET created_at=? WHERE email=?", (t, email))


@pytest.fixture(scope="module")
def ctx(client):
    penulis = daftar(client, "penulis-suara@test.id", "Penulis Cibiru")
    pembaca1 = daftar(client, "pembaca1-suara@test.id", "Pembaca Satu")
    pembaca2 = daftar(client, "pembaca2-suara@test.id", "Pembaca Dua")
    kur = client.post("/api/auth/login", json={"email": "kurator@test.id", "password": "kurator-rahasia"}).json()
    r = client.post("/api/submissions?submit=true", headers=auth(penulis["access_token"]),
                    json={"region_code": "32.73.19", "type": "tradisi", "title": "Sumur Leluhur Cibiru",
                          "body": BODY, "oral_knowledge": True})
    assert r.status_code == 201, r.text
    r = client.post(f"/api/review-queue/{r.json()['id']}/decision", headers=auth(kur["access_token"]),
                    json={"decision": "published"})
    assert r.status_code == 200, r.text
    return {"penulis": penulis, "p1": pembaca1["access_token"], "p2": pembaca2["access_token"],
            "kur": kur["access_token"], "story_id": r.json()["story_id"]}


def poin(client, user_id):
    return client.get(f"/api/users/{user_id}").json()["euy_points"]


def test_trust_levels():
    assert trust_level(0)["name"] == "Pendatang" and trust_level(-5)["level"] == 1
    assert trust_level(10) == {"level": 2, "name": "Warga", "next_at": 50}
    assert trust_level(400) == {"level": 5, "name": "Sesepuh", "next_at": None}


def test_published_story_gives_points(client, ctx):
    uid = ctx["penulis"]["user"]["id"]
    prof = client.get(f"/api/users/{uid}").json()
    assert prof["euy_points"] == 10 and prof["published_stories"] == 1
    assert prof["trust"]["name"] == "Warga"
    assert prof["stories"][0]["id"] == ctx["story_id"]
    assert "email" not in prof  # profil publik tidak membocorkan email
    me = client.get("/api/me", headers=auth(ctx["penulis"]["access_token"])).json()
    assert me["euy_points"] == 10 and me["trust"]["level"] == 2


def test_vote_up_switch_and_clear(client, ctx):
    sid, uid = ctx["story_id"], ctx["penulis"]["user"]["id"]
    r = client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p1"]), json={"value": 1})
    assert r.status_code == 200, r.text
    assert r.json() == {"story_id": sid, "my_vote": 1, "upvotes": 1, "downvotes": 0, "score": 1}
    client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p1"]), json={"value": 1})  # idempoten
    client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p2"]), json={"value": 1})
    assert poin(client, uid) == 12

    r = client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p2"]), json={"value": -1})
    assert r.json()["upvotes"] == 1 and r.json()["downvotes"] == 1 and r.json()["score"] == 0
    assert poin(client, uid) == 10

    story = client.get(f"/api/stories/{sid}?count_read=false", headers=auth(ctx["p2"])).json()
    assert story["my_vote"] == -1 and story["author_id"] == uid and story["score"] == 0

    r = client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p2"]), json={"value": 0})
    assert r.json()["my_vote"] == 0 and r.json()["downvotes"] == 0
    assert poin(client, uid) == 11
    top = client.get("/api/stories?sort=top&limit=1").json()["items"]
    assert top[0]["id"] == sid  # kisah seed belum punya suara


def test_filter_and_top_authors(client, ctx):
    sid, uid = ctx["story_id"], ctx["penulis"]["user"]["id"]
    kom = client.get("/api/stories?origin=community&limit=100").json()["items"]
    assert any(i["id"] == sid for i in kom) and all(i["origin"] == "community" for i in kom)
    seed = client.get("/api/stories?origin=seed&limit=100").json()["items"]
    assert seed and all(i["origin"] != "community" for i in seed)
    assert all(i["local_label"] for i in client.get("/api/stories?local_only=true").json()["items"])
    assert client.get("/api/stories?origin=lain").status_code == 422
    top = client.get("/api/users/top?limit=50").json()["items"]
    me = next(t for t in top if t["id"] == uid)
    assert me["euy_points"] == client.get(f"/api/users/{uid}").json()["euy_points"]
    assert [t["euy_points"] for t in top] == sorted((t["euy_points"] for t in top), reverse=True)
    assert all("email" not in t for t in top)


def test_vote_rules(client, ctx):
    sid = ctx["story_id"]
    assert client.put(f"/api/stories/{sid}/vote", json={"value": 1}).status_code == 401
    r = client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["penulis"]["access_token"]), json={"value": 1})
    assert r.status_code == 403  # tidak boleh memberi suara pada kisah sendiri
    assert client.put("/api/stories/sty_tidakada/vote", headers=auth(ctx["p1"]), json={"value": 1}).status_code == 404
    assert client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p1"]), json={"value": 2}).status_code == 422
    assert client.get("/api/users/usr_tidakada").status_code == 404


def test_new_account_cannot_vote(client, ctx):
    baru = daftar(client, "baru-suara@test.id", "Akun Baru", umur_hari=0)
    me = client.get("/api/me", headers=auth(baru["access_token"])).json()
    assert me["can_vote"] is False
    sisa = datetime.fromisoformat(me["vote_allowed_from"]) - datetime.now(timezone.utc)
    assert timedelta(days=13) < sisa <= timedelta(days=14)
    r = client.put(f"/api/stories/{ctx['story_id']}/vote", headers=auth(baru["access_token"]), json={"value": 1})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "account_too_new"
    # mencabut suara (yang memang tidak ada) tetap boleh
    r = client.put(f"/api/stories/{ctx['story_id']}/vote", headers=auth(baru["access_token"]), json={"value": 0})
    assert r.status_code == 200
    # 13 hari belum cukup, 14 hari cukup
    set_umur("baru-suara@test.id", timedelta(days=13))
    assert client.put(f"/api/stories/{ctx['story_id']}/vote", headers=auth(baru["access_token"]),
                      json={"value": 1}).status_code == 403
    set_umur("baru-suara@test.id", timedelta(days=14, minutes=1))
    r = client.put(f"/api/stories/{ctx['story_id']}/vote", headers=auth(baru["access_token"]), json={"value": 1})
    assert r.status_code == 200, r.text
    client.put(f"/api/stories/{ctx['story_id']}/vote", headers=auth(baru["access_token"]), json={"value": 0})


def test_votes_count_toward_popularity(client, ctx):
    sid = ctx["story_id"]
    client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p1"]), json={"value": 1})
    client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p2"]), json={"value": 1})
    s = client.get(f"/api/stories/{sid}?count_read=false").json()
    assert s["score"] == 2
    assert s["popularity"] == s["read_count_7d"] + 3 * s["save_count"] + 5 * 2
    client.put(f"/api/stories/{sid}/vote", headers=auth(ctx["p2"]), json={"value": -1})
    s = client.get(f"/api/stories/{sid}?count_read=false").json()
    assert s["popularity"] == s["read_count_7d"] + 3 * s["save_count"] + 5 * 0
    for p in ("p1", "p2"):
        client.put(f"/api/stories/{sid}/vote", headers=auth(ctx[p]), json={"value": 0})


def tambah_kisah(conn, sid, author_id, popularity=0, upvotes=0, published_at="2026-01-01T00:00:00+00:00"):
    conn.execute(
        "INSERT INTO stories(id, region_code, type, title, body, summary, origin, author_id, author_display, "
        "popularity, upvotes, published_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, "32.73.19", "tradisi", f"Kisah {sid}", BODY, "ringkas", "community", author_id, "Uji",
         popularity, upvotes, published_at),
    )


def test_author_tier_boosts_ranking(client):
    """Penutur (6 kisah = 60 poin) mendapat dorongan setara 1 suara; Warga (1 kisah) tidak."""
    senior = daftar(client, "senior-urut@test.id", "Penutur Senior")["user"]["id"]
    junior = daftar(client, "junior-urut@test.id", "Warga Junior")["user"]["id"]
    ids = [f"sty_urut_isi{i}" for i in range(5)] + ["sty_urut_senior", "sty_urut_junior"]
    with tx() as conn:
        for sid in ids[:5]:
            tambah_kisah(conn, sid, senior)
        tambah_kisah(conn, "sty_urut_senior", senior, popularity=100000, upvotes=0)
        # kisah junior lebih baru, jadi tanpa dorongan ia menang saat skornya sama
        tambah_kisah(conn, "sty_urut_junior", junior, popularity=100000, upvotes=0,
                     published_at="2026-06-01T00:00:00+00:00")
    try:
        assert client.get(f"/api/users/{senior}").json()["trust"]["name"] == "Penutur"
        urut = lambda q: [i["id"] for i in client.get(f"/api/stories?{q}&limit=100").json()["items"]]
        pop = urut("sort=popular")
        assert pop[:2] == ["sty_urut_senior", "sty_urut_junior"]
        top = urut("sort=top&region_code=32.73.19")
        assert top.index("sty_urut_senior") < top.index("sty_urut_junior")
        assert urut("sort=newest").index("sty_urut_junior") < urut("sort=newest").index("sty_urut_senior")
        # dorongannya kecil: selisih lebih dari 1 suara (5 poin popularitas) tetap mengalahkannya
        with tx() as conn:
            conn.execute("UPDATE stories SET popularity=100006 WHERE id='sty_urut_junior'")
        assert urut("sort=popular")[:2] == ["sty_urut_junior", "sty_urut_senior"]
    finally:
        with tx() as conn:
            conn.executemany("DELETE FROM stories WHERE id=?", [(i,) for i in ids])


def test_takedown_removes_points(client, ctx):
    sid, uid = ctx["story_id"], ctx["penulis"]["user"]["id"]
    r = client.post(f"/api/stories/{sid}/takedown", headers=auth(ctx["kur"]), json={"reason": "Uji penurunan"})
    assert r.status_code == 200
    prof = client.get(f"/api/users/{uid}").json()
    assert prof["euy_points"] == 0 and prof["trust"]["name"] == "Pendatang" and prof["stories"] == []
