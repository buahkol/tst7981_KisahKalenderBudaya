# Kisah & Kalender Budaya

Layanan inti (core) Kisah & Kalender Budaya untuk ekosistem **Jelajah Nusantara** (Tubes II3160 TST × II3140 PWAM, ITB).
Kisah budaya hasil crowdsourcing warga yang dikurasi (kirim → saran AI → kurator → terbit) dan kalender acara budaya Bandung Raya.

- **Stack**: FastAPI (Python 3.12) + SQLite (WAL, FTS5), nginx sebagai gateway, Cloudflare Tunnel untuk `<nama>.stei.fun`.
- **Jejak memori** (diukur): core ±40 MB, nginx ±3 MB. Image core ±205 MB.
- **AI**: `llama-server` (llama.cpp) di laptop tim lewat Tailscale → DeepSeek API → tanpa AI (kiriman tetap masuk antrian manual). AI hanya memberi saran, tidak pernah menerbitkan.
- **Dokumentasi API**: `/docs` (Swagger) dan `docs/openapi.json`.

## Arsitektur

```
 Aplikasi Expo / layanan lain
            │ HTTPS
            ▼
 Cloudflare Tunnel (<nama>.stei.fun)      ← tanpa membuka port di router
            │
 ┌──────────── STB HG680P (Armbian, Docker) ─────────────┐
 │ nginx :8080  (64 MB, 0.5 CPU, rate limit)             │
 │    │                                                   │
 │    ▼                                                   │
 │ core FastAPI :8000 (256 MB, 1 CPU) ── SQLite (volume)  │
 └────────────────────────┬──────────────────────────────┘
                          │ Tailscale (opsional, untuk saran AI)
                          ▼
            llama.cpp di laptop → DeepSeek API → antrian manual
```

Layanan tetap berjalan penuh tanpa AI: kiriman langsung masuk antrian kurator dengan ringkasan otomatis (potongan 80 kata).

## Cara mendapat akses

- **Endpoint baca** (kisah, acara, wilayah) publik, tanpa token, dibatasi 10 request/detik per IP.
- **Pengguna aplikasi**: daftar lewat `POST /api/auth/register`, lalu pakai `access_token` sebagai `Authorization: Bearer <token>`.
- **Kurator**: akun kurator pertama dibuat dari `.env`, kurator lain diangkat lewat `POST /api/users/{id}/role?role=curator`.
- **Antar-server**: `GET /api/feed` wajib `X-API-Key`, satu kunci per kelompok. **Sementara**, selama `FEED_PUBLIC=1` di `.env`, feed juga bisa dibaca tanpa kunci; kembalikan ke `0` untuk mewajibkan kunci lagi. Kurator membuat dan mencabut kunci lewat `/api/partner-keys` (lihat "Demo API key per kelompok" di bawah). Endpoint baca lain tetap publik karena dipakai aplikasi mobile, dan kunci di dalam APK tidak bisa dirahasiakan.

## Contoh request

```bash
BASE=https://<nama>.stei.fun

# kisah terpopuler di Bandung Kota
curl "$BASE/api/stories?cultural_region=reg_bandung_kota&sort=popular&limit=5"

# untuk Jelajah Rute: ringkasan kisah per kecamatan + acara pada tanggal perjalanan
curl "$BASE/api/stories/summaries?region_codes=32.73.19,32.17.01"
curl "$BASE/api/events?region_code=32.73.19&from=2027-04-20&to=2027-04-26"

# untuk NusaJalur: kisah dan acara dalam radius 2 km
curl "$BASE/api/stories/nearby?lat=-6.9175&lon=107.6093&radius_km=2"

# untuk SIGAP: acara besar (>= 5.000 pengunjung)
curl "$BASE/api/events?from=2026-12-01&to=2027-03-31&min_attendance=5000"

# daftar, kirim kisah, lalu kurator menerbitkan
TOKEN=$(curl -s -X POST $BASE/api/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"warga@mail.id","password":"rahasia123","display_name":"Warga","home_region_code":"32.04.32"}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -X POST "$BASE/api/submissions?submit=true" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"region_code":"32.04.32","type":"tradisi","title":"Kendang Penenang Sawah","body":"<150-3000 karakter>","oral_knowledge":true}'
curl -X POST "$BASE/api/review-queue/<sub_id>/decision" -H "Authorization: Bearer $KURATOR_TOKEN" \
  -H 'Content-Type: application/json' -d '{"decision":"published"}'
```

