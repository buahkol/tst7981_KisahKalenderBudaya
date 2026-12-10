# Kisah & Kalender Budaya — API Reference for Partner Teams

Core service for the **Jelajah Nusantara** ecosystem (Tubes II3160 TST × II3140 PWAM, ITB).
It provides two curated, crowdsourced datasets for Bandung Raya:

- **Cultural stories (kisah)** — community-submitted, AI-assisted, curator-published narratives
  (`legenda`, `sejarah`, `tradisi`, `kuliner`), tagged with a region and an optional GPS point.
- **Cultural events (kalender)** — a calendar of cultural events with dates, location, indoor/outdoor
  setting, and expected attendance.

Everything below is what another service can consume **without touching the database**.
Public read endpoints are unauthenticated; writes are JWT-protected and mostly curator-only.

- **Interactive docs:** `GET /docs` (Swagger UI) and `GET /openapi.json` (machine spec)
- **Health:** `GET /health`

---

## 1. Base URL and environments

| Environment | Base URL |
|---|---|
| Production | `https://ciciclaypot.stei.fun` |
| Local dev | `http://localhost:8000` (uvicorn) or `http://localhost:8080` (via nginx) |

All payloads are JSON. Timestamps are ISO-8601 UTC (`2026-04-20T09:15:00+00:00`). Dates are `YYYY-MM-DD`.
Coordinates are **WGS84** (`lat`, `lon`).

CORS is open by default (`CORS_ORIGINS=*`), so browser clients are fine.

---

## 2. Access tiers

There are four tiers. The tier is decided per endpoint, not per caller.

| Tier | Credential | Used by |
|---|---|---|
| **Public** | none | mobile app and partner services reading stories/events/regions |
| **Partner** | `X-API-Key: kkb_...` (one key per team) | partner servers reading `GET /api/feed` |
| **User** | `Authorization: Bearer <JWT>` | mobile app: profile, saved stories, submissions |
| **Curator** | `Authorization: Bearer <JWT>` where `role == "curator"` | moderation, publishing, event CRUD |

JWT is issued by `POST /api/auth/register` and `POST /api/auth/login`, signed HS256, valid for
`JWT_TTL_HOURS` (default **168 h / 7 days**). There is no refresh endpoint — re-login when expired (401).

### Partner API keys (`X-API-Key`)

`GET /api/feed` is the only endpoint that requires `X-API-Key`. Every partner team (Jelajah Rute,
NusaJalur, SIGAP, ...) gets **its own key** from a Kisah & Kalender Budaya curator (§6.8):

- Keys look like `kkb_` + 32 random characters. Only a SHA-256 hash is stored; the full key is shown once.
- Missing, wrong or revoked key → **401** `{"detail": "..."}` with `WWW-Authenticate: ApiKey`.
- A curator can revoke one team's key at any time; other teams keep working. `last_used_at` shows
  whether a key is still in use. Lost key → revoke it and ask for a new one.
- Keys are for **server-to-server** calls only. Never ship one inside a mobile app (APKs can be unpacked),
  which is why the read endpoints the apps use stay public and rate-limited instead.
- `API_KEYS` in `.env` is an optional comma-separated list of operator keys (testing/emergencies).

Other public read endpoints (`/api/stories*`, `/api/events*`, `/api/regions*`) need no credential.

### Rate limits (enforced by nginx, per client IP)

| Scope | Limit |
|---|---|
| Public reads (`GET /api/*`, `/health`, `/docs`) | **10 req/s**, burst 40 |
| Writes (`POST/PATCH/PUT/DELETE /api/*`, `/api/auth/*`) | **30 req/min**, burst 10 |

Exceeding a limit returns **HTTP 429** with an HTML nginx body (not JSON). Handle 429 with backoff.

### Error format

FastAPI-style. Either a plain message:

```json
{ "detail": "Kisah tidak ditemukan" }
```

or a structured object (submission validation, duplicate rule, daily limit):

```json
{ "detail": { "code": "submission_invalid", "errors": ["Isi kisah harus 150 sampai 3000 karakter (sekarang 42)"] } }
```

Common codes: `400` bad request, `401` missing/invalid token, `403` not owner / not curator,
`404` not found, `409` wrong state (e.g. editing a non-draft), `422` validation error,
`429` rate limit or daily submission limit, `500` unexpected.

---

## 3. Endpoint index

