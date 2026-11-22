"""Konfigurasi dari environment variable (.env dibaca oleh docker compose)."""
import os


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


class Settings:
    def __init__(self) -> None:
        self.db_path = _env("DB_PATH", "./data/kkb.db")
        self.jwt_secret = _env("JWT_SECRET", "dev-secret-ganti-di-env")
        self.jwt_ttl_hours = int(_env("JWT_TTL_HOURS", "168"))
        # X-API-Key untuk panggilan antar-server (opsional untuk endpoint publik)
        self.api_keys = {k for k in _env("API_KEYS").split(",") if k}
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
        self.deepseek_api_key = _env("DEEPSEEK_API_KEY")
        self.deepseek_base_url = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
        self.deepseek_model = _env("DEEPSEEK_MODEL", "deepseek-chat")
        self.deepseek_timeout = float(_env("DEEPSEEK_TIMEOUT", "30"))

        self.seed_on_start = _env("SEED_ON_START", "1") == "1"
        self.max_submissions_per_day = int(_env("MAX_SUBMISSIONS_PER_DAY", "5"))


settings = Settings()
