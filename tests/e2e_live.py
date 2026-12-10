# E2E terhadap server hidup (bukan TestClient). Butuh server dengan SOROTAN_* terisi, SEED_SOROTAN=1, kurator kurator@e2e.id.
# Pakai: python tests/e2e_live.py http://127.0.0.1:8123   (nama file sengaja tidak diawali test_ agar tak ikut pytest)
import sys, json, time, httpx
from datetime import date, timedelta

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8123"
KUR = ("kurator@e2e.id", "kurator-e2e-rahasia")
c = httpx.Client(base_url=BASE, timeout=30)
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond), info))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {info}"))


def H(t):
    return {"Authorization": f"Bearer {t}"}


def body(n=300):
    return ("Cerita tradisi ini diwariskan turun-temurun oleh warga kampung di lereng bukit. " * 10)[:n]


# ---------- 1. Publik ----------
r = c.get("/health"); j = r.json()
check("health ok", r.status_code == 200 and j["status"] == "ok" and j["stories"] >= 20 and j["events"] >= 11, j)
r = c.get("/api/regions"); check("regions: 5 wilayah budaya", r.status_code == 200 and len(r.json()["items"]) == 5)
r = c.get("/api/regions/codes?q=sukasari"); check("region codes search", r.status_code == 200 and any(x["code"].startswith("32.73") for x in r.json()["items"]), r.text[:200])
r = c.get("/api/stories?limit=100"); j = r.json(); check("stories list (seed)", j["total"] >= 20 and len(j["items"]) == min(j["total"], 100), j.get("total"))
sid0 = j["items"][0]["id"]
r = c.get("/api/stories?q=sangkuriang"); check("stories FTS q=sangkuriang", r.status_code == 200 and r.json()["total"] >= 1, r.text[:200])
r = c.get("/api/stories?cultural_region=reg_bandung_kota&sort=newest&limit=5"); check("filter cultural_region", r.status_code == 200 and r.json()["total"] >= 1)
r = c.get("/api/stories?type=legenda"); check("filter type", r.status_code == 200 and all(x["type"] == "legenda" for x in r.json()["items"]))
r = c.get("/api/stories?limit=0"); check("limit=0 -> 422", r.status_code == 422, r.status_code)
r = c.get("/api/stories/summaries?region_codes=32.73.19,32.17.01,99.99.99"); j = r.json()
check("summaries incl. unknown code empty", r.status_code == 200 and j["regions"].get("99.99.99") == [], j)
r = c.get("/api/stories/nearby?lat=-6.9175&lon=107.6093&radius_km=5"); check("nearby", r.status_code == 200 and "items" in r.json())
r = c.get("/api/stories/nearby?lat=-6.9175"); check("nearby tanpa lon -> 422", r.status_code == 422)
r = c.get(f"/api/stories/{sid0}"); j = r.json(); check("story detail has body/sources", r.status_code == 200 and j.get("body") and "sources" in j)
r = c.get("/api/stories/sty_tidakada"); check("story 404", r.status_code == 404)
r = c.get("/api/events?from=2026-12-01&to=2027-03-31"); j = r.json(); check("events window", r.status_code == 200 and len(j["items"]) > 0, j)
r = c.get("/api/events?from=2026-12-01&to=2027-03-31&min_attendance=5000"); check("events min_attendance", r.status_code == 200 and all(e["expected_attendance"] >= 5000 for e in r.json()["items"]))
r = c.get("/api/events?lat=-6.9175&lon=107.6093&radius_km=5&from=2027-01-01&to=2027-12-31"); check("events radius has distance_km", r.status_code == 200 and all("distance_km" in e for e in r.json()["items"]))
r = c.get("/api/events?from=2026-01-01&to=2028-12-31"); check("events span >400 hari ditolak (4xx)", 400 <= r.status_code < 500, r.status_code)
r = c.get("/api/events?from=bukan-tanggal"); check("events tanggal jelek 4xx", 400 <= r.status_code < 500, r.status_code)
r = c.get("/api/events?from=2027-01-01&to=2027-12-31"); ev = r.json()["items"]
annual = [e for e in ev if e["recurrence"] == "annual"]
check("annual diproyeksi date_confirmed=false di tahun lain", r.status_code == 200 and any(e["date_confirmed"] is False for e in annual) or not annual, annual[:1])
r = c.get("/api/events/featured"); check("featured public", r.status_code == 200 and "items" in r.json(), r.text[:200])
r = c.get("/api/sorotan/info"); info = r.json(); check("sorotan info open", r.status_code == 200 and info.get("open") is True, info)
r = c.get("/api/feed?since=0&limit=200"); check("feed tanpa X-API-Key ditolak 401", r.status_code == 401, r.status_code)