| # | Method | Path | Auth | Purpose |
|---|---|---|---|---|
| 1 | GET | `/health` | public | service status, dataset counts, AI status |
| 2 | GET | `/api/stories` | public | list/filter/search published stories |
| 3 | GET | `/api/stories/summaries` | public | top stories per region code (batch) |
| 4 | GET | `/api/stories/nearby` | public | stories within a radius |
| 5 | GET | `/api/stories/{story_id}` | public (+optional JWT) | full story detail |
| 6 | GET | `/api/events` | public | event calendar with recurrence projection |
| 7 | GET | `/api/events/{event_id}` | public | single event (raw record) |
| 8 | GET | `/api/regions` | public | cultural regions + member region codes |
| 9 | GET | `/api/regions/codes` | public | searchable region code dictionary |
| 10 | GET | `/api/feed` | partner (`X-API-Key`) | domain-event outbox (incremental sync) |
| 11 | POST | `/api/auth/register` | public | create contributor, returns JWT |
| 12 | POST | `/api/auth/login` | public | login, returns JWT |
| 13 | GET | `/api/me` | user | own profile |
| 14 | GET | `/api/me/saved` | user | own saved stories |
| 15 | POST | `/api/stories/{story_id}/save` | user | save story |
| 16 | DELETE | `/api/stories/{story_id}/save` | user | unsave story |
| 17 | POST | `/api/submissions` | user | create story draft (optionally submit) |
| 18 | GET | `/api/submissions` | user | list own submissions |
| 19 | GET | `/api/submissions/{sid}` | user/curator | read one submission |
| 20 | PATCH | `/api/submissions/{sid}` | user (owner) | edit draft / needs_revision |
| 21 | POST | `/api/submissions/{sid}/submit` | user (owner) | push draft into review queue |
| 22 | DELETE | `/api/submissions/{sid}` | user (owner) | delete own draft |
| 23 | POST | `/api/users/{user_id}/role` | curator | promote/demote a user |
| 24 | GET | `/api/review-queue` | curator | submissions awaiting moderation |
| 25 | POST | `/api/review-queue/{sid}/ai-retry` | curator | re-run AI assist |
| 26 | POST | `/api/review-queue/{sid}/decision` | curator | publish / reject / request revision |
| 27 | POST | `/api/events` | curator | create event |
| 28 | PATCH | `/api/events/{event_id}` | curator / organizer (own) | update event (organizer edits go back to review) |
| 29 | DELETE | `/api/events/{event_id}` | curator | delete event |
| 30 | POST | `/api/events/submit` | user | propose an event (enters `in_review`) |
| 31 | GET | `/api/events/mine` | user | own proposed events with status |
| 32 | GET | `/api/event-queue` | curator | proposed events awaiting review |
| 33 | POST | `/api/event-queue/{event_id}/decision` | curator | publish / reject a proposed event |
| 34 | POST | `/api/events/{event_id}/feature` | curator | mark a published event as Sorotan (paid highlight) |
| 35 | POST | `/api/stories/{story_id}/takedown` | curator | unpublish a story (emits `StoryUnpublished`) |
| 36 | GET | `/api/events/featured` | public | active Sorotan events (app home screen) |
| 37 | GET | `/api/sorotan/info` | public | Sorotan price, max weeks, bank account (`open: false` until configured) |
| 38 | GET | `/api/events/{event_id}/sorotan` | user (organizer) / curator | Sorotan status of one event: active period, slot, running order |
| 39 | POST | `/api/events/{event_id}/sorotan-orders` | user (organizer) | order Sorotan for an own published event |
| 40 | GET | `/api/me/sorotan-orders` | user | own Sorotan orders |
| 41 | GET | `/api/sorotan-orders/{order_id}` | user (owner) / curator | read one order |
| 42 | POST | `/api/sorotan-orders/{order_id}/paid` | user (owner) | confirm the transfer was sent |
| 43 | POST | `/api/sorotan-orders/{order_id}/cancel` | user (owner) | cancel before confirming the transfer |
| 44 | GET | `/api/sorotan-queue` | curator | orders awaiting payment verification |
| 45 | POST | `/api/sorotan-queue/{order_id}/decision` | curator | approve (activates Sorotan) / reject an order |
| 46 | PATCH | `/api/me` | user | edit own display name / home region code |
| 47 | POST | `/api/me/password` | user | change own password (requires the old one) |
| 48 | PUT | `/api/stories/{story_id}/vote` | user | upvote / downvote / clear vote (not on own story) |
| 49 | GET | `/api/users/{user_id}` | public | public author profile: Euy Points, trust level, stories |
| 50 | GET | `/api/users/top` | public | top authors by Euy Points (`limit` 1–50, default 10) |
| 51 | PUT | `/api/me/avatar` | user | upload profile photo (JPEG ≤ 500 KB, base64) |
| 52 | DELETE | `/api/me/avatar` | user | remove profile photo |
| 53 | GET | `/api/users/{user_id}/avatar` | public | profile photo bytes (`image/jpeg`) |
| 54 | POST | `/api/partner-keys` | curator | create an API key for one partner team (key shown once) |
| 55 | GET | `/api/partner-keys` | curator | list keys (`include_revoked=true` to see revoked ones) |
| 56 | DELETE | `/api/partner-keys/{key_id}` | curator | revoke a key (401 for that team from then on) |

---

## 4. Shared object shapes

These appear inside multiple responses. `null` fields are always present unless noted.

### Story (`story_out`)

```json
{
  "id": "sty_AbCdEf123",
  "region_code": "32.17.01",
  "location": { "lat": -6.7596, "lon": 107.6098 },
  "type": "legenda",
  "title": "Sangkuriang dan Lahirnya Tangkuban Parahu",
  "summary": "Menurut legenda Sunda, Sangkuriang adalah putra Dayang Sumbi ...",
  "origin": "seed_ai",
  "author_id": null,
  "author_display": "Tim Kurator",
  "local_label": false,
  "read_count_7d": 12,
  "save_count": 3,
  "popularity": 21,
  "upvotes": 5,
  "downvotes": 1,
  "score": 4,
  "published_at": "2025-11-22T21:59:00+00:00",
  "image_url": "https://upload.wikimedia.org/wikipedia/commons/thumb/.../800px-Gua_Pawon.jpg",
  "image_credit": "Nama pembuat",
  "image_license": "CC BY-SA 4.0",
  "image_page": "https://commons.wikimedia.org/wiki/File:Gua_Pawon.jpg"
}
```

