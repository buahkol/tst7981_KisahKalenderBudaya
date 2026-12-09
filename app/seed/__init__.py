"""Muat data awal: wilayah budaya, 77 kode kecamatan Bandung Raya, kisah seed, acara tahunan."""
import json
import logging
from pathlib import Path

from ..db import now_iso, tx
from ..config import settings
from ..domain import FEATURE_MAX_PER_REGION, feature_until, truncate_words

HERE = Path(__file__).parent
SEED_AUTHOR = "Tim Kisah & Kalender Budaya (disusun dari Wikipedia)"
IMAGE_FIELDS = ("image_url", "image_credit", "image_license", "image_page")
log = logging.getLogger("kkb.seed")


def _load(name: str):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def load_seed() -> None:
    with tx() as conn:
        if not conn.execute("SELECT 1 FROM cultural_regions LIMIT 1").fetchone():
            for r in _load("cultural_regions.json"):
                conn.execute("INSERT INTO cultural_regions(id,name,parent,summary) VALUES (:id,:name,:parent,:summary)", r)
            for c in _load("region_codes.json"):
                conn.execute("INSERT INTO region_codes(code,name,kabkota,cultural_region_id) "
                             "VALUES (:code,:name,:kabkota,:cultural_region_id)", c)
            log.info("Seed wilayah dimuat")

        _backfill_legacy(conn)
        ts = now_iso()

        def add_story(s):
            cur = conn.execute(
                "INSERT OR IGNORE INTO stories(id,region_code,lat,lon,type,title,body,summary,sources,origin,"
                "author_display,published_at,image_url,image_credit,image_license,image_page) "
                "VALUES (?,?,?,?,?,?,?,?,?, 'seed_ai', ?,?,?,?,?,?)",
                (s["id"], s["region_code"], s["lat"], s["lon"], s["type"], s["title"], s["body"],
                 s.get("summary") or truncate_words(s["body"]), json.dumps(s["sources"], ensure_ascii=False),
                 SEED_AUTHOR, ts, *(s.get(k) for k in IMAGE_FIELDS)),
            )
            if cur.rowcount:
                conn.execute("INSERT INTO stories_fts(story_id,title,body) VALUES (?,?,?)",
                             (s["id"], s["title"], s["body"]))
            return cur.rowcount

        def add_event(e):
            return conn.execute(
                "INSERT OR IGNORE INTO cultural_events(id,region_code,name,description,start_date,end_date,lat,lon,"
                "location_text,setting,expected_attendance,recurrence,source_url,image_url,updated_at) VALUES "
                "(:id,:region_code,:name,:description,:start_date,:end_date,:lat,:lon,:location_text,:setting,"
                ":expected_attendance,:recurrence,:source_url,:image_url,:updated_at)",
                {**e, "image_url": e.get("image_url"), "updated_at": ts},
            ).rowcount

        for name, add in (("stories.json", add_story), ("events.json", add_event)):
            n = _apply(conn, _load(name), add)
            if n:
                log.info("Seed %s: %d baru", name, n)
        _backfill_images(conn)
        _clear_seed_points(conn)

    if settings.seed_sorotan:
        load_sorotan_demo()

def _apply(conn, items, add) -> int:
    """Muat tiap id seed sekali seumur database: yang sudah pernah dimuat lalu dihapus kurator
    (takedown kisah, DELETE acara) tidak muncul lagi saat restart."""
    added = 0
    for it in items:
        if conn.execute("SELECT 1 FROM seed_applied WHERE id=?", (it["id"],)).fetchone():
            continue
        added += add(it) or 0
        conn.execute("INSERT INTO seed_applied(id) VALUES (?)", (it["id"],))
    return added


def _backfill_images(conn) -> None:
    """Kisah seed yang dimuat sebelum ada kolom foto: isi fotonya dari stories.json (hanya yang masih kosong)."""
    n = 0
    for s in _load("stories.json"):
        if s.get("image_url"):
            n += conn.execute(
                "UPDATE stories SET image_url=?, image_credit=?, image_license=?, image_page=? "
                "WHERE id=? AND origin='seed_ai' AND image_url IS NULL",
                (*(s.get(k) for k in IMAGE_FIELDS), s["id"])).rowcount
    if n:
        log.info("Foto kisah seed diisi: %d", n)


def _clear_seed_points(conn) -> None:
    """Kisah seed yang di stories.json sengaja tanpa titik (alat musik, tari, makanan) dulu dimuat dengan
    titik cadangan pusat kota. Kosongkan titiknya di database lama supaya app tidak membuka peta ke sana."""
    ids = [(s["id"],) for s in _load("stories.json") if s.get("lat") is None]
    n = sum(conn.execute("UPDATE stories SET lat=NULL, lon=NULL WHERE id=? AND origin='seed_ai' "
                         "AND lat IS NOT NULL", i).rowcount for i in ids)
    if n:
        log.info("Titik cadangan kisah seed dikosongkan: %d", n)


def _backfill_legacy(conn) -> None:
    """Database dari sebelum ada seed_applied: loader lama memuat semua sty_seed*/evt_seed* sekaligus,
    jadi id itu dianggap sudah dimuat (termasuk yang sudah dihapus kurator)."""
    if conn.execute("SELECT 1 FROM seed_applied LIMIT 1").fetchone():
        return
    for table, name, prefix in (("stories WHERE origin='seed_ai'", "stories.json", "sty_seed"),
                                ("cultural_events", "events.json", "evt_seed")):
        if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            conn.executemany("INSERT OR IGNORE INTO seed_applied(id) VALUES (?)",
                             [(x["id"],) for x in _load(name) if x["id"].startswith(prefix)])


def load_sorotan_demo() -> None:
    """Contoh Sorotan supaya bagian Sorotan di Beranda tidak kosong saat demo.

    Hanya menyentuh acara yang terbit dan belum pernah disorot (featured_until NULL): setelah masa
    tayangnya habis, featured_until tetap terisi tanggal lampau sehingga contoh ini tidak aktif lagi
    setiap restart. Batas slot per wilayah tetap dihormati."""
    from ..routers.calendar import sorotan_slots_taken  # impor di sini: routers bergantung pada modul lain

    with tx() as conn:
        for s in _load("sorotan.json"):
            row = conn.execute("SELECT * FROM cultural_events WHERE id=? AND status='published' "
                               "AND featured_until IS NULL", (s["event_id"],)).fetchone()
            if not row or sorotan_slots_taken(conn, row) >= FEATURE_MAX_PER_REGION:
                continue
            conn.execute("UPDATE cultural_events SET featured_until=?, updated_at=? WHERE id=?",
                         (feature_until(None, s["weeks"]), now_iso(), row["id"]))
            log.info("Contoh Sorotan diaktifkan: %s", row["name"])