# ---------- 2. Auth ----------
tag = str(int(time.time()))
def reg(email, name, home=None):
    p = {"email": email, "password": "rahasia123", "display_name": name}
    if home: p["home_region_code"] = home
    return c.post("/api/auth/register", json=p)

r = reg(f"warga{tag}@mail.id", "Warga Satu", "32.04.32"); j = r.json()
check("register 201 + token", r.status_code == 201 and j.get("access_token"), r.text[:200])
W = j["access_token"]; W_id = j["user"]["id"]
r = reg(f"warga{tag}@mail.id", "Dobel"); check("register email dobel 409", r.status_code == 409, r.status_code)
r = reg(f"x{tag}@mail.id", "X", "00.00.00"); check("register wilayah tak dikenal 422", r.status_code == 422, r.status_code)
r = c.post("/api/auth/register", json={"email": "a@b.id", "password": "pendek", "display_name": "Abc"}); check("password <8 422", r.status_code == 422)
r = c.post("/api/auth/login", json={"email": f"warga{tag}@mail.id", "password": "salah-salah"}); check("login salah 401", r.status_code == 401)
r = c.post("/api/auth/login", json={"email": f"warga{tag}@mail.id", "password": "rahasia123"}); check("login benar", r.status_code == 200 and r.json()["access_token"])
r = c.get("/api/me"); check("me tanpa token 401", r.status_code == 401)
r = c.get("/api/me", headers={"Authorization": "Bearer ngawur"}); check("me token ngawur 401", r.status_code == 401)
r = c.get("/api/me", headers=H(W)); check("me", r.status_code == 200 and r.json()["role"] == "contributor", r.text)
r = c.post("/api/auth/login", json={"email": KUR[0], "password": KUR[1]}); check("login kurator bootstrap", r.status_code == 200 and r.json()["user"]["role"] == "curator", r.text[:200])
K = r.json()["access_token"]; K_id = r.json()["user"]["id"]
r = c.post("/api/partner-keys", headers=H(K), json={"partner": "E2E " + str(int(time.time()))})
check("kurator buat API key mitra", r.status_code == 201 and r.json()["key"].startswith("kkb_"), r.text[:200])
PK_id = r.json()["id"]; MITRA = {"X-API-Key": r.json()["key"]}
r = c.get("/api/feed?since=0&limit=200", headers=MITRA); feed = r.json()["items"]; check("feed bisa dibaca dengan API key", r.status_code == 200 and isinstance(feed, list))
seq0 = max([f["seq"] for f in feed], default=0)

# ---------- 3. Simpan kisah ----------
r = c.post(f"/api/stories/{sid0}/save", headers=H(W)); check("save", r.status_code in (200, 201) and r.json()["saved"] is True, r.text)
r = c.post(f"/api/stories/{sid0}/save", headers=H(W)); check("save idempoten", r.status_code in (200, 201), r.status_code)
r = c.get("/api/me/saved", headers=H(W)); check("saved list", [x["id"] for x in r.json()["items"]] == [sid0], r.text[:200])
r = c.get(f"/api/stories/{sid0}", headers=H(W)); check("detail saved_by_me", r.json().get("saved_by_me") is True)
r = c.post("/api/stories/sty_tidakada/save", headers=H(W)); check("save 404", r.status_code == 404)
r = c.delete(f"/api/stories/{sid0}/save", headers=H(W)); check("unsave", r.status_code == 200 and r.json()["saved"] is False)

