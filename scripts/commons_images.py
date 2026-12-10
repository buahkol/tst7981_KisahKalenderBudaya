"""Isi foto kisah seed dari Wikimedia Commons (hanya berkas bebas yang ada di Commons).

Untuk tiap kisah di app/seed/stories.json yang bersumber artikel Wikipedia, ambil gambar utama artikel
(MediaWiki pageimages), lalu baca lisensi dan pembuatnya dari Commons (extmetadata). Hasilnya ditulis
sebagai image_url (thumbnail 800 px), image_credit, image_license, dan image_page (halaman berkas).
Gambar non-bebas (hanya ada di Wikipedia lokal) dilewati. Kisah tanpa gambar utama dicari lewat
pencarian Commons dan ditandai "cari" supaya ditinjau manual; hasil tinjauan dicatat di CURATED.

    python scripts/commons_images.py --dry-run
    python scripts/commons_images.py
"""
import argparse
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = {"User-Agent": "KisahKalenderBudaya-seed/1.0 (educational project; python-urllib)"}
SEED = Path(__file__).resolve().parent.parent / "app" / "seed" / "stories.json"
COMMONS = "https://commons.wikimedia.org/w/api.php"
IDWIKI = "https://id.wikipedia.org/w/api.php"
FREE = re.compile(r"^(cc[ -]by|cc0|public domain|pd|gfdl|attribution)", re.I)
BAD_EXT = (".svg", ".pdf", ".tif", ".tiff", ".ogg", ".webm", ".ogv", ".djvu", ".mid", ".wav", ".mp3")
# Hasil tinjauan manual (Des 2026): id kisah -> nama berkas Commons, atau None = biarkan tanpa foto.
# Dipakai untuk kisah tanpa gambar utama di artikel, dan untuk menolak hasil pencarian yang salah tempat.
CURATED = {
    "sty_seed01": "Tangkuban Perahu Panorama.jpg",
    "sty_seed05": "Gedung Sate Bandung.jpg",
    "sty_seed11": "PERTUJUKAN ANGKLUNG INTERAKTIF DI SAUNG ANGKLUNG UDJO.jpg",
    "sty_seed13": "Cepot in wayang golek form, 2015-05-14 03.jpg",
    # Wiranatakusumah II, bupati yang memindahkan ibu kota dari Krapyak ke Bandung
    "sty_seed15": "Makam Pendiri Kota Bandung RA Wiranatakusumah II (Dalem Kaum) Bupati Bandung ke 6 2.jpg",
    "sty_seed16": "Cileunca Lake.jpg",
    "sty_seed19": "Curug Dago.jpg",
    "sty_seed20": "Gua Belanda di Tahura-1.jpg",  # Gua Belanda di Tahura Djuanda (bukan yang di Gunung Puntang)
    "sty_wf3c84d0d": "Gunung burangrang @ Villa Alabare - panoramio.jpg",
    "sty_wf502354e": "Gunung Manglayang.jpg",
    "sty_w822e28dd": "Burangrang Tangkuban Parahu Pacet 2022.jpg",  # gunung yang mengelilingi Situ Lembang; danaunya di kawasan militer
    "sty_w4c975526": "Wawacan Pangeran Dipati Ukur III (page 1 crop).jpg",  # sampul wawacan tentang Dipati Ukur
    "sty_w6e03cc36": "Inggit Garnasih.jpg",
    "sty_wa78024de": "COLLECTIE TROPENMUSEUM Hotel Preanger Bandoeng TMnr 60022731.jpg",
    "sty_wecee406b": "Sri Baduga Museum.JPG",
    "sty_wdd5f9f89": "K.A.R. Bosscha di depan rumahnya di perkebunan teh Malabar, Bandung, tahun 1928.jpg",
    "sty_w3e586c94": "Ansambel Angklung, Calung, dan Drum.jpg",
    "sty_wc0ea2e75": "Closeup of a gong from gamelan degung.jpg",  # pencarian memberi grup di Meksiko
    "sty_w2072848c": "Kacapi Suling.jpg",  # kacapi mengiringi carita pantun
    "sty_w3937f4c0": "Colenak 1.jpg",
    "sty_w43de216f": "Gula Aren Asli Puncak Pato.jpg",  # belum ada foto borondong di Commons; pakai bahannya
    "sty_wb4563c8f": "Tapai peuyeum Pasar Baru.JPG",  # pencarian memberi tapai beras Sabah
    "sty_w01102577": "Misro 1.jpg",
    # Hasil pencarian yang sudah dicek benar, dikunci supaya tidak berubah bila hasil pencarian bergeser
    "sty_seed06": "Gedung Merdeka (27413383155).jpg",
    "sty_seed12": "Jaipongan Langit Biru 01.jpg",
    "sty_seed17": "Batagor dan Bumbu Kacang.jpg",
    "sty_wfb3cc7f3": "Bandung Institute of Technology, Indonesia, 2019-12-03.jpg",
    "sty_w62d51c93": "TMP Cikutra 4.jpg",
    "sty_w04c141e1": "COLLECTIE TROPENMUSEUM Malabar Radiostation op de Malabarberg TMnr 10006813.jpg",
    "sty_wd0b6269f": "Rujak cireng, Purwokerto 2015-03-22.jpg",
    "sty_wf2cd747c": "Nasi Timbel Bakar 2.png",
    "sty_w150d3a2e": "Oncom tekstur.jpg",
    # Gambar utama artikel yang sudah dicek
    "sty_seed14": "Masjid Raya Bandung dan Alun-alun Bandung (potrait).jpg",
    "sty_w62ec6dcc": "COLLECTIE TROPENMUSEUM De moskee aan de alun-alun in Bandoeng TMnr 10028380.jpg",
    "sty_w8c6d2d0d": "Seblak 3.jpg",
    "sty_w09b8cc33": "Bojongmenje 1.jpg",
    "sty_w3789824e": "Masjid Besar Cipaganti 7.jpg",
    "sty_w9da3a743": "Cilok sambal tomat.jpg",
}
BAD_NAME = re.compile(r"(logo|lambang|coat of arms|flag|bendera|map|peta|locator|signature|icon)", re.I)