- `type` ∈ `legenda | sejarah | tradisi | kuliner`
- `origin` ∈ `community` (published submission) | `seed_ai` (seeded, AI-drafted, curator-reviewed)
- `location` is `null` when the story has no point
- `local_label`: `true` when the story's cultural region equals the author's home cultural region
  (used as a "by a local" badge)
- `author_id` is the contributor's user id (open `/api/users/{author_id}` for their Euy Points);
  `null` for seed stories
- `upvotes` / `downvotes` are reader votes; `score = upvotes − downvotes`. They feed the author's
  Euy Points and `popularity`
- `popularity = read_count_7d + 3 × save_count + 5 × score`
- `image_*` are `null` when a story has no photo. Seed-story photos are free files from Wikimedia
  Commons (`scripts/commons_images.py`); clients must show `image_credit` + `image_license` and link
  to `image_page` wherever the photo is shown in full
- Detail responses add: `body` (full text), `sources` (array), `related_story_ids` (array),
  `related` (`[{id, title, type}]` for those ids that still exist: other versions of the same story,
  linked by a curator in both directions and removed when either story is taken down),
  and `saved_by_me` + `my_vote` (`1 | -1 | 0`) when a valid user token is sent

### Event occurrence (`event_out`)

```json
{
  "id": "evt_XyZ789",
  "region_code": "32.73.19",
  "name": "Festival Budaya Sunda",
  "description": "...",
  "start_date": "2027-04-20",
  "end_date": "2027-04-22",
  "location": { "lat": -6.9175, "lon": 107.6093 },
  "location_text": "Alun-alun Bandung",
  "setting": "outdoor",
  "expected_attendance": 5000,
  "recurrence": "annual",
  "source_url": "https://...",
  "image_url": "https://...",
  "updated_at": "2026-01-10T08:00:00+00:00",
  "date_confirmed": false,
  "featured": false
}
```

- `setting` ∈ `outdoor | indoor`
- `recurrence` ∈ `annual | once`
- `date_confirmed`: `true` if these dates are the curator-entered ones; `false` if the event is
  `annual` and the dates were **projected** into the requested year. Show an "estimated date" hint
  when `false`.
- `distance_km` is added only when `lat`/`lon` are supplied to `/api/events`
- `featured`: `true` while the event is a paid **Sorotan** highlight. It never changes ordering or
  filtering of `/api/events` (still sorted by `start_date`); apps that show it must label it as sponsored.
  Only `published` events are ever returned by the public endpoints.

### Region objects

```json
// GET /api/regions
{
  "items": [
    {
      "id": "reg_bandung_kota",
      "name": "Bandung Kota",
      "parent": null,
      "summary": "...",
      "region_codes": [
        { "code": "32.73.01", "name": "Sukasari", "kabkota": "Kota Bandung" }
      ]
    }
  ]
}

// GET /api/regions/codes
{
  "items": [
    { "code": "32.73.01", "name": "Sukasari", "kabkota": "Kota Bandung", "cultural_region_id": "reg_bandung_kota" }
  ]
}
```

Seeded coverage: **5 cultural regions**, **77 kecamatan** in Kota Bandung (`32.73`),
Kabupaten Bandung (`32.04`), Kabupaten Bandung Barat (`32.17`), **20 stories**, **11 events**.

Cultural region IDs: `reg_bandung_kota`, `reg_bandung_utara`, `reg_bandung_selatan`,
`reg_bandung_timur`, `reg_bandung_barat`.

---

## 5. Public read endpoints (the integration surface)

### 5.1 `GET /health`

Liveness + dataset counters. Useful for uptime checks and "is AI available" status.

```json
{
  "status": "ok",
  "service": "kisah-kalender-budaya",
  "stories": 20,
  "events": 11,
  "ai": { "local_configured": true, "deepseek_configured": true,
          "last": { "engine": "local", "at": "2026-12-07T08:00:00+00:00", "ok": true } }
}
```

### 5.2 `GET /api/stories` — list / filter / search

| Query | Type | Default | Meaning |
|---|---|---|---|
| `region_code` | string | – | exact kecamatan code, e.g. `32.73.19` |
| `cultural_region` | string | – | cultural region id, e.g. `reg_bandung_kota` |
| `type` | string | – | `legenda\|sejarah\|tradisi\|kuliner` |
| `q` | string | – | full-text search (SQLite FTS5); words are AND-ed |
| `origin` | `community\|seed` | – | community submissions only, or seed stories only |
| `local_only` | bool | `false` | only stories with `local_label = true` |
| `sort` | `popular\|newest\|top` | `popular` | popularity + author boost desc, then newest; newest only; or `score` + author boost desc (see 8) |
| `limit` | int 1–100 | 20 | page size |
| `offset` | int ≥0 | 0 | page offset |

Response: `{ "total": <int>, "items": [Story, ...] }` (list form — no `body`).

```bash
curl "$BASE/api/stories?cultural_region=reg_bandung_kota&sort=popular&limit=5"
curl "$BASE/api/stories?region_code=32.73.19&type=legenda&q=tangkuban"
```

### 5.3 `GET /api/stories/summaries` — batch per region

Designed for route planners that need "top N stories for each of these kecamatan" in one call.

| Query | Type | Default | Meaning |
|---|---|---|---|
| `region_codes` | string **required** | – | comma-separated codes; first 30 used |
| `limit_per_region` | int 1–10 | 3 | top stories per code |

```json
{
  "regions": {
    "32.73.19": [
      { "id": "sty_...", "title": "...", "summary": "...", "type": "tradisi", "popularity": 40 }
    ],
    "32.17.01": []
  }
}
```

