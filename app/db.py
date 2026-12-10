"""SQLite (WAL + FTS5). Satu file database, cocok untuk STB 2 GB."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import Request

from .config import settings

SCHEMA = """
-- Id seed (kisah/acara) yang pernah dimuat. Seed yang dihapus kurator tidak dimuat ulang saat restart.
CREATE TABLE IF NOT EXISTS seed_applied (id TEXT PRIMARY KEY);
-- API key per kelompok mitra untuk endpoint antar-server (saat ini GET /api/feed).
-- Yang disimpan hanya hash SHA-256; kunci utuh hanya ditampilkan sekali saat dibuat. revoked_at terisi = dicabut.
CREATE TABLE IF NOT EXISTS partner_keys (
  id TEXT PRIMARY KEY, partner TEXT NOT NULL, note TEXT,
  key_hash TEXT UNIQUE NOT NULL, key_prefix TEXT NOT NULL,
  created_by TEXT, created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS cultural_regions (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, parent TEXT, summary TEXT
);
CREATE TABLE IF NOT EXISTS region_codes (
  code TEXT PRIMARY KEY, name TEXT NOT NULL, kabkota TEXT NOT NULL,
  cultural_region_id TEXT REFERENCES cultural_regions(id)
);
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
  display_name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'contributor',
  home_region_code TEXT REFERENCES region_codes(code),
  published_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS story_submissions (
  id TEXT PRIMARY KEY, author_id TEXT NOT NULL REFERENCES users(id),
  region_code TEXT NOT NULL REFERENCES region_codes(code),
  lat REAL, lon REAL, type TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
  sources TEXT NOT NULL DEFAULT '[]', oral_knowledge INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'draft', ai_status TEXT NOT NULL DEFAULT 'none',
  ai_assist TEXT, review TEXT, story_id TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, submitted_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_sub_author ON story_submissions(author_id, submitted_at);
CREATE INDEX IF NOT EXISTS ix_sub_status ON story_submissions(status);
CREATE TABLE IF NOT EXISTS stories (
  id TEXT PRIMARY KEY, submission_id TEXT, region_code TEXT NOT NULL REFERENCES region_codes(code),
  lat REAL, lon REAL, type TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
  summary TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]', origin TEXT NOT NULL,
  author_id TEXT, author_display TEXT NOT NULL, local_label INTEGER NOT NULL DEFAULT 0,
  related_story_ids TEXT NOT NULL DEFAULT '[]',
  save_count INTEGER NOT NULL DEFAULT 0, read_count_7d INTEGER NOT NULL DEFAULT 0,
  popularity INTEGER NOT NULL DEFAULT 0, published_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_story_region ON stories(region_code, popularity DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS stories_fts USING fts5(story_id UNINDEXED, title, body);
CREATE TABLE IF NOT EXISTS story_reads_daily (
  story_id TEXT NOT NULL, day TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (story_id, day)
);
CREATE TABLE IF NOT EXISTS saved_stories (
  user_id TEXT NOT NULL, story_id TEXT NOT NULL, saved_at TEXT NOT NULL,
  PRIMARY KEY (user_id, story_id)
);
-- Suara pembaca (naik/turun) untuk kisah. Satu suara per pengguna per kisah; dasar Euy Points penulis.
CREATE TABLE IF NOT EXISTS story_votes (
  user_id TEXT NOT NULL REFERENCES users(id), story_id TEXT NOT NULL,
  value INTEGER NOT NULL CHECK (value IN (-1, 1)), voted_at TEXT NOT NULL,
  PRIMARY KEY (user_id, story_id)
);
CREATE INDEX IF NOT EXISTS ix_vote_story ON story_votes(story_id);
-- Foto profil (JPEG <= 500 KB, metadata sudah dibuang). Di database supaya ikut backup harian.
CREATE TABLE IF NOT EXISTS user_avatars (
  user_id TEXT PRIMARY KEY REFERENCES users(id), data BLOB NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cultural_events (
  id TEXT PRIMARY KEY, region_code TEXT NOT NULL REFERENCES region_codes(code),
  name TEXT NOT NULL, description TEXT, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
  lat REAL NOT NULL, lon REAL NOT NULL, location_text TEXT NOT NULL,
  setting TEXT NOT NULL, expected_attendance INTEGER NOT NULL DEFAULT 0,
  recurrence TEXT NOT NULL DEFAULT 'once', source_url TEXT,
  created_by TEXT, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_event_region ON cultural_events(region_code);
-- Pesanan Sorotan oleh penyelenggara. Status: awaiting_payment -> awaiting_verification -> approved,
-- atau rejected / cancelled / expired (tidak transfer dalam batas waktu).
-- Acara tidak pernah dihapus permanen (status 'deleted'), jadi pesanan dan bukti bayarnya tetap ada
-- walaupun event_id masih ON DELETE CASCADE.
CREATE TABLE IF NOT EXISTS sorotan_orders (
  id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES cultural_events(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id), weeks INTEGER NOT NULL,
  price_per_week INTEGER NOT NULL, unique_code INTEGER NOT NULL, amount INTEGER NOT NULL,
  status TEXT NOT NULL, sender_name TEXT, transfer_note TEXT, paid_at TEXT,
  expires_at TEXT NOT NULL, decided_by TEXT, decided_at TEXT, decision_note TEXT, featured_until TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sorotan_status ON sorotan_orders(status, updated_at);
CREATE INDEX IF NOT EXISTS ix_sorotan_user ON sorotan_orders(user_id, created_at);
CREATE TABLE IF NOT EXISTS ai_cache (
  key TEXT PRIMARY KEY, result TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS domain_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL,
  payload TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect() -> sqlite3.Connection:
    d = os.path.dirname(settings.db_path)
    if d:
        os.makedirs(d, exist_ok=True)
    # check_same_thread=False: FastAPI menjalankan dependency sinkron (get_db, current_user) dan endpoint
    # di thread pool, jadi satu koneksi per request bisa dipakai dari beberapa thread secara bergantian
    # (tidak bersamaan). Tanpa ini SQLite melempar ProgrammingError secara acak -> HTTP 500.
    conn = sqlite3.connect(settings.db_path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-8000")  # ~8 MB
    return conn


@contextmanager
def tx():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_db(request: Request):
    """FastAPI dependency: satu koneksi per request, commit di akhir.

    Selalu dipakai sebagai Depends(get_db, scope="function"). Dengan scope bawaan ("request"),
    FastAPI baru menjalankan kode sesudah yield SETELAH respons terkirim: klien sudah menerima 201
    padahal commit belum terjadi (dan bisa gagal), dan request berikutnya bisa membaca data lama.

    Request yang mengubah data langsung mengambil kunci tulis (BEGIN IMMEDIATE) sebelum membaca apa pun.
    Tanpa ini, dua request bisa sama-sama membaca status lama lalu sama-sama menulis: dua kurator yang
    menekan "Terbitkan" bersamaan menghasilkan dua kisah dari satu kiriman. SQLite memang hanya punya
    satu penulis, jadi ini tidak mengurangi throughput; request GET tetap bebas membaca (WAL)."""
    with tx() as conn:
        if request.method not in READ_METHODS:
            conn.execute("BEGIN IMMEDIATE")
        yield conn


# Kolom yang ditambahkan setelah rilis awal. CREATE TABLE IF NOT EXISTS tidak menambah kolom ke tabel
# yang sudah ada, jadi database lama di STB dimigrasi di sini (idempoten).
MIGRATIONS = {
    "cultural_events": [
        # Acara dari pengguna masuk in_review dulu; acara lama dan buatan kurator langsung published.
        ("status", "TEXT NOT NULL DEFAULT 'published'"),
        ("review_note", "TEXT"),
        # Sorotan (listing berbayar): aktif selama featured_until >= hari ini.
        ("featured_until", "TEXT"),
        # Foto acara (URL https, opsional): latar kartu Sorotan dan sampul Detail Acara.
        ("image_url", "TEXT"),
        # Tanggal acara bersorotan masuk tinjauan ulang karena diubah penyelenggara. Saat disetujui lagi,
        # sisa masa Sorotan yang tertahan dikembalikan (lihat decide_event), lalu kolom ini dikosongkan.
        ("featured_paused_since", "TEXT"),
        # Perubahan dari penyelenggara untuk acara yang sudah terbit (JSON kolom -> nilai baru). Selama
        # ditinjau, acara tetap tampil dengan data lama; disetujui = diterapkan, ditolak = dibuang.
        ("pending_changes", "TEXT"),
        ("pending_since", "TEXT"),
        # Kapan acara mulai menunggu kurator (ajuan baru / diajukan ulang). Tidak bergeser saat acara
        # diubah lagi selama menunggu, supaya penyelenggara tidak terlempar ke belakang antrean.
        ("review_requested_at", "TEXT"),
    ],
    "story_submissions": [
        # Foto kiriman (link https) beserta pemilik/pembuatnya dan lisensinya; disalin ke kisah saat terbit.
        ("image_url", "TEXT"),
        ("image_credit", "TEXT"),
        ("image_license", "TEXT"),
    ],
    "users": [
        # Detik (epoch) kata sandi terakhir diganti. Token yang dibuat sebelum itu ditolak.
        ("password_changed_at", "INTEGER"),
        # Waktu foto profil terakhir diganti (NULL = tanpa foto); dipakai sebagai versi di avatar_url.
        ("avatar_updated_at", "TEXT"),
    ],
    "stories": [
        # Foto kisah: kisah seed memakai berkas bebas Wikimedia Commons, wajib disertai kredit & lisensi.
        ("image_url", "TEXT"),
        ("image_credit", "TEXT"),
        ("image_license", "TEXT"),
        ("image_page", "TEXT"),
        # Suara pembaca, dihitung ulang dari story_votes setiap ada suara baru.
        ("upvotes", "INTEGER NOT NULL DEFAULT 0"),
        ("downvotes", "INTEGER NOT NULL DEFAULT 0"),
    ],
}


def migrate(conn: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_event_status ON cultural_events(status)")


def init_db() -> None:
    with tx() as conn:
        conn.executescript(SCHEMA)
        migrate(conn)


def emit(conn: sqlite3.Connection, type_: str, payload: dict) -> None:
    conn.execute(
        "INSERT INTO domain_events(type, payload, created_at) VALUES (?,?,?)",
        (type_, json.dumps(payload, ensure_ascii=False), now_iso()),
    )
