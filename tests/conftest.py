"""Lingkungan uji. Diset sebelum modul app diimpor, karena app.config.settings dibuat saat impor."""
import os
import tempfile

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["JWT_SECRET"] = "uji-" + "0123456789abcdef" * 3
os.environ["BOOTSTRAP_CURATOR_EMAIL"] = "kurator@test.id"
os.environ["BOOTSTRAP_CURATOR_PASSWORD"] = "kurator-rahasia"
os.environ["LLM_BASE_URL"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["SEED_SOROTAN"] = "0"  # tes slot Sorotan butuh wilayah yang kosong; contoh Sorotan diuji terpisah
os.environ["API_KEYS"] = "kunci-operator-uji"  # kunci operator untuk tes yang membaca /api/feed
