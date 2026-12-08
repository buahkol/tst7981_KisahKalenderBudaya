"""Muat data awal: wilayah budaya, 77 kode kecamatan Bandung Raya, kisah seed, acara tahunan."""
import json
import logging
from pathlib import Path

from ..db import now_iso, tx
from ..config import settings
from ..domain import FEATURE_MAX_PER_REGION, feature_until, truncate_words

HERE = Path(__file__).parent
SEED_AUTHOR = "Tim Kisah & Kalender Budaya (disusun dari Wikipedia)"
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

        if not conn.execute("SELECT 1 FROM stories WHERE origin='seed_ai' LIMIT 1").fetchone():
            ts = now_iso()
            for s in _load("stories.json"):
                conn.execute(
                    "INSERT OR IGNORE INTO stories(id,region_code,lat,lon,type,title,body,summary,sources,origin,"
                    "author_display,published_at) VALUES (?,?,?,?,?,?,?,?,?, 'seed_ai', ?, ?)",
                    (s["id"], s["region_code"], s["lat"], s["lon"], s["type"], s["title"], s["body"],
                     s.get("summary") or truncate_words(s["body"]), json.dumps(s["sources"], ensure_ascii=False),
                     SEED_AUTHOR, ts),
                )
                conn.execute("INSERT INTO stories_fts(story_id,title,body) VALUES (?,?,?)", (s["id"], s["title"], s["body"]))
            log.info("Seed kisah dimuat")

        if not conn.execute("SELECT 1 FROM cultural_events LIMIT 1").fetchone():
            for e in _load("events.json"):
                conn.execute(
                    "INSERT INTO cultural_events(id,region_code,name,description,start_date,end_date,lat,lon,"
                    "location_text,setting,expected_attendance,recurrence,source_url,updated_at) VALUES "
                    "(:id,:region_code,:name,:description,:start_date,:end_date,:lat,:lon,:location_text,:setting,"
                    ":expected_attendance,:recurrence,:source_url,:updated_at)", {**e, "updated_at": now_iso()},
                )
            log.info("Seed acara dimuat")

    if settings.seed_sorotan:
        load_sorotan_demo()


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