## Struktur

```
app/
  main.py            # FastAPI app, startup (init DB, seed, kurator awal), /health
  config.py          # semua konfigurasi dari .env
  db.py              # skema SQLite + FTS5, domain_events (outbox sederhana)
  auth.py            # JWT (pengguna) dan X-API-Key per kelompok (require_api_key, dipakai /api/feed)
  domain.py          # aturan domain: validasi kiriman, CurationPolicy, PopularityPolicy, kalender
  ai.py              # Bantuan Kurasi AI + anti-corruption layer ke llama.cpp / DeepSeek, cek duplikat FTS5
  schemas.py         # request/response
  routers/
    account.py       # konteks pengguna: daftar, login, profil, koleksi simpanan
    curation.py      # konteks Kontribusi + Kurasi
    archive.py       # konteks Arsip Kisah (+ API untuk Jelajah Rute dan NusaJalur)
    calendar.py      # konteks Kalender Budaya, wilayah, feed (wajib X-API-Key)
    sorotan.py       # pesanan Sorotan (listing acara berbayar)
    partners.py      # API key per kelompok mitra (buat, daftar, cabut; khusus kurator)
  seed/              # 77 kode kecamatan Bandung Raya, 5 wilayah budaya, 74 kisah (scripts/wiki_seed.py), 37 acara (26 contoh)
tests/               # pytest (alur, hardening, Sorotan, suara, API key mitra) dan e2e_live.py (server hidup)
nginx/nginx.conf     # gateway + rate limit
docker-compose.yml
```

## API utama

| Untuk | Endpoint | Auth |
|---|---|---|
| Jelajah Rute | `GET /api/stories/summaries?region_codes=32.73.09,32.17.01` | publik |
| Jelajah Rute | `GET /api/events?region_code=32.73.19&from=2026-12-01&to=2026-12-05` | publik |
| NusaJalur | `GET /api/stories/nearby?lat=-6.92&lon=107.61&radius_km=2` | publik |
| NusaJalur | `GET /api/events?lat=-6.92&lon=107.61&radius_km=2&from=…&to=…` | publik |
| SIGAP | `GET /api/events?from=…&to=…&min_attendance=5000` | publik |
| Aplikasi | `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/me` | – / JWT |
| Aplikasi | `PATCH /api/me`, `POST /api/me/password` (edit profil, ganti kata sandi) | JWT |
| Aplikasi | `GET /api/stories?region_code=&cultural_region=&q=&sort=popular`, `GET /api/stories/{id}` | publik |
| Aplikasi | `POST/DELETE /api/stories/{id}/save`, `GET /api/me/saved` | JWT |
| Kontributor | `POST /api/submissions?submit=true`, `PATCH /api/submissions/{id}`, `POST /api/submissions/{id}/submit` | JWT |
| Kurator | `GET /api/review-queue`, `POST /api/review-queue/{id}/decision`, `POST /api/review-queue/{id}/ai-retry` | JWT kurator |
| Kurator | `POST/PATCH/DELETE /api/events` | JWT kurator |
| Penyelenggara | `POST /api/events/submit`, `GET /api/events/mine` | JWT |
| Kurator | `GET /api/event-queue`, `POST /api/event-queue/{id}/decision`, `POST /api/events/{id}/feature` | JWT kurator |
| Sorotan | `GET /api/sorotan/info`, `GET /api/events/featured` (publik); `POST /api/events/{id}/sorotan-orders`, `POST /api/sorotan-orders/{id}/paid` (penyelenggara); `GET /api/sorotan-queue`, `POST /api/sorotan-queue/{id}/decision` (kurator) | lihat docs/API.md §6.5 |
| Semua | `GET /api/regions`, `GET /api/regions/codes?q=` | publik |
| Layanan mitra | `GET /api/feed?since=` (perubahan kisah dan acara) | `X-API-Key` per kelompok (opsional selama `FEED_PUBLIC=1`) |
| Kurator | `POST /api/partner-keys`, `GET /api/partner-keys`, `DELETE /api/partner-keys/{id}` | JWT kurator |

