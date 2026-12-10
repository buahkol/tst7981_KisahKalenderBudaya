"""Aturan domain: validasi kiriman, CurationPolicy, PopularityPolicy, EuyPointsPolicy, util lokasi."""
import difflib
import json
import math
import re
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException

from .avatar import avatar_url

STORY_TYPES = {"legenda", "sejarah", "tradisi", "kuliner"}
SUB_STATUSES = {"draft", "in_review", "published", "rejected", "needs_revision"}
DECISIONS = {"published", "rejected", "needs_revision"}
EVENT_SETTINGS = {"outdoor", "indoor"}
RECURRENCES = {"annual", "once"}
BODY_MIN, BODY_MAX = 150, 3000
SUMMARY_MAX_WORDS = 80
SAVE_WEIGHT = 3
VOTE_WEIGHT = 5  # satu suara bersih (naik - turun) setara 5 kali dibaca dalam seminggu
DRAFTS_MAX = 20  # draft per pengguna; draft tidak kena batas kiriman harian, jadi tanpa ini disk STB bisa dibanjiri


# ---------- Kontribusi ----------
def validate_for_submit(sub: dict) -> None:
    """Syarat kiriman sebelum masuk in_review (lihat makalah DDD bagian a)."""
    errors = []
    if not sub["title"] or not sub["title"].strip():
        errors.append("Judul wajib diisi")
    if not sub["region_code"]:
        errors.append("Wilayah wajib dipilih")
    n = len(sub["body"] or "")
    if n < BODY_MIN or n > BODY_MAX:
        errors.append(f"Isi kisah harus {BODY_MIN} sampai {BODY_MAX} karakter (sekarang {n})")
    sources = sub["sources"] if isinstance(sub["sources"], list) else json.loads(sub["sources"] or "[]")
    if not sources and not sub["oral_knowledge"]:
        errors.append("Cantumkan minimal satu sumber atau tandai sebagai pengetahuan lisan warga")
    if sub.get("image_url") and not sub.get("image_credit"):
        errors.append("Cantumkan pemilik atau pembuat foto")
    if errors:
        raise HTTPException(422, {"code": "submission_invalid", "errors": errors})


def check_daily_limit(conn, author_id: str, limit: int) -> None:
    since = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
    n = conn.execute(
        "SELECT COUNT(*) FROM story_submissions WHERE author_id=? AND submitted_at>=?",
        (author_id, since),
    ).fetchone()[0]
    if n >= limit:
        raise HTTPException(429, {"code": "daily_limit", "message": f"Batas {limit} kiriman per 24 jam tercapai"})


# ---------- Kurasi ----------
def truncate_words(text: str, n: int = SUMMARY_MAX_WORDS) -> str:
    words = re.split(r"\s+", (text or "").strip())
    return " ".join(words[:n]) + ("…" if len(words) > n else "")


# Perapian AI hanya boleh membetulkan ejaan dan tanda baca (aturan bisnis 5). Teks yang berubah
# terlalu jauh dianggap tulisan ulang dan dibuang, sehingga kurator hanya melihat teks asli.
TIDY_MIN_SIMILARITY = 0.85
TIDY_MAX_LENGTH_DRIFT = 0.15


def tidy_rejection_reason(original: str, tidied: str | None) -> str | None:
    """Kembalikan alasan jika tidied_body bukan sekadar perapian dari original, atau None jika layak."""
    if not tidied:
        return None
    n_orig, n_tidy = len(original), len(tidied)
    if n_tidy < BODY_MIN or n_tidy > BODY_MAX:
        return f"panjang hasil rapi {n_tidy} karakter, di luar {BODY_MIN} sampai {BODY_MAX}"
    if abs(n_tidy - n_orig) > TIDY_MAX_LENGTH_DRIFT * n_orig:
        return f"panjang berubah dari {n_orig} menjadi {n_tidy} karakter (ada bagian yang hilang atau ditambah)"
    ratio = difflib.SequenceMatcher(None, original, tidied, autojunk=False).ratio()
    if ratio < TIDY_MIN_SIMILARITY:
        return f"kemiripan dengan teks asli hanya {ratio:.2f} (kalimat ditulis ulang)"
    return None


