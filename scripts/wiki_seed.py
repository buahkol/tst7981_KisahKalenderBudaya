"""Ambil kisah seed dari Wikipedia bahasa Indonesia (CC BY-SA 4.0) lewat MediaWiki API resmi.

Daftar artikel dikurasi manual di CANDIDATES (judul, jenis kisah, kode kecamatan). Isi kisah diambil
dari teks artikel (bagian pembuka, lalu bagian berikutnya bila terlalu pendek), dipotong di batas
kalimat agar 150-3000 karakter. Koordinat diambil dari artikel, lalu dari Wikidata (CC0), lalu dari
nilai cadangan di CANDIDATES. Setiap kisah mencatat URL permanen revisi yang dipakai dan lisensinya.

    python scripts/wiki_seed.py            # tulis ke app/seed/stories.json (kisah lama dipertahankan)
    python scripts/wiki_seed.py --dry-run  # tampilkan hasil tanpa menulis
"""
import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

API = "https://id.wikipedia.org/w/api.php"
WIKIDATA = "https://www.wikidata.org/w/api.php"
UA = {"User-Agent": "KisahKalenderBudaya-seed/1.0 (educational project; python-urllib)"}
SEED = Path(__file__).resolve().parent.parent / "app" / "seed" / "stories.json"
MIN_LEN, TARGET_LEN, MAX_LEN = 150, 1400, 3000
STOP_SECTIONS = {"referensi", "rujukan", "catatan", "catatan kaki", "lihat pula", "lihat juga", "pranala luar",
                 "bacaan lanjutan", "galeri", "daftar pustaka", "sumber", "kepustakaan", "pustaka"}

# Untuk kisah yang tidak terikat satu tempat (alat musik, tari, makanan): simpan tanpa titik.
# Dulu dipakai titik pusat kota sebagai cadangan, akibatnya app membuka peta ke pusat kota dan
# "wisata di sekitar" selalu Jalan Braga.
TANPA_TITIK = "tanpa-titik"
FOTO = ("image_url", "image_credit", "image_license", "image_page")