Unknown codes return an empty array (not an error). This is the cheapest way to decorate a route.

### 5.4 `GET /api/stories/nearby` — radius search

| Query | Type | Default | Meaning |
|---|---|---|---|
| `lat`, `lon` | float **required** | – | WGS84 center |
| `radius_km` | float 0–50 | 2.0 | search radius |
| `limit` | int 1–100 | 20 | max results |

Returns `{ "items": [ { ...Story, "distance_km": 1.23 } ] }`, sorted nearest-first.
Items without a location are excluded.

```bash
curl "$BASE/api/stories/nearby?lat=-6.9175&lon=107.6093&radius_km=2"
```

### 5.5 `GET /api/stories/{story_id}` — detail

| Query | Type | Default | Meaning |
|---|---|---|---|
| `count_read` | bool | `true` | increment the 7-day read counter (affects `popularity`) |

Send `Authorization: Bearer <token>` to also get `saved_by_me` and `my_vote`.

> A reader (logged-in user, otherwise client IP) is counted at most once per story per day.
>
> **Integration tip:** `count_read=true` writes to the database. For crawlers, caches, or prefetch,
> call with `count_read=false` to avoid inflating popularity. Details add `body`, `sources`,
> `related_story_ids`.

### 5.6 `GET /api/events` — calendar with recurrence projection

| Query | Type | Default | Meaning |
|---|---|---|---|
| `region_code` | string | – | exact kecamatan code |
| `cultural_region` | string | – | cultural region id |
| `from` | date `YYYY-MM-DD` | today | window start |
| `to` | date `YYYY-MM-DD` | `from + 90 days` | window end (max span **400 days**) |
| `lat`, `lon` | float | – | center for radius filter (both required together) |
| `radius_km` | float 1–100 | 5 | radius when `lat`/`lon` given |
| `min_attendance` | int ≥0 | – | e.g. `5000` for large-scale events |
| `setting` | `outdoor\|indoor` | – | venue type |

Response: `{ "from": "...", "to": "...", "items": [EventOccurrence, ...] }`, sorted by `start_date`.
**No pagination** — a 400-day window over annual events can return several occurrences per event.

Key semantics:

- **Recurrence projection:** `annual` events are projected into every year overlapping the window;
  projected occurrences carry `date_confirmed: false`. `once` events appear only in their real window.
- A multi-day event overlapping the window is returned with the original `start_date`/`end_date`
  (not clipped to the window).
- `min_attendance` and `setting` filter the base event, not individual occurrences.
- `distance_km` is included per item when `lat`/`lon` are supplied.

```bash
# Jelajah Rute style
curl "$BASE/api/events?region_code=32.73.19&from=2027-04-20&to=2027-04-26"
# NusaJalur style
curl "$BASE/api/events?lat=-6.9175&lon=107.6093&radius_km=2&from=2027-04-20&to=2027-04-26"
# SIGAP style (big events only)
curl "$BASE/api/events?from=2026-12-01&to=2027-03-31&min_attendance=5000"
```

### 5.7 `GET /api/events/{event_id}` — raw event

Returns the stored record **without** occurrence projection (the base `start_date`/`end_date`,
no `date_confirmed`, no `distance_km`). Use `/api/events` for calendar rendering.

### 5.8 `GET /api/regions` and `GET /api/regions/codes`

`/api/regions` gives the 5 cultural regions with their member kecamatan (useful for building filter
chips). `/api/regions/codes?q=tangkuban` searches `name`, `kabkota`, and `code` (LIKE, case-insensitive
for ASCII) and returns the flat dictionary with `cultural_region_id`.

### 5.9 `GET /api/feed` — incremental sync / event outbox

**Requires `X-API-Key`** (see §2). Without a valid key: `401`.

| Query | Type | Default | Meaning |
|---|---|---|---|
| `since` | int | 0 | last seen `seq`; return events with `seq > since` |
| `limit` | int 1–200 | 50 | batch size |

```bash
curl -H "X-API-Key: $KKB_API_KEY" "$BASE/api/feed?since=0&limit=50"
```

Only `StoryPublished`, `StoryUnpublished`, `EventScheduled` and `EventUnpublished` are exposed (other
internal events are filtered out). On `StoryUnpublished` (payload `{story_id, region_code}`) or
`EventUnpublished` (payload `{event_id, region_code, reason}`), drop the item from any cache; an event
that is approved again arrives as a new `EventScheduled`.

```json
{
  "items": [
    { "seq": 42, "type": "StoryPublished",
      "payload": { "story_id": "sty_...", "submission_id": "sub_...", "region_code": "32.73.19" },
      "created_at": "2026-04-20T10:00:00+00:00" },
    { "seq": 43, "type": "EventScheduled",
      "payload": { "event_id": "evt_...", "region_code": "32.73.19", "start_date": "2027-04-20" },
      "created_at": "..." }
  ]
}
```

Poll with `since = max(seq)` from the previous page to build a cache or trigger notifications.
Note: `EventScheduled` is also emitted for updates (with `updated: true`) and does not carry the
new dates — re-fetch `/api/events/{id}` when you see it.

---

## 6. Authenticated (app) endpoints

These exist so a mobile app can register users, save stories, and submit contributions. Most partner
teams reading data do **not** need them, but they are documented for completeness.

### 6.1 Register / login

