"""Bantuan Kurasi AI + anti-corruption layer ke mesin LLM.

Urutan: llama.cpp di laptop (via Tailscale) -> DeepSeek API -> tanpa AI.
Hasil apa pun diterjemahkan ke value object AiAssist yang sama, sehingga
model kurasi tidak peduli mesin mana yang dipakai. AI hanya memberi saran.
"""
import hashlib
import json
import logging
import re

import httpx

from .config import settings
from .db import emit, now_iso, tx
from .domain import SUMMARY_MAX_WORDS, truncate_words

log = logging.getLogger("kkb.ai")
last_engine_status: dict = {"engine": None, "at": None, "error": None}

SYSTEM_PROMPT = (
    "Kamu asisten kurator kisah budaya Indonesia. Balas HANYA dengan JSON valid berbentuk "
    '{"tidied_body": str, "summary": str, "flags": [str]}. '
    "tidied_body: perbaiki ejaan dan tanda baca bahasa Indonesia TANPA mengubah makna, fakta, "
    "nama, atau gaya bercerita. summary: ringkasan paling banyak 80 kata. "
    "flags: isi dengan nilai dari daftar [\"SARA\", \"info_pribadi\", \"kekerasan\", \"promosi\"] "
    "hanya jika teks benar-benar mengandungnya, selain itu []."
)


STOPWORDS = set("""yang dengan untuk dari pada dalam atau juga karena sebagai adalah akan oleh
tidak sudah masih para kini lalu saat setelah sejak tahun bahwa menjadi warga kampung kota
bandung tempat sangat lebih banyak hingga sampai antara mereka sebuah dapat secara""".split())


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[0-9a-zà-ÿ]{4,}", text.lower()) if w not in STOPWORDS}


def find_duplicates(conn, sub: dict, limit: int = 3, min_overlap: float = 0.3) -> list[dict]:
    """Kandidat duplikat: kisah terbit di wilayah budaya yang sama, diurutkan FTS5 (bm25),
    lalu disaring dengan rasio kata kunci kiriman yang juga muncul di kisah tersebut."""
    terms = _terms(f"{sub['title']} {sub['body']}")
    if not terms:
        return []
    q = " OR ".join(f'"{t}"' for t in list(terms)[:40])
    rows = conn.execute(
        """SELECT s.id, s.title, s.body, s.region_code
           FROM stories_fts JOIN stories s ON s.id = stories_fts.story_id
           JOIN region_codes rc ON rc.code = s.region_code
           WHERE stories_fts MATCH ?
             AND rc.cultural_region_id = (SELECT cultural_region_id FROM region_codes WHERE code=?)
           ORDER BY bm25(stories_fts) LIMIT 10""",
        (q, sub["region_code"]),
    ).fetchall()
    out = []
    for r in rows:
        overlap = len(terms & _terms(f"{r['title']} {r['body']}")) / len(terms)
        if overlap >= min_overlap:
            out.append({"story_id": r["id"], "title": r["title"], "region_code": r["region_code"],
                        "similarity": round(overlap, 2)})
    return sorted(out, key=lambda x: -x["similarity"])[:limit]


def _parse(content: str) -> dict:
    m = re.search(r"\{.*\}", content, re.S)
    data = json.loads(m.group(0) if m else content)
    flags = [f for f in data.get("flags", []) if isinstance(f, str)][:5]
    return {
        "tidied_body": str(data.get("tidied_body") or "").strip() or None,
        "summary": truncate_words(str(data.get("summary") or ""), SUMMARY_MAX_WORDS) or None,
        "flags": flags,
    }


async def _chat(base_url: str, model: str, api_key: str | None, timeout: float, title: str, body: str) -> dict:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    payload = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 1500,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Judul: {title}\n\nIsi:\n{body}"},
        ],
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(base_url.rstrip("/") + "/chat/completions", json=payload, headers=headers)
        r.raise_for_status()
        return _parse(r.json()["choices"][0]["message"]["content"])


async def generate(title: str, body: str) -> tuple[dict, str]:
    """Coba llama.cpp lalu DeepSeek. Kembalikan (hasil, engine)."""
    engines = []
    if settings.llm_base_url:
        engines.append(("local", settings.llm_base_url, settings.llm_model, None, settings.llm_timeout))
    if settings.deepseek_api_key:
        engines.append(("deepseek", settings.deepseek_base_url, settings.deepseek_model,
                        settings.deepseek_api_key, settings.deepseek_timeout))
    for name, url, model, key, timeout in engines:
        try:
            res = await _chat(url, model, key, timeout, title, body)
            last_engine_status.update(engine=name, at=now_iso(), error=None)
            return res, name
        except Exception as e:  # timeout, koneksi, JSON rusak
            log.warning("AI engine %s gagal: %s", name, e)
            last_engine_status.update(engine=name, at=now_iso(), error=f"{type(e).__name__}: {e}"[:200])
    return {"tidied_body": None, "summary": truncate_words(body), "flags": []}, "none"


async def run_assist(submission_id: str) -> None:
    """Dijalankan di background setelah kiriman masuk in_review."""
    with tx() as conn:
        row = conn.execute("SELECT * FROM story_submissions WHERE id=?", (submission_id,)).fetchone()
        if not row or row["status"] != "in_review":
            return
        sub = dict(row)
        conn.execute("UPDATE story_submissions SET ai_status='running' WHERE id=?", (submission_id,))
        dups = find_duplicates(conn, sub)
        key = hashlib.sha256(f"{sub['title']}\n{sub['body']}".encode()).hexdigest()
        cached = conn.execute("SELECT result FROM ai_cache WHERE key=?", (key,)).fetchone()

    if cached:
        res = json.loads(cached["result"])
        engine = res.pop("engine", "cache")
    else:
        res, engine = await generate(sub["title"], sub["body"])

    assist = {**res, "duplicate_candidates": dups, "engine": engine, "generated_at": now_iso()}
    with tx() as conn:
        if engine != "none" and not cached:
            conn.execute("INSERT OR REPLACE INTO ai_cache(key, result, created_at) VALUES (?,?,?)",
                         (key, json.dumps({**res, "engine": engine}, ensure_ascii=False), now_iso()))
        conn.execute(
            "UPDATE story_submissions SET ai_assist=?, ai_status=?, updated_at=? WHERE id=? AND status='in_review'",
            (json.dumps(assist, ensure_ascii=False), "done" if engine != "none" else "failed", now_iso(), submission_id),
        )
        emit(conn, "AiAssistCompleted", {"submission_id": submission_id, "engine": engine})
