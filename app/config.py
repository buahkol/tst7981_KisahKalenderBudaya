"""Konfigurasi dari environment variable (.env dibaca oleh docker compose)."""
import os


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


class Settings:
    def __init__(self) -> None:
        self.db_path = _env("DB_PATH", "./data/kkb.db")
        self.jwt_secret = _env("JWT_SECRET")
        self.jwt_ttl_hours = int(_env("JWT_TTL_HOURS", "168"))
        # Kunci operator untuk X-API-Key (darurat/tes). Kunci per kelompok dibuat kurator lewat /api/partner-keys
        self.api_keys = {k for k in _env("API_KEYS").split(",") if k}
        # Sementara: FEED_PUBLIC=1 membuka GET /api/feed tanpa X-API-Key (kunci yang valid tetap dikenali).
        self.feed_public = _env("FEED_PUBLIC", "0") == "1"
        self.cors_origins = [o for o in _env("CORS_ORIGINS", "*").split(",") if o]

        # Kurator pertama dibuat otomatis saat start jika belum ada
        self.bootstrap_curator_email = _env("BOOTSTRAP_CURATOR_EMAIL")
        self.bootstrap_curator_password = _env("BOOTSTRAP_CURATOR_PASSWORD")

        # Mesin AI: llama.cpp di laptop (via Tailscale) -> DeepSeek -> tanpa AI
        self.llm_base_url = _env("LLM_BASE_URL")  # mis. http://100.x.y.z:8090/v1
        self.llm_model = _env("LLM_MODEL", "local")
        self.llm_api_key = _env("LLM_API_KEY")  # dikirim sebagai Bearer jika llama-server memakai --api-key
        self.llm_timeout = float(_env("LLM_TIMEOUT", "20"))
        # Isi 3.000 karakter + ringkasan + bungkus JSON butuh sekitar 900 token, beri ruang lebih
        self.llm_max_tokens = int(_env("LLM_MAX_TOKENS", "2500"))
        # Mesin cadangan: API apa pun yang kompatibel dengan OpenAI Chat Completions (mis. TokenHarbor, DeepSeek).
        # Nama FALLBACK_* didahulukan; DEEPSEEK_* tetap dibaca supaya .env lama tidak rusak.
        # Nama atribut deepseek_* dipertahankan di kode (dan "deepseek" sebagai label mesin) agar tes dan app tidak berubah.
        self.deepseek_api_key = _env("FALLBACK_API_KEY") or _env("DEEPSEEK_API_KEY")
        self.deepseek_base_url = _env("FALLBACK_BASE_URL") or _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
        self.deepseek_model = _env("FALLBACK_MODEL") or _env("DEEPSEEK_MODEL", "deepseek-chat")
        self.deepseek_timeout = float(_env("FALLBACK_TIMEOUT") or _env("DEEPSEEK_TIMEOUT", "30"))

        self.seed_on_start = _env("SEED_ON_START", "1") == "1"
        # Contoh Sorotan untuk demo (app/seed/sorotan.json), sekali per acara. Set 0 untuk mematikan.
        self.seed_sorotan = _env("SEED_SOROTAN", "1") == "1"
        self.max_submissions_per_day = int(_env("MAX_SUBMISSIONS_PER_DAY", "5"))

        # Sorotan (listing berbayar, transfer manual). Pemesanan baru dibuka kalau rekening diisi.
        self.sorotan_price_per_week = int(_env("SOROTAN_PRICE_PER_WEEK", "99000"))
        self.sorotan_bank = _env("SOROTAN_BANK")
        self.sorotan_account_number = _env("SOROTAN_ACCOUNT_NUMBER")
        self.sorotan_account_name = _env("SOROTAN_ACCOUNT_NAME")
        self.sorotan_payment_hours = int(_env("SOROTAN_PAYMENT_HOURS", "24"))

    @property
    def sorotan_open(self) -> bool:
        return bool(self.sorotan_bank and self.sorotan_account_number and self.sorotan_account_name)


# Nilai contoh dari .env.example / versi lama. Siapa pun yang membaca repo tahu nilai ini.
_PLACEHOLDERS = {"", "dev-secret-ganti-di-env", "ganti-dengan-openssl-rand-hex-32", "ganti-password-kurator"}


def check_settings(s: "Settings") -> None:
    """Dipanggil saat start. Tolak jalan dengan secret yang bisa ditebak, karena dengan JWT_SECRET
    yang diketahui siapa pun bisa membuat token kurator sendiri."""
    errors = []
    if s.jwt_secret in _PLACEHOLDERS or len(s.jwt_secret) < 32:
        errors.append("JWT_SECRET wajib diisi string acak minimal 32 karakter (openssl rand -hex 32)")
    if s.bootstrap_curator_email and (
        s.bootstrap_curator_password in _PLACEHOLDERS or len(s.bootstrap_curator_password) < 12
    ):
        errors.append("BOOTSTRAP_CURATOR_PASSWORD masih contoh atau kurang dari 12 karakter")
    if errors:
        raise RuntimeError("Konfigurasi tidak aman: " + "; ".join(errors))


settings = Settings()