def get(base, **params):
    url = base + "?" + urllib.parse.urlencode({**params, "format": "json", "formatversion": 2})
    err = None
    for i in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:  # 429: Wikimedia membatasi laju, tunggu sesuai Retry-After
            err = e
            ra = e.headers.get("Retry-After", "")
            time.sleep(min(int(ra), 60) if ra.isdigit() else 5 * (i + 1))
        except Exception as e:
            err = e
            time.sleep(2 * (i + 1))
    # Jangan diam-diam lanjut: kegagalan jaringan dulu membuat gambar artikel terlewat dan pencarian
    # memberi foto yang belum ditinjau. stories.json hanya ditulis di akhir, jadi gagal = tidak ada yang berubah.
    raise RuntimeError(f"Permintaan ke {base} gagal: {err}")


def strip(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def file_info(filename):
    """Metadata satu berkas di Commons, atau None bila tidak ada di Commons / tidak bebas / bukan foto."""
    if filename.lower().endswith(BAD_EXT) or BAD_NAME.search(filename):
        return None
    d = get(COMMONS, action="query", titles="File:" + filename, prop="imageinfo",
            iiprop="url|extmetadata|mime", iiurlwidth=800)
    pages = d.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing") or "imageinfo" not in pages[0]:
        return None
    ii = pages[0]["imageinfo"][0]
    if not ii.get("mime", "").startswith("image/"):
        return None
    md = ii.get("extmetadata", {})
    lic = strip(md.get("LicenseShortName", {}).get("value"))
    if not lic or not FREE.match(lic):
        return None
    artist = strip(md.get("Artist", {}).get("value")) or "Pengunggah Wikimedia Commons"
    return {
        "image_url": ii.get("thumburl") or ii["url"],
        "image_credit": artist[:120],
        "image_license": lic,
        "image_page": ii["descriptionurl"],
    }


def lead_file(title):
    d = get(IDWIKI, action="query", titles=title, prop="pageimages", piprop="name", redirects=1)
    pages = d.get("query", {}).get("pages", [])
    return pages[0].get("pageimage") if pages else None


def commons_search(query):
    d = get(COMMONS, action="query", generator="search", gsrsearch=query, gsrnamespace=6, gsrlimit=8,
            prop="imageinfo", iiprop="url")
    pages = sorted(d.get("query", {}).get("pages", []), key=lambda p: p.get("index", 99))
    return [p["title"].removeprefix("File:") for p in pages]


def find(story):
    if story["id"] in CURATED:
        f = CURATED[story["id"]]
        info = f and file_info(f)
        return (info, "kurasi") if info else (None, None)
    src =next((s["url_or_ref"] for s in story["sources"] if "wikipedia.org/wiki/" in s["url_or_ref"]), None)
    if src:
        title = urllib.parse.unquote(src.rsplit("/wiki/", 1)[1]).replace("_", " ")
        f = lead_file(title)
        info = f and file_info(f)
        if info:
            return info, "artikel"
    for fn in commons_search(story["title"].split(",")[0]):
        info = file_info(fn)
        if info:
            return info, "cari"
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="timpa image_url yang sudah terisi")
    a = ap.parse_args()
    stories = json.loads(SEED.read_text(encoding="utf-8"))
    miss = 0
    for s in stories:
        if s.get("image_url") and not a.force:
            continue
        info, how = find(s)
        if info:
            s.update(info)
            print(f"[{how:7}] {s['id']:15} {s['title'][:42]:42} {info['image_license']:14} {info['image_page']}")
        else:
            miss += 1
            print(f"[KOSONG ] {s['id']:15} {s['title']}")
        time.sleep(0.2)
    print(f"\n{len(stories) - miss}/{len(stories)} kisah punya foto, {miss} kosong")
    if not a.dry_run:
        SEED.write_text(json.dumps(stories, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print("ditulis ke", SEED)


if __name__ == "__main__":
    sys.exit(main())