# ---------- 4. Kontribusi -> kurasi -> terbit ----------
sub = {"region_code": "32.04.32", "type": "tradisi", "title": "Kendang Penenang Sawah", "body": body(400), "oral_knowledge": True, "lat": -7.0, "lon": 107.6}
r = c.post("/api/submissions", json={**sub, "body": "pendek"}, headers=H(W)); check("draft boleh body pendek", r.status_code in (200, 201), r.text[:200])
short_id = r.json()["id"]
r = c.post(f"/api/submissions/{short_id}/submit", headers=H(W)); check("submit body pendek ditolak 4xx", 400 <= r.status_code < 500, r.status_code)
r = c.delete(f"/api/submissions/{short_id}", headers=H(W)); check("hapus draft", r.status_code in (200, 204), r.status_code)
r = c.post("/api/submissions?submit=true", json={**sub, "oral_knowledge": False}, headers=H(W)); check("tanpa sumber & bukan lisan ditolak", 400 <= r.status_code < 500, r.text[:200])
r = c.post("/api/submissions?submit=true", json=sub, headers=H(W)); j = r.json()
check("submit=true -> in_review", r.status_code in (200, 201) and j["status"] == "in_review", r.text[:300])
SUB = j["id"]
time.sleep(1)
r = c.get(f"/api/submissions/{SUB}", headers=H(W)); check("tanpa AI: ai_status none/failed, tetap masuk antrean", r.status_code == 200 and r.json()["status"] == "in_review", r.json().get("ai_status"))
r = c.get("/api/review-queue", headers=H(W)); check("antrean kurasi: user biasa 403", r.status_code == 403)
r = c.get("/api/review-queue", headers=H(K)); check("antrean kurator berisi kiriman", r.status_code == 200 and any(x["id"] == SUB for x in r.json()["items"]))
r = c.get("/api/stories?q=Kendang+Penenang"); check("belum terbit -> tak bocor publik", r.json()["total"] == 0)
r = c.post(f"/api/review-queue/{SUB}/decision", json={"decision": "published"}, headers=H(W)); check("user biasa tak bisa putuskan 403", r.status_code == 403)
r = c.post(f"/api/review-queue/{SUB}/decision", json={"decision": "rejected"}, headers=H(K)); check("tolak tanpa alasan 4xx", 400 <= r.status_code < 500, r.status_code)
r = c.post(f"/api/review-queue/{SUB}/decision", json={"decision": "needs_revision", "reason": "Tambahkan sumber"}, headers=H(K)); check("needs_revision", r.status_code == 200, r.text[:200])
r = c.patch(f"/api/submissions/{SUB}", json={"title": "Kendang Penenang Sawah Bandung"}, headers=H(W)); check("edit saat needs_revision", r.status_code == 200 and r.json()["status"] == "draft", r.text[:200])
r = c.post(f"/api/submissions/{SUB}/submit", headers=H(W)); check("resubmit", r.status_code == 200 and r.json()["status"] == "in_review", r.text[:200])
r = c.post(f"/api/review-queue/{SUB}/decision", json={"decision": "published"}, headers=H(K)); j = r.json()
check("publish", r.status_code == 200, r.text[:400])
r = c.get("/api/stories?q=Kendang+Penenang"); items = r.json()["items"]
check("kisah terbit tampil publik", len(items) == 1 and items[0]["origin"] == "community", items)
story_id = items[0]["id"]
check("local_label true (wilayah asal sama)", items[0]["local_label"] is True, items[0])
r = c.get("/api/me", headers=H(W)); check("published_count=1", r.json()["published_count"] == 1)
r = c.get("/api/feed?since=%d" % seq0, headers=MITRA); check("feed memuat StoryPublished", any(f["type"] == "StoryPublished" and f["payload"]["story_id"] == story_id for f in r.json()["items"]), r.text[:300])
r = c.post(f"/api/stories/{story_id}/takedown", json={"reason": "Mengandung data pribadi"}, headers=H(W)); check("takedown user biasa 403", r.status_code == 403)
r = c.post(f"/api/stories/{story_id}/takedown", json={"reason": "Mengandung data pribadi"}, headers=H(K)); check("takedown kurator", r.status_code == 200, r.text[:200])
r = c.get(f"/api/stories/{story_id}"); check("kisah ditakedown 404", r.status_code == 404, r.status_code)
r = c.get("/api/feed?since=%d" % seq0, headers=MITRA); check("feed StoryUnpublished", any(f["type"] == "StoryUnpublished" for f in r.json()["items"]))
r = c.get("/api/me", headers=H(W)); check("published_count kembali 0", r.json()["published_count"] == 0)

# kurator tak bisa putuskan kiriman sendiri
r = c.post("/api/submissions?submit=true", json={**sub, "title": "Kiriman Kurator Sendiri"}, headers=H(K)); ksub = r.json()["id"]
r = c.post(f"/api/review-queue/{ksub}/decision", json={"decision": "published"}, headers=H(K)); check("kurator putuskan kiriman sendiri 403", r.status_code == 403, r.status_code)

