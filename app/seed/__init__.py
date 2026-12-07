"""Muat data awal: wilayah budaya, 77 kode kecamatan Bandung Raya, kisah seed, acara tahunan."""
import json
import logging
from pathlib import Path

from ..db import now_iso, tx
from ..domain import truncate_words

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

        # Per id, supaya kisah seed yang ditambahkan belakangan ikut masuk ke database yang sudah berjalan.
        ts = now_iso()
        added = 0
        for s in _load("stories.json"):
            cur = conn.execute(
                "INSERT OR IGNORE INTO stories(id,region_code,lat,lon,type,title,body,summary,sources,origin,"
                "author_display,published_at) VALUES (?,?,?,?,?,?,?,?,?, 'seed_ai', ?, ?)",
                (s["id"], s["region_code"], s["lat"], s["lon"], s["type"], s["title"], s["body"],
                 s.get("summary") or truncate_words(s["body"]), json.dumps(s["sources"], ensure_ascii=False),
                 SEED_AUTHOR, ts),
            )
            if cur.rowcount:
                conn.execute("INSERT INTO stories_fts(story_id,title,body) VALUES (?,?,?)", (s["id"], s["title"], s["body"]))
                added += 1
        if added:
            log.info("Seed kisah dimuat: %d baru", added)

        if not conn.execute("SELECT 1 FROM cultural_events LIMIT 1").fetchone():
            for e in _load("events.json"):
                conn.execute(
                    "INSERT INTO cultural_events(id,region_code,name,description,start_date,end_date,lat,lon,"
                    "location_text,setting,expected_attendance,recurrence,source_url,updated_at) VALUES "
                    "(:id,:region_code,:name,:description,:start_date,:end_date,:lat,:lon,:location_text,:setting,"
                    ":expected_attendance,:recurrence,:source_url,:updated_at)", {**e, "updated_at": now_iso()},
                )
            log.info("Seed acara dimuat")
