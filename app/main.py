"""Kisah & Kalender Budaya: layanan inti (core) untuk STB."""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import ai
from .auth import hash_password, new_id
from .config import check_settings, settings
from .db import init_db, now_iso, tx
from .domain import recompute_popularity
from .routers import account, archive, calendar, curation, sorotan
from .seed import load_seed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("kkb")


def bootstrap_curator() -> None:
    if not (settings.bootstrap_curator_email and settings.bootstrap_curator_password):
        return
    with tx() as conn:
        email = settings.bootstrap_curator_email.lower()
        if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            return
        conn.execute(
            "INSERT INTO users(id,email,password_hash,display_name,role,created_at) VALUES (?,?,?,?, 'curator', ?)",
            (new_id("usr"), email, hash_password(settings.bootstrap_curator_password), "Kurator Utama", now_iso()),
        )
        log.info("Kurator awal dibuat: %s", email)


async def popularity_loop() -> None:
    """Hitung ulang skor populer tiap jam supaya jendela 7 hari bergeser."""
    while True:
        try:
            with tx() as conn:
                recompute_popularity(conn)
        except Exception as e:
            log.warning("recompute_popularity gagal: %s", e)
        await asyncio.sleep(3600)


async def resume_ai_jobs() -> None:
    """BackgroundTasks hanya hidup di memori: kiriman yang sedang/menunggu diproses AI saat server
    restart akan macet di queued/running. Jalankan ulang satu per satu setelah start."""
    with tx() as conn:
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM story_submissions WHERE status='in_review' AND ai_status IN ('queued','running') "
            "ORDER BY submitted_at").fetchall()]
    if ids:
        log.info("Melanjutkan %d tugas AI yang terputus", len(ids))
    for sid in ids:
        await ai.run_assist(sid)


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_settings(settings)
    init_db()
    if settings.seed_on_start:
        load_seed()
    bootstrap_curator()
    tasks = [asyncio.create_task(popularity_loop()), asyncio.create_task(resume_ai_jobs())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(
    title="Kisah & Kalender Budaya API",
    version="1.0.0",
    description="Layanan inti Jelajah Nusantara: kisah budaya hasil crowdsourcing yang dikurasi, "
                "dan kalender acara budaya Bandung Raya.",
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])
for r in (account.router, curation.router, archive.router, calendar.router, sorotan.router):
    app.include_router(r)


@app.get("/health", tags=["sistem"])
def health():
    with tx() as conn:
        n_story = conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0]
        n_event = conn.execute("SELECT COUNT(*) FROM cultural_events").fetchone()[0]
    return {
        "status": "ok", "service": "kisah-kalender-budaya", "stories": n_story, "events": n_event,
        "ai": {"local_configured": bool(settings.llm_base_url),
               "deepseek_configured": bool(settings.deepseek_api_key),
               # Pesan error mentah tidak ditampilkan: isinya bisa memuat URL/IP Tailscale laptop AI
               "last": {"engine": ai.last_engine_status["engine"], "at": ai.last_engine_status["at"],
                        "ok": ai.last_engine_status["error"] is None}},
    }
