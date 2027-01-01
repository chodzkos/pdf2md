"""Silnik `vlm-endpoint` (i alias `paddleocr-vl`) na atrapie HTTP — bez serwera, modelu i GPU.

WSZYSTKIE odpowiedzi serwera w tym pliku są SYNTETYCZNE (zbudowane w kodzie testu). To NIE są
nagrane odpowiedzi modeli z dodatku C (`docs/ROADMAP_V2.md`) — te nagrania są prywatne i nie
trafiły do repozytorium. W większości testów renderowanie stron (PyMuPDF) jest podmienione:
atrapa zwraca gotowe pliki „PNG”, więc testy nie wymagają PyMuPDF. Wyjątek: testy
`test_real_render_*` renderują prawdziwą stronę `tests/fixtures/test_text_1page.pdf` produkcyjnym
`iter_page_batches` (bez PyMuPDF są pomijane); podmieniony jest tylko HTTP.
"""

from __future__ import annotations

import base64
import json
import socket
import urllib.error
from collections.abc import Callable, Iterator
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from pdf2md.core import config
from pdf2md.engines import paddleocr_vl_engine, vlm_endpoint_engine
from pdf2md.engines.base import ConversionCancelled
from pdf2md.engines.paddleocr_vl_engine import PaddleOCRVLEngine
from pdf2md.engines.vlm_cleanup import CLEAN_MODES
from pdf2md.engines.vlm_endpoint_engine import (
    PRESETS,
    RETRY_TEMPERATURE,
    VLMEndpointEngine,
)

URL = "http://vlm.test:8080/v1"

# ── syntetyczne treści (NIE nagrania z dodatku C) ────────────────────────────

SYNTH_PAGE_1 = "# Rozdział 1\n\nSyntetyczna strona pierwsza."
SYNTH_PAGE_2 = "Syntetyczna strona druga, poprawna przy ponowieniu."
SYNTH_PAGE_3 = "Syntetyczna strona trzecia."
SYNTH_LOOP = "Wstęp.\n\n" + "Synteza: ta sama długa fraza wraca bez końca w kółko. " * 20
LOOP_MARK = "wraca bez końca"


def _settings(**overrides: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "vlm_endpoint_url": URL,
        "vlm_endpoint_preset": "paddleocr-vl",
        "vlm_endpoint_model": "",
        "vlm_endpoint_prompt": "",
        "vlm_endpoint_max_tokens": 0,
        "vlm_endpoint_cleanup": "",
        "vlm_endpoint_timeout": 30.0,
        "paddleocr_vl_url": "http://localhost:8000/v1",
        "paddleocr_vl_model": "PaddlePaddle/PaddleOCR-VL-1.6",
        "paddleocr_vl_prompt": "OCR:",
        "paddleocr_vl_timeout": 120.0,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _completion(content: str, finish_reason: str | None = "stop") -> dict[str, Any]:
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ]
    }


class _Resp:
    def __init__(self, body: bytes = b"{}", status: int = 200) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class FakeServer:
    """Atrapa endpointu: GET /models → 200, POST /chat/completions → kolejne odpowiedzi."""

    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.pings: list[str] = []

    def __call__(self, req: Any, timeout: float | None = None) -> _Resp:
        if isinstance(req, str):
            self.pings.append(req)
            return _Resp(status=200)
        body = json.loads(req.data)
        self.requests.append({"url": req.full_url, "timeout": timeout, "body": body})
        if not self.replies:
            raise AssertionError("atrapa: nieoczekiwane dodatkowe żądanie")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, bytes):
            return _Resp(reply)
        return _Resp(json.dumps(reply).encode())

    @property
    def temperatures(self) -> list[float]:
        return [r["body"]["temperature"] for r in self.requests]


@pytest.fixture
def pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[int], list[Path]]:
    """Podmienia render PDF → PNG: `pages(n)` tworzy n atrap stron w jednej paczce."""

    def make(n: int) -> list[Path]:
        created: list[Path] = []

        def fake_batches(pdf_path: str, **kwargs: Any) -> Iterator[list[str]]:
            work = Path(kwargs["work_dir"])
            paths = []
            for i in range(1, n + 1):
                png = work / f"page_{i:04d}.png"
                png.write_bytes(b"\x89PNG-synthetic-" + str(i).encode())
                created.append(png)
                paths.append(str(png))
            yield paths

        monkeypatch.setattr(vlm_endpoint_engine, "iter_page_batches", fake_batches)
        return created

    return make


def _engine(monkeypatch: pytest.MonkeyPatch, server: FakeServer, **cfg: Any) -> VLMEndpointEngine:
    monkeypatch.setattr(vlm_endpoint_engine, "get_settings", lambda: _settings(**cfg))
    monkeypatch.setattr(vlm_endpoint_engine.urllib.request, "urlopen", server)
    return VLMEndpointEngine()


# ── ustawienia modelu ────────────────────────────────────────────────────────


def test_builtin_presets() -> None:
    assert PRESETS["paddleocr-vl"].prompt == "OCR:"
    assert PRESETS["deepseek-ocr"].prompt == "Free OCR."
    assert PRESETS["chandra"].cleanup == "html"
    assert PRESETS["paddleocr-vl"].cleanup == "text"
    assert PRESETS["deepseek-ocr"].cleanup == "text"


def test_config_constants_match_engine() -> None:
    """Config nie importuje silników — jego kopie kluczy muszą się zgadzać."""
    assert tuple(PRESETS) == config.VLM_ENDPOINT_PRESETS
    assert tuple(CLEAN_MODES) == config.VLM_ENDPOINT_CLEANUP_MODES


