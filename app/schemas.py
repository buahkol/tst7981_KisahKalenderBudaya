"""Bentuk request/response (Pydantic) dan helper serialisasi baris DB."""
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .domain import ATTENDANCE_MAX, SOROTAN_MAX_WEEKS, is_featured

StoryType = Literal["legenda", "sejarah", "tradisi", "kuliner"]

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
HTTP_URL_RE = re.compile(r"^https?://[^\s]+$", re.I)


def _http_url(v: str | None) -> str | None:
    """Link yang dibuka app (Linking.openURL) harus http(s): javascript:, intent:, dll. ditolak."""
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if not HTTP_URL_RE.match(v):
        raise ValueError("harus berupa link yang diawali http:// atau https://")
    return v


def _https_url(v: str | None) -> str | None:
    """Foto acara dimuat langsung oleh app: wajib https (HTTP polos diblokir Android/iOS)."""
    v = _http_url(v)
    if v is not None and not v.lower().startswith("https://"):
        raise ValueError("foto harus berupa link https://")
    return v


def _blank_none(v: str | None) -> str | None:
    """Teks opsional: spasi di ujung dibuang, string kosong disimpan sebagai null."""
    if v is None:
        return None
    return v.strip() or None


def _reject_nulls(data, fields: set[str]):
    """Di PATCH, field yang dikirim eksplisit null untuk kolom NOT NULL dulu memicu HTTP 500."""
    if isinstance(data, dict):
        bad = sorted(k for k in fields if k in data and data[k] is None)
        if bad:
            raise ValueError(f"field berikut tidak boleh null: {', '.join(bad)}")
    return data


class Masukan(BaseModel):
    """Dasar semua body request: NaN/Infinity ditolak (JSON Python menerimanya, SQLite dan math tidak)."""
    model_config = ConfigDict(allow_inf_nan=False)