# batas harian 5
Z = reg(f"limit{tag}@mail.id", "Limit User").json()["access_token"]
codes = []
for i in range(6):
    r = c.post("/api/submissions?submit=true", json={**sub, "title": f"Kisah Batas Nomor {i}"}, headers=H(Z)); codes.append(r.status_code)
check("batas 5 kiriman/hari -> ke-6 429", codes[:5] == [codes[0]] * 5 and codes[0] in (200, 201) and codes[5] == 429, codes)

# promosi role
r = c.post(f"/api/users/{W_id}/role?role=curator", headers=H(W)); check("promosi oleh non-kurator 403", r.status_code == 403)
r = c.post(f"/api/users/{K_id}/role?role=contributor", headers=H(K)); check("kurator ubah role sendiri 409", r.status_code == 409, r.status_code)
Y = reg(f"kur2{tag}@mail.id", "Kurator Dua").json(); Y_id = Y["user"]["id"]
r = c.post(f"/api/users/{Y_id}/role?role=curator", headers=H(K)); check("angkat kurator", r.status_code == 200, r.text[:200])

# ---------- 5. Acara + Sorotan ----------
# Tanggal relatif ke hari ini: /events/featured hanya memuat acara dalam 90 hari ke depan
EV_START = (date.today() + timedelta(days=30)).isoformat()
EV_END = (date.today() + timedelta(days=31)).isoformat()
RANGE = f"from={(date.today() + timedelta(days=25)).isoformat()}&to={(date.today() + timedelta(days=40)).isoformat()}"
ev_in = {"region_code": "32.73.19", "name": "Pagelaran Wayang Golek E2E", "description": "Tes", "start_date": EV_START, "end_date": EV_END,
         "lat": -6.9175, "lon": 107.6093, "location_text": "Gedung Kesenian Rumentang Siang", "setting": "indoor", "expected_attendance": 300, "recurrence": "once", "source_url": "https://example.org/wayang"}
r = c.post("/api/events", json=ev_in, headers=H(W)); check("buat acara langsung: user biasa 403", r.status_code == 403)
r = c.post("/api/events/submit", json={**ev_in, "source_url": "javascript:alert(1)"}, headers=H(W)); check("source_url non-http ditolak", 400 <= r.status_code < 500, r.status_code)
r = c.post("/api/events/submit", json=ev_in, headers=H(W)); EV = r.json(); check("ajukan acara -> in_review", r.status_code in (200, 201) and EV["status"] == "in_review", r.text[:300])
EV_id = EV["id"]
r = c.get(f"/api/events/{EV_id}"); check("acara in_review tak tampil publik 404", r.status_code == 404, r.status_code)
r = c.get(f"/api/events/{EV_id}", headers=H(W)); check("proposer bisa lihat", r.status_code == 200)
r = c.get("/api/events/mine", headers=H(W)); check("events/mine", any(e["id"] == EV_id for e in r.json()["items"]))
r = c.get("/api/event-queue", headers=H(K)); check("event-queue kurator", any(e["id"] == EV_id for e in r.json()["items"]))
r = c.post(f"/api/event-queue/{EV_id}/decision", json={"decision": "rejected"}, headers=H(K)); check("tolak acara tanpa alasan 4xx", 400 <= r.status_code < 500, r.status_code)
r = c.post(f"/api/event-queue/{EV_id}/decision", json={"decision": "published", "expected_attendance": 450}, headers=H(K)); check("publish acara + koreksi attendance", r.status_code == 200 and r.json().get("expected_attendance") == 450, r.text[:300])
r = c.get(f"/api/events?{RANGE}"); check("acara terbit tampil di kalender", any(e["id"] == EV_id for e in r.json()["items"]))
r = c.get("/api/feed?since=%d" % seq0, headers=MITRA); check("feed EventScheduled", any(f["type"] == "EventScheduled" and f["payload"]["event_id"] == EV_id for f in r.json()["items"]))