def curation_check(sub: dict, curator: dict, decision: str, duplicate_resolution: dict | None) -> None:
    """CurationPolicy: hanya kurator, bukan kiriman sendiri, duplikat wajib diputuskan."""
    if curator["role"] != "curator":
        raise HTTPException(403, "Khusus kurator budaya")
    if sub["status"] != "in_review":
        raise HTTPException(409, f"Kiriman berstatus {sub['status']}, bukan in_review")
    if sub["author_id"] == curator["id"]:
        raise HTTPException(403, "Kurator tidak boleh memutuskan kirimannya sendiri")
    if decision not in DECISIONS:
        raise HTTPException(422, f"Keputusan harus salah satu dari {sorted(DECISIONS)}")
    ai = json.loads(sub["ai_assist"]) if sub["ai_assist"] else {}
    if ai.get("duplicate_candidates") and decision == "published":
        if not duplicate_resolution or duplicate_resolution.get("kind") not in {"distinct", "linked"}:
            raise HTTPException(422, {
                "code": "duplicate_unresolved",
                "message": "Ada kandidat duplikat. Isi duplicate_resolution.kind = distinct atau linked",
            })


# ---------- Arsip & Popularitas ----------
def recompute_popularity(conn, story_id: str | None = None) -> None:
    """PopularityPolicy: popularity = read_count_7d + 3 x save_count + 5 x (upvotes - downvotes)."""
    since = (date.today() - timedelta(days=6)).isoformat()
    where, args = ("WHERE id=?", (story_id,)) if story_id else ("", ())
    conn.execute(
        f"""UPDATE stories SET
              read_count_7d = COALESCE((SELECT SUM(n) FROM story_reads_daily r
                                        WHERE r.story_id = stories.id AND r.day >= ?), 0),
              save_count = (SELECT COUNT(*) FROM saved_stories s WHERE s.story_id = stories.id)
            {where}""",
        (since, *args),
    )
    conn.execute(
        f"UPDATE stories SET popularity = read_count_7d + {SAVE_WEIGHT} * save_count"
        f" + {VOTE_WEIGHT} * (upvotes - downvotes) {where}", args,
    )


# ---------- Suara & Euy Points ----------
VOTE_VALUES = {-1, 0, 1}  # 0 = cabut suara
VOTE_MIN_ACCOUNT_DAYS = 14  # akun baru belum boleh memberi suara, supaya akun palsu tidak bisa langsung dipakai
EUY_PER_STORY = 10        # tiap kisah yang terbit (lolos kurasi) bernilai 10 poin
# Tingkat kepercayaan: (poin minimal, nama). Urut naik.
TRUST_LEVELS = [
    (0, "Pendatang"),
    (10, "Warga"),
    (50, "Penutur"),
    (150, "Penjaga Kisah"),
    (400, "Sesepuh"),
]


# Dorongan urutan dari tingkat penulis, dalam satuan "suara naik tambahan". Kecil dengan sengaja:
# cukup untuk memecah skor yang mirip, tidak sampai mengalahkan kisah yang jelas lebih disukai pembaca.
# Pendatang dan Warga tidak mendapat dorongan supaya akun baru tidak bisa langsung memanfaatkannya.
TIER_BOOST = {"Penutur": 1, "Penjaga Kisah": 2, "Sesepuh": 3}


def author_boost_sql(story_alias: str = "s") -> tuple[str, str]:
    """(JOIN, ekspresi) untuk dorongan tingkat penulis tiap kisah, dihitung dari Euy Points saat ini.

    Ekspresi bernilai 0 untuk kisah tanpa penulis (kisah awal tim). Rumus poin sama dengan euy_points."""
    join = (f"LEFT JOIN (SELECT author_id, {EUY_PER_STORY} * COUNT(*) + SUM(upvotes - downvotes) AS ep "
            f"FROM stories WHERE author_id IS NOT NULL GROUP BY author_id) ae ON ae.author_id = {story_alias}.author_id")
    cases = " ".join(f"WHEN ae.ep >= {min_pts} THEN {TIER_BOOST[name]}"
                     for min_pts, name in reversed(TRUST_LEVELS) if name in TIER_BOOST)
    return join, f"(CASE {cases} ELSE 0 END)"


def recount_votes(conn, story_id: str) -> None:
    conn.execute(
        """UPDATE stories SET
              upvotes = (SELECT COUNT(*) FROM story_votes v WHERE v.story_id = stories.id AND v.value = 1),
              downvotes = (SELECT COUNT(*) FROM story_votes v WHERE v.story_id = stories.id AND v.value = -1)
            WHERE id = ?""",
        (story_id,),
    )


def vote_allowed_from(created_at: str) -> str:
    """Waktu (ISO, UTC) akun mulai boleh memberi suara."""
    t = datetime.fromisoformat(created_at)
    if t.tzinfo is None:  # jaga-jaga untuk data lama tanpa zona waktu: anggap UTC
        t = t.replace(tzinfo=timezone.utc)
    return (t + timedelta(days=VOTE_MIN_ACCOUNT_DAYS)).isoformat()