@pytest.mark.parametrize("preset", ["paddleocr-vl", "deepseek-ocr", "chandra"])
def test_request_uses_preset(preset: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    png = tmp_path / "p.png"
    png.write_bytes(b"x")
    server = FakeServer([_completion("<p>tekst</p>" if preset == "chandra" else "tekst")])
    engine = _engine(monkeypatch, server, vlm_endpoint_preset=preset)

    assert engine.ocr_page(str(png)) == "tekst"

    (req,) = server.requests
    assert req["url"] == f"{URL}/chat/completions"
    assert req["timeout"] == 30.0
    body = req["body"]
    assert body["model"] == PRESETS[preset].model
    assert body["temperature"] == 0.0
    assert "max_tokens" not in body  # domyślnie limit serwera
    text_part = next(p for p in body["messages"][0]["content"] if p["type"] == "text")
    assert text_part["text"] == PRESETS[preset].prompt


def test_overrides_model_prompt_max_tokens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    png = tmp_path / "p.png"
    png.write_bytes(b"x")
    server = FakeServer([_completion("ok")])
    engine = _engine(
        monkeypatch,
        server,
        vlm_endpoint_preset="deepseek-ocr",
        vlm_endpoint_model="moj-model",
        vlm_endpoint_prompt="Mój prompt",
        vlm_endpoint_max_tokens=2048,
    )
    engine.ocr_page(str(png))
    body = server.requests[0]["body"]
    assert body["model"] == "moj-model"
    assert body["max_tokens"] == 2048
    assert body["messages"][0]["content"][1]["text"] == "Mój prompt"


# ── brak nowych automatycznych połączeń ──────────────────────────────────────


def test_empty_url_means_no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("vlm-endpoint bez adresu nie może łączyć się z siecią")

    monkeypatch.setattr(vlm_endpoint_engine, "get_settings", lambda: _settings(vlm_endpoint_url=""))
    monkeypatch.setattr(vlm_endpoint_engine.urllib.request, "urlopen", forbidden)
    engine = VLMEndpointEngine()

    assert engine.is_configured() is False
    assert engine.is_available() is False
    result = engine.convert(str(tmp_path / "doc.pdf"))
    assert result.markdown == ""
    assert "brak adresu serwera" in result.warnings[0]


def test_default_settings_disable_engine() -> None:
    assert config.Settings().vlm_endpoint_url == ""


def test_list_engines_does_not_ping_unconfigured_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`list-engines` z domyślnym configiem: żadnego żądania pod adres vlm-endpoint."""
    import pdf2md.engines  # noqa: F401
    from pdf2md.cli.main import cli
    from pdf2md.core.registry import engine_registry

    monkeypatch.setattr(config, "_CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(config, "_CONFIG_FILE", tmp_path / "cfg" / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(engine_registry, "_engines", [VLMEndpointEngine()])

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("nieoczekiwane połączenie sieciowe")

    monkeypatch.setattr(vlm_endpoint_engine.urllib.request, "urlopen", forbidden)
    result = CliRunner().invoke(cli, ["list-engines", "--json"])
    assert result.exit_code == 0, result.output
    rows = {row["key"]: row for row in json.loads(result.stdout)["data"]["engines"]}
    assert rows["vlm-endpoint"]["available"] is False
    assert "nieskonfigurowany" in rows["vlm-endpoint"]["feasibility"]


# ── konwersja: strażnik, ponowienie, ostrzeżenia ─────────────────────────────


def test_convert_cleans_grounding(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(1)
    raw = "<|ref|>title<|/ref|><|det|>[[1,2,3,4]]<|/det|>\n# Tytuł\n\nTreść."
    server = FakeServer([_completion(raw)])
    engine = _engine(monkeypatch, server, vlm_endpoint_preset="deepseek-ocr")

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert result.markdown == "# Tytuł\n\nTreść."
    assert result.warnings == []
    assert result.metadata["failed_pages"] == []
    assert result.metadata["preset"] == "deepseek-ocr"


def test_convert_chandra_html_to_markdown(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(1)
    html = "<h1>Tytuł</h1><p>Akapit <b>pierwszy</b>.</p><script>alert(1)</script>"
    server = FakeServer([_completion(html)])
    engine = _engine(monkeypatch, server, vlm_endpoint_preset="chandra")

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert result.markdown == "# Tytuł\n\nAkapit pierwszy."


def test_loop_retried_once_then_success(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(3)
    server = FakeServer(
        [
            _completion(SYNTH_PAGE_1),
            _completion(SYNTH_LOOP),  # strona 2: pętla
            _completion(SYNTH_PAGE_2),  # strona 2: ponowienie udane
            _completion(SYNTH_PAGE_3),
        ]
    )
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert server.temperatures == [0.0, 0.0, RETRY_TEMPERATURE, 0.0]
    assert result.pages == 3
    assert result.warnings == []
    assert result.metadata["failed_pages"] == []
    assert LOOP_MARK not in result.markdown
    assert result.markdown == "\n\n---\n\n".join([SYNTH_PAGE_1, SYNTH_PAGE_2, SYNTH_PAGE_3])


def test_loop_twice_page_failed_never_appended(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(3)
    out = tmp_path / "work"
    server = FakeServer(
        [
            _completion(SYNTH_PAGE_1),
            _completion(SYNTH_LOOP),
            _completion(SYNTH_LOOP),  # ponowienie też w pętli
            _completion(SYNTH_PAGE_3),
        ]
    )
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"), output_dir=str(out))

    assert len(server.requests) == 4  # dokładnie jedno ponowienie
    assert LOOP_MARK not in result.markdown
    assert result.markdown == f"{SYNTH_PAGE_1}\n\n---\n\n{SYNTH_PAGE_3}"
    assert result.pages == 3
    assert result.metadata["failed_pages"] == [2]
    assert any(w.startswith("Strona 2:") and "repetition" in w for w in result.warnings)
    assert any("strony: 2" in w for w in result.warnings)
    # odrzucona treść nie trafia też do plików pośrednich
    assert not (out / "md_pages" / "page_0002.md").exists()
    record = json.loads((out / "ocr_json" / "page_0002.json").read_text(encoding="utf-8"))
    assert record["failed"] is True
    assert "markdown" not in record


def test_failed_pages_summary_joins_consecutive_pages_into_range(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    """#186: ten sam zapis listy stron co w PyMuPDF4LLM; metadane zostają pełną listą."""
    pages(4)
    loops = [_completion(SYNTH_LOOP)] * 4  # strony 2 i 3: próba + ponowienie
    server = FakeServer([_completion(SYNTH_PAGE_1), *loops, _completion(SYNTH_PAGE_3)])
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"), output_dir=str(tmp_path / "work"))

    assert result.metadata["failed_pages"] == [2, 3]
    pages_text = "strony: 2–3"  # noqa: RUF001 — zakres zapisuje półpauza
    summary = f"{engine.name}: 2 z 4 stron nieudanych ({pages_text}) — brak ich treści w wyniku"
    assert summary in result.warnings


def test_token_limit_retried_then_success(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(1)
    server = FakeServer(
        [_completion("Ucięty tek", finish_reason="length"), _completion(SYNTH_PAGE_1)]
    )
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert result.markdown == SYNTH_PAGE_1
    assert "Ucięty" not in result.markdown
    assert result.warnings == []


def test_token_limit_twice_fails_page(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(1)
    server = FakeServer(
        [_completion("Ucięty A", finish_reason="length"), _completion("Ucięty B", "length")]
    )
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert result.markdown == ""
    assert result.is_empty
    assert result.metadata["failed_pages"] == [1]
    assert any(w.startswith("Strona 1:") and "token_limit" in w for w in result.warnings)


def test_content_filter_not_retried(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(2)
    server = FakeServer(
        [_completion("x", finish_reason="content_filter"), _completion(SYNTH_PAGE_3)]
    )
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert len(server.requests) == 2
    assert result.markdown == SYNTH_PAGE_3
    assert result.metadata["failed_pages"] == [1]
    assert any("Strona 1:" in w and "content_filter" in w for w in result.warnings)


def test_malformed_json_fails_page(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(1)
    server = FakeServer([b"<html>proxy error</html>"])
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert result.markdown == ""
    assert result.metadata["failed_pages"] == [1]
    assert any("malformed_response" in w for w in result.warnings)


# ── anulowanie i błędy serwera ───────────────────────────────────────────────


def test_cancel_at_page_boundary(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(3)
    server = FakeServer([_completion(SYNTH_PAGE_1)])
    engine = _engine(monkeypatch, server)
    calls = {"n": 0}

    def should_cancel() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    with pytest.raises(ConversionCancelled, match="stronie 2"):
        engine.convert(str(tmp_path / "doc.pdf"), should_cancel=should_cancel)
    assert len(server.requests) == 1


def test_cancel_before_retry(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(1)
    server = FakeServer([_completion(SYNTH_LOOP)])
    engine = _engine(monkeypatch, server)
    calls = {"n": 0}

    def should_cancel() -> bool:
        calls["n"] += 1
        return calls["n"] > 1  # granica strony 1 przepuszcza, ponowienie już nie

    with pytest.raises(ConversionCancelled, match="stronie 1"):
        engine.convert(str(tmp_path / "doc.pdf"), should_cancel=should_cancel)
    assert len(server.requests) == 1


def test_server_down_returns_error_result(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(vlm_endpoint_engine, "get_settings", lambda: _settings())
    monkeypatch.setattr(vlm_endpoint_engine.urllib.request, "urlopen", refused)

    result = VLMEndpointEngine().convert(str(tmp_path / "doc.pdf"))

    assert result.markdown == ""
    assert "nie odpowiada" in result.warnings[0]
    assert URL in result.warnings[0]


def test_http_error_mid_conversion_returns_error_result(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(2)
    err = urllib.error.HTTPError(
        f"{URL}/chat/completions",
        500,
        "boom",
        {},
        BytesIO(b"model crashed"),  # type: ignore[arg-type]
    )
    server = FakeServer([_completion(SYNTH_PAGE_1), err])
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(tmp_path / "doc.pdf"))

    assert result.markdown == ""
    assert "HTTP 500" in result.warnings[0]


# ── alias paddleocr-vl i stare klucze konfiguracji ──────────────────────────


def test_alias_uses_legacy_keys_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pages_png = tmp_path / "p.png"
    pages_png.write_bytes(b"x")
    legacy = _settings(
        paddleocr_vl_url="http://paddle.test:9000/v1/",
        paddleocr_vl_model="moj/paddle",
        paddleocr_vl_prompt="OCR stary:",
        paddleocr_vl_timeout=7.0,
        vlm_endpoint_url="http://inny.test/v1",
        vlm_endpoint_preset="chandra",
        vlm_endpoint_model="nie-ten",
    )
    monkeypatch.setattr(paddleocr_vl_engine, "get_settings", lambda: legacy)
    server = FakeServer([_completion("<|det|>[[0,0,1,1]]<|/det|>Tekst strony")])
    monkeypatch.setattr(paddleocr_vl_engine.urllib.request, "urlopen", server)

    engine = PaddleOCRVLEngine()
    cfg = engine.endpoint_config()
    assert (cfg.url, cfg.model, cfg.prompt, cfg.timeout, cfg.preset, cfg.cleanup) == (
        "http://paddle.test:9000/v1",
        "moj/paddle",
        "OCR stary:",
        7.0,
        "paddleocr-vl",
        "text",
    )
    assert engine.ocr_page(str(pages_png)) == "Tekst strony"
    assert server.requests[0]["url"] == "http://paddle.test:9000/v1/chat/completions"
    assert server.requests[0]["timeout"] == 7.0


def test_alias_retry_through_guard(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(1)
    monkeypatch.setattr(paddleocr_vl_engine, "get_settings", lambda: _settings())
    server = FakeServer([_completion(SYNTH_LOOP), _completion(SYNTH_LOOP)])
    monkeypatch.setattr(paddleocr_vl_engine.urllib.request, "urlopen", server)

    result = PaddleOCRVLEngine().convert(str(tmp_path / "doc.pdf"))

    assert server.pings == ["http://localhost:8000/v1/models"]
    assert result.engine_used == "PaddleOCR-VL"
    assert result.markdown == ""
    assert result.metadata["failed_pages"] == [1]


def test_legacy_toml_keys_load_and_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stary config z samym `[paddleocr_vl]` działa; zapis zachowuje stare i dodaje nowe klucze."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[paddleocr_vl]\npaddleocr_vl_url = "http://gpu.test:8000/v1"\n'
        'paddleocr_vl_model = "m/legacy"\npaddleocr_vl_prompt = "OCR:"\n'
        "paddleocr_vl_timeout = 33.0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config, "_settings_cache", None)

    settings = config.get_settings()
    assert settings.paddleocr_vl_url == "http://gpu.test:8000/v1"
    assert settings.paddleocr_vl_timeout == 33.0
    assert settings.vlm_endpoint_url == ""

    monkeypatch.setattr(paddleocr_vl_engine, "get_settings", config.get_settings)
    cfg = PaddleOCRVLEngine().endpoint_config()
    assert (cfg.url, cfg.model, cfg.timeout) == ("http://gpu.test:8000/v1", "m/legacy", 33.0)

    config.save_settings(settings)
    text = cfg_file.read_text(encoding="utf-8")
    assert 'paddleocr_vl_url = "http://gpu.test:8000/v1"' in text
    assert "[vlm_endpoint]" in text
    assert 'vlm_endpoint_url = ""' in text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("vlm_endpoint_preset", "nieznany"),
        ("vlm_endpoint_cleanup", "markdown"),
        ("vlm_endpoint_url", "ftp://host/v1"),
        ("vlm_endpoint_url", "http://user:pass@host/v1"),
        ("vlm_endpoint_max_tokens", -1),
        ("vlm_endpoint_timeout", 0),
    ],
)
def test_settings_reject_invalid(field: str, value: Any) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        config.Settings(**{field: value})


def test_settings_normalize_valid() -> None:
    s = config.Settings(
        vlm_endpoint_preset=" DeepSeek-OCR ",
        vlm_endpoint_cleanup="HTML",
        vlm_endpoint_url=" http://localhost:8080/v1 ",
    )
    assert s.vlm_endpoint_preset == "deepseek-ocr"
    assert s.vlm_endpoint_cleanup == "html"
    assert s.vlm_endpoint_url == "http://localhost:8080/v1"


# ── prawdziwy render fixture (PyMuPDF) + atrapa HTTP ────────────────────────
#
# Produkcyjne `iter_page_batches` renderuje `tests/fixtures/test_text_1page.pdf`; atrapą jest
# wyłącznie `urlopen` (a gniazda są zablokowane), więc obraz strony nigdzie nie wychodzi.

FIXTURE_1PAGE = Path(__file__).resolve().parents[1] / "fixtures" / "test_text_1page.pdf"
REAL_RENDER_DPI = 100
#: Syntetyczny, płynny, zmyślony akapit — bez powtórzeń; NIE nagranie z dodatku C.
SYNTH_INVENTED = (
    "Syntetyczny zmyślony akapit: kapitan Zefiryn Wodomierz spisał w dzienniku trzy latarnie "
    "nad zatoką Bursztynową, a każda z nich świeciła innym kolorem przez całą zimę."
)
INVENTED_MARK = "Zefiryn Wodomierz"


def _png_payloads(server: FakeServer) -> list[bytes]:
    out = []
    for req in server.requests:
        (image,) = [p for p in req["body"]["messages"][0]["content"] if p["type"] == "image_url"]
        url = image["image_url"]["url"]
        prefix = "data:image/png;base64,"
        assert url.startswith(prefix)
        out.append(base64.b64decode(url[len(prefix) :], validate=True))
    return out


def _assert_real_fixture_png(payload: bytes) -> None:
    """Ładunek to prawdziwy PNG strony 1 fixture w zadanym DPI — nie atrapa."""
    pymupdf = _require_pymupdf()
    assert payload.startswith(b"\x89PNG\r\n\x1a\n")
    sent = pymupdf.Pixmap(payload)
    with pymupdf.open(FIXTURE_1PAGE) as doc:
        page = doc[0]
        scale = REAL_RENDER_DPI / 72
        expected = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))
        assert abs(sent.width - page.rect.width * scale) <= 1
        assert abs(sent.height - page.rect.height * scale) <= 1
    assert (sent.width, sent.height, sent.n) == (expected.width, expected.height, expected.n)
    assert sent.width > 300 and sent.height > 300
    assert sent.samples == expected.samples  # te same piksele co render fixture
    assert len(set(sent.samples)) > 2  # nie pusta/jednolita strona


@pytest.fixture
def real_render(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_pymupdf()
    assert FIXTURE_1PAGE.is_file()
    assert vlm_endpoint_engine.iter_page_batches.__module__ == "pdf2md.scan.preprocessing"

    def no_socket(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("test nie może otwierać połączeń sieciowych")

    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setattr(socket.socket, "connect", no_socket)


@pytest.mark.usefixtures("real_render")
def test_real_render_synthetic_loop_twice_fails_page_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "work"
    server = FakeServer([_completion(SYNTH_LOOP), _completion(SYNTH_LOOP)])
    engine = _engine(monkeypatch, server)

    result = engine.convert(str(FIXTURE_1PAGE), dpi=REAL_RENDER_DPI, output_dir=str(out))

    # dokładnie dwie próby OCR (pierwsza + jedno ponowienie), obie z prawdziwym PNG strony 1
    assert len(server.requests) == 2
    assert server.temperatures == [0.0, RETRY_TEMPERATURE]
    first, second = _png_payloads(server)
    _assert_real_fixture_png(first)
    assert second == first
    # strona 1 nieudana: ostrzeżenie z numerem, metadane, zero odrzuconej treści
    assert result.pages == 1
    assert result.metadata["failed_pages"] == [1]
    assert any(w.startswith("Strona 1:") and "repetition" in w for w in result.warnings)
    assert any("strony: 1" in w for w in result.warnings)
    assert result.markdown == ""
    assert LOOP_MARK not in result.markdown
    assert not (out / "md_pages" / "page_0001.md").exists()
    record = json.loads((out / "ocr_json" / "page_0001.json").read_text(encoding="utf-8"))
    assert record["failed"] is True and "markdown" not in record
    assert list((out / "png").iterdir()) == []  # PNG usunięty po stronie


@pytest.mark.usefixtures("real_render")
def test_real_render_synthetic_fluent_invention_accepted_known_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Brak ramki: poprawnie zakończony tekst nie jest oceniany na podstawie obrazu."""
    pymupdf = _require_pymupdf()
    with pymupdf.open(FIXTURE_1PAGE) as doc:
        fixture_text = doc[0].get_text()
    assert fixture_text.strip()  # fixture ma warstwę tekstu — porównanie ma sens
    assert INVENTED_MARK.lower() not in fixture_text.lower()

    reply = _completion(SYNTH_INVENTED, finish_reason="stop")
    reply["usage"] = {"prompt_tokens": 900, "completion_tokens": 48, "total_tokens": 948}
    server = FakeServer([reply])
    engine = _engine(monkeypatch, server, vlm_endpoint_max_tokens=512)

    result = engine.convert(str(FIXTURE_1PAGE), dpi=REAL_RENDER_DPI)

    assert len(server.requests) == 1  # jedna próba, bez ponowienia
    assert server.requests[0]["body"]["max_tokens"] == 512
    _assert_real_fixture_png(_png_payloads(server)[0])
    # zaakceptowane i NIEwykryte
    assert result.markdown == SYNTH_INVENTED
    assert INVENTED_MARK in result.markdown
    assert result.warnings == []
    assert result.metadata["failed_pages"] == []
    assert result.pages == 1


# ── zgodność fragmentu z obrazem: wygenerowany PDF + prawdziwy render + CLI --json ──
#
# PDF-y są generowane w teście przez PyMuPDF (żadnych plików spoza repozytorium). Pozycje ramek
# `<|det|>` są wyliczane z warstwy tekstu wygenerowanej strony (nie wpisane na sztywno) i podane
# w skali 0-1000. Render to produkcyjne `iter_page_batches`; atrapą jest tylko HTTP.

UNCONFIRMED = "brak potwierdzenia fragmentu w obrazie"
PAGE_W, PAGE_H = 360.0, 480.0
SYNTH_LATIN = "Syntetyczny akapit drukowany na stronie testowej numer jeden."
SYNTH_CJK = "合成测试文本漢字の検証用段落です"
SYNTH_MARGIN = (
    "Syntetyczny długi fragment bez pokrycia: tego zdania nie ma na stronie, a ramka wskazuje "
    "pusty, jasny margines dolny."
)


def _require_pymupdf() -> Any:
    """PyMuPDF albo pominięcie — w CI (`PDF2MD_EXPECT_PYMUPDF=1`) brak PyMuPDF to błąd."""
    import importlib.util
    import os

    if (
        os.environ.get("PDF2MD_EXPECT_PYMUPDF") == "1"
        and importlib.util.find_spec("pymupdf") is None
    ):
        pytest.fail("PDF2MD_EXPECT_PYMUPDF=1, a PyMuPDF nie jest zainstalowany")
    return pytest.importorskip("pymupdf")


def _make_pdf(
    path: Path,
    lines: list[tuple[str, float, str]],
    *,
    gray: float = 1.0,
    specks: tuple[tuple[float, float], ...] = (),
    ink: float = 0.0,
    more_pages: tuple[list[tuple[str, float, str]], ...] = (),
) -> None:
    """Strona PAGE_W x PAGE_H z liniami (tekst, y linii bazowej, czcionka); opcjonalnie szare
    tło, drobne kropki szumu (x, y) w punktach, szarość druku `ink` (0 = czerń, 1 = biel)
    i kolejne strony (`more_pages`, ten sam format linii)."""
    pymupdf = _require_pymupdf()
    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    if gray < 1.0:
        page.draw_rect(page.rect, color=None, fill=(gray, gray, gray))
    for text, baseline, font in lines:
        page.insert_text((36, baseline), text, fontname=font, fontsize=14, color=(ink,) * 3)
    for x, y in specks:
        page.draw_rect(pymupdf.Rect(x, y, x + 0.6, y + 0.6), color=None, fill=(0, 0, 0))
    for extra in more_pages:
        next_page = doc.new_page(width=PAGE_W, height=PAGE_H)
        for text, baseline, font in extra:
            next_page.insert_text((36, baseline), text, fontname=font, fontsize=14)
    doc.save(str(path))
    doc.close()


def _norm_box(path: Path, needle: str) -> list[int]:
    """Ramka linii zawierającej `needle` z warstwy tekstu PDF, w skali 0-1000."""
    pymupdf = _require_pymupdf()
    with pymupdf.open(path) as doc:
        page = doc[0]
        for x0, y0, x1, y1, text, *_ in page.get_text("blocks"):
            if needle[:6] in text.replace("\n", ""):
                # Linia może wychodzić poza prawą krawędź strony - przycinamy do 0-1000,
                # inaczej ramka byłaby „poza skalą” i pomijana (test przechodziłby pusto).
                w, h = page.rect.width, page.rect.height
                coords = (x0 / w, y0 / h, x1 / w, y1 / h)
                return [min(1000, max(0, round(v * 1000))) for v in coords]
    raise AssertionError("brak bloku tekstu w wygenerowanym PDF")


def _det(box: list[int], text: str, label: str = "text") -> str:
    return f"<|det|>{label} [{box[0]}, {box[1]}, {box[2]}, {box[3]}]<|/det|>{text}\n"


def _cli_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[Any],
    *,
    preset: str = "deepseek-ocr",
    extra_cfg: str = "",
    engines: list[Any] | None = None,
) -> FakeServer:
    """Środowisko CLI: config z `vlm_endpoint_url`, zarejestrowane silniki, atrapa HTTP,
    zablokowane gniazda i prawdziwy render (`iter_page_batches`)."""
    import pdf2md.engines  # noqa: F401
    from pdf2md.core.registry import engine_registry

    _require_pymupdf()
    assert vlm_endpoint_engine.iter_page_batches.__module__ == "pdf2md.scan.preprocessing"

    def no_socket(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("test nie może otwierać połączeń sieciowych")

    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setattr(socket.socket, "connect", no_socket)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "config.toml").write_text(
        f'[vlm_endpoint]\nvlm_endpoint_url = "{URL}"\nvlm_endpoint_preset = "{preset}"\n'
        + extra_cfg,
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "_CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", cfg_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(engine_registry, "_engines", engines or [VLMEndpointEngine()])
    server = FakeServer([r if isinstance(r, BaseException) else _completion(r) for r in replies])
    monkeypatch.setattr(vlm_endpoint_engine.urllib.request, "urlopen", server)
    return server


def _cli_convert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pdf: Path,
    reply: str | list[Any],
    *,
    preset: str = "deepseek-ocr",
    extra_cfg: str = "",
    json_mode: bool = True,
    out: Path | None = None,
    expect_exit: int = 0,
    extra_args: tuple[str, ...] = (),
) -> tuple[Any, str, FakeServer]:
    """`pdf2md convert --engine vlm-endpoint` z prawdziwym renderem i atrapą HTTP
    (`reply` = odpowiedź na stronę 1 albo lista odpowiedzi na kolejne żądania)."""
    from pdf2md.cli.main import cli

    replies = [reply] if isinstance(reply, str) else list(reply)
    server = _cli_env(tmp_path, monkeypatch, replies, preset=preset, extra_cfg=extra_cfg)
    out = out or tmp_path / f"{pdf.stem}.md"
    args = ["convert", str(pdf), "--engine", "vlm-endpoint", "-o", str(out), *extra_args]
    result = CliRunner().invoke(cli, [*args, "--json"] if json_mode else args)
    assert result.exit_code == expect_exit, result.output
    _assert_real_generated_png(_png_payloads(server)[0], pdf)
    markdown = out.read_text(encoding="utf-8") if expect_exit == 0 else ""
    return result, markdown, server


def _assert_real_generated_png(payload: bytes, pdf: Path) -> None:
    """Do atrapy HTTP trafił prawdziwy PNG wygenerowanej strony (proporcje strony, nie atrapa)."""
    pymupdf = _require_pymupdf()
    sent = pymupdf.Pixmap(payload)
    assert payload.startswith(b"\x89PNG\r\n\x1a\n")
    assert abs(sent.width / sent.height - PAGE_W / PAGE_H) < 0.01
    assert sent.width > 300


def _entry(result: Any) -> dict[str, Any]:
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    (entry,) = payload["data"]["files"]
    assert entry["status"] == "ok"
    return dict(entry)


def _unconfirmed(warnings: list[str]) -> list[str]:
    return [w for w in warnings if UNCONFIRMED in w]


def test_real_render_cli_json_warns_on_long_fragment_over_blank_margin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "margines.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")])
    printed = _norm_box(pdf, SYNTH_LATIN)
    reply = _det(printed, SYNTH_LATIN) + _det([80, 880, 920, 960], SYNTH_MARGIN)

    result, markdown, server = _cli_convert(tmp_path, monkeypatch, pdf, reply)

    entry = _entry(result)
    (warning,) = _unconfirmed(entry["warnings"])
    assert "Strona 1" in warning
    # bez fragmentu tekstu w ostrzeżeniu
    for word in ("pokrycia", "margines dolny", "Syntetyczny", "akapit"):
        assert word not in warning
    # treść zachowana, bez odrzucenia, ponowienia ani zmiany statusu
    assert len(server.requests) == 1
    assert SYNTH_MARGIN in markdown and SYNTH_LATIN in markdown
    assert "<|det|>" not in markdown
    assert entry["chars"] == len(markdown)


def test_real_render_cli_plain_output_shows_unconfirmed_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zwykła konwersja (bez --json) też pokazuje ostrzeżenie; treść zapisana w Markdownie."""
    pdf = tmp_path / "zwykla.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")])
    reply = _det([80, 880, 920, 960], SYNTH_MARGIN)

    result, markdown, _ = _cli_convert(tmp_path, monkeypatch, pdf, reply, json_mode=False)

    output = result.output.replace("\n", " ")
    assert UNCONFIRMED in output and "Strona 1" in output
    assert "pokrycia" not in output
    assert SYNTH_MARGIN in markdown


def test_real_render_cli_json_printed_latin_and_cjk_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fragmenty z ramkami na rzeczywiście wydrukowanym tekście (także CJK z wbudowanej
    czcionki PyMuPDF) — bez ostrzeżenia, treść w Markdownie."""
    pdf = tmp_path / "druk.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv"), (SYNTH_CJK * 2, 140, "china-s")])
    latin_box = _norm_box(pdf, SYNTH_LATIN)
    cjk_box = _norm_box(pdf, SYNTH_CJK)
    assert cjk_box[1] > latin_box[3]  # dwie różne linie, CJK naprawdę na stronie
    # CJK: 32 znaki bez spacji — fragment „długi” niezależnie od pisma
    reply = _det(latin_box, SYNTH_LATIN) + _det(cjk_box, SYNTH_CJK * 2)

    result, markdown, _ = _cli_convert(tmp_path, monkeypatch, pdf, reply)

    entry = _entry(result)
    assert _unconfirmed(entry["warnings"]) == []
    assert SYNTH_LATIN in markdown and SYNTH_CJK * 2 in markdown


def test_real_render_cli_json_cjk_on_blank_margin_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kryterium nie zależy od pisma: długi fragment CJK na pustym marginesie też ostrzega."""
    pdf = tmp_path / "cjk.pdf"
    _make_pdf(pdf, [(SYNTH_CJK * 2, 72, "china-s")])
    reply = _det(_norm_box(pdf, SYNTH_CJK), SYNTH_CJK * 2) + _det(
        [80, 880, 920, 960], SYNTH_CJK * 2
    )

    result, markdown, _ = _cli_convert(tmp_path, monkeypatch, pdf, reply)

    (warning,) = _unconfirmed(_entry(result)["warnings"])
    assert "Strona 1" in warning and SYNTH_CJK[:2] not in warning
    assert markdown.count(SYNTH_CJK * 2) == 2


def test_real_render_cli_json_misregistered_box_keeps_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ramka przesunięta względem wydrukowanej linii (częściowo albo całkiem obok tekstu) może
    ostrzec, ale tekst ZAWSZE zostaje, bez ponowienia i bez zmiany statusu."""
    pdf = tmp_path / "przesuniecie.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")])
    x0, y0, x1, y1 = _norm_box(pdf, SYNTH_LATIN)
    height = y1 - y0
    partly = [x0 + 40, y0 + height * 2 // 3, min(1000, x1 + 40), y1 + height * 2 // 3]
    beside = [x0, y1 + height, x1, y1 + 2 * height]
    reply = _det(partly, SYNTH_LATIN) + _det(beside, SYNTH_LATIN)

    result, markdown, server = _cli_convert(tmp_path, monkeypatch, pdf, reply)

    entry = _entry(result)
    assert len(_unconfirmed(entry["warnings"])) <= 1
    assert len(server.requests) == 1
    assert markdown.count(SYNTH_LATIN) == 2


def test_real_render_cli_json_thin_blank_band_between_printed_lines_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cienka (kilka px), szeroka ramka w pustym pasie między dwiema wydrukowanymi liniami:
    oceniany jest DOKŁADNY obszar, więc sąsiedni druk go nie „potwierdza”; rzadki szum przy
    krawędzi nie znosi ostrzeżenia. Treść zostaje."""
    pdf = tmp_path / "pasek.pdf"
    lines = [(SYNTH_LATIN, 72, "helv"), (SYNTH_LATIN.upper(), 100, "helv")]
    _make_pdf(pdf, lines)
    top = _norm_box(pdf, SYNTH_LATIN)
    bottom = _norm_box(pdf, SYNTH_LATIN.upper())
    assert bottom[1] - top[3] >= 6  # pusty pas między liniami
    mid = (top[3] + bottom[1]) / 2
    y0 = mid - 1.0  # ok. 5 px przy 400 DPI
    speck = (top[0] / 1000 * PAGE_W + 1, (mid / 1000) * PAGE_H - 0.3)
    _make_pdf(pdf, lines, specks=(speck,))
    band = f"<|det|>text [{top[0]}, {y0:.1f}, {top[2]}, {y0 + 2.0:.1f}]<|/det|>{SYNTH_MARGIN}\n"

    result, markdown, server = _cli_convert(
        tmp_path, monkeypatch, pdf, _det(top, SYNTH_LATIN) + band
    )

    (warning,) = _unconfirmed(_entry(result)["warnings"])
    assert "Strona 1" in warning
    assert len(server.requests) == 1
    assert SYNTH_MARGIN in markdown and SYNTH_LATIN in markdown


@pytest.mark.parametrize(
    ("case", "reply", "preset", "extra_cfg"),
    [
        # nieznana konwencja (paddleocr-vl) — ramka ignorowana, znacznik usunięty
        ("nieznana skala", _det([80, 880, 920, 960], SYNTH_MARGIN), "paddleocr-vl", ""),
        # małe liczby przy nieznanej skali NIE są zgadywane jako ułamki (cała strona)
        ("małe liczby", _det([0, 0, 1, 1], SYNTH_MARGIN), "paddleocr-vl", ""),
        # jawne wyłączenie przy ustawieniach ze znaną konwencją
        (
            "wyłączone",
            _det([80, 880, 920, 960], SYNTH_MARGIN),
            "deepseek-ocr",
            'vlm_endpoint_det_boxes = "off"\n',
        ),
        # brak ramki
        ("bez ramki", SYNTH_MARGIN, "deepseek-ocr", ""),
        # zniekształcone znaczniki
        ("poza skalą", _det([80, 880, 920, 1960], SYNTH_MARGIN), "deepseek-ocr", ""),
        ("odwrócona", _det([920, 960, 80, 880], SYNTH_MARGIN), "deepseek-ocr", ""),
        ("3 liczby", f"<|det|>text [80, 880, 920]<|/det|>{SYNTH_MARGIN}", "deepseek-ocr", ""),
        ("inna etykieta", _det([80, 880, 920, 960], SYNTH_MARGIN, "image"), "deepseek-ocr", ""),
        (
            "kilka ramek",
            f"<|ref|>text<|/ref|><|det|>[[80, 880, 920, 960], [80, 10, 920, 60]]<|/det|>"
            f"{SYNTH_MARGIN}",
            "deepseek-ocr",
            "",
        ),
        ("niedomknięty", f"<|det|>text [80, 880, 920, 960]{SYNTH_MARGIN}", "deepseek-ocr", ""),
        # ramka zbyt mała na długi fragment przy znanej skali — sygnał niejasny
        ("ramka-punkt", _det([500, 900, 501, 901], SYNTH_MARGIN), "deepseek-ocr", ""),
        # obszar niższy niż 3 px albo cienki i wąski — nie oceniamy
        (
            "za niska",
            f"<|det|>text [80, 900, 920, 900.5]<|/det|>{SYNTH_MARGIN}",
            "deepseek-ocr",
            "",
        ),
        ("cienka i wąska", _det([500, 900, 520, 902], SYNTH_MARGIN), "deepseek-ocr", ""),
        # krótki fragment — nie „długi”
        ("krótki", _det([80, 880, 920, 960], "Przypis 1."), "deepseek-ocr", ""),
        # własny model przy ustawieniach deepseek-ocr NIE dziedziczy skali ramek
        (
            "własny model",
            _det([80, 880, 920, 960], SYNTH_MARGIN),
            "deepseek-ocr",
            'vlm_endpoint_model = "inny/model-ocr"\n',
        ),
    ],
)
def test_real_render_cli_json_ambiguous_signal_no_warning_no_loss(
    case: str,
    reply: str,
    preset: str,
    extra_cfg: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf = tmp_path / "pusta.pdf"
    _make_pdf(pdf, [])  # pusta, jasna strona — gdyby ramka była oceniana, byłoby ostrzeżenie

    result, markdown, server = _cli_convert(
        tmp_path, monkeypatch, pdf, reply, preset=preset, extra_cfg=extra_cfg
    )

    entry = _entry(result)
    assert _unconfirmed(entry["warnings"]) == [], case
    assert len(server.requests) == 1
    body = "Przypis 1." if case == "krótki" else SYNTH_MARGIN
    assert body in markdown, case


def test_real_render_cli_json_degraded_gray_page_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Szary (zdegradowany) skan: obszar nie jest jasnym tłem — bez oceny, bez ostrzeżenia."""
    pdf = tmp_path / "szary.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")], gray=0.55)

    result, markdown, _ = _cli_convert(
        tmp_path, monkeypatch, pdf, _det([80, 880, 920, 960], SYNTH_MARGIN)
    )

    assert _unconfirmed(_entry(result)["warnings"]) == []
    assert SYNTH_MARGIN in markdown


def test_real_render_cli_json_opt_in_norm1000_for_other_preset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jawne włączenie skali 0-1000 dla ustawień bez znanej konwencji."""
    pdf = tmp_path / "optin.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")])
    reply = f"<|ref|>text<|/ref|><|det|>[[80, 880, 920, 960]]<|/det|>{SYNTH_MARGIN}"

    result, markdown, _ = _cli_convert(
        tmp_path,
        monkeypatch,
        pdf,
        reply,
        preset="paddleocr-vl",
        extra_cfg='vlm_endpoint_det_boxes = "norm1000"\n',
    )

    (warning,) = _unconfirmed(_entry(result)["warnings"])
    assert "Strona 1" in warning
    assert SYNTH_MARGIN in markdown and "<|ref|>" not in markdown


def test_real_render_cli_json_repetition_warning_has_no_text_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pętla: ponowienie i odrzucenie jak dotąd, ale ostrzeżenie bez podglądu treści."""
    import pdf2md.engines  # noqa: F401
    from pdf2md.cli.main import cli
    from pdf2md.core.registry import engine_registry

    pdf = tmp_path / "petla.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")])
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "config.toml").write_text(
        f'[vlm_endpoint]\nvlm_endpoint_url = "{URL}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(config, "_CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", cfg_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(engine_registry, "_engines", [VLMEndpointEngine()])
    server = FakeServer([_completion(SYNTH_LOOP), _completion(SYNTH_LOOP)])
    monkeypatch.setattr(vlm_endpoint_engine.urllib.request, "urlopen", server)

    result = CliRunner().invoke(
        cli,
        ["convert", str(pdf), "--engine", "vlm-endpoint", "-o", str(tmp_path / "p.md"), "--json"],
    )

    payload = json.loads(result.stdout)
    (entry,) = payload["data"]["files"]
    assert entry["status"] == "error"  # jedyna strona odrzucona → pusty wynik, jak dotąd
    assert server.temperatures == [0.0, RETRY_TEMPERATURE]
    repetition = [w for w in entry["warnings"] if "repetition" in w]
    assert repetition and all(w.startswith("Strona 1:") for w in repetition)
    for w in entry["warnings"]:
        assert LOOP_MARK not in w and "Synteza" not in w


# ── kontrola obrazu na obrazach generowanych Pillow (bez PyMuPDF) ───────────


@pytest.mark.parametrize(
    ("preset", "model", "det_boxes", "expected"),
    [
        ("deepseek-ocr", "", "", "norm1000"),
        ("deepseek-ocr", PRESETS["deepseek-ocr"].model, "", "norm1000"),
        ("deepseek-ocr", "inny/model-ocr", "", "off"),
        ("deepseek-ocr", "inny/model-ocr", "norm1000", "norm1000"),
        ("paddleocr-vl", "", "", "off"),
        ("paddleocr-vl", "", "norm1000", "norm1000"),
    ],
)
def test_det_boxes_custom_model_does_not_inherit_preset_scale(
    monkeypatch: pytest.MonkeyPatch, preset: str, model: str, det_boxes: str, expected: str
) -> None:
    engine = _engine(
        monkeypatch,
        FakeServer([]),
        vlm_endpoint_preset=preset,
        vlm_endpoint_model=model,
        vlm_endpoint_det_boxes=det_boxes,
    )
    assert engine.endpoint_config().det_boxes == expected


def _page_image(path: Path, size: tuple[int, int] = (2000, 2667)) -> Any:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    # dwie „linie druku” (gęste pionowe kreski) z pustym pasem 40 px między nimi
    for top in (400, 470):
        for x in range(200, 1800, 9):
            draw.rectangle((x, top, x + 3, top + 30), fill="black")
    draw.rectangle((210, 449, 213, 451), fill="black")  # szum przy krawędzi pasa
    img.save(path)
    return img


def _frag(px: tuple[int, int, int, int], size: tuple[int, int] = (2000, 2667)) -> Any:
    from pdf2md.engines.page_image_check import BoxedFragment

    w, h = size
    return BoxedFragment(px[0] / w, px[1] / h, px[2] / w, px[3] / h, chars=60)


def test_image_check_thin_band_exact_region(tmp_path: Path) -> None:
    from pdf2md.engines.page_image_check import count_unsupported

    png = tmp_path / "p.png"
    _page_image(png)
    # 4 px pasa między liniami (z jedną kropką szumu) → ostrzeżenie mimo druku tuż obok
    assert count_unsupported(png, [_frag((200, 447, 1800, 451))]) == 1
    # ramka na druku → potwierdzona; częściowo na druku → potwierdzona
    assert count_unsupported(png, [_frag((200, 400, 1800, 430))]) == 0
    assert count_unsupported(png, [_frag((200, 425, 1800, 445))]) == 0
    # za niska (2 px) i za wąska → nie oceniamy
    assert count_unsupported(png, [_frag((200, 447, 1800, 449))]) == 0
    assert count_unsupported(png, [_frag((900, 447, 950, 451))]) == 0
    # krótki fragment → nie oceniamy
    short = _frag((200, 447, 1800, 451))
    assert count_unsupported(png, [type(short)(short.x0, short.y0, short.x1, short.y1, 5)]) == 0


def test_image_check_low_contrast_and_unreadable_skip(tmp_path: Path) -> None:
    from PIL import Image

    from pdf2md.engines.page_image_check import count_unsupported

    gray = tmp_path / "g.png"
    Image.new("L", (2000, 2667), 150).save(gray)
    assert count_unsupported(gray, [_frag((200, 2400, 1800, 2600))]) == 0
    # Blady druk na jasnym papierze nie jest dowodem pustej ramki.
    from PIL import ImageDraw

    faint = Image.new("L", (2000, 2667), 252)
    ImageDraw.Draw(faint).text((220, 2440), SYNTH_LATIN, fill=215, font_size=42)
    faint.save(gray)
    assert count_unsupported(gray, [_frag((200, 2400, 1800, 2500))]) == 0
    broken = tmp_path / "b.png"
    broken.write_bytes(b"nie obraz")
    assert count_unsupported(broken, [_frag((200, 2400, 1800, 2600))]) == 0


def test_image_check_work_is_bounded_per_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image

    from pdf2md.engines import page_image_check

    png = tmp_path / "w.png"
    Image.new("L", (2000, 2667), 255).save(png)
    crops: list[int] = []
    real = page_image_check._is_unsupported

    def counting(gray: Any, box: tuple[int, int, int, int]) -> bool:
        crops.append((box[2] - box[0]) * (box[3] - box[1]))
        return real(gray, box)

    monkeypatch.setattr(page_image_check, "_is_unsupported", counting)
    band = _frag((0, 0, 2000, 500))  # 1 mln px na fragment
    count = page_image_check.count_unsupported(png, [band] * page_image_check.MAX_FRAGMENTS)
    assert count == len(crops) < page_image_check.MAX_FRAGMENTS
    assert sum(crops) <= page_image_check.MAX_PAGE_PIXELS
    # obszar większy niż limit na obszar → pominięty bez pracy
    crops.clear()
    assert page_image_check.count_unsupported(png, [_frag((0, 0, 2000, 2667))]) == 0
    assert crops == []


# ── CLI end-to-end (atrapa HTTP + atrapa renderu) ───────────────────────────


def test_cli_convert_vlm_endpoint_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]]
) -> None:
    import pdf2md.engines  # noqa: F401
    from pdf2md.cli.main import cli
    from pdf2md.core.registry import engine_registry

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "config.toml").write_text(
        f'[vlm_endpoint]\nvlm_endpoint_url = "{URL}"\nvlm_endpoint_preset = "deepseek-ocr"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "_CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", cfg_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(engine_registry, "_engines", [VLMEndpointEngine()])
    pages(2)
    server = FakeServer(
        [_completion(SYNTH_PAGE_1), _completion(SYNTH_LOOP), _completion(SYNTH_LOOP)]
    )
    monkeypatch.setattr(vlm_endpoint_engine.urllib.request, "urlopen", server)

    pdf = tmp_path / "skan.pdf"
    pdf.write_bytes(Path("tests/fixtures/test_text_1page.pdf").read_bytes())
    out = tmp_path / "skan.md"

    result = CliRunner().invoke(
        cli, ["convert", str(pdf), "--engine", "vlm-endpoint", "-o", str(out), "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    (entry,) = payload["data"]["files"]
    assert entry["status"] == "ok"
    assert any("Strona 2:" in w for w in entry["warnings"])
    written = out.read_text(encoding="utf-8")
    assert SYNTH_PAGE_1 in written
    assert LOOP_MARK not in written
    assert server.requests[0]["body"]["messages"][0]["content"][1]["text"] == "Free OCR."


# ── regresje audytu E08 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("existing", [True, False], ids=["istniejacy-plik", "nowy-plik"])
def test_real_render_cli_json_two_blank_ocr_pages_is_empty_output(
    existing: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dwie strony z samymi białymi znakami: separatory stron nie mogą udawać treści —
    bez --allow-empty kod 1 i empty_output; istniejący plik nietknięty, nowy nie powstaje."""
    pdf = tmp_path / "puste.pdf"
    _make_pdf(pdf, [], more_pages=([],))
    out = tmp_path / "wynik.md"
    previous = b"poprzedni wynik \xff\xfe bez zmian\n"
    if existing:
        out.write_bytes(previous)

    result, _, server = _cli_convert(
        tmp_path, monkeypatch, pdf, ["  \n\t ", "\n\n"], out=out, expect_exit=1
    )

    assert len(server.requests) == 2  # obie strony naprawdę przeszły przez OCR
    payload = json.loads(result.stdout)
    (entry,) = payload["data"]["files"]
    assert entry["status"] == "error"
    assert entry["error"]["code"] == "empty_output"
    assert entry["chars"] == 0
    if existing:
        assert out.read_bytes() == previous
    else:
        assert not out.exists()


def test_blank_pages_add_no_separator(
    monkeypatch: pytest.MonkeyPatch, pages: Callable[[int], list[Path]], tmp_path: Path
) -> None:
    pages(3)
    server = FakeServer([_completion(" \n"), _completion(SYNTH_PAGE_2), _completion("\t")])
    result = _engine(monkeypatch, server).convert(str(tmp_path / "doc.pdf"))
    # pusta strona nie dokłada separatora; jedyna treść bez „---”
    assert result.markdown == SYNTH_PAGE_2
    assert result.pages == 3

    pages(2)
    server = FakeServer([_completion(" \n"), _completion("\n\n")])
    result = _engine(monkeypatch, server).convert(str(tmp_path / "doc.pdf"))
    assert result.markdown == ""
    assert result.pages == 2


def test_real_render_cli_scan_json_vlm_endpoint_reports_source_pages_and_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pdf2md scan --json` z profilem `ocr.engine: vlm-endpoint` i wyłączoną korektą:
    strona 1 — długi fragment z ramką na pustym marginesie (ostrzeżenie, treść zostaje),
    strona 2 — pętla dwa razy (pominięta). Liczba stron = strony źródła, nie pliki md."""
    from pdf2md.cli.main import cli
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

    pdf = tmp_path / "skan.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")], more_pages=([(SYNTH_LATIN.upper(), 72, "helv")],))
    page_1 = _det(_norm_box(pdf, SYNTH_LATIN), SYNTH_LATIN) + _det(
        [80, 880, 920, 960], SYNTH_MARGIN
    )
    profile = tmp_path / "vlm-endpoint.yaml"
    profile.write_text(
        "name: vlm-endpoint-test\ndpi: 100\nocr: {engine: vlm-endpoint}\n"
        "llm_cleanup: {enabled: false}\n"
        "output: {markdown: true, epub: false, quality_report: false}\n",
        encoding="utf-8",
    )
    server = _cli_env(
        tmp_path,
        monkeypatch,
        [page_1, SYNTH_LOOP, SYNTH_LOOP],
        engines=[VLMEndpointEngine(), ScanPipelineEngine()],
    )
    results: list[Any] = []
    real_convert = ScanPipelineEngine.convert

    def capture(self: Any, pdf_path: str, **kwargs: object) -> Any:
        results.append(real_convert(self, pdf_path, **kwargs))
        return results[-1]

    monkeypatch.setattr(ScanPipelineEngine, "convert", capture)
    out_dir = tmp_path / "wynik"

    result = CliRunner().invoke(
        cli, ["scan", str(pdf), "--profile", str(profile), "-o", str(out_dir), "--json"]
    )

    assert result.exit_code == 0, result.output
    # 3 wywołania HTTP: strona 1 raz, strona 2 — próba + jedno ponowienie
    assert len(server.requests) == 3
    assert server.temperatures == [0.0, 0.0, RETRY_TEMPERATURE]
    first, second, third = _png_payloads(server)
    _assert_real_generated_png(first, pdf)
    assert second == third != first
    entry = json.loads(result.stdout)["data"]["file"]
    assert entry["status"] == "ok"
    assert entry["pages"] == 2  # strony źródła, nie liczba udanych plików md
    warnings = entry["warnings"]
    numbered = [w for w in warnings if w.startswith("Strona ")]
    assert len(numbered) == 2, warnings
    assert numbered[0].startswith("Strona 1:") and UNCONFIRMED in numbered[0]
    assert numbered[1].startswith("Strona 2:") and "repetition" in numbered[1]
    assert len(warnings) == len(set(warnings))  # bez podwójnego raportowania
    assert sum("strony: 2" in w for w in warnings) == 1
    for w in warnings:
        assert LOOP_MARK not in w and "Synteza" not in w and "pokrycia" not in w
    book = (out_dir / "book.md").read_text(encoding="utf-8")
    assert SYNTH_LATIN in book and SYNTH_MARGIN in book  # pełna strona 1
    assert LOOP_MARK not in book and SYNTH_LATIN.upper() not in book  # strona 2 pominięta
    assert entry["chars"] == len(book)
    # metadane OCR przeniesione z silnika strony
    (scan_result,) = results
    assert scan_result.pages == 2
    assert scan_result.metadata["failed_pages"] == [2]
    ocr = scan_result.metadata["ocr"]
    assert ocr["engine"] == VLMEndpointEngine.name
    assert ocr["pages"] == 2
    assert ocr["model"] == PRESETS["deepseek-ocr"].model
    assert ocr["preset"] == "deepseek-ocr"


@pytest.mark.parametrize(
    ("existing", "allow_empty"),
    [(True, False), (True, True), (False, False), (False, True)],
    ids=["istniejacy", "istniejacy-allow-empty", "nowy", "nowy-allow-empty"],
)
def test_real_render_cli_scan_json_fatal_http_error_after_page_1_fails_without_export(
    existing: bool, allow_empty: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP 500 po przyjętej stronie 1 to błąd krytyczny silnika: `scan --json` kończy się
    kodem 1 z błędem w JSON, częściowe md_pages nie trafiają do book.md (istniejący plik
    bajtowo bez zmian, nowy nie powstaje — także z `--allow-empty`), work/ sprzątnięty."""
    from pdf2md.cli.main import cli
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

    pdf = tmp_path / "skan.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")], more_pages=([(SYNTH_LATIN.upper(), 72, "helv")],))
    page_1 = _det(_norm_box(pdf, SYNTH_LATIN), SYNTH_LATIN)
    profile = tmp_path / "vlm-endpoint.yaml"
    profile.write_text(
        "name: vlm-endpoint-test\ndpi: 100\nocr: {engine: vlm-endpoint}\n"
        "llm_cleanup: {enabled: false}\n"
        "output: {markdown: true, epub: false, quality_report: false}\n",
        encoding="utf-8",
    )
    err = urllib.error.HTTPError(
        f"{URL}/chat/completions",
        500,
        "boom",
        {},
        BytesIO(b"model crashed"),  # type: ignore[arg-type]
    )
    server = _cli_env(
        tmp_path, monkeypatch, [page_1, err], engines=[VLMEndpointEngine(), ScanPipelineEngine()]
    )
    out_dir = tmp_path / "wynik"
    book = out_dir / "book.md"
    previous = "# Poprzedni przebieg\n\nTreść sprzed awarii.\n".encode()
    if existing:
        out_dir.mkdir()
        book.write_bytes(previous)

    args = ["scan", str(pdf), "--profile", str(profile), "-o", str(out_dir), "--json"]
    result = CliRunner().invoke(cli, [*args, "--allow-empty"] if allow_empty else args)

    assert result.exit_code == 1, result.output
    assert len(server.requests) == 2  # strona 1 przyjęta, strona 2 → HTTP 500
    _assert_real_generated_png(_png_payloads(server)[0], pdf)
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert payload["error"]
    entry = payload["data"]["file"]
    assert entry["status"] == "error"
    assert "HTTP 500" in entry["error"]["message"]
    if existing:
        assert book.read_bytes() == previous
    else:
        assert not book.exists()
    assert not (out_dir / "book.epub").exists()
    assert not (out_dir / "report.html").exists()
    assert not list(out_dir.glob("pdf2md_scanpipe_*"))  # work/ sprzątnięty


def test_scan_pipeline_other_ocr_engine_without_ocr_metadata_compatible(
    tmp_path: Path,
) -> None:
    """Silnik OCR bez ostrzeżeń/`failed_pages` (np. Marker): zachowanie jak dotąd."""
    from pdf2md.engines.base import ConversionResult
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

    class _PlainOCR:
        name = "Plain OCR"

        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            md_dir = Path(str(kwargs["output_dir"])) / "md_pages"
            md_dir.mkdir(parents=True)
            (md_dir / "page_0001.md").write_text(SYNTH_PAGE_1, encoding="utf-8")
            return ConversionResult(markdown=SYNTH_PAGE_1, engine_used=self.name, pages=1)

    result = ScanPipelineEngine().convert(
        str(tmp_path / "x.pdf"),
        ocr_engine=_PlainOCR(),
        output_dir=str(tmp_path / "out"),
        profile={"output": {"markdown": True, "epub": False}},
    )

    assert result.pages == 1
    assert result.warnings == []
    assert result.metadata["failed_pages"] == []
    assert result.metadata["ocr"]["engine"] == "Plain OCR"
    assert "Syntetyczna strona pierwsza." in result.markdown


@pytest.mark.parametrize("ink", [230, 240])
@pytest.mark.parametrize("shifted", [False, True], ids=["dokladna", "przesunieta"])
@pytest.mark.parametrize(
    ("text", "font", "needle"),
    [(SYNTH_LATIN, "helv", SYNTH_LATIN), (SYNTH_CJK * 2, "china-s", SYNTH_CJK)],
    ids=["latin", "cjk"],
)
def test_real_render_cli_json_light_gray_print_alone_no_warnings(
    text: str,
    font: str,
    needle: str,
    shifted: bool,
    ink: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sam druk w szarości 230 i 240/255 na białym papierze, ramka z faktycznego położenia
    tekstu w PDF (także lekko przesunięta): żadnych ostrzeżeń, treść zachowana."""
    from PIL import Image

    pdf = tmp_path / "jasny.pdf"
    _make_pdf(pdf, [(text, 72, font)], ink=ink / 255)
    printed = _norm_box(pdf, needle)
    x0, y0, x1, y1 = printed
    if shifted:
        dx, dy = (x1 - x0) // 50, (y1 - y0) // 3
        printed = [x0 + dx, y0 + dy, min(1000, x1 + dx), y1 + dy]

    result, markdown, server = _cli_convert(tmp_path, monkeypatch, pdf, _det(printed, text))

    # render naprawdę zawiera jasnoszary druk 230/255 w ramce (nie czerń, nie pusto)
    img = Image.open(BytesIO(_png_payloads(server)[0])).convert("L")
    w, h = img.size
    crop = img.crop((x0 * w // 1000, y0 * h // 1000, x1 * w // 1000, y1 * h // 1000))
    levels = [level for level, n in enumerate(crop.histogram()) if n]
    assert ink - 4 <= levels[0] <= ink + 4 and levels[-1] == 255
    entry = _entry(result)
    assert entry["warnings"] == []
    assert text in markdown and entry["chars"] == len(markdown)


def test_real_render_cli_json_light_gray_print_almost_empty_margin_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kontrola: ta sama strona z drukiem 230/255, a druga ramka na marginesie z jedną kropką
    szumu — dokładnie jedno ostrzeżenie (margines), obie treści zachowane."""
    pdf = tmp_path / "jasny-margines.pdf"
    speck = (0.5 * PAGE_W, 0.92 * PAGE_H)
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")], ink=230 / 255, specks=(speck,))
    reply = _det(_norm_box(pdf, SYNTH_LATIN), SYNTH_LATIN) + _det([80, 880, 920, 960], SYNTH_MARGIN)

    result, markdown, _ = _cli_convert(tmp_path, monkeypatch, pdf, reply)

    (warning,) = _unconfirmed(_entry(result)["warnings"])
    assert "Strona 1" in warning and "(1 fragment " in warning  # tylko margines
    assert SYNTH_LATIN in markdown and SYNTH_MARGIN in markdown


def test_image_check_relative_to_local_background(tmp_path: Path) -> None:
    from PIL import Image, ImageDraw

    from pdf2md.engines.page_image_check import count_unsupported

    png = tmp_path / "jasny.png"
    img = Image.new("L", (2000, 2667), 255)
    ImageDraw.Draw(img).text((220, 440), SYNTH_LATIN, fill=230, font_size=42)
    img.save(png)
    assert count_unsupported(png, [_frag((200, 420, 1800, 500))]) == 0  # jasnoszary druk
    assert count_unsupported(png, [_frag((200, 2400, 1800, 2500))]) == 1  # pusty margines
    # papier lekko przyciemniony (250) i druk 226 — nadal potwierdzony
    tinted = Image.new("L", (2000, 2667), 250)
    ImageDraw.Draw(tinted).text((220, 440), SYNTH_LATIN, fill=226, font_size=42)
    tinted.save(png)
    assert count_unsupported(png, [_frag((200, 420, 1800, 500))]) == 0
    assert count_unsupported(png, [_frag((200, 2400, 1800, 2500))]) == 1


def _varying_paper(
    path: Path, profile: str, top: int = 255, specks: tuple[int, ...] = (), print_row: bool = False
) -> None:
    """Papier o jasności zmiennej w poziomie (`steps`: pasy 400 px co 12 poziomów, `gradient`:
    płynnie o 36 poziomów), opcjonalne kropki 3x3 px w cienkim pasie y=2400-2406 i linia
    „druku” (kreski 25 poziomów ciemniejsze od lokalnego papieru) w y=400-440."""
    from PIL import Image, ImageDraw

    img = Image.new("L", (2000, 2667))
    draw = ImageDraw.Draw(img)
    for x in range(2000):
        level = top - (12 * (x // 400) if profile == "steps" else 36 * x // 2000)
        draw.line((x, 0, x, 2666), fill=level)
        if print_row and x % 9 < 3:
            draw.line((x, 400, x, 440), fill=level - 25)
    for x in specks:
        draw.rectangle((x, 2401, x + 2, 2403), fill=0)
    img.save(path)


@pytest.mark.parametrize("profile", ["steps", "gradient"])
def test_image_check_per_cell_background_on_varying_paper(profile: str, tmp_path: Path) -> None:
    """Prawie pusty cienki pas na papierze o zmiennej jasności: tło liczone w każdej komórce
    osobno, więc różnice papieru między komórkami nie blokują oceny (dawny próg 97% papieru
    całego obszaru pomijał taką ramkę)."""
    from pdf2md.engines.page_image_check import count_unsupported

    png = tmp_path / "papier.png"
    thin, shifted = _frag((200, 2400, 1800, 2406)), _frag((237, 2400, 1837, 2406))
    _varying_paper(png, profile, specks=(1000,))
    assert count_unsupported(png, [thin]) == 1  # jedna komórka z szumem - nadal pusto
    assert count_unsupported(png, [shifted]) == 1  # granice pasów w środku komórek
    # druk w każdej komórce (25 poziomów ciemniejszy od lokalnego papieru) → potwierdzony
    _varying_paper(png, profile, print_row=True)
    assert count_unsupported(png, [_frag((200, 400, 1800, 440))]) == 0
    assert count_unsupported(png, [_frag((237, 395, 1837, 435))]) == 0
    # dwie zajęte komórki to już nie szum
    _varying_paper(png, profile, specks=(500, 1500))
    assert count_unsupported(png, [thin]) == 0
    # szary papier (tło komórki < BACKGROUND_MIN choćby w części obszaru) → nie oceniamy
    _varying_paper(png, profile, top=190)
    assert count_unsupported(png, [thin]) == 0
    _varying_paper(png, profile, top=225)  # jasny początek, szary koniec - niejasne
    assert count_unsupported(png, [thin]) == 0


# ── katalogi tymczasowe silnika ─────────────────────────────────────────────


def _vlm_temp_dirs(root: Path) -> list[Path]:
    return sorted(root.glob("pdf2md_vlm_*"))


@pytest.fixture
def system_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izolowany katalog tymczasowy systemu (tempfile.gettempdir())."""
    import tempfile

    root = tmp_path / "system-tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _http_500() -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        f"{URL}/chat/completions",
        500,
        "boom",
        {},  # type: ignore[arg-type]
        BytesIO(b"model crashed"),
    )


def test_real_render_cli_json_success_removes_engine_temp_dir(
    system_tmp: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "ok.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")], more_pages=([(SYNTH_LATIN, 72, "helv")],))
    seen: list[list[str]] = []
    real = VLMEndpointEngine.ocr_page_guarded

    def spy(self: Any, image_path: str, page_no: int, *args: Any) -> Any:
        seen.append([p.name for d in _vlm_temp_dirs(system_tmp) for p in d.rglob("*.md")])
        return real(self, image_path, page_no, *args)

    monkeypatch.setattr(VLMEndpointEngine, "ocr_page_guarded", spy)

    result, markdown, _ = _cli_convert(tmp_path, monkeypatch, pdf, [SYNTH_PAGE_1, SYNTH_PAGE_3])

    assert _entry(result)["status"] == "ok"
    assert SYNTH_PAGE_1 in markdown and SYNTH_PAGE_3 in markdown
    assert seen == [[], ["page_0001.md"]]  # katalog silnika istniał, z plikiem strony 1
    assert _vlm_temp_dirs(system_tmp) == []


def test_real_render_cli_json_http_error_after_page_removes_engine_temp_dir(
    system_tmp: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "blad.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")], more_pages=([(SYNTH_LATIN, 72, "helv")],))
    seen: list[list[str]] = []
    real = VLMEndpointEngine.ocr_page_guarded

    def spy(self: Any, image_path: str, page_no: int, *args: Any) -> Any:
        seen.append([p.name for d in _vlm_temp_dirs(system_tmp) for p in d.rglob("*.md")])
        return real(self, image_path, page_no, *args)

    monkeypatch.setattr(VLMEndpointEngine, "ocr_page_guarded", spy)

    result, _, _ = _cli_convert(
        tmp_path, monkeypatch, pdf, [SYNTH_PAGE_1, _http_500()], expect_exit=1
    )

    assert seen[1] == ["page_0001.md"]  # strona 1 zapisana przed błędem strony 2
    assert json.loads(result.stdout)["data"]["files"][0]["status"] == "error"
    assert _vlm_temp_dirs(system_tmp) == []


@pytest.mark.parametrize("outcome", ["ok", "cancel", "error"])
def test_engine_temp_dir_cleanup_never_touches_caller_output_dir(
    outcome: str,
    system_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
    pages: Callable[[int], list[Path]],
    tmp_path: Path,
) -> None:
    calls = {"n": 0}

    def should_cancel() -> bool:
        calls["n"] += 1
        return outcome == "cancel" and calls["n"] > 1

    def run(**kwargs: Any) -> Any:
        pages(2)
        replies: list[Any] = [_completion(SYNTH_PAGE_1)]
        if outcome == "ok":
            replies.append(_completion(SYNTH_PAGE_2))
        elif outcome == "error":
            replies.append(_http_500())
        engine = _engine(monkeypatch, FakeServer(replies))
        calls["n"] = 0
        if outcome == "cancel":
            with pytest.raises(ConversionCancelled, match="stronie 2"):
                engine.convert(str(tmp_path / "doc.pdf"), should_cancel=should_cancel, **kwargs)
            return None
        return engine.convert(str(tmp_path / "doc.pdf"), should_cancel=should_cancel, **kwargs)

    # katalog silnika (bez output_dir): usunięty po każdym zakończeniu, także po stronie 1
    result = run()
    assert _vlm_temp_dirs(system_tmp) == []
    if outcome == "ok":
        assert result.markdown == f"{SYNTH_PAGE_1}\n\n---\n\n{SYNTH_PAGE_2}"
        assert result.metadata["work_dir"] == ""
        assert result.metadata["failed_pages"] == []
    elif outcome == "error":
        assert result.markdown == "" and "HTTP 500" in result.warnings[0]

    # katalog wołającego: zostaje z plikami stron, także po anulowaniu i błędzie
    owned = tmp_path / "caller-owned"
    owned.mkdir()
    (owned / "keep.txt").write_text("caller", encoding="utf-8")
    result = run(output_dir=str(owned))
    assert (owned / "keep.txt").read_text(encoding="utf-8") == "caller"
    assert (owned / "md_pages" / "page_0001.md").read_text(encoding="utf-8") == SYNTH_PAGE_1
    assert _vlm_temp_dirs(system_tmp) == []
    if outcome == "ok":
        assert result.metadata["work_dir"] == str(owned)


@pytest.mark.parametrize("fail", [False, True])
def test_vlm_base_temp_dir_removed_caller_dir_kept(
    fail: bool, system_tmp: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Wspólna baza VLM (VLMEngine): ten sam kontrakt katalogu roboczego."""
    from pdf2md.engines import vlm_base

    class _Stub(vlm_base.VLMEngine):
        name = "Stub VLM"

        def is_available(self) -> bool:
            return True

        def load_model(self) -> None:
            return None

        def _ocr_page(self, image_path: str) -> str:
            if fail and image_path.endswith("0002.png"):
                raise RuntimeError("awaria strony 2")
            return SYNTH_PAGE_1

    def fake_batches(pdf_path: str, **kwargs: Any) -> Iterator[list[str]]:
        work = Path(kwargs["work_dir"])
        paths = [work / f"page_{i:04d}.png" for i in (1, 2)]
        for p in paths:
            p.write_bytes(b"\x89PNG-synthetic")
        yield [str(p) for p in paths]

    monkeypatch.setattr(vlm_base, "iter_page_batches", fake_batches)
    owned = tmp_path / "caller-owned"
    for kwargs in ({}, {"output_dir": str(owned)}):
        if fail:
            with pytest.raises(RuntimeError, match="strony 2"):
                _Stub().convert(str(tmp_path / "doc.pdf"), **kwargs)
        else:
            assert _Stub().convert(str(tmp_path / "doc.pdf"), **kwargs).pages == 2
        assert _vlm_temp_dirs(system_tmp) == []
    assert (owned / "md_pages" / "page_0001.md").read_text(encoding="utf-8") == SYNTH_PAGE_1


# ── regresje audytu E08 (2) ──────────────────────────────────────────────────


@pytest.mark.parametrize("existing", [True, False], ids=["istniejacy-plik", "nowy-plik"])
@pytest.mark.parametrize("allow_empty", [True, False], ids=["allow-empty", "bez-allow-empty"])
def test_real_render_cli_convert_json_fatal_http_error_after_page_1_keeps_output(
    existing: bool,
    allow_empty: bool,
    system_tmp: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`convert --json` (także z `--allow-empty`): HTTP 500 po przyjętej stronie 1 to błąd
    krytyczny silnika — kod 1, `engine_error` z HTTP 500 w JSON, poprzednie bajty bez zmian,
    nowy plik nie powstaje, żadnych plików ubocznych ani katalogów tymczasowych."""
    pdf = tmp_path / "blad.pdf"
    _make_pdf(pdf, [(SYNTH_LATIN, 72, "helv")], more_pages=([(SYNTH_LATIN, 72, "helv")],))
    out_dir = tmp_path / "wynik"
    out_dir.mkdir()
    out = out_dir / "blad.md"
    previous = b"poprzedni wynik \xff\x00 bez zmian"
    if existing:
        out.write_bytes(previous)

    result, _, server = _cli_convert(
        tmp_path,
        monkeypatch,
        pdf,
        [SYNTH_PAGE_1, _http_500()],
        out=out,
        expect_exit=1,
        extra_args=("--allow-empty",) if allow_empty else (),
    )

    assert len(server.requests) == 2  # strona 1 przyjęta, strona 2 → HTTP 500
    payload = json.loads(result.stdout)
    assert payload["ok"] is False and payload["exit_code"] == 1
    (entry,) = payload["data"]["files"]
    assert entry["status"] == "error"
    assert entry["error"]["code"] == "engine_error"
    assert "HTTP 500" in entry["error"]["message"]
    assert sorted(p.name for p in out_dir.iterdir()) == (["blad.md"] if existing else [])
    if existing:
        assert out.read_bytes() == previous
    assert _vlm_temp_dirs(system_tmp) == []


def test_real_render_cli_convert_json_two_blank_pages_allow_empty_writes_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kontrola: dwie naprawdę puste strony z `--allow-empty` to sukces z pustym plikiem."""
    pdf = tmp_path / "puste.pdf"
    _make_pdf(pdf, [], more_pages=([],))
    out = tmp_path / "puste.md"
    out.write_bytes(b"poprzedni wynik")

    result, _, server = _cli_convert(
        tmp_path, monkeypatch, pdf, ["  \n", "\n\n"], out=out, extra_args=("--allow-empty",)
    )

    assert len(server.requests) == 2
    entry = _entry(result)
    assert entry["chars"] == 0
    assert any(w.startswith("empty_output:") for w in entry["warnings"])
    assert out.read_bytes() == b""


def test_image_check_weak_contrast_noise_on_thin_margin_still_warns(tmp_path: Path) -> None:
    """Słaby kontrast sam nie jest dowodem: szum skanu (odchylenie standardowe 4 i rozsiane piksele
    12 poziomów ciemniejsze) na jasnym papierze w pustym pasie nadal daje ostrzeżenie."""
    import random

    from PIL import Image

    from pdf2md.engines.page_image_check import count_unsupported

    rng = random.Random(1234)
    png = tmp_path / "szum.png"
    for paper in (255, 246):
        img = Image.new("L", (2000, 2667), paper)
        px = img.load()
        assert px is not None
        for y in range(2390, 2420):
            for x in range(150, 1850):
                px[x, y] = max(0, min(255, paper + round(rng.gauss(0, 4))))
            for x in rng.sample(range(150, 1850), 40):
                px[x, y] = paper - 12
        img.save(png)
        assert count_unsupported(png, [_frag((200, 2400, 1800, 2406))]) == 1, paper
        assert count_unsupported(png, [_frag((200, 2395, 1800, 2415))]) == 1, paper
