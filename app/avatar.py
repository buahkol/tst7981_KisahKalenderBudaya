"""Foto profil: validasi JPEG, buang metadata (EXIF/GPS), URL berversi.

App sudah memotong foto jadi persegi dan mengompresnya ke <= 500 KB sebelum diunggah. Server tetap
memeriksa: hanya JPEG, ukuran dibatasi, dan segmen metadata dibuang supaya lokasi GPS dari kamera
tidak ikut tersebar. Foto disimpan sebagai BLOB di SQLite, jadi ikut ter-backup oleh deploy/stb/backup.sh."""
import base64
import binascii

from fastapi import HTTPException

AVATAR_MAX_BYTES = 500 * 1024
# Segmen yang dibuang: APP1..APP15 (EXIF, XMP, IPTC, dll.) dan COM (komentar).
# APP0 (JFIF) dipertahankan karena memuat info kerapatan piksel yang aman.
_DROP_MARKERS = set(range(0xE1, 0xF0)) | {0xFE}


def decode_jpeg(image_base64: str) -> bytes:
    """Base64 (boleh berawalan data:image/jpeg;base64,) -> byte JPEG yang valid dan tidak terlalu besar."""
    data = image_base64.split(",", 1)[1] if image_base64.startswith("data:") else image_base64
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "Foto bukan base64 yang valid")
    if len(raw) > AVATAR_MAX_BYTES:
        raise HTTPException(413, f"Foto terlalu besar ({len(raw) // 1024} KB), maksimal {AVATAR_MAX_BYTES // 1024} KB")
    if not raw.startswith(b"\xff\xd8\xff") or not raw.rstrip(b"\x00").endswith(b"\xff\xd9"):
        raise HTTPException(422, "Foto harus berformat JPEG")
    return strip_metadata(raw)


def strip_metadata(jpeg: bytes) -> bytes:
    """Buang segmen metadata sebelum data gambar (SOS). Isi gambar tidak diubah."""
    out = bytearray(jpeg[:2])  # SOI
    i = 2
    while i + 4 <= len(jpeg):
        if jpeg[i] != 0xFF:
            raise HTTPException(422, "Berkas JPEG rusak")
        marker = jpeg[i + 1]
        if marker == 0xFF:  # byte pengisi
            i += 1
            continue
        if marker == 0xDA:  # SOS: sisanya data gambar, salin apa adanya
            out += jpeg[i:]
            return bytes(out)
        length = int.from_bytes(jpeg[i + 2:i + 4], "big")
        if length < 2 or i + 2 + length > len(jpeg):
            raise HTTPException(422, "Berkas JPEG rusak")
        if marker not in _DROP_MARKERS:
            out += jpeg[i:i + 2 + length]
        i += 2 + length
    raise HTTPException(422, "Berkas JPEG rusak")


def avatar_url(user_id: str, updated_at: str | None) -> str | None:
    """Path relatif (tanpa host) dengan versi, supaya app dan cache bisa menyimpannya selamanya."""
    if not updated_at:
        return None
    v = "".join(ch for ch in updated_at if ch.isdigit())
    return f"/api/users/{user_id}/avatar?v={v}"