def can_vote(created_at: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return datetime.fromisoformat(vote_allowed_from(created_at)) <= now


def check_can_vote(user: dict) -> None:
    if not can_vote(user["created_at"]):
        raise HTTPException(403, {
            "code": "account_too_new",
            "message": f"Akun baru bisa memberi suara setelah berumur {VOTE_MIN_ACCOUNT_DAYS} hari",
            "vote_allowed_from": vote_allowed_from(user["created_at"]),
        })


def trust_level(points: int) -> dict:
    """Tingkat kepercayaan dari Euy Points, beserta ambang tingkat berikutnya (None jika sudah puncak)."""
    idx = 0
    for i, (min_pts, _) in enumerate(TRUST_LEVELS):
        if points >= min_pts:
            idx = i
    nxt = TRUST_LEVELS[idx + 1][0] if idx + 1 < len(TRUST_LEVELS) else None
    return {"level": idx + 1, "name": TRUST_LEVELS[idx][1], "next_at": nxt}


def top_authors(conn, limit: int) -> list[dict]:
    """Penulis dengan Euy Points tertinggi (hanya yang punya kisah terbit). Rumus sama dengan euy_points."""
    rows = conn.execute(
        f"""SELECT u.id, u.display_name, u.role, u.avatar_updated_at, COUNT(s.id) AS n,
                  COALESCE(SUM(s.upvotes - s.downvotes), 0) AS net
           FROM users u JOIN stories s ON s.author_id = u.id
           GROUP BY u.id ORDER BY {EUY_PER_STORY} * COUNT(s.id) + net DESC, n DESC, u.display_name
           LIMIT ?""", (limit,),
    ).fetchall()
    out = []
    for r in rows:
        points = EUY_PER_STORY * r["n"] + r["net"]
        out.append({"id": r["id"], "display_name": r["display_name"], "role": r["role"],
                    "avatar_url": avatar_url(r["id"], r["avatar_updated_at"]),
                    "euy_points": points, "trust": trust_level(points), "published_stories": r["n"]})
    return out


def euy_points(conn, user_id: str) -> dict:
    """EuyPointsPolicy: euy_points = 10 x kisah terbit + (suara naik - suara turun) di kisah-kisahnya.

    Dihitung langsung dari kisah yang masih terbit, bukan disimpan sebagai penghitung terpisah, jadi
    kisah yang diturunkan kurator otomatis ikut mengurangi poin. Hanya kisah terbit yang dihitung
    (bukan kiriman), supaya poin tidak bisa digelembungkan dengan mengirim banyak draf."""
    n, net, up, down = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(upvotes - downvotes), 0), COALESCE(SUM(upvotes), 0), "
        "COALESCE(SUM(downvotes), 0) FROM stories WHERE author_id=?", (user_id,),
    ).fetchone()
    points = EUY_PER_STORY * n + net
    return {"euy_points": points, "trust": trust_level(points),
            "published_stories": n, "upvotes_received": up, "downvotes_received": down}


# ---------- Lokasi ----------
def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bbox(lat: float, lon: float, radius_km: float):
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(math.cos(math.radians(lat)), 0.01))
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


def validate_point(lat, lon, required: bool = False) -> None:
    if lat is None and lon is None:
        if required:
            raise HTTPException(422, "Lokasi (lat, lon) wajib diisi")
        return
    if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        raise HTTPException(422, "Koordinat tidak valid (WGS84)")


# ---------- Kalender ----------
EVENT_MAX_DAYS = 90           # acara (termasuk tahunan) paling lama 90 hari; tahunan > 1 tahun = tampil tiap hari
EVENT_YEAR_MIN, EVENT_YEAR_MAX = 2000, 2100
ATTENDANCE_MAX = 10_000_000  # perkiraan pengunjung; batas atas mencegah overflow INTEGER SQLite
PENDING_EVENTS_MAX = 5        # acara menunggu tinjauan (baru atau perubahan) per pengguna, mencegah antrean dibanjiri
REVIEW_URGENT_DAYS = 14       # di antrean kurator, acara yang berlangsung dalam 14 hari didahulukan
FEATURE_MAX_PER_REGION = 3    # Sorotan aktif per wilayah budaya, supaya kalender tidak penuh iklan
SOROTAN_MAX_WEEKS = 4         # satu pesanan Sorotan paling lama 4 minggu
SOROTAN_OPEN_ORDERS_MAX = 3   # pesanan belum selesai per pengguna


def is_featured(featured_until: str | None, today: date | None = None) -> bool:
    return bool(featured_until) and date.fromisoformat(featured_until) >= (today or date.today())