Aturan domain yang ditegakkan: isi 150–3.000 karakter, minimal satu sumber atau `oral_knowledge=true`, batas 5 kiriman per 24 jam,
kontributor tidak bisa menerbitkan kirimannya sendiri, alasan wajib saat tolak atau minta revisi, kandidat duplikat wajib diputuskan
(`duplicate_resolution.kind` = `distinct`, `linked`, atau `duplicate`), skor populer = dibaca 7 hari + 3 × disimpan + 5 × (suara naik − suara turun), dengan dorongan kecil dari tingkat penulis
(Penutur +1, Penjaga Kisah +2, Sesepuh +3 setara suara naik) saat mengurutkan `sort=popular` dan `sort=top`,
label warga lokal jika wilayah budaya kisah sama dengan wilayah budaya asal kontributor.
Acara yang diajukan pengguna masuk `in_review` dan baru tampil setelah disetujui kurator (kurator boleh
mengoreksi `expected_attendance`). Perubahan oleh penyelenggara pada acara yang sudah terbit disimpan sebagai
`pending_changes` dan ditinjau ulang, sementara versi lama tetap tampil di kalender sampai perubahan disetujui.
Antrean acara kurator diurutkan menurut urgensi: acara bersorotan dulu, lalu acara yang berlangsung dalam 14 hari
(terdekat dulu), lalu yang paling lama menunggu. Sorotan (listing berbayar, transfer manual) maksimal 3 per wilayah budaya dan
hanya menambah `featured: true`, tanpa mengubah urutan `/api/events`. Penyelenggara memesan Sorotan sendiri:
server memberi nominal + kode unik 3 digit, penyelenggara transfer lalu konfirmasi, kurator mencocokkan mutasi
dan mengaktifkan. Pesanan yang berjalan menahan slot wilayah; yang tidak dibayar dalam 24 jam kedaluwarsa.
Rekening tujuan diisi lewat `SOROTAN_*` di `.env`; selama kosong pemesanan belum dibuka.
Acara `annual` diproyeksikan ke tahun yang diminta dengan `date_confirmed: false` sampai kurator memperbarui tanggalnya.

## Demo API key per kelompok

Setiap kelompok mitra punya kuncinya sendiri. Yang disimpan di database hanya hash-nya, dan kunci yang dicabut
langsung ditolak tanpa mengganggu kelompok lain.

```bash
BASE=https://ciciclaypot.stei.fun
KURATOR=$(curl -s -X POST $BASE/api/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"<email kurator>","password":"<sandi kurator>"}' | python3 -c "import sys,json;print(json.load(sys.stdin)['access_token'])")

# 1. Tanpa kunci: 401 (200 kalau FEED_PUBLIC=1)
curl -i "$BASE/api/feed?since=0&limit=5"

# 2. Kurator membuat satu kunci per kelompok (kunci utuh hanya tampil sekali)
for P in "Jelajah Rute" "NusaJalur" "SIGAP"; do
  curl -s -X POST $BASE/api/partner-keys -H "Authorization: Bearer $KURATOR" \
    -H 'Content-Type: application/json' -d "{\"partner\":\"$P\"}"; echo
done
KEY_RUTE=kkb_...   # salin "key" milik Jelajah Rute dari keluaran di atas
KEY_SIGAP=kkb_...  # salin "key" milik SIGAP

# 3. Kelompok memakai kuncinya: 200
curl -s -H "X-API-Key: $KEY_RUTE" "$BASE/api/feed?since=0&limit=5"

# 4. Daftar kunci (tanpa kunci utuh), lalu cabut kunci Jelajah Rute
curl -s -H "Authorization: Bearer $KURATOR" $BASE/api/partner-keys
curl -i -X DELETE -H "Authorization: Bearer $KURATOR" $BASE/api/partner-keys/<id kunci Jelajah Rute>

# 5. Kunci yang dicabut ditolak 401, kelompok lain tetap 200
curl -i -H "X-API-Key: $KEY_RUTE"  "$BASE/api/feed?since=0&limit=5"
curl -i -H "X-API-Key: $KEY_SIGAP" "$BASE/api/feed?since=0&limit=5"

# 6. Bukan kurator: 403
curl -i -H "Authorization: Bearer $TOKEN" $BASE/api/partner-keys
```