`POST /api/auth/register` — body `{ email, password (≥8), display_name (2–60), home_region_code? }`.
`201` with `{ access_token, token_type: "bearer", user }`. `409` if email exists, `422` if
`home_region_code` is unknown.

`POST /api/auth/login` — body `{ email, password }` → `{ access_token, token_type, user }`, `401` on bad credentials.

`user` = `{ id, email, display_name, role, home_region_code, published_count, euy_points, trust,
published_stories, upvotes_received, downvotes_received, can_vote, vote_allowed_from, avatar_url }` — see 6.6
for `euy_points`, `trust`, and the 14-day voting rule.

### 6.2 Profile and saved stories

- `GET /api/me` → the `user` object.
- `PATCH /api/me` body `{ display_name?, home_region_code? }` → the updated `user` object. Only fields that
  are sent change. `display_name` is trimmed, 2–60 chars, and cannot be `null` (`422`). `home_region_code`
  must exist in `/api/regions/codes` (`422` otherwise); `null` or `""` clears it. Other keys (`email`,
  `role`, …) are ignored. Stories already published keep the author name they were published with.
- `POST /api/me/password` body `{ old_password, new_password }` → `{ access_token, token_type }`. `403` if
  `old_password` is wrong, `422` if `new_password` is under 8 chars or equals the old one. Every JWT issued
  before the change (sessions on other devices) stops working and gets `401` "Sesi berakhir karena kata
  sandi diganti"; the client must store the returned token. Rate-limited like `/api/auth/*`.
- `GET /api/me/saved` → `{ items: [ { ...Story, saved_at } ] }`.
- `POST /api/stories/{id}/save` → `{ story_id, saved: true }` (idempotent), `404` if story missing.
- `DELETE /api/stories/{id}/save` → `{ story_id, saved: false }`.

### 6.3 Submissions (contribution flow)

`POST /api/submissions` — create a **draft**. Query `submit=true` sends it straight to review.

Body:

```json
{
  "region_code": "32.04.32",
  "type": "tradisi",
  "title": "Kendang Penenang Sawah",
  "body": "<150–3000 characters>",
  "lat": -6.9,
  "lon": 107.6,
  "sources": [
    { "kind": "wikipedia", "url_or_ref": "https://id.wikipedia.org/...", "license": "CC BY-SA 4.0", "retrieved_at": "2026-01-01" }
  ],
  "oral_knowledge": false,
  "image_url": "https://example.org/kendang.jpg",
  "image_credit": "Warga Jelekong",
  "image_license": "Milik pengirim"
}
```

- `image_url` (optional) must be `https://`; when set, `image_credit` (who took or owns the photo) is
  required to submit. `image_license` is free text. On publish the three fields are copied to the story.
  In `PATCH`, `null` removes the photo.

- `sources[].kind` ∈ `wikipedia | buku | wawancara_warga | artikel | lainnya`
- Either at least one source **or** `oral_knowledge: true` is required to submit.
- Body length must be **150–3000** characters at submit time.
- Max **5 submissions per rolling 24 h** per user (`MAX_SUBMISSIONS_PER_DAY`); `429` when exceeded.

Submission status machine: `draft → in_review → published | rejected | needs_revision`
(`needs_revision` can be edited and resubmitted, returning to `in_review`).

Other endpoints:

- `GET /api/submissions?status=draft` → own submissions, newest first.
- `GET /api/submissions/{sid}` → owner or curator, else `404`.
- `PATCH /api/submissions/{sid}` → only when `draft` or `needs_revision`; resets to `draft`.
- `POST /api/submissions/{sid}/submit` → validates and queues AI assist. Duplicate candidates are searched
  in the database right away and stored as `ai_assist.duplicate_candidates`, before the AI job runs, so the
  duplicate rule applies even while AI is queued, slow, or down.
- `DELETE /api/submissions/{sid}` → only own `draft` (`409` otherwise).

`submission_out` includes `status`, `ai_status` (`none|queued|running|done|failed`), `ai_assist`
(summary, `tidied_body`, duplicate candidates), and `review` (curator decision + reason) when present.

### 6.4 Curator-only operations

- `POST /api/users/{user_id}/role?role=contributor|curator` — promote/demote (`403` if caller not curator,
  `409` if a curator tries to change their own role, so at least one curator always remains).
- `POST /api/stories/{story_id}/takedown` — body `{ reason }`: remove a published story (e.g. it turned out
  to contain personal data). The source submission becomes `rejected` with the reason, the author's
  `published_count` drops by one, and `StoryUnpublished` is emitted.
- `GET /api/review-queue` — `{ items: [ { ...Submission, author_name } ] }` for `in_review`.
- `POST /api/review-queue/{sid}/ai-retry` — re-queue AI assist.
- `POST /api/review-queue/{sid}/decision` — body `{ decision, reason?, use_tidied_body?, summary?, duplicate_resolution? }`:
  - `decision` ∈ `published | rejected | needs_revision`
  - `reason` **required** for reject / needs_revision
  - a curator cannot decide on their own submission (`403`)
  - if duplicate candidates exist, publishing requires `duplicate_resolution.kind` = `distinct` or `linked`
    (`duplicate` forces rejection, so `reason` is then required); `linked` requires `story_id` of an
    existing published story and links both stories to each other (`related_story_ids`). A submission that
    entered review before candidates were stored at submit gets them computed here; the `422
    duplicate_unresolved` response leaves them saved so the curator sees them after reloading
  - publishing creates the story, indexes it for FTS, bumps the author's `published_count`,
    and emits `StoryPublished`