def feature_until(current: str | None, weeks: int, today: date | None = None) -> str:
    """Sorotan dibeli per minggu. Bila masih aktif, perpanjang dari akhir periode yang berjalan."""
    today = today or date.today()
    base = date.fromisoformat(current) + timedelta(days=1) if is_featured(current, today) else today
    return (base + timedelta(days=7 * weeks - 1)).isoformat()


def resume_feature(featured_until: str | None, paused_since: str | None, today: date | None = None) -> str | None:
    """Sorotan yang dijeda selama acara ditinjau ulang: sisa masa saat dijeda dihitung mulai hari ini.
    Tidak pernah memperpendek masa yang sudah ada."""
    if not featured_until or not paused_since:
        return featured_until
    today = today or date.today()
    until, paused = date.fromisoformat(featured_until), date.fromisoformat(paused_since)
    remaining = (until - paused).days + 1  # hari Sorotan yang belum terpakai saat dijeda
    if remaining <= 0:
        return featured_until
    return max(until, today + timedelta(days=remaining - 1)).isoformat()


def next_occurrence(ev: dict, today: date | None = None) -> tuple[date, date] | None:
    """Kemunculan acara yang sedang berlangsung atau terdekat (hingga ~13 bulan ke depan)."""
    today = today or date.today()
    occ = next(iter(occurrences(ev, today, today + timedelta(days=400))), None)
    return (occ[0], occ[1]) if occ else None


def review_urgency(row: dict, pending: dict | None, today: date | None = None) -> dict:
    """Seberapa mendesak sebuah acara di antrean kurator.

    - featured: Sorotan berbayar sedang berjalan (atau dijeda, data lama) -> paling atas
    - days_until: hari menuju kemunculan terdekat, 0 jika sedang berlangsung, None jika sudah lewat.
      Untuk perubahan, diambil yang lebih dekat antara tanggal lama (yang sedang tampil) dan tanggal baru.
    - waiting_since: sejak kapan acara menunggu kurator
    Urutan: featured dulu, lalu acara dalam REVIEW_URGENT_DAYS hari (terdekat dulu), lalu yang paling lama menunggu."""
    today = today or date.today()
    versions = [row] + ([{**row, **pending}] if pending else [])
    days = [(occ[0] - today).days if occ[0] > today else 0
            for occ in (next_occurrence(v, today) for v in versions) if occ]
    featured = is_featured(row["featured_until"], today) or bool(row["featured_paused_since"])
    waiting = (row["pending_since"] if pending else None) or row["review_requested_at"] or row["updated_at"]
    return {"featured": featured, "days_until": min(days) if days else None, "waiting_since": waiting}


def urgency_sort_key(u: dict) -> tuple:
    soon = u["days_until"] is not None and u["days_until"] <= REVIEW_URGENT_DAYS
    return (not u["featured"], u["days_until"] if soon else REVIEW_URGENT_DAYS + 1, u["waiting_since"] or "")


def sorotan_window(ev: dict, current: str | None, today: date | None = None) -> tuple[int, date | None]:
    """Berapa minggu Sorotan yang masih berguna untuk acara ini, dan kapan kemunculannya berakhir.
    Sorotan dimulai hari ini, atau sehari setelah Sorotan yang berjalan berakhir. Membeli minggu
    setelah acara selesai tidak berguna, karena acara yang sudah lewat tidak tampil di Beranda."""
    today = today or date.today()
    start = date.fromisoformat(current) + timedelta(days=1) if is_featured(current, today) else today
    occ = next(iter(occurrences(ev, start, start + timedelta(days=400))), None)
    if not occ:
        return 0, None
    end = occ[1]
    weeks = -(-((end - start).days + 1) // 7)  # pembulatan ke atas
    return min(max(weeks, 1), SOROTAN_MAX_WEEKS), end


def _shift_year(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:  # 29 Feb
        return d.replace(year=year, day=28)


def occurrences(ev: dict, frm: date, to: date):
    """Kembalikan kemunculan acara yang beririsan dengan [frm, to].
    Acara tahunan diproyeksikan ke tahun yang diminta; date_confirmed=False
    jika tanggalnya hasil proyeksi (kurator perlu memperbarui tiap tahun)."""
    start, end = date.fromisoformat(ev["start_date"]), date.fromisoformat(ev["end_date"])
    if ev["recurrence"] != "annual":
        if start <= to and end >= frm:
            yield start, end, True
        return
    span = end - start
    for y in range(frm.year - 1, to.year + 1):
        s = _shift_year(start, y)
        e = s + span
        if s <= to and e >= frm:
            yield s, e, y == start.year