## Jalankan di laptop (development)

```bash
pip install -r requirements-dev.txt
pytest -q
# server menolak start tanpa JWT_SECRET acak (min. 32 karakter)
JWT_SECRET=$(openssl rand -hex 32) uvicorn app.main:app --reload   # buka http://localhost:8000/docs
```

## Setup di STB HG680P

Asumsi: STB sudah berisi Armbian (atau Linux arm64 lain) dan bisa di-SSH dari laptop.

### 1. Cek sistem dan pasang Docker

```bash
uname -m                  # harus aarch64
free -h && df -h /
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER   # lalu logout dan login lagi
docker compose version
```

### 2. Swap 1 GB (lewati jika `free -h` sudah menunjukkan swap)

```bash
sudo fallocate -l 1G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

### 3. Tailscale (supaya STB bisa memanggil llama.cpp di laptop)

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
tailscale ip -4           # catat; lakukan hal yang sama di laptop
```

### 4. Clone, isi .env, jalankan

```bash
git clone https://github.com/<akun>/kisah-kalender-budaya.git
cd kisah-kalender-budaya
cp .env.example .env
sed -i "s/^JWT_SECRET=.*/JWT_SECRET=$(openssl rand -hex 32)/" .env
nano .env                 # isi password kurator, LLM_BASE_URL, FALLBACK_API_KEY
docker compose up -d --build
curl http://localhost:8080/health
```

Dari laptop di jaringan yang sama: `http://<ip-stb>:8080/docs`.

### 5. Cloudflare Tunnel ke `<nama>.stei.fun`

Jika cloudflared sudah jalan sebagai service di STB (`systemctl status cloudflared`), cukup set Public Hostname di dashboard Cloudflare ke `http://localhost:8080` dan lewati container cloudflared. Jika belum:


1. Buat tunnel (atau minta dari asisten) di Cloudflare Zero Trust → Networks → Tunnels, salin token-nya.
2. Tambahkan Public Hostname `<nama>.stei.fun` → service `http://nginx:80`.
3. Isi `CLOUDFLARE_TUNNEL_TOKEN` di `.env`, lalu:

```bash
docker compose --profile tunnel up -d
curl https://<nama>.stei.fun/health
```

### 6. llama.cpp di laptop

Model: **Air-26B-A4B** (turunan Gemma 4 26B-A4B, MoE, GGUF ~13,5 GB). Chat template sudah tertanam di GGUF,
jadi cukup `--jinja`. Unit systemd lengkap beserta catatan tuning ada di `deploy/llm/kkb-llm.service`:

```bash
# di laptop AI
mkdir -p ~/kkb-llm ~/.config/systemd/user
(umask 077; openssl rand -hex 24 > ~/kkb-llm/api-key)
cp deploy/llm/kkb-llm.service ~/.config/systemd/user/     # sesuaikan --host (tailscale ip -4) dan -m
systemctl --user daemon-reload && systemctl --user enable --now kkb-llm.service
sudo loginctl enable-linger $USER
```

Di `.env` STB:

```
LLM_BASE_URL=http://<ip-tailscale-laptop>:8090/v1
LLM_MODEL=air-26b-a4b
LLM_API_KEY=<isi ~/kkb-llm/api-key>
```

