"""Uji anti-corruption layer mesin AI: parsing jawaban, aturan perapian, dan urutan fallback."""
import asyncio
import json

import httpx
import pytest

from app import ai
from app.config import settings
from app.domain import tidy_rejection_reason

ORIGINAL = ("dulu di kampung cibiru ada seorang aki aki yg tiap sore memainkan kendang di pinggir sawah ,warga "
            "percaya iramanya bikin padi tumbuh subur dan hama menjauh.sampai skrg kendang tua itu masih di simpan "
            "di balai kampung dan di tabuh tiap musim tanam.")
TIDIED = ("Dulu di Kampung Cibiru ada seorang aki-aki yang tiap sore memainkan kendang di pinggir sawah. Warga "
          "percaya iramanya bikin padi tumbuh subur dan hama menjauh. Sampai sekarang kendang tua itu masih "
          "disimpan di balai kampung dan ditabuh tiap musim tanam.")


# ---------- aturan perapian (domain) ----------
def test_tidy_guard_accepts_spelling_fixes():
    assert tidy_rejection_reason(ORIGINAL, TIDIED) is None


def test_tidy_guard_rejects_dropped_content():
    body = ORIGINAL + " " + ORIGINAL  # model pernah membuang paragraf yang berulang
    assert "panjang berubah" in tidy_rejection_reason(body, TIDIED)


def test_tidy_guard_rejects_rewrite():
    rewrite = ("Di sebuah desa bernama Cibiru, hiduplah kakek penabuh kendang. Setiap senja ia bermain di tepi "
               "persawahan, dan penduduk meyakini alunan musiknya menyuburkan tanaman serta mengusir hama dari ladang. "
               "Kendang itu kini disimpan di balai.")
    assert abs(len(rewrite) - len(ORIGINAL)) < 0.15 * len(ORIGINAL)  # lolos cek panjang, harus kena cek kemiripan
    assert "kemiripan" in tidy_rejection_reason(ORIGINAL, rewrite)


def test_tidy_guard_rejects_out_of_bounds_length():
    assert "di luar" in tidy_rejection_reason(ORIGINAL, "Terlalu pendek.")


def test_apply_guard_drops_tidied_and_keeps_summary():
    res = ai._apply_tidy_guard({"tidied_body": "Terlalu pendek.", "summary": "s", "flags": []}, ORIGINAL)
    assert res["tidied_body"] is None and res["summary"] == "s" and res["tidy_rejected_reason"]


# ---------- parsing jawaban model ----------
def _payload(**kw):
    return json.dumps({"tidied_body": TIDIED, "summary": "Ringkasan.", "flags": [], **kw}, ensure_ascii=False)


@pytest.mark.parametrize("content", [
    _payload(),
    "```json\n" + _payload() + "\n```",
    "<think>pakai format {\"x\": 1} dulu</think>\n" + _payload(),
    "<|channel>thought\nrencana {a}\n<channel|>" + _payload(),
    "Berikut hasilnya {catatan}: " + _payload(),
])
def test_parse_tolerates_wrappers(content):
    res = ai._parse(content)
    assert res["tidied_body"] == TIDIED and res["summary"] == "Ringkasan."


def test_parse_filters_unknown_flags_and_truncates_summary():
    res = ai._parse(_payload(flags=["SARA", "lucu", 3], summary="kata " * 120))
    assert res["flags"] == ["SARA"]
    assert len(res["summary"].split()) == 80


def test_parse_rejects_garbage():
    with pytest.raises(ValueError):
        ai._parse("maaf, saya tidak bisa")


# ---------- urutan mesin: llama.cpp -> DeepSeek -> tanpa AI ----------
@pytest.fixture
def engines(monkeypatch):
    monkeypatch.setattr(settings, "llm_base_url", "http://laptop:8090/v1")
    monkeypatch.setattr(settings, "llm_api_key", "kunci-laptop")
    monkeypatch.setattr(settings, "deepseek_api_key", "kunci-deepseek")
    seen = []

    def install(handler):
        def recording(request: httpx.Request):
            seen.append(request)
            return handler(request)

        real = httpx.AsyncClient
        monkeypatch.setattr(ai.httpx, "AsyncClient",
                            lambda **kw: real(transport=httpx.MockTransport(recording), **kw))
        return seen

    return install


def _ok(content, finish="stop"):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": finish}]})


def test_local_engine_sends_key_and_json_mode(engines):
    seen = engines(lambda req: _ok(_payload()))
    res, engine = asyncio.run(ai.generate("Kendang", ORIGINAL))
    assert engine == "local" and res["tidied_body"] == TIDIED
    assert seen[0].headers["Authorization"] == "Bearer kunci-laptop"
    body = json.loads(seen[0].content)
    assert body["response_format"] == {"type": "json_object"} and body["max_tokens"] == settings.llm_max_tokens


def test_falls_back_to_deepseek_when_laptop_times_out(engines):
    def handler(req):
        if req.url.host == "laptop":
            raise httpx.ConnectTimeout("laptop mati")
        return _ok(_payload())

    seen = engines(handler)
    _, engine = asyncio.run(ai.generate("Kendang", ORIGINAL))
    assert engine == "deepseek" and seen[1].headers["Authorization"] == "Bearer kunci-deepseek"


def test_truncated_answer_counts_as_failure(engines):
    engines(lambda req: _ok(_payload()[:50], finish="length"))
    res, engine = asyncio.run(ai.generate("Kendang", ORIGINAL))
    assert engine == "none" and res["tidied_body"] is None and res["summary"]


def test_fallback_env_names_with_legacy_deepseek_names(monkeypatch):
    from app.config import Settings

    keys = ["FALLBACK_API_KEY", "FALLBACK_BASE_URL", "FALLBACK_MODEL", "FALLBACK_TIMEOUT",
            "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL", "DEEPSEEK_TIMEOUT"]
    for k in keys:
        monkeypatch.delenv(k, raising=False)
    # .env lama (DEEPSEEK_*) tetap jalan
    monkeypatch.setenv("DEEPSEEK_API_KEY", "lama")
    monkeypatch.setenv("DEEPSEEK_MODEL", "model-lama")
    s = Settings()
    assert (s.deepseek_api_key, s.deepseek_model, s.deepseek_base_url) == ("lama", "model-lama", "https://api.deepseek.com/v1")
    # FALLBACK_* menang bila keduanya ada
    monkeypatch.setenv("FALLBACK_API_KEY", "baru")
    monkeypatch.setenv("FALLBACK_BASE_URL", "https://tokenharbor.ai/v1")
    monkeypatch.setenv("FALLBACK_MODEL", "claude-haiku-5.5")
    monkeypatch.setenv("FALLBACK_TIMEOUT", "12")
    s = Settings()
    assert (s.deepseek_api_key, s.deepseek_base_url, s.deepseek_model, s.deepseek_timeout) == (
        "baru", "https://tokenharbor.ai/v1", "claude-haiku-5.5", 12.0)


def test_rule_flags_catch_what_model_was_told_to_hide():
    from app.ai import rule_flags
    assert rule_flags("hubungi 0812-3456-7890 ya") == {"info_pribadi"}
    assert rule_flags("WA +62 812 3456 7890") == {"info_pribadi"}
    assert rule_flags("kunjungi situs-promo.xyz sekarang") == {"promosi"}
    assert rule_flags("lihat https://contoh.id/a") == {"promosi"}
    # Teks budaya biasa (tahun, angka, singkatan) tidak ditandai
    assert rule_flags("Pada tahun 1928 sebanyak 1.500 warga menari di alun-alun. Dll.") == set()