# Sorotan
r = c.post(f"/api/events/{EV_id}/sorotan-orders", json={"weeks": 2}, headers=H(Z)); check("order sorotan bukan penyelenggara 403", r.status_code == 403, r.status_code)
r = c.post(f"/api/events/{EV_id}/sorotan-orders", json={"weeks": 2}, headers=H(W)); O = r.json()
check("order sorotan 201 + kode unik", r.status_code == 201 and O["amount"] > 99000 * 2 and O["amount"] - 198000 < 1000, r.text[:300])
r = c.post(f"/api/events/{EV_id}/sorotan-orders", json={"weeks": 1}, headers=H(W)); check("order ganda 409", r.status_code == 409, r.status_code)
r = c.post(f"/api/sorotan-queue/{O['id']}/decision", json={"decision": "approved"}, headers=H(K)); check("approve sebelum bayar -> ditolak 4xx", 400 <= r.status_code < 500, r.status_code)
r = c.post(f"/api/sorotan-orders/{O['id']}/paid", json={"sender_name": "Warga Satu", "note": "BCA"}, headers=H(W)); check("konfirmasi bayar", r.status_code == 200 and r.json()["status"] == "awaiting_verification", r.text[:300])
r = c.post(f"/api/sorotan-orders/{O['id']}/cancel", headers=H(W)); check("cancel setelah paid 409", r.status_code == 409, r.status_code)
r = c.get("/api/sorotan-queue?status=awaiting_verification", headers=H(K)); check("sorotan-queue", any(o["id"] == O["id"] for o in r.json()["items"]))
r = c.post(f"/api/sorotan-queue/{O['id']}/decision", json={"decision": "rejected"}, headers=H(K)); check("tolak order tanpa alasan 4xx", 400 <= r.status_code < 500, r.status_code)
r = c.post(f"/api/sorotan-queue/{O['id']}/decision", json={"decision": "approved"}, headers=H(K)); check("approve order", r.status_code == 200 and r.json()["status"] == "approved", r.text[:300])
r = c.get("/api/events/featured"); check("event tampil di featured", any(e["id"] == EV_id for e in r.json()["items"]), r.text[:300])
r = c.get(f"/api/events?{RANGE}"); check("featured:true di /api/events", any(e["id"] == EV_id and e["featured"] for e in r.json()["items"]))
r = c.get(f"/api/events/{EV_id}/sorotan", headers=H(W)); check("status sorotan event", r.status_code == 200, r.text[:200])
# edit oleh penyelenggara -> kembali in_review
r = c.patch(f"/api/events/{EV_id}", json={"name": "Pagelaran Wayang Golek E2E v2"}, headers=H(W)); check("edit penyelenggara -> in_review", r.status_code == 200 and r.json()["status"] == "in_review", r.text[:200])
r = c.get(f"/api/events?{RANGE}"); check("acara hilang dari kalender saat re-review", not any(e["id"] == EV_id for e in r.json()["items"]))
r = c.post(f"/api/events/{EV_id}/feature", json={"weeks": 1}, headers=H(K)); check("feature event non-published 409", r.status_code == 409, r.status_code)
# CRUD kurator
r = c.post("/api/events", json={**ev_in, "name": "Acara Kurator E2E"}, headers=H(K)); KEV = r.json(); check("kurator buat acara langsung published", r.status_code in (200, 201), r.text[:200])
r = c.patch(f"/api/events/{KEV['id']}", json={"expected_attendance": None}, headers=H(K)); check("PATCH null field wajib 422", r.status_code == 422, r.status_code)
r = c.delete(f"/api/events/{KEV['id']}", headers=H(K)); check("hapus acara 204", r.status_code == 204, r.status_code)
r = c.delete(f"/api/events/{KEV['id']}", headers=H(K)); check("hapus lagi 404", r.status_code == 404)

# ---------- 6. Ketahanan ----------
r = c.get("/api/stories?q=%22%27%28%29%20OR%20AND%20NEAR*"); check("FTS injection tak 500", r.status_code < 500, r.status_code)
r = c.get("/api/stories?region_code=' OR 1=1 --"); check("SQLi region_code aman", r.status_code == 200 and r.json()["total"] == 0, r.text[:100])
r = c.get("/api/events/evt_x%00y"); check("id aneh tak 500", r.status_code < 500)
r = c.post("/api/auth/login", content="bukan json", headers={"Content-Type": "application/json"}); check("body rusak 422", r.status_code == 422)
r = c.options("/api/stories", headers={"Origin": "http://localhost:8081", "Access-Control-Request-Method": "GET"}); check("CORS preflight (Expo web)", r.status_code in (200, 204) and r.headers.get("access-control-allow-origin") in ("*", "http://localhost:8081"), dict(r.headers))

fails = [x for x in results if not x[1]]
print(f"\n=== {len(results) - len(fails)}/{len(results)} lolos ===")
sys.exit(1 if fails else 0)
