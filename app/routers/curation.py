"""Konteks Kontribusi (kiriman) dan Kurasi (antrian + keputusan kurator)."""
import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException

from .. import ai
from ..auth import current_user, new_id, require_curator
from ..config import settings
from ..db import emit, get_db, now_iso
from ..domain import DRAFTS_MAX, check_daily_limit, curation_check, truncate_words, validate_for_submit, validate_point
from ..schemas import DecisionIn, SubmissionIn, SubmissionPatch, submission_out

router = APIRouter(prefix="/api", tags=["kontribusi & kurasi"])


def _region_exists(conn, code: str) -> None:
    if not conn.execute("SELECT 1 FROM region_codes WHERE code=?", (code,)).fetchone():
        raise HTTPException(422, f"region_code {code} tidak dikenal (lihat GET /api/regions/codes)")


def _get_sub(conn, sid: str):
    row = conn.execute("SELECT * FROM story_submissions WHERE id=?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "Kiriman tidak ditemukan")
    return dict(row)


def _submit(conn, sub: dict, user: dict, bg: BackgroundTasks) -> None:
    validate_for_submit(sub)
    check_daily_limit(conn, user["id"], settings.max_submissions_per_day)
    ts = now_iso()
    # Kandidat duplikat dicari langsung di database saat kiriman masuk, bukan menunggu tugas AI,
    # supaya aturan "duplikat wajib diputuskan" berlaku walau AI masih antre, lambat, atau mati.
    first_assist = json.dumps({"duplicate_candidates": ai.find_duplicates(conn, sub)}, ensure_ascii=False)
    conn.execute(
        "UPDATE story_submissions SET status='in_review', ai_status='queued', ai_assist=?, review=NULL, "
        "submitted_at=?, updated_at=? WHERE id=?", (first_assist, ts, ts, sub["id"]),
    )
    emit(conn, "SubmissionReceived", {"submission_id": sub["id"], "region_code": sub["region_code"]})
    conn.commit()  # pastikan tersimpan sebelum tugas AI di background membaca kiriman
    bg.add_task(ai.run_assist, sub["id"])


# ---------- Kontribusi ----------
@router.post("/submissions", status_code=201)
def create_submission(body: SubmissionIn, bg: BackgroundTasks, submit: bool = False,
                      user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Buat kiriman berstatus draft. Pakai ?submit=true untuk langsung mengirim ke kurasi."""
    _region_exists(conn, body.region_code)
    validate_point(body.lat, body.lon)
    n_draft = conn.execute("SELECT COUNT(*) FROM story_submissions WHERE author_id=? AND status='draft'",
                           (user["id"],)).fetchone()[0]
    if n_draft >= DRAFTS_MAX:
        raise HTTPException(429, f"Maksimal {DRAFTS_MAX} draft; kirim atau hapus draft lama dulu")
    sid, ts = new_id("sub"), now_iso()
    conn.execute(
        "INSERT INTO story_submissions(id,author_id,region_code,lat,lon,type,title,body,sources,oral_knowledge,"
        "image_url,image_credit,image_license,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'draft', ?, ?)",
        (sid, user["id"], body.region_code, body.lat, body.lon, body.type, body.title.strip(), body.body.strip(),
         json.dumps([s.model_dump() for s in body.sources], ensure_ascii=False), int(body.oral_knowledge),
         body.image_url, body.image_credit, body.image_license, ts, ts),
    )
    if submit:
        _submit(conn, _get_sub(conn, sid), user, bg)
    return submission_out(_get_sub(conn, sid))


@router.get("/submissions")
def my_submissions(status: str | None = None, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    q, args = "SELECT * FROM story_submissions WHERE author_id=?", [user["id"]]
    if status:
        q += " AND status=?"
        args.append(status)
    rows = conn.execute(q + " ORDER BY updated_at DESC", args).fetchall()
    return {"items": [submission_out(r) for r in rows]}


@router.get("/submissions/{sid}")
def get_submission(sid: str, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    sub = _get_sub(conn, sid)
    if sub["author_id"] != user["id"] and user["role"] != "curator":
        raise HTTPException(404, "Kiriman tidak ditemukan")
    return submission_out(sub)


@router.patch("/submissions/{sid}")
def edit_submission(sid: str, body: SubmissionPatch, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    """Ubah kiriman draft atau needs_revision. Kiriman needs_revision kembali menjadi draft."""
    sub = _get_sub(conn, sid)
    if sub["author_id"] != user["id"]:
        raise HTTPException(403, "Hanya penulis yang boleh mengubah kiriman")
    if sub["status"] not in {"draft", "needs_revision"}:
        raise HTTPException(409, f"Kiriman berstatus {sub['status']} tidak bisa diubah")
    changes = body.model_dump(exclude_unset=True)
    if "region_code" in changes:
        _region_exists(conn, changes["region_code"])
    if "sources" in changes:
        changes["sources"] = json.dumps(changes["sources"], ensure_ascii=False)
    if "oral_knowledge" in changes:
        changes["oral_knowledge"] = int(changes["oral_knowledge"])
    merged = {**sub, **changes}
    validate_point(merged["lat"], merged["lon"])
    changes.update(status="draft", updated_at=now_iso())
    cols = ", ".join(f"{k}=?" for k in changes)
    conn.execute(f"UPDATE story_submissions SET {cols} WHERE id=?", (*changes.values(), sid))
    return submission_out(_get_sub(conn, sid))


@router.post("/submissions/{sid}/submit")
def submit_submission(sid: str, bg: BackgroundTasks, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    sub = _get_sub(conn, sid)
    if sub["author_id"] != user["id"]:
        raise HTTPException(403, "Hanya penulis yang boleh mengirim")
    if sub["status"] not in {"draft", "needs_revision"}:
        raise HTTPException(409, f"Kiriman berstatus {sub['status']}")
    _submit(conn, sub, user, bg)
    return submission_out(_get_sub(conn, sid))


@router.delete("/submissions/{sid}", status_code=204)
def delete_draft(sid: str, user=Depends(current_user), conn=Depends(get_db, scope="function")):
    sub = _get_sub(conn, sid)
    if sub["author_id"] != user["id"] or sub["status"] != "draft":
        raise HTTPException(409, "Hanya draft milik sendiri yang bisa dihapus")
    conn.execute("DELETE FROM story_submissions WHERE id=?", (sid,))


# ---------- Kurasi ----------
@router.get("/review-queue", tags=["kurasi"])
def review_queue(curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    rows = conn.execute(
        "SELECT s.*, u.display_name AS author_name FROM story_submissions s JOIN users u ON u.id=s.author_id "
        "WHERE s.status='in_review' ORDER BY s.submitted_at"
    ).fetchall()
    return {"items": [{**submission_out(r), "author_name": r["author_name"]} for r in rows]}


@router.post("/review-queue/{sid}/ai-retry", tags=["kurasi"])
def ai_retry(sid: str, bg: BackgroundTasks, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    sub = _get_sub(conn, sid)
    if sub["status"] != "in_review":
        raise HTTPException(409, "Hanya kiriman in_review")
    conn.execute("UPDATE story_submissions SET ai_status='queued' WHERE id=?", (sid,))
    conn.commit()
    bg.add_task(ai.run_assist, sid)
    return {"id": sid, "ai_status": "queued"}


@router.post("/review-queue/{sid}/decision", tags=["kurasi"])
def decide(sid: str, body: DecisionIn, curator=Depends(require_curator), conn=Depends(get_db, scope="function")):
    sub = _get_sub(conn, sid)
    if sub["status"] == "in_review":
        # Kiriman lama (masuk sebelum duplikat dicari saat kirim) yang AI-nya belum selesai
        assist = json.loads(sub["ai_assist"]) if sub["ai_assist"] else {}
        if "duplicate_candidates" not in assist:
            assist["duplicate_candidates"] = ai.find_duplicates(conn, sub)
            sub["ai_assist"] = json.dumps(assist, ensure_ascii=False)
            conn.execute("UPDATE story_submissions SET ai_assist=? WHERE id=?", (sub["ai_assist"], sid))
            # Simpan walau keputusan di bawah ditolak (kurator perlu melihat kandidatnya), lalu ambil lagi
            # kunci tulis dan baca ulang kiriman, supaya dua kurator tetap tidak bisa memutuskan bersamaan
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            sub = _get_sub(conn, sid)
    res = body.duplicate_resolution.model_dump() if body.duplicate_resolution else None
    decision = body.decision
    if res and res["kind"] == "duplicate" and decision == "published":
        # Kiriman duplikat tidak diterbitkan. Minta revisi tetap minta revisi: dulu pilihan duplikat
        # mengubah keputusan apa pun menjadi tolak, termasuk "Minta revisi".
        decision = "rejected"
    curation_check(sub, curator, decision, res)
    if decision == "published" and res and res["kind"] == "linked":
        if not res.get("story_id") or not conn.execute(
            "SELECT 1 FROM stories WHERE id=?", (res["story_id"],)
        ).fetchone():
            raise HTTPException(422, "duplicate_resolution.story_id wajib berisi id kisah terbit yang ditautkan")
    if decision in {"rejected", "needs_revision"} and not body.reason.strip():
        raise HTTPException(422, "Alasan wajib diisi untuk tolak atau minta revisi")

    ts = now_iso()
    review = {"decision": decision, "reason": body.reason, "curator_id": curator["id"],
              "duplicate_resolution": res, "decided_at": ts}
    story_id = None
    if decision == "published":
        ai_assist = json.loads(sub["ai_assist"]) if sub["ai_assist"] else {}
        text = ai_assist.get("tidied_body") if body.use_tidied_body and ai_assist.get("tidied_body") else sub["body"]
        summary = truncate_words(body.summary or ai_assist.get("summary") or text)
        author = conn.execute("SELECT * FROM users WHERE id=?", (sub["author_id"],)).fetchone()
        same_region = conn.execute(
            "SELECT a.cultural_region_id IS NOT NULL AND a.cultural_region_id = b.cultural_region_id "
            "FROM region_codes a, region_codes b WHERE a.code=? AND b.code=?",
            (sub["region_code"], author["home_region_code"]),
        ).fetchone()
        related = [res["story_id"]] if res and res["kind"] == "linked" and res.get("story_id") else []
        story_id = new_id("sty")
        conn.execute(
            "INSERT INTO stories(id,submission_id,region_code,lat,lon,type,title,body,summary,sources,origin,"
            "author_id,author_display,local_label,related_story_ids,published_at,image_url,image_credit,image_license) "
            "VALUES (?,?,?,?,?,?,?,?,?,?, 'community', ?,?,?,?,?,?,?,?)",
            (story_id, sid, sub["region_code"], sub["lat"], sub["lon"], sub["type"], sub["title"], text, summary,
             sub["sources"], author["id"], author["display_name"], int(bool(same_region and same_region[0])),
             json.dumps(related), ts, sub["image_url"], sub["image_credit"], sub["image_license"]),
        )
        conn.execute("INSERT INTO stories_fts(story_id,title,body) VALUES (?,?,?)", (story_id, sub["title"], text))
        for other in related:  # tautan versi lain berlaku dua arah
            old = conn.execute("SELECT related_story_ids FROM stories WHERE id=?", (other,)).fetchone()
            ids = json.loads(old["related_story_ids"] or "[]")
            if story_id not in ids:
                conn.execute("UPDATE stories SET related_story_ids=? WHERE id=?", (json.dumps(ids + [story_id]), other))
        conn.execute("UPDATE users SET published_count=published_count+1 WHERE id=?", (author["id"],))
        emit(conn, "StoryPublished", {"story_id": story_id, "submission_id": sid, "region_code": sub["region_code"]})
    elif decision == "rejected":
        emit(conn, "SubmissionRejected", {"submission_id": sid})

    conn.execute("UPDATE story_submissions SET status=?, review=?, story_id=?, updated_at=? WHERE id=?",
                 (decision, json.dumps(review, ensure_ascii=False), story_id, ts, sid))
    return submission_out(_get_sub(conn, sid))