class RegisterIn(Masukan):
    email: str = Field(min_length=5, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=2, max_length=60)
    home_region_code: str | None = None

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip().lower()
        if not EMAIL_RE.match(v):
            raise ValueError("format email tidak valid")
        return v

    @field_validator("display_name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _display_name(v)


def _display_name(v: str) -> str:
    v = v.strip()
    if len(v) < 2:
        raise ValueError("nama tampilan minimal 2 karakter (tanpa spasi di ujung)")
    return v


class AvatarIn(Masukan):
    # 500 KB dalam base64 ~ 683 ribu karakter. Batas longgar (nginx juga memotong di 1 MB) supaya foto
    # yang sedikit kebesaran mendapat 413 dengan pesan ukuran, bukan 422 validasi
    image_base64: str = Field(min_length=100, max_length=1_000_000,
                              description="JPEG dalam base64 (boleh berawalan data:image/jpeg;base64,)")


class ProfilPatch(Masukan):
    """PATCH /api/me: hanya field yang dikirim yang diubah. home_region_code boleh null (hapus)."""
    display_name: str | None = Field(None, min_length=2, max_length=60)
    home_region_code: str | None = Field(None, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def _no_null(cls, data):
        return _reject_nulls(data, {"display_name"})

    @field_validator("display_name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        return None if v is None else _display_name(v)

    @field_validator("home_region_code")
    @classmethod
    def _region(cls, v: str | None) -> str | None:
        return (v.strip() or None) if v is not None else None


class PasswordChangeIn(Masukan):
    old_password: str = Field(max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class LoginIn(Masukan):
    email: str = Field(max_length=120)
    password: str = Field(max_length=128)


class SourceIn(Masukan):
    kind: Literal["wikipedia", "buku", "wawancara_warga", "artikel", "lainnya"]
    url_or_ref: str = Field(min_length=3, max_length=500)
    license: str | None = Field(None, max_length=100)
    retrieved_at: str | None = Field(None, max_length=40)


class SubmissionIn(Masukan):
    region_code: str
    type: StoryType
    title: str = Field(max_length=150)
    body: str = Field(max_length=3000)
    lat: float | None = None
    lon: float | None = None
    # Dibatasi supaya satu kiriman tidak bisa dipakai menimbun data (dulu tanpa batas)
    sources: list[SourceIn] = Field([], max_length=10)
    oral_knowledge: bool = False
    # Foto kisah (opsional): link https, pemilik/pembuat foto (wajib bila ada foto), dan lisensinya
    image_url: str | None = Field(None, max_length=500)
    image_credit: str | None = Field(None, max_length=200)
    image_license: str | None = Field(None, max_length=100)

    _img = field_validator("image_url")(classmethod(lambda cls, v: _https_url(v)))
    _img_text = field_validator("image_credit", "image_license")(classmethod(lambda cls, v: _blank_none(v)))


class SubmissionPatch(Masukan):
    region_code: str | None = None
    type: StoryType | None = None
    title: str | None = Field(None, max_length=150)
    body: str | None = Field(None, max_length=3000)
    lat: float | None = None
    lon: float | None = None
    sources: list[SourceIn] | None = Field(None, max_length=10)
    oral_knowledge: bool | None = None
    # null menghapus foto
    image_url: str | None = Field(None, max_length=500)
    image_credit: str | None = Field(None, max_length=200)
    image_license: str | None = Field(None, max_length=100)

    _img = field_validator("image_url")(classmethod(lambda cls, v: _https_url(v)))
    _img_text = field_validator("image_credit", "image_license")(classmethod(lambda cls, v: _blank_none(v)))
    _not_null = model_validator(mode="before")(
        classmethod(lambda cls, d: _reject_nulls(d, {"region_code", "type", "title", "body", "sources",
                                                     "oral_knowledge"})))


class DuplicateResolution(Masukan):
    kind: Literal["distinct", "linked", "duplicate"]
    story_id: str | None = None


class TakedownIn(Masukan):
    reason: str = Field(min_length=3, max_length=1000)


class VoteIn(Masukan):
    value: Literal[-1, 0, 1] = Field(description="1 = suara naik, -1 = suara turun, 0 = cabut suara")


class DecisionIn(Masukan):
    decision: Literal["published", "rejected", "needs_revision"]
    reason: str = Field("", max_length=1000)
    use_tidied_body: bool = False
    summary: str | None = Field(None, max_length=800)
    duplicate_resolution: DuplicateResolution | None = None


class EventIn(Masukan):
    region_code: str
    name: str = Field(min_length=3, max_length=150)
    description: str | None = Field(None, max_length=2000)
    start_date: str  # YYYY-MM-DD
    end_date: str
    lat: float
    lon: float
    location_text: str = Field(min_length=3, max_length=200)
    setting: Literal["outdoor", "indoor"]
    expected_attendance: int = Field(0, ge=0, le=ATTENDANCE_MAX)
    recurrence: Literal["annual", "once"] = "once"
    source_url: str | None = Field(None, max_length=500)
    image_url: str | None = Field(None, max_length=500)

    _url = field_validator("source_url")(classmethod(lambda cls, v: _http_url(v)))
    _img = field_validator("image_url")(classmethod(lambda cls, v: _https_url(v)))


class EventPatch(Masukan):
    region_code: str | None = None
    name: str | None = Field(None, min_length=3, max_length=150)
    description: str | None = Field(None, max_length=2000)
    start_date: str | None = None
    end_date: str | None = None
    lat: float | None = None
    lon: float | None = None
    location_text: str | None = Field(None, min_length=3, max_length=200)
    setting: Literal["outdoor", "indoor"] | None = None
    expected_attendance: int | None = Field(None, ge=0, le=ATTENDANCE_MAX)
    recurrence: Literal["annual", "once"] | None = None
    source_url: str | None = Field(None, max_length=500)
    image_url: str | None = Field(None, max_length=500)

    _url = field_validator("source_url")(classmethod(lambda cls, v: _http_url(v)))
    _img = field_validator("image_url")(classmethod(lambda cls, v: _https_url(v)))
    _not_null = model_validator(mode="before")(
        classmethod(lambda cls, d: _reject_nulls(d, {"region_code", "name", "start_date", "end_date", "lat", "lon",
                                                     "location_text", "setting", "expected_attendance",
                                                     "recurrence"})))


class EventDecisionIn(Masukan):
    decision: Literal["published", "rejected"]
    reason: str | None = Field(None, max_length=1000)
    # Kurator menetapkan angka pengunjung (dipakai SIGAP); kosong = pakai angka dari pengaju.
    expected_attendance: int | None = Field(None, ge=0, le=ATTENDANCE_MAX)


class FeatureIn(Masukan):
    weeks: int = Field(1, ge=1, le=12)


class SorotanOrderIn(Masukan):
    weeks: int = Field(1, ge=1, le=SOROTAN_MAX_WEEKS)


class TransferIn(Masukan):
    sender_name: str = Field(min_length=2, max_length=100)  # nama pemilik rekening pengirim
    note: str | None = Field(None, max_length=300)

    _strip = field_validator("sender_name", "note", mode="before")(classmethod(lambda cls, v: v.strip() if isinstance(v, str) else v))


class SorotanDecisionIn(Masukan):
    decision: Literal["approved", "rejected"]
    reason: str | None = Field(None, max_length=500)


def _loc(r):
    return {"lat": r["lat"], "lon": r["lon"]} if r["lat"] is not None else None


def submission_out(r) -> dict:
    return {
        "id": r["id"], "author_id": r["author_id"], "region_code": r["region_code"],
        "location": _loc(r), "type": r["type"], "title": r["title"], "body": r["body"],
        "sources": json.loads(r["sources"]), "oral_knowledge": bool(r["oral_knowledge"]),
        "status": r["status"], "ai_status": r["ai_status"],
        "ai_assist": json.loads(r["ai_assist"]) if r["ai_assist"] else None,
        "review": json.loads(r["review"]) if r["review"] else None,
        "story_id": r["story_id"], "created_at": r["created_at"],
        "updated_at": r["updated_at"], "submitted_at": r["submitted_at"],
        "image_url": r["image_url"], "image_credit": r["image_credit"], "image_license": r["image_license"],
    }


def story_out(r, full: bool = True) -> dict:
    d = {
        "id": r["id"], "region_code": r["region_code"], "location": _loc(r), "type": r["type"],
        "title": r["title"], "summary": r["summary"], "origin": r["origin"],
        "author_id": r["author_id"], "author_display": r["author_display"], "local_label": bool(r["local_label"]),
        "upvotes": r["upvotes"], "downvotes": r["downvotes"], "score": r["upvotes"] - r["downvotes"],
        "read_count_7d": r["read_count_7d"], "save_count": r["save_count"],
        "popularity": r["popularity"], "published_at": r["published_at"],
        "image_url": r["image_url"], "image_credit": r["image_credit"],
        "image_license": r["image_license"], "image_page": r["image_page"],
    }
    if full:
        d.update(body=r["body"], sources=json.loads(r["sources"]),
                 related_story_ids=json.loads(r["related_story_ids"]))
    return d


def event_out(r, occ=None, owner_view: bool = False) -> dict:
    d = {
        "id": r["id"], "region_code": r["region_code"], "name": r["name"],
        "description": r["description"], "start_date": r["start_date"], "end_date": r["end_date"],
        "location": {"lat": r["lat"], "lon": r["lon"]}, "location_text": r["location_text"],
        "setting": r["setting"], "expected_attendance": r["expected_attendance"],
        "recurrence": r["recurrence"], "source_url": r["source_url"], "image_url": r["image_url"],
        "updated_at": r["updated_at"],
        # Sorotan yang dijeda (acara sedang ditinjau ulang) tidak dihitung tampil
        "featured": is_featured(r["featured_until"]) and not r["featured_paused_since"],
    }
    if owner_view:
        d.update(status=r["status"], review_note=r["review_note"], featured_until=r["featured_until"],
                 featured_paused_since=r["featured_paused_since"], created_by=r["created_by"],
                 # perubahan dari penyelenggara yang menunggu kurator; acara tetap tampil dengan data di atas
                 pending_changes=json.loads(r["pending_changes"]) if r["pending_changes"] else None,
                 pending_since=r["pending_since"])
    if occ:
        s, e, confirmed = occ
        d.update(start_date=s.isoformat(), end_date=e.isoformat(), date_confirmed=confirmed)
    return d


class PartnerKeyIn(Masukan):
    partner: str = Field(min_length=2, max_length=60)  # nama kelompok/layanan, mis. "Jelajah Rute"
    note: str | None = Field(None, max_length=200)

    _strip = field_validator("partner", "note", mode="before")(classmethod(lambda cls, v: v.strip() if isinstance(v, str) else v))
