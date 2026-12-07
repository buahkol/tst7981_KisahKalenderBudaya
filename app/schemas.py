"""Bentuk request/response (Pydantic) dan helper serialisasi baris DB."""
import json
from typing import Literal

from pydantic import BaseModel, Field

from .domain import is_featured

StoryType = Literal["legenda", "sejarah", "tradisi", "kuliner"]


class RegisterIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=2, max_length=60)
    home_region_code: str | None = None


class LoginIn(BaseModel):
    email: str
    password: str


class SourceIn(BaseModel):
    kind: Literal["wikipedia", "buku", "wawancara_warga", "artikel", "lainnya"]
    url_or_ref: str = Field(min_length=3, max_length=500)
    license: str | None = None
    retrieved_at: str | None = None


class SubmissionIn(BaseModel):
    region_code: str
    type: StoryType
    title: str = Field(max_length=150)
    body: str = Field(max_length=3000)
    lat: float | None = None
    lon: float | None = None
    sources: list[SourceIn] = []
    oral_knowledge: bool = False


class SubmissionPatch(BaseModel):
    region_code: str | None = None
    type: StoryType | None = None
    title: str | None = Field(None, max_length=150)
    body: str | None = Field(None, max_length=3000)
    lat: float | None = None
    lon: float | None = None
    sources: list[SourceIn] | None = None
    oral_knowledge: bool | None = None


class DuplicateResolution(BaseModel):
    kind: Literal["distinct", "linked", "duplicate"]
    story_id: str | None = None


class DecisionIn(BaseModel):
    decision: Literal["published", "rejected", "needs_revision"]
    reason: str = Field("", max_length=1000)
    use_tidied_body: bool = False
    summary: str | None = Field(None, max_length=800)
    duplicate_resolution: DuplicateResolution | None = None


class EventIn(BaseModel):
    region_code: str
    name: str = Field(min_length=3, max_length=150)
    description: str | None = Field(None, max_length=2000)
    start_date: str  # YYYY-MM-DD
    end_date: str
    lat: float
    lon: float
    location_text: str = Field(min_length=3, max_length=200)
    setting: Literal["outdoor", "indoor"]
    expected_attendance: int = Field(0, ge=0)
    recurrence: Literal["annual", "once"] = "once"
    source_url: str | None = None


class EventPatch(BaseModel):
    region_code: str | None = None
    name: str | None = None
    description: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    lat: float | None = None
    lon: float | None = None
    location_text: str | None = None
    setting: Literal["outdoor", "indoor"] | None = None
    expected_attendance: int | None = Field(None, ge=0)
    recurrence: Literal["annual", "once"] | None = None
    source_url: str | None = None


class EventDecisionIn(BaseModel):
    decision: Literal["published", "rejected"]
    reason: str | None = Field(None, max_length=1000)
    # Kurator menetapkan angka pengunjung (dipakai SIGAP); kosong = pakai angka dari pengaju.
    expected_attendance: int | None = Field(None, ge=0)


class FeatureIn(BaseModel):
    weeks: int = Field(1, ge=1, le=12)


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
    }


def story_out(r, full: bool = True) -> dict:
    d = {
        "id": r["id"], "region_code": r["region_code"], "location": _loc(r), "type": r["type"],
        "title": r["title"], "summary": r["summary"], "origin": r["origin"],
        "author_display": r["author_display"], "local_label": bool(r["local_label"]),
        "read_count_7d": r["read_count_7d"], "save_count": r["save_count"],
        "popularity": r["popularity"], "published_at": r["published_at"],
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
        "recurrence": r["recurrence"], "source_url": r["source_url"], "updated_at": r["updated_at"],
        "featured": is_featured(r["featured_until"]),
    }
    if owner_view:
        d.update(status=r["status"], review_note=r["review_note"], featured_until=r["featured_until"])
    if occ:
        s, e, confirmed = occ
        d.update(start_date=s.isoformat(), end_date=e.isoformat(), date_confirmed=confirmed)
    return d