- Event create/delete (`POST/DELETE /api/events`) is curator-only; `DELETE` returns `204` (`404` if unknown).
  Delete is soft: the event gets `status: "deleted"` and disappears from every endpoint, but its Sorotan
  orders and payment records are kept. Unpaid orders (`awaiting_payment`) are cancelled; orders awaiting
  verification stay in the curator queue. A deleted published event emits `EventUnpublished` with
  `reason: "deleted"`.
- `PATCH /api/events/{id}`: curators may edit any event; the change applies at once and the status is kept.
  The organizer who proposed it may edit their own event:
  - `published`: the change is stored as `pending_changes` (owner view, `{ field: new value }`) and the
    event **keeps showing with its current data**, Sorotan included, until a curator decides. Editing
    again merges into the pending change; setting a field back to its live value drops it. A pending
    change counts toward the 5 pending limit. Nothing is emitted until it is approved.
  - `rejected`: goes back to `in_review`. `in_review`: edited in place, stays `in_review`.

  Others get `403` (published) or `404` (not published). Events paused under the old rule
  (`featured_paused_since` set, status `in_review`) still get their remaining Sorotan days back when published.
- Event validation: `source_url` must be `http(s)://`; `image_url` (optional photo) must be `https://`; years 2000–2100; duration at most 90 days.
  In `PATCH`, sending `null` for a required field returns `422` (only `description`/`source_url`/
  `image_url` can be cleared).

### 6.5 Event listing by organizers (Sorotan)

Any logged-in user (e.g. an event organizer) can propose an event; a curator reviews it before it appears.

- `POST /api/events/submit` — same body as `POST /api/events`; returns the event with `status: "in_review"`.
  Max 5 events awaiting review (new or pending change) per user (`429`).
- `GET /api/events/mine` — `{ items: [ { ...Event, status, review_note, featured_until } ] }`.
- `GET /api/events/{id}` — events not yet `published` return `404` except to their proposer or a curator.
- `GET /api/event-queue` (curator) — new events (`status = in_review`) and published events with
  `pending_changes`, most urgent first. Each item adds `review_kind` (`new|edit`) and
  `urgency: { featured, days_until, waiting_since }`. Order: events with a running (or paused) Sorotan;
  then events happening within 14 days, nearest first (`days_until` 0 = ongoing; for an edit, the nearer
  of the live and proposed dates); then the longest waiting. `waiting_since` does not move when the
  organizer edits again while waiting.
- `POST /api/event-queue/{id}/decision` (curator) — body `{ decision: "published"|"rejected", reason?, expected_attendance? }`:
  - `reason` **required** when rejecting; a curator cannot review an event they proposed (`403`)
  - `expected_attendance` lets the curator set the figure partners such as SIGAP rely on
  - publishing emits `EventScheduled`; nothing is emitted while the event is `in_review`
  - for a pending change (`review_kind: edit`): `published` applies it (emits `EventScheduled` with
    `updated: true`); `rejected` discards it, the event stays published with its old data and
    `review_note` tells the organizer why. Sorotan is not touched either way
- `POST /api/events/{id}/feature` (curator) — body `{ weeks: 1..12 }`, after the organizer's payment is
  confirmed (MVP: manual transfer). Sets `featured_until`; an active highlight is extended from its end.
  At most **3** active Sorotan per cultural region (`409` when full); only `published` events (`409` otherwise).
  Curators use this directly; organizers go through the order flow below.

#### Sorotan orders (organizer pays, curator verifies)

No payment gateway: the organizer transfers to the team account and a curator matches it against the
bank statement. Configure `SOROTAN_BANK`, `SOROTAN_ACCOUNT_NUMBER`, `SOROTAN_ACCOUNT_NAME` (and optionally
`SOROTAN_PRICE_PER_WEEK`, default 99000; `SOROTAN_PAYMENT_HOURS`, default 24). Until all three account
fields are set, `GET /api/sorotan/info` returns `open: false` and new orders get `409`.

Order statuses: `awaiting_payment` → `awaiting_verification` → `approved`, or `rejected` / `cancelled` /
`expired`.

- `GET /api/events/{id}/sorotan` also returns `max_weeks` and `event_end`: a Sorotan starts today (or the
  day after an active one ends) and buying weeks past the end of the event's next occurrence is useless,
  so `max_weeks = ceil(days until event_end / 7)`, capped at 4; `0` when the event is over.
- `POST /api/events/{id}/sorotan-orders` — body `{ weeks: 1..4 }`, at most `max_weeks` (`422`; `409` when
  the event is over). Only the event's proposer, only for a
  `published` event (`409`); others get `403`. Curators cannot order Sorotan at all (`403`): they verify
  the payments. One running order per event (`409`), at most 3 running
  orders per user (`429`). The response carries `amount = price_per_week × weeks + unique_code`
  (`unique_code` 1–999, unique among running orders) and `payment: { bank, account_number, account_name }`;
  the organizer must transfer that exact amount before `expires_at`.
- A running order **holds a regional slot**: active Sorotan plus running orders for non-featured events
  count toward the 3-per-region limit, so a paid order is not refused because someone else took the slot.
  Extending an active Sorotan always fits. Unpaid orders expire after `SOROTAN_PAYMENT_HOURS` and release it.
- `POST /api/sorotan-orders/{id}/paid` — body `{ sender_name (2..100), note? (≤300) }`, owner only, only
  while `awaiting_payment`. Cancelling is only possible before this step. Both stay possible while the
  event is being re-reviewed or after its change was rejected (money may already have been sent).