# (judul artikel, jenis, kode kecamatan, (lat, lon) cadangan / None / TANPA_TITIK, judul kisah atau None)
CANDIDATES = [
    # legenda & alam
    ("Gunung Burangrang", "legenda", "32.17.03", (-6.7667, 107.5667), None),
    ("Gunung Manglayang", "legenda", "32.04.07", (-6.8667, 107.7333), None),
    ("Situ Cisanti", "sejarah", "32.04.31", None, "Situ Cisanti, Hulu Sungai Citarum"),
    ("Gunung Wayang", "sejarah", "32.04.31", (-7.2000, 107.6667), None),
    ("Danau Bandung Purba", "sejarah", "32.73.19", None, None),
    ("Curug Cimahi", "sejarah", "32.17.03", None, None),
    ("Situ Lembang", "sejarah", "32.17.02", None, None),
    ("Gunung Patuha", "legenda", "32.04.40", None, None),
    ("Gunung Malabar", "sejarah", "32.04.15", (-7.1333, 107.6500), None),
    # sejarah
    ("Kampung Mahmud", "tradisi", "32.04.10", (-6.9772, 107.5603), "Kampung Adat Mahmud di Tepi Citarum"),
    ("Candi Bojongmenje", "sejarah", "32.04.28", (-6.9530, 107.8170), None),
    ("Dipati Ukur", "sejarah", "32.17.11", (-6.9500, 107.4700), "Dipati Ukur, Bupati Wedana Tatar Ukur"),
    ("Inggit Garnasih", "sejarah", "32.73.11", (-6.9283, 107.6130), None),
    ("Dewi Sartika", "sejarah", "32.73.11", (-6.9250, 107.6060), "Dewi Sartika, Perintis Sekolah Perempuan"),
    ("Gedung Indonesia Menggugat", "sejarah", "32.73.19", (-6.9150, 107.6150), None),
    ("Gedung Pakuan", "sejarah", "32.73.19", (-6.9150, 107.6170), None),
    ("Gedung Dwi Warna", "sejarah", "32.73.09", (-6.9040, 107.6180), None),
    ("Hotel Savoy Homann", "sejarah", "32.73.19", (-6.9216, 107.6085), None),
    ("Grand Hotel Preanger Bandung", "sejarah", "32.73.19", (-6.9213, 107.6113), "Hotel Preanger di Jalan Asia Afrika"),
    ("Institut Teknologi Bandung", "sejarah", "32.73.02", (-6.8915, 107.6107), None),
    ("Villa Isola", "sejarah", "32.73.01", (-6.8640, 107.5940), None),
    ("Kebun Binatang Bandung", "sejarah", "32.73.02", None, None),
    ("Stasiun Bandung", "sejarah", "32.73.05", None, None),
    ("Museum Pos Indonesia", "sejarah", "32.73.09", (-6.9020, 107.6195), None),
    ("Museum Sri Baduga", "sejarah", "32.73.10", (-6.9370, 107.6030), None),
    ("Taman Makam Pahlawan Cikutra", "sejarah", "32.73.18", (-6.8990, 107.6420), None),
    ("Monumen Perjuangan Rakyat Jawa Barat", "sejarah", "32.73.02", (-6.8930, 107.6180), None),
    ("Masjid Cipaganti", "sejarah", "32.73.02", (-6.8910, 107.6040), None),
    ("Alun-alun Bandung", "sejarah", "32.73.11", (-6.9218, 107.6070), None),
    ("Jalan Raya Pos", "sejarah", "32.73.19", (-6.9210, 107.6100), "Jalan Raya Pos Daendels"),
    ("Karel Albert Rudolf Bosscha", "sejarah", "32.04.15", (-7.1520, 107.6050), "K.A.R. Bosscha, Administrator Perkebunan Teh"),
    ("Stasiun Radio Malabar", "sejarah", "32.04.17", None, None),
    ("Terowongan Sasaksaat", "sejarah", "32.17.07", None, None),
    ("Jembatan Cikubang", "sejarah", "32.17.07", None, None),
    ("Waduk Saguling", "sejarah", "32.17.16", None, None),
    # tradisi
    ("Karinding", "tradisi", "32.73.26", (-6.9050, 107.7000), None),
    ("Calung", "tradisi", "32.73.19", TANPA_TITIK, None),
    ("Degung", "tradisi", "32.73.11", (-6.9230, 107.6060), None),
    ("Kacapi", "tradisi", "32.73.19", TANPA_TITIK, None),
    ("Pantun Sunda", "tradisi", "32.73.19", TANPA_TITIK, None),
    ("Tari Merak", "tradisi", "32.73.19", TANPA_TITIK, None),
    # kuliner
    ("Colenak", "kuliner", "32.73.14", (-6.9130, 107.6460), None),
    ("Cireng", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Cimol", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Cilok", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Seblak", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Mi kocok", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Borondong", "kuliner", "32.04.33", (-7.0450, 107.7550), None),
    ("Tapai singkong", "kuliner", "32.17.08", (-6.8430, 107.4970), "Peuyeum, Tapai Singkong Sunda"),
    ("Bajigur", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Nasi timbel", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Lotek", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Misro", "kuliner", "32.73.19", TANPA_TITIK, None),
    ("Oncom", "kuliner", "32.73.19", TANPA_TITIK, None),
]


def get(url: str, params: dict) -> dict:
    q = urllib.parse.urlencode({**params, "format": "json", "formatversion": 2})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{url}?{q}", headers=UA), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500 or attempt == 5:
                raise
            wait = int(e.headers.get("Retry-After") or 0) or 5 * 2 ** attempt
            print(f"  HTTP {e.code}, tunggu {wait} dtk", file=sys.stderr)
            time.sleep(min(wait, 120))
    raise RuntimeError("unreachable")


def fetch_page(title: str) -> dict | None:
    d = get(API, {"action": "query", "redirects": 1, "titles": title,
                  "prop": "extracts|coordinates|pageprops|revisions|info", "inprop": "url",
                  "explaintext": 1, "exsectionformat": "wiki", "ppprop": "wikibase_item", "rvprop": "ids"})
    page = d["query"]["pages"][0]
    if page.get("missing"):
        return None
    return page


def wikidata_coords(qid: str | None) -> tuple[float, float] | None:
    if not qid:
        return None
    d = get(WIKIDATA, {"action": "wbgetclaims", "entity": qid, "property": "P625"})
    claims = d.get("claims", {}).get("P625") or []
    if not claims:
        return None
    v = claims[0]["mainsnak"].get("datavalue", {}).get("value")
    return (v["latitude"], v["longitude"]) if v else None


def clean(text: str) -> str:
    text = re.sub(r"\[\d+\]|\[butuh rujukan\]|\[a\]", "", text)
    text = re.sub(r"\s*\((?:[^()]*?(?:Aksara Sunda|bahasa Belanda|Belanda:|Sunda:|EYD|Ejaan|pelafalan|IPA)[^()]*)\)", "", text, flags=re.I)
    text = re.sub(r"\(\s*[;,]?\s*\)", "", text)  # kurung kosong sisa pelafalan/templat
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def build_body(extract: str) -> str:
    """Ambil paragraf berurutan sampai ~TARGET_LEN, berhenti di bagian rujukan, potong di batas kalimat."""
    paras: list[str] = []
    total = 0
    for line in extract.split("\n"):
        line = line.strip()
        if not line:
            continue
        h = re.fullmatch(r"=+\s*(.*?)\s*=+", line)
        if h:
            if h.group(1).lower() in STOP_SECTIONS:
                break
            continue
        if len(line) < 40:  # butir daftar pendek / keterangan tabel
            continue
        if line.startswith(("•", "-", "*")) or line.endswith((":", "berikut.", "berikut ini.")):  # daftar + pengantarnya
            continue
        line = clean(line)
        paras.append(line)
        total += len(line) + 2
        if total >= TARGET_LEN:
            break
    body = "\n\n".join(paras)
    if len(body) > MAX_LEN or total >= TARGET_LEN:
        limit = min(MAX_LEN, max(TARGET_LEN, len("\n\n".join(paras[:1]))))
        cut = body[:limit]
        end = max(cut.rfind(". "), cut.rfind(".\n"), cut.rfind(".") if cut.endswith(".") else -1)
        body = cut[: end + 1] if end > MIN_LEN else cut
    return body.strip()


def story_id(title: str) -> str:
    return "sty_w" + hashlib.sha1(title.encode()).hexdigest()[:8]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    existing = json.loads(SEED.read_text(encoding="utf-8"))
    taken_urls = {s["sources"][0]["url_or_ref"] for s in existing if not s["id"].startswith("sty_w")}
    kept = [s for s in existing if not s["id"].startswith("sty_w")]
    foto_lama = {s["id"]: s for s in existing if s["id"].startswith("sty_w")}
    today = date.today().isoformat()
    new, skipped = [], []

    for title, kind, code, fallback, story_title in CANDIDATES:
        page = fetch_page(title)
        time.sleep(1.5)  # sopan ke API (anonim mudah kena 429)
        if not page:
            skipped.append((title, "artikel tidak ada"))
            continue
        url = page["fullurl"]
        if url in taken_urls:
            skipped.append((title, "sudah ada di seed"))
            continue
        body = build_body(page.get("extract", ""))
        if len(body) < MIN_LEN:
            skipped.append((title, f"teks terlalu pendek ({len(body)})"))
            continue
        if fallback == TANPA_TITIK:
            latlon = None
        else:
            coords = page.get("coordinates", [{}])[0]
            latlon = ((coords["lat"], coords["lon"]) if coords.get("lat") is not None
                      else wikidata_coords(page.get("pageprops", {}).get("wikibase_item")) or fallback)
            if not latlon or not (-7.4 < latlon[0] < -6.6 and 107.2 < latlon[1] < 108.0):
                latlon = fallback  # koordinat di luar Bandung Raya (mis. muara sungai, asal hidangan)
            if not latlon:
                skipped.append((title, "tanpa koordinat"))
                continue
        revid = page["revisions"][0]["revid"]
        new.append({
            "id": story_id(page["title"]), "type": kind, "region_code": code,
            "lat": round(latlon[0], 5) if latlon else None, "lon": round(latlon[1], 5) if latlon else None,
            "title": story_title or page["title"], "body": body,
            "sources": [{
                "kind": "wikipedia",
                "url_or_ref": url,
                "license": f"CC BY-SA 4.0; teks dari artikel Wikipedia \"{page['title']}\" revisi {revid} "
                           f"(https://id.wikipedia.org/w/index.php?oldid={revid}), para kontributor Wikipedia",
                "retrieved_at": today,
            }],
        })
        # Foto dari scripts/commons_images.py ikut dipertahankan saat kisah dibuat ulang
        lama = foto_lama.get(new[-1]["id"], {})
        new[-1].update({k: lama[k] for k in FOTO if k in lama})
        print(f"ok   {page['title']:<40} {len(body):>5} chr  {code}  {latlon}")

    for t, why in skipped:
        print(f"skip {t:<40} {why}")
    print(f"\n{len(new)} kisah baru, {len(kept)} kisah lama dipertahankan")
    if args.dry_run:
        print(json.dumps(new[:2], ensure_ascii=False, indent=1))
        return
    SEED.write_text(json.dumps(kept + new, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"ditulis ke {SEED}")


if __name__ == "__main__":
    main()