Cek dari STB: `curl -H "Authorization: Bearer <key>" http://<ip-tailscale-laptop>:8090/v1/models`.
Status mesin AI terakhir terlihat di `/health`.

Waktu saran AI yang terukur (RTX 4060 Laptop 8 GB): isi 1.400 karakter ±14 s, isi 2.900 karakter dengan sedikit
salah ketik ±19 s. Isi panjang yang penuh salah ketik (>2.000 karakter) bisa melewati `LLM_TIMEOUT=20` dan beralih
ke DeepSeek atau tanpa AI, sesuai urutan fallback di PRD.

Perapian ejaan dijaga di `domain.tidy_rejection_reason`: hasil AI dibuang (`ai_assist.tidy_rejected_reason`)
bila panjangnya berubah lebih dari 15% atau kemiripannya dengan teks asli di bawah 0,85, supaya AI tidak bisa
menulis ulang atau membuang bagian kisah. Teks asli kontributor selalu disimpan.

### TLS untuk tunnel dan backup otomatis (STB)

Konfigurasi khusus STB tidak mengubah `docker-compose.yml`/`nginx.conf`; ia dipasang lewat file terpisah di `deploy/stb/`:

```bash
cp deploy/stb/docker-compose.override.yml docker-compose.override.yml   # di-ignore git; dimuat otomatis
mkdir -p certs && chmod 700 certs   # taruh cert.pem dan key.pem (chmod 600), jangan di-commit
docker compose up -d
# backup harian 03:00, simpan 14 terakhir di ~/backups/kkb
(crontab -l 2>/dev/null; echo "0 3 * * * $PWD/deploy/stb/backup.sh >> $HOME/backups/kkb/backup.log 2>&1") | crontab -
```

Port `1122` (TLS untuk Cloudflare Tunnel) hanya mendengarkan di `127.0.0.1`; port `80` terbuka untuk jaringan lokal.

### Operasional

```bash
docker compose logs -f core                 # log
git pull && docker compose up -d --build    # update
docker compose exec core python -c "import sqlite3;s=sqlite3.connect('/srv/data/kkb.db');b=sqlite3.connect('/srv/data/backup.db');s.backup(b)"
docker compose cp core:/srv/data/backup.db ./backup-$(date +%F).db   # backup
```

## Catatan seed

- `app/seed/region_codes.json`: 77 kecamatan Kota Bandung (32.73), Kabupaten Bandung (32.04), dan Kabupaten Bandung Barat (32.17),
  diambil dari dataset [cahyadsn/wilayah](https://github.com/cahyadsn/wilayah) (Kepmendagri).
- `app/seed/stories.json`: 74 kisah awal dari artikel Wikipedia bahasa Indonesia (CC BY-SA 4.0). 20 pertama disusun ulang manual; 54 sisanya (`id` berawalan `sty_w`) diambil dengan `python scripts/wiki_seed.py` lewat MediaWiki API, teksnya kutipan artikel dengan URL, nomor revisi, dan lisensi di `sources`. Koordinat dari artikel atau Wikidata (CC0).
  Teks ditulis ulang secara ringkas. Sebelum demo, kurator sebaiknya mencocokkan fakta dengan artikel aslinya.
- `app/seed/events.json`: 11 acara (`evt_seed*`) dengan tanggal dan perkiraan pengunjung awal yang perlu diperbarui kurator tiap tahun, ditambah 26 acara contoh fiktif (`evt_demo*`, 7–20 Desember 2026) untuk demo kalender. Acara contoh ditandai "Data contoh untuk demo, bukan jadwal resmi." di deskripsinya dan tidak punya `source_url`; kurator bisa menghapusnya lewat `DELETE /api/events/{id}`. Setiap id seed hanya dimuat sekali per database (tabel `seed_applied`), jadi kisah atau acara seed yang dihapus kurator tidak muncul lagi saat restart.
- Seed hanya dimuat saat tabelnya kosong, jadi aman untuk restart.
