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
    pymupdf = pytest.importorskip("pymupdf")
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
    pytest.importorskip("pymupdf")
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
    """ZNANE OGRANICZENIE (nie cel): strażnik nie widzi obrazu, więc płynny zmyślony tekst
    z `finish_reason=stop` i poniżej limitu tokenów przechodzi w jednej próbie, bez ostrzeżeń.
    Test dokumentuje obecne zachowanie — gdy powstanie wykrywanie zmyśleń, ma zostać odwrócony.
    """
    pymupdf = pytest.importorskip("pymupdf")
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