- Every order carries `event_name` and `event_status` (`published|in_review|rejected|deleted`).
  `GET /api/me/sorotan-orders` is the only place an organizer still sees orders of a deleted event,
  with the curator's `decision_note`.
- `GET /api/sorotan-queue?status=awaiting_verification|awaiting_payment` (curator) — orders with event and
  orderer details (`user_display`, `user_email`, `event_status`). Running orders of a non-deleted event
  also carry `event_end` (end of the event's next occurrence) and `featured_until_if_approved` (where the
  Sorotan would end if approved today), because the run starts at verification, not at ordering.
- `POST /api/sorotan-queue/{id}/decision` (curator) — body `{ decision: "approved"|"rejected", reason? }`.
  `reason` is required when rejecting. Approving applies `weeks` exactly like `/feature` (extends an active
  Sorotan from its end) and stores the resulting `featured_until` on the order; the event must be
  `published`. Otherwise `409` with a message per state: `in_review` (approve the event first),
  `rejected` (wait for a resubmission or reject + refund), `deleted` (reject + refund). A curator cannot
  decide an order they placed (`403`).
- `GET /api/events/featured?limit=10` (public) — published events whose Sorotan is active, one entry per
  event with its nearest occurrence in the next 90 days, sorted by date. `GET /api/events` stays neutral:
  Sorotan only sets `featured: true` there and never changes its ordering.
- Demo data: with `SEED_SOROTAN=1` (default) the server features the events in `app/seed/sorotan.json`
  (Imlek and Cap Go Meh, 4 weeks) at start, once per event and only if it was never featured and a slot is free.

### 6.6 Votes and Euy Points

- `PUT /api/stories/{id}/vote` body `{ value: 1 | -1 | 0 }` (`0` clears the vote) →
  `{ story_id, my_vote, upvotes, downvotes, score }`. One vote per user per story; a new vote replaces
  the old one. `403` on your own story, `404` if the story is missing, `422` for any other value.
  The account must be at least **14 days old** to vote: otherwise `403` with
  `detail = { code: "account_too_new", message, vote_allowed_from }`. Clearing a vote (`0`) is always allowed.
- `GET /api/users/{user_id}` (public, no email) →
  `{ id, display_name, role, home_region_code, joined_at, euy_points, trust, published_stories,
  upvotes_received, downvotes_received, stories: [Story, ...] }` (latest 20 published stories).
- `GET /api/users/top?limit=10` (public) → `{ items: [ { id, display_name, role, euy_points, trust,
  published_stories } ] }`, authors with at least one published story, highest Euy Points first.
- **Euy Points** = 10 × published stories + Σ(upvotes − downvotes) over those stories. Computed from
  the stories that are currently published, so a takedown removes the story's points and votes.
  Submissions that are not published earn nothing.
- `trust` = `{ level, name, next_at }`, from Euy Points: `0` Pendatang (1), `10` Warga (2),
  `50` Penutur (3), `150` Penjaga Kisah (4), `400` Sesepuh (5). `next_at` is `null` at the top level.

### 6.7 Profile photo

- `PUT /api/me/avatar` body `{ image_base64 }` (JPEG, optionally prefixed `data:image/jpeg;base64,`) →
  `{ avatar_url, size_bytes }`. Max **500 KB** after decoding (`413` above that), JPEG only (`422`
  otherwise). Metadata segments (EXIF incl. GPS, XMP, comments) are stripped before storing.
  The app crops to a square, resizes to ≤ 800 px and lowers JPEG quality until it fits.
  nginx allows a 1 MB body on this path only (all other requests stay at 64 KB).
- `DELETE /api/me/avatar` → `{ avatar_url: null }`.
- `GET /api/users/{id}/avatar` → `image/jpeg`, `404` when the user has no photo. Use `avatar_url`
  (a host-relative path with `?v=<version>`) from `/api/me`, `/api/users/{id}` or `/api/users/top`;
  it changes on every upload, so responses are cached as `immutable`.
- Photos are stored as BLOBs in SQLite, so `deploy/stb/backup.sh` backs them up with everything else.

### 6.8 Partner API keys (curator only)

- `POST /api/partner-keys` body `{ partner: "Jelajah Rute", note?: "server itinerary" }` (partner 2–60
  chars, note ≤ 200) → `201 { id, partner, note, key, key_prefix, created_at, last_used_at: null,
  revoked_at: null, active: true, warning }`. **`key` appears only in this response.** At most 50 active keys.
- `GET /api/partner-keys[?include_revoked=true]` → `{ items: [ { id, partner, note, key_prefix,
  created_at, last_used_at, revoked_at, active } ] }`, newest first. Never contains the full key.
- `DELETE /api/partner-keys/{key_id}` → `204` (also when already revoked), `404` for an unknown id.
  The team using that key gets `401` on its next call; other keys are unaffected.
- Non-curators get `403`, no token `401`.

---

## 7. What this API gives another team

### 7.1 For **Jelajah Rute** (route/itinerary planner)

- Decorate each kecamatan on a route with **top cultural stories**:
  `GET /api/stories/summaries?region_codes=32.73.19,32.17.01&limit_per_region=3`
  → one round-trip, includes `title`, `summary`, `type`, `popularity`, `id` for a detail link.
