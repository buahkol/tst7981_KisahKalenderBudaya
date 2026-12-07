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

        _backfill_legacy(conn)
        ts = now_iso()

        def add_story(s):
            cur = conn.execute(
                "INSERT OR IGNORE INTO stories(id,region_code,lat,lon,type,title,body,summary,sources,origin,"
                "author_display,published_at) VALUES (?,?,?,?,?,?,?,?,?, 'seed_ai', ?, ?)",
                (s["id"], s["region_code"], s["lat"], s["lon"], s["type"], s["title"], s["body"],
                 s.get("summary") or truncate_words(s["body"]), json.dumps(s["sources"], ensure_ascii=False),
                 SEED_AUTHOR, ts),
            )
            if cur.rowcount:
                conn.execute("INSERT INTO stories_fts(story_id,title,body) VALUES (?,?,?)",
                             (s["id"], s["title"], s["body"]))
            return cur.rowcount

        def add_event(e):
            return conn.execute(
                "INSERT OR IGNORE INTO cultural_events(id,region_code,name,description,start_date,end_date,lat,lon,"
                "location_text,setting,expected_attendance,recurrence,source_url,updated_at) VALUES "
                "(:id,:region_code,:name,:description,:start_date,:end_date,:lat,:lon,:location_text,:setting,"
                ":expected_attendance,:recurrence,:source_url,:updated_at)", {**e, "updated_at": ts},
            ).rowcount

        for name, add in (("stories.json", add_story), ("events.json", add_event)):
            n = _apply(conn, _load(name), add)
            if n:
                log.info("Seed %s: %d baru", name, n)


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