- Attach **events happening during the trip window**:
  `GET /api/events?region_code=32.73.19&from=2027-04-20&to=2027-04-26`
  → exact kecamatan + date slice, recurrence already projected.
- Build region pickers from `GET /api/regions`.

### 7.2 For **NusaJalur** (location-based exploration)

- **Stories near a point:** `GET /api/stories/nearby?lat=...&lon=...&radius_km=2`
  → sorted by `distance_km`, ready to render as map pins.
- **Events near a point:** `GET /api/events?lat=...&lon=...&radius_km=2&from=...&to=...`
  → same object with `distance_km`.
- Both return stable `id`s so you can deep-link into the detail pages.
- Stories with no coordinates are excluded from radius queries — surface them via `region_code` instead.

### 7.3 For **SIGAP** (large-event awareness)

- **High-attendance events in a period:**
  `GET /api/events?from=2026-12-01&to=2027-03-31&min_attendance=5000`
  → `expected_attendance`, `setting`, `location_text`, `recurrence`, `date_confirmed`.
- Use `date_confirmed: false` to label projected annual dates as estimates.
- `setting: "outdoor"` helps weather/field decisions.

### 7.4 For any cache / notification service

- `GET /api/feed?since=<seq>` (with your team's `X-API-Key`) is a pull-based outbox. Store the max `seq`, poll periodically,
  and react to `StoryPublished` / `EventScheduled`.
- All list endpoints are read-only and safe to cache; only story detail increments counters
  (`count_read=false` disables that).

### 7.5 What the data guarantees

- Only **curator-published** stories are exposed by `/api/stories*` — drafts, pending, and rejected
  submissions never leak to public endpoints.
- `published_at`, `region_code`, `type`, and `summary` are always present on a story.
- Events always have non-null `lat`, `lon`, `location_text`, `setting`, `start_date`, `end_date`.
- Region codes are Kepmendagri-style (`32.73.19`), so they join cleanly with external wilayah datasets.

---

## 8. Domain rules worth knowing as a consumer

- **Popularity** = reads in the last 7 rolling days + 3 × saves + 5 × net votes. Recomputed hourly and
  on read/save/vote. Do not treat it as an all-time view count.
- **Author boost** in `sort=popular` and `sort=top`: stories by a Penutur get the equivalent of 1 extra
  upvote, Penjaga Kisah 2, Sesepuh 3 (in `popular` one upvote = 5 popularity points). Pendatang, Warga
  and seed stories get none. It only breaks near-ties; a story ahead by more than the boost stays
  ahead. The stored `popularity` and `score` fields do not include it.
- **Euy Points** (trust of an author) = 10 × published stories + net votes on them; see 6.6.
- **Local label** (`local_label`) means the story's cultural region matches the contributor's home
  cultural region — a provenance signal, not a verification badge.
- **Annual events** are projected; `date_confirmed=false` until a curator updates the year's dates.
- **`needs_revision`** submissions are editable by their author and re-enter the queue.
- Every publish/reject emits a domain event (only the two publish types are exposed via `/api/feed`).
- The service runs fully **without AI**: submissions still queue for manual curation. AI only
  suggests summaries/spelling fixes and flags duplicate candidates; it never publishes.

---

## 9. Known limitations / gotchas

- **`X-API-Key` guards only `/api/feed`** (see §2). Other reads are public, writes use JWT.
- **`/api/events` is not paginated.** Keep `from`/`to` windows tight (≤ 90 days recommended) and use
  `region_code`/`cultural_region`/`radius_km` to bound results.
- **`/api/events/{id}` is raw** (no recurrence projection, no `date_confirmed`). Use the list endpoint
  for calendar math.
- **Radius filters use a bounding box prefilter + haversine**, so results are accurate but a
  very large `radius_km` over dense data costs more.
- **Rate limit 429 responses are nginx HTML**, not JSON — parse defensively.
- **No ETag/If-None-Match or `updated_since` on stories.** Use `/api/feed` for change tracking.
- **Story detail has a write side effect** (`count_read`); disable it for bots/prefetch.
- **`q` uses FTS5 with quoted words AND-ed**; no fuzzy matching, no stemming.
- **Seed data is demo-grade**: 20 stories / 11 events, with dates and attendance estimates that
  curators are expected to refresh. Check `origin: "seed_ai"` if provenance matters.

---

## 10. Quick-start for a partner service

```bash
BASE=https://<nama>.stei.fun

# 1. Smoke test
curl -s "$BASE/health" | python3 -m json.tool

# 2. Get region catalog
curl -s "$BASE/api/regions/codes?q=bandung" | python3 -m json.tool

# 3. Top stories for a route (one call, many codes)
curl -s "$BASE/api/stories/summaries?region_codes=32.73.19,32.17.01&limit_per_region=3" | python3 -m json.tool

# 4. Events on a trip window, big ones only
curl -s "$BASE/api/events?region_code=32.73.19&from=2027-04-20&to=2027-04-26&min_attendance=1000" | python3 -m json.tool

# 5. Nearby stories for a map
curl -s "$BASE/api/stories/nearby?lat=-6.9175&lon=107.6093&radius_km=2" | python3 -m json.tool

# 6. Incremental sync loop (needs your team's key, ask a curator)
SEQ=0
curl -s -H "X-API-Key: $KKB_API_KEY" "$BASE/api/feed?since=$SEQ&limit=200" | python3 -m json.tool
```

If you need write access (publishing events, curating stories), request a **curator account** from the
team — see `POST /api/users/{user_id}/role` for how existing curators grant it.
