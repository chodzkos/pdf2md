"""Dostawca `local` (serwer zgodny z OpenAI) na atrapie HTTP — bez prawdziwych modeli i sieci.

Atrapa to serwer ``http.server`` na 127.0.0.1 (port losowy) w wątku testu: przechodzi pełną
ścieżkę ``urllib`` (nagłówki, kody HTTP, limit czasu), ale nie wychodzi poza ten komputer.
Przypadki z adresem w sieci podmieniają otwieranie połączeń na wyjątek — dowód, że żadna
sonda nie jest wykonywana.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pypdf
import pytest
from click.testing import CliRunner, Result

from pdf2md.core import config
from pdf2md.core.config import Settings
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.llm import local_provider
from pdf2md.llm._metadata import normalize_provider_key, provider_key_of
from pdf2md.llm.local_provider import (
    LocalLLMError,
    LocalOpenAIProvider,
    is_loopback_url,
    normalize_base_url,
    public_url,
)

SECRET = "sk-local-TAJNY-0123456789"


# ── atrapa serwera ───────────────────────────────────────────────────────────


@dataclass
class Reply:
    status: int = 200
    body: Any = None  # dict/list → JSON; bytes → surowo
    delay_s: float = 0.0
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class StubServer:
    url: str
    routes: dict[tuple[str, str], Reply]
    requests: list[dict[str, Any]]


def _handler(routes: dict[tuple[str, str], Reply], log: list[dict[str, Any]]) -> type:
    class Handler(BaseHTTPRequestHandler):
        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            log.append(
                {
                    "method": method,
                    "path": self.path,
                    "headers": dict(self.headers),
                    "json": json.loads(raw) if raw else None,
                }
            )
            reply = routes.get((method, self.path), Reply(404, {"error": "brak trasy"}))
            if reply.delay_s:
                time.sleep(reply.delay_s)
            body = reply.body
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            try:
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):  # klient odpadł po limicie czasu
                pass

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


@pytest.fixture()
def stub() -> Iterator[StubServer]:
    routes: dict[tuple[str, str], Reply] = {}
    log: list[dict[str, Any]] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(routes, log))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield StubServer(f"http://127.0.0.1:{server.server_address[1]}/v1", routes, log)
    finally:
        server.shutdown()
        server.server_close()


def _use_settings(monkeypatch: pytest.MonkeyPatch, **values: Any) -> Settings:
    settings = Settings(**values)
    monkeypatch.setattr(config, "_settings_cache", settings)
    return settings


def _models(*ids: str) -> dict[str, Any]:
    return {"object": "list", "data": [{"id": ident, "object": "model"} for ident in ids]}


def _completion(content: Any, finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ]
    }


def _forbid_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Każda próba otwarcia połączenia przez dostawcę `local` = błąd testu."""
    attempts: list[str] = []

    def _boom() -> Any:
        attempts.append("open")
        raise AssertionError("dostawca local nie powinien otwierać połączenia")

    monkeypatch.setattr(local_provider, "_build_opener", _boom)
    return attempts


# ── klucz, adresy ────────────────────────────────────────────────────────────


def test_provider_key_is_local_not_openai() -> None:
    provider = LocalOpenAIProvider()
    # Nazwa wyświetlana zawiera „OpenAI” — klucz musi pochodzić z jawnego atrybutu.
    assert normalize_provider_key(provider.name) == "openai"
    assert provider_key_of(provider) == "local"
    assert provider.auto_select is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://localhost:8080", "http://localhost:8080/v1"),
        ("http://localhost:8080/", "http://localhost:8080/v1"),
        ("http://localhost:8080/v1/", "http://localhost:8080/v1"),
        ("  ", ""),
    ],
)
def test_normalize_base_url(raw: str, expected: str) -> None:
    assert normalize_base_url(raw) == expected


def test_public_url_strips_credentials_query_and_fragment() -> None:
    assert public_url("http://user:pw@host:8080/v1?k=1#x") == "http://host:8080/v1"
    assert public_url("nie-adres") == "(niepoprawny adres)"


@pytest.mark.parametrize(
    ("url", "loopback"),
    [
        ("http://localhost:8080/v1", True),
        ("http://127.0.0.1:8080/v1", True),
        ("http://127.1.2.3/v1", True),
        ("http://[::1]:8080/v1", True),
        ("http://api.localhost/v1", True),
        ("http://10.0.0.5:8080/v1", False),
        ("http://192.168.1.10/v1", False),
        ("https://llm.example.com/v1", False),
        ("http://localhost.example.com/v1", False),
        ("", False),
    ],
)
def test_is_loopback_url_without_dns(url: str, loopback: bool) -> None:
    assert is_loopback_url(url) is loopback


@pytest.mark.parametrize(
    "bad",
    [
        "ftp://host/v1",
        "localhost:8080",
        "http:///v1",
        "http://user:pw@host/v1",
        "http://h:99999/v1",
        f"http://host/v1?api_key={SECRET}",  # sekret w parametrze → `config show`, komunikaty
        "http://host/v1#frag",
    ],
)
def test_config_rejects_bad_local_llm_url(bad: str) -> None:
    with pytest.raises(ValueError, match="local_llm_url"):
        Settings(local_llm_url=bad)


def test_cli_bad_local_llm_url_in_config_file_does_not_echo_value(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zły adres w config.toml: czytelny błąd (kod 1) bez wartości — a nie ślad z `input_value`."""
    monkeypatch.setattr(config, "_settings_cache", None)
    config._CONFIG_DIR.mkdir(parents=True)
    config._CONFIG_FILE.write_text(
        f'[local_llm]\nlocal_llm_url = "http://user:{SECRET}@127.0.0.1:9/v1"\n', encoding="utf-8"
    )

    for args in (("list-llm",), ("list-llm", "--json")):
        result = _run(*args)

        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert SECRET not in result.stdout + result.stderr
        assert "local_llm_url nie może zawierać danych logowania" in result.stdout + result.stderr


def test_config_rejects_non_positive_timeout() -> None:
    with pytest.raises(ValueError, match="local_llm_timeout"):
        Settings(local_llm_timeout=0)


# ── wyłączony / nieskonfigurowany: zero połączeń ─────────────────────────────


def test_empty_url_disables_provider_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = _forbid_network(monkeypatch)
    _use_settings(monkeypatch, local_llm_url="", local_llm_model="m")
    provider = LocalOpenAIProvider()

    assert provider.is_available() is False
    assert "local_llm_url" in (provider.availability_error() or "")
    with pytest.raises(LocalLLMError, match="local_llm_url"):
        provider.correct("tekst", system_prompt="popraw")
    assert attempts == []


def test_missing_model_is_reported_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = _forbid_network(monkeypatch)
    _use_settings(monkeypatch, local_llm_url="http://localhost:9/v1", local_llm_model="")

    assert "local_llm_model" in (LocalOpenAIProvider().availability_error() or "")
    assert attempts == []


# ── sukces ───────────────────────────────────────────────────────────────────


def test_success_availability_and_correction(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(
        monkeypatch, local_llm_url=stub.url, local_llm_model="bielik", local_llm_api_key=SECRET
    )
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("bielik", "qwen3"))
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion("Poprawiony tekst."))
    provider = LocalOpenAIProvider()

    assert provider.is_available() is True
    assert provider.list_models() == ["bielik", "qwen3"]
    assert provider.correct("Popsuty tekst", system_prompt="Popraw OCR", temperature=0.0) == (
        "Poprawiony tekst."
    )

    chat = [r for r in stub.requests if r["method"] == "POST"][-1]
    assert chat["path"] == "/v1/chat/completions"
    assert chat["json"] == {
        "model": "bielik",
        "messages": [
            {"role": "system", "content": "Popraw OCR"},
            {"role": "user", "content": "Popsuty tekst"},
        ],
        "stream": False,
        "temperature": 0.0,
    }
    assert chat["headers"]["Authorization"] == f"Bearer {SECRET}"


def test_no_authorization_header_without_key_and_openai_key_not_reused(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(
        monkeypatch,
        local_llm_url=stub.url,
        local_llm_model="m",
        openai_api_key="sk-openai-NIE-WYSYLAJ",
    )
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion("ok"))

    LocalOpenAIProvider().correct("x", system_prompt="s")

    assert "Authorization" not in stub.requests[-1]["headers"]


def test_bound_model_overrides_config(stub: StubServer, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="")
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("inny"))
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion("ok"))
    singleton = LocalOpenAIProvider()

    bound = singleton.bind_model("z-flagi")

    assert singleton.is_available() is False  # bez modelu
    assert bound.is_available() is True  # model spoza /models nie blokuje (llama.cpp)
    bound.correct("x", system_prompt="s")
    assert stub.requests[-1]["json"]["model"] == "z-flagi"


def test_postprocess_uses_chat_and_returns_result(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("POST", "/v1/chat/completions")] = Reply(
        body=_completion([{"type": "text", "text": "# Tytuł"}, {"type": "text", "text": "\nTreść"}])
    )

    result = LocalOpenAIProvider().postprocess("# tytul\ntresc")

    assert result.text == "# Tytuł\nTreść"
    assert result.provider_used == LocalOpenAIProvider.name


# ── błędy HTTP ───────────────────────────────────────────────────────────────


def test_http_error_is_readable_and_scrubs_echoed_key(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(
        monkeypatch, local_llm_url=stub.url, local_llm_model="m", local_llm_api_key=SECRET
    )
    stub.routes[("POST", "/v1/chat/completions")] = Reply(
        500, {"error": f"model crashed, header was Bearer {SECRET}"}
    )

    with pytest.raises(LocalLLMError) as info:
        LocalOpenAIProvider().correct("x", system_prompt="s")

    message = str(info.value)
    assert "HTTP 500" in message
    assert "model crashed" in message
    assert SECRET not in message
    assert info.value.__cause__ is None  # bez łańcucha z obiektem żądania/nagłówkami


def test_models_http_error_makes_provider_unavailable(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("GET", "/v1/models")] = Reply(401, {"error": "unauthorized"})

    provider = LocalOpenAIProvider()

    assert provider.is_available() is False
    assert "HTTP 401" in (provider.availability_error() or "")


def test_redirect_is_not_followed(stub: StubServer, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_settings(
        monkeypatch, local_llm_url=stub.url, local_llm_model="m", local_llm_api_key=SECRET
    )
    stub.routes[("POST", "/v1/chat/completions")] = Reply(
        307, {}, headers={"Location": "http://127.0.0.1:9/ukradnij"}
    )

    with pytest.raises(LocalLLMError, match="HTTP 307"):
        LocalOpenAIProvider().correct("x", system_prompt="s")
    assert len(stub.requests) == 1  # klucz nie poszedł pod drugi adres


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        (b"<html>to nie JSON</html>", "nie jest poprawnym JSON"),
        ({"object": "list"}, "bez listy"),
        ([1, 2], "nieznanym formacie"),
    ],
)
def test_models_malformed_responses(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch, body: Any, fragment: str
) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("GET", "/v1/models")] = Reply(body=body)

    with pytest.raises(LocalLLMError, match=fragment):
        LocalOpenAIProvider().list_models()


def test_unreachable_server_is_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    with socket.socket() as sock:  # wolny port, na którym nikt nie słucha
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    _use_settings(monkeypatch, local_llm_url=f"http://127.0.0.1:{port}/v1", local_llm_model="m")

    error = LocalOpenAIProvider().availability_error()

    assert error is not None and "nieosiągalny" in error


# ── limit czasu ──────────────────────────────────────────────────────────────


def test_timeout_raises_readable_error(stub: StubServer, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m", local_llm_timeout=0.2)
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion("za późno"), delay_s=1.0)

    started = time.monotonic()
    with pytest.raises(LocalLLMError, match=r"limicie czasu 0\.2 s"):
        LocalOpenAIProvider().correct("x", system_prompt="s")
    assert time.monotonic() - started < 0.9


def test_probe_timeout_is_capped(stub: StubServer, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m", local_llm_timeout=120)
    monkeypatch.setattr(local_provider, "PROBE_TIMEOUT_S", 0.2)
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("m"), delay_s=1.0)

    assert "limicie czasu" in (LocalOpenAIProvider().availability_error() or "")


# ── pusta odpowiedź ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        _completion(""),
        _completion("   \n"),
        _completion(None),
        _completion([]),
        {"choices": []},
        {"choices": [{"message": {}}]},
        {},
    ],
)
def test_empty_response_is_rejected_not_silently_used(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch, body: Any
) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=body)

    with pytest.raises(LocalLLMError, match="pustą odpowiedź"):
        LocalOpenAIProvider().correct("tekst do zachowania", system_prompt="s")


@pytest.mark.parametrize(
    "content",
    ["część", [{"type": "text", "text": "część"}]],
    ids=["text", "parts"],
)
def test_truncated_response_is_rejected_not_partial(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch, content: Any
) -> None:
    """``finish_reason: length`` = odpowiedź ucięta limitem tokenów → błąd, nie część tekstu."""
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion(content, "length"))

    with pytest.raises(LocalLLMError, match="ucięta limitem tokenów"):
        LocalOpenAIProvider().correct("x", system_prompt="s")


@pytest.mark.parametrize(
    "parts",
    [
        [{"type": "text", "text": None}],
        [{"type": "text", "text": "dobre"}, {"type": "text", "text": None}],
        [{"type": "text", "text": 123}],
        [{"type": "text", "text": "dobre"}, {"type": "text", "text": ["x"]}],
        [{"type": "text"}],
        [{"type": "text", "text": "dobre"}, None],
        [{"type": "text", "text": "dobre"}, "luźny napis"],
    ],
    ids=["null", "null-after-text", "int", "list", "missing", "none-part", "str-part"],
)
def test_malformed_text_parts_are_rejected(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch, parts: list[Any]
) -> None:
    """Część tekstowa bez napisu nigdy nie trafia do wyniku jako ``None``/``123``/``['x']``."""
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion(parts))

    with pytest.raises(LocalLLMError, match="niepoprawną część treści"):
        LocalOpenAIProvider().correct("x", system_prompt="s")


@pytest.mark.parametrize(
    "parts",
    [
        [{"type": "image_url", "image_url": {"url": "data:,"}}],
        [{"type": "text", "text": "  \n"}, {"type": "text", "text": ""}],
    ],
    ids=["no-text-parts", "blank-text"],
)
def test_parts_without_usable_text_are_rejected(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch, parts: list[Any]
) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion(parts))

    with pytest.raises(LocalLLMError, match="pustą odpowiedź"):
        LocalOpenAIProvider().correct("x", system_prompt="s")


def test_valid_multipart_text_is_preserved(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Poprawne części tekstowe są sklejane bez zmian; części nietekstowe są pomijane."""
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    parts = [
        {"type": "text", "text": "Pierwsza linia.\n"},
        {"type": "image_url", "image_url": {"url": "data:,"}},
        {"type": "text", "text": ""},
        {"type": "text", "text": "Druga — zażółć."},
    ]
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=_completion(parts))

    result = LocalOpenAIProvider().correct("x", system_prompt="s")

    assert result == "Pierwsza linia.\nDruga — zażółć."
    assert "None" not in result


# ── report (doctor) ──────────────────────────────────────────────────────────


def test_report_without_probe_opens_no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = _forbid_network(monkeypatch)
    _use_settings(
        monkeypatch,
        local_llm_url="http://10.0.0.5:8080/v1",
        local_llm_model="m",
        local_llm_api_key=SECRET,
    )
    provider = LocalOpenAIProvider()

    report = provider.report(probe=False)

    assert provider.probe_allowed_by_default() is False
    assert report["configured"] is True
    assert report["checked"] is False
    assert report["available"] is None
    assert report["endpoint"] == "http://10.0.0.5:8080/v1"
    assert report["api_key"] is True
    assert SECRET not in json.dumps(report)
    assert attempts == []


def test_report_with_probe_shows_model_presence(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="bielik")
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("qwen3"))

    report = LocalOpenAIProvider().report(probe=True)

    assert report["checked"] is True
    assert report["available"] is True
    assert report["models"] == ["qwen3"]
    assert report["model_present"] is False


# ── CLI: --llm local, list-llm, doctor ───────────────────────────────────────


@pytest.fixture()
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from pdf2md.scan import profiles

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(profiles, "_USER_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(
        "pdf2md.llm.ollama_provider.OllamaProvider.is_available", lambda self: False
    )
    monkeypatch.setattr(
        "pdf2md.cli.main.check_all",
        lambda: {
            "system": {"platform": "Linux-test"},
            "gpu": {},
            "tesseract": {"available": False, "languages": []},
            "poppler": False,
            "pandoc": False,
            "calibre": False,
            "ollama": {"available": True, "models": ["gemma3:4b"]},
        },
    )
    from pdf2md.detection.hardware import HardwareInfo

    monkeypatch.setattr(
        "pdf2md.cli.main.detect_hardware",
        lambda: HardwareInfo(state="no_gpu", name="", vram_gb=None, arch="", driver_cuda=""),
    )
    from pdf2md.core.registry import engine_registry

    monkeypatch.setattr(engine_registry, "_engines", [])
    return tmp_path


def _run(*args: str) -> Result:
    from pdf2md.cli.main import cli

    return CliRunner().invoke(cli, list(args))


def _json(result: Result) -> dict[str, Any]:
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def _local_row(result: Result) -> dict[str, Any]:
    rows = _json(result)["data"]["providers"]
    return next(row for row in rows if row["key"] == "local")


@pytest.mark.parametrize("key", ["local_llm_api_key", "openai_api_key"])
def test_config_set_api_key_is_saved_but_never_echoed(
    key: str, cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`config set …_api_key` zapisuje klucz, ale nie pokazuje go (ani fragmentu) na stdout/stderr."""
    monkeypatch.setattr(config, "_settings_cache", None)  # konfiguracja z pliku w tmp

    result = _run("config", "set", key, SECRET)

    assert result.exit_code == 0, result.output
    for stream in (result.stdout, result.stderr):
        assert SECRET not in stream
        assert SECRET[:4] not in stream and SECRET[-4:] not in stream  # bez maski „sk-l...6789”
    assert result.stdout.strip() == f"Zapisano: {key} = (ustawiony — wartość ukryta)"
    # Utrwalony dokładnie: w pliku i po ponownym odczycie konfiguracji z dysku.
    assert f'{key} = "{SECRET}"' in config._CONFIG_FILE.read_text(encoding="utf-8")
    monkeypatch.setattr(config, "_settings_cache", None)
    assert getattr(config.get_settings(), key) == SECRET


def test_config_set_empty_api_key_reports_cleared(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "_settings_cache", None)
    assert _run("config", "set", "local_llm_api_key", SECRET).exit_code == 0
    monkeypatch.setattr(config, "_settings_cache", None)

    result = _run("config", "set", "local_llm_api_key", "")

    assert result.exit_code == 0, result.output
    assert SECRET not in result.stdout + result.stderr
    assert result.stdout.strip() == "Zapisano: local_llm_api_key = (wyczyszczony)"
    monkeypatch.setattr(config, "_settings_cache", None)
    assert config.get_settings().local_llm_api_key == ""


def test_config_set_non_secret_value_is_still_echoed(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "_settings_cache", None)

    result = _run("config", "set", "local_llm_model", "qwen3-8b")

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "Zapisano: local_llm_model = qwen3-8b"


def test_select_llm_local_resolves_by_key_and_binds_before_check(
    stub: StubServer, cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.cli.main import _select_llm

    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="")
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("x"))

    provider = _select_llm("local", "z-flagi")

    assert isinstance(provider, LocalOpenAIProvider)
    assert provider.model_override == "z-flagi"


def test_select_llm_local_unavailable_reason_without_secret(
    stub: StubServer, cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.cli.json_output import CliError
    from pdf2md.cli.main import _select_llm

    _use_settings(
        monkeypatch, local_llm_url=stub.url, local_llm_model="m", local_llm_api_key=SECRET
    )
    stub.routes[("GET", "/v1/models")] = Reply(403, {"error": f"bad key {SECRET}"})

    with pytest.raises(CliError) as info:
        _select_llm("local", None)

    assert info.value.code == "llm_unavailable"
    assert "HTTP 403" in str(info.value)
    assert SECRET not in str(info.value)


TEXT_PDF = Path(__file__).resolve().parents[1] / "fixtures" / "test_text_1page.pdf"


class _TextLayerEngine(ConversionEngine):
    """Silnik tylko dla testu: warstwa tekstowa PDF przez pypdf; zapamiętuje wywołania."""

    name = "TextLayer"
    description = "atrapa bez OCR"
    supports_ocr = False
    supports_llm = False

    def __init__(self) -> None:
        self.calls: list[str] = []

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append(pdf_path)
        reader = pypdf.PdfReader(pdf_path)
        text = "\n\n".join((page.extract_text() or "").strip() for page in reader.pages)
        return ConversionResult(markdown=text, engine_used=self.name, pages=len(reader.pages))


@pytest.fixture()
def text_engine(cli_env: Path, monkeypatch: pytest.MonkeyPatch) -> _TextLayerEngine:
    from pdf2md.core.registry import engine_registry

    engine = _TextLayerEngine()
    monkeypatch.setattr(engine_registry, "_engines", [engine])
    return engine


def test_cli_convert_llm_local_unreachable_port_is_llm_unavailable(
    cli_env: Path, text_engine: _TextLayerEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port zajęty (bind) bez listen(): sonda `GET /v1/models` zawodzi → `llm_unavailable`.

    Gniazdo jest trzymane do końca wywołania CLI. System może odmówić połączenia albo
    nie odpowiedzieć przed upływem limitu sondy. W obu przypadkach konwersja nie rusza.
    """
    import socket

    pdf = cli_env / "tekst.pdf"
    pdf.write_bytes(TEXT_PDF.read_bytes())
    output = cli_env / "tekst.md"

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))  # bez listen(): nikt nie przyjmie połączenia
        port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}/v1"
        _use_settings(monkeypatch, local_llm_url=url, local_llm_model="m", local_llm_timeout=1)

        result = _run("convert", str(pdf), "--engine", "textlayer", "--llm", "local", "--json")

    assert result.exit_code == 1, result.output
    payload = _json(result)
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert payload["data"] is None
    assert payload["error"]["code"] == "llm_unavailable"
    message = payload["error"]["message"]
    prefix = f"Dostawca LLM nie jest gotowy: {LocalOpenAIProvider.name} — serwer {url}/models "

    assert message.startswith(prefix), message
    reason = message[len(prefix) :]
    refused = reason.startswith("jest nieosiągalny: ")
    timed_out = reason == "nie odpowiedział w limicie czasu 1 s"
    assert refused or timed_out, message
    assert "Traceback" not in result.stdout + result.stderr
    assert text_engine.calls == []  # silnik nie został uruchomiony
    assert not output.exists()  # żadnego Markdownu
    assert list(cli_env.glob("**/*.md")) == []


def test_cli_convert_llm_local_chat_503_fails_file_and_keeps_existing_output(
    stub: StubServer,
    cli_env: Path,
    text_engine: _TextLayerEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /models OK, POST /chat/completions → 503: plik nieudany, istniejący wynik nietknięty."""
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("m"))
    stub.routes[("POST", "/v1/chat/completions")] = Reply(503, {"error": "model loading"})
    pdf = cli_env / "tekst.pdf"
    pdf.write_bytes(TEXT_PDF.read_bytes())
    existing = cli_env / "tekst.md"
    existing.write_text("STARY WYNIK\n", encoding="utf-8")
    fresh = cli_env / "nowy.md"

    args = ("convert", str(pdf), "--engine", "textlayer", "--llm", "local", "--json", "-o")
    result = _run(*args, str(existing))
    fresh_result = _run(*args, str(fresh))

    assert result.exit_code == 1, result.output
    payload = _json(result)
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert payload["error"] == {"code": "conversion_failed", "message": "Nieudane: 1 z 1 plików."}
    data = payload["data"]
    assert data["engine"] == "TextLayer"
    assert data["llm"] == LocalOpenAIProvider.name
    assert data["llm_mode"] == "none"
    assert data["summary"]["total"] == 1
    assert data["summary"]["ok"] == 0
    assert data["summary"]["failed"] == 1
    [entry] = data["files"]
    assert entry["status"] == "error"
    assert entry["output"] is None
    assert entry["error"] == {
        "code": "engine_error",
        "message": (
            f'serwer {stub.url}/chat/completions zwrócił HTTP 503: {{"error": "model loading"}}'
        ),
    }
    assert "Traceback" not in result.stdout + result.stderr

    # Kolejność: sonda dostępności, potem dokładnie jedno wywołanie czatu (na każde uruchomienie).
    assert [(r["method"], r["path"]) for r in stub.requests] == [
        ("GET", "/v1/models"),
        ("POST", "/v1/chat/completions"),
    ] * 2
    assert text_engine.calls == [str(pdf), str(pdf)]

    assert existing.read_text(encoding="utf-8") == "STARY WYNIK\n"  # istniejący przetrwał
    assert fresh_result.exit_code == 1, fresh_result.output
    assert not fresh.exists()  # nowy wynik nie powstał
    assert list(cli_env.glob("*.md")) == [existing]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        (_completion("ucięta poło", "length"), "ucięta limitem tokenów"),
        (_completion([{"type": "text", "text": None}]), "niepoprawną część treści"),
        (
            _completion([{"type": "text", "text": "częś"}, {"type": "text", "text": 7}]),
            "niepoprawną część treści",
        ),
        (_completion([{"type": "image_url", "image_url": {"url": "data:,"}}]), "pustą odpowiedź"),
        (_completion("tekst mimo filtra", "content_filter"), "content_filter"),
    ],
    ids=["length", "null-text", "int-text", "no-text", "content-filter"],
)
def test_cli_convert_llm_local_invalid_reply_keeps_existing_output(
    stub: StubServer,
    cli_env: Path,
    text_engine: _TextLayerEngine,
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any],
    fragment: str,
) -> None:
    """Ucięta/zniekształcona/odfiltrowana odpowiedź: plik nieudany dla starego i nowego ``-o``.

    Istniejący wynik zachowuje bajty, nowy wynik nie powstaje.
    """
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("m"))
    stub.routes[("POST", "/v1/chat/completions")] = Reply(body=body)
    pdf = cli_env / "tekst.pdf"
    pdf.write_bytes(TEXT_PDF.read_bytes())
    existing = cli_env / "tekst.md"
    existing.write_bytes(b"STARY WYNIK\n")
    fresh = cli_env / "nowy.md"

    args = ("convert", str(pdf), "--engine", "textlayer", "--llm", "local", "--json", "-o")
    for target in (existing, fresh):
        result = _run(*args, str(target))

        assert result.exit_code == 1, result.output
        payload = _json(result)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "conversion_failed"
        [entry] = payload["data"]["files"]
        assert entry["status"] == "error"
        assert entry["output"] is None
        assert fragment in entry["error"]["message"]
        assert "None" not in entry["error"]["message"]
    assert [(r["method"], r["path"]) for r in stub.requests] == [
        ("GET", "/v1/models"),
        ("POST", "/v1/chat/completions"),
    ] * 2
    assert text_engine.calls == [str(pdf)] * 2
    assert existing.read_bytes() == b"STARY WYNIK\n"
    assert not fresh.exists()
    assert list(cli_env.glob("*.md")) == [existing]


def test_list_llm_local_not_configured_by_default(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _forbid_network(monkeypatch)
    _use_settings(monkeypatch)

    result = _run("list-llm", "--json")

    assert result.exit_code == 0, result.output
    assert _local_row(result)["status"] == "not_configured"
    assert attempts == []


def test_list_llm_remote_endpoint_is_not_probed(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _forbid_network(monkeypatch)
    _use_settings(monkeypatch, local_llm_url="https://llm.example.com/v1", local_llm_model="m")

    result = _run("list-llm", "--json")

    assert result.exit_code == 0, result.output
    assert _local_row(result)["status"] == "not_checked"
    assert attempts == []


def test_list_llm_loopback_endpoint_is_probed(
    stub: StubServer, cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="m")
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("m"))

    row = _local_row(_run("list-llm", "--json"))

    assert row["status"] == "ready"
    assert row["model"] == "m"


def test_doctor_remote_endpoint_not_probed_without_flag(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _forbid_network(monkeypatch)
    _use_settings(
        monkeypatch,
        local_llm_url="http://10.0.0.5:8080/v1",
        local_llm_model="m",
        local_llm_api_key=SECRET,
    )

    result = _run("doctor", "--json")

    assert result.exit_code == 0, result.output
    local = _json(result)["data"]["local_llm"]
    assert local["configured"] is True
    assert local["checked"] is False
    assert local["endpoint"] == "http://10.0.0.5:8080/v1"
    assert _json(result)["data"]["api_keys"]["local_llm"] is True
    assert SECRET not in result.stdout
    assert attempts == []

    text = _run("doctor", "--plain")
    assert "--probe-remote" in text.stdout
    assert SECRET not in text.stdout
    assert attempts == []


def test_doctor_probe_remote_flag_probes(cli_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_settings(monkeypatch, local_llm_url="http://10.0.0.5:8080/v1", local_llm_model="m")
    calls: list[str] = []

    def _fake_list(self: LocalOpenAIProvider) -> list[str]:
        calls.append(self._base_url())
        return ["m"]

    monkeypatch.setattr(LocalOpenAIProvider, "list_models", _fake_list)

    local = _json(_run("doctor", "--json", "--probe-remote"))["data"]["local_llm"]

    assert calls == ["http://10.0.0.5:8080/v1"]
    assert local["checked"] is True
    assert local["model_present"] is True


def test_doctor_reports_ollama_model_presence(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_settings(monkeypatch, ollama_model="qwen3:14b")

    result = _run("doctor", "--json")
    ollama = _json(result)["data"]["ollama"]

    assert ollama["model"] == "qwen3:14b"
    assert ollama["model_present"] is False  # sugerowany model nie jest na serwerze
    assert "qwen3:14b — ❌ brak na serwerze" in _run("doctor", "--plain").stdout


def test_doctor_ollama_untagged_model_matches_latest(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.cli.main import _ollama_model_report

    settings = _use_settings(monkeypatch, ollama_model="bielik")

    report = _ollama_model_report({"available": True, "models": ["bielik:latest"]}, settings)
    offline = _ollama_model_report({"available": False, "models": []}, settings)

    assert report["model_present"] is True
    assert offline["model_present"] is None


def test_compare_auto_pick_never_probes_local(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Automatyczny wybór dostawcy (`compare --llm-score` bez `--llm`) pomija `local`."""
    attempts = _forbid_network(monkeypatch)
    _use_settings(monkeypatch, local_llm_url="https://llm.example.com/v1", local_llm_model="m")
    from pdf2md.core.registry import llm_registry

    picked = [p for p in llm_registry.get_all() if p.auto_select and p.is_available()]

    assert all(not isinstance(p, LocalOpenAIProvider) for p in picked)
    assert attempts == []


# ── Scan Pipeline: profil wskazuje `local` ───────────────────────────────────


def test_scan_pipeline_selects_local_from_profile_with_profile_model(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

    _use_settings(monkeypatch, local_llm_url=stub.url, local_llm_model="")
    stub.routes[("GET", "/v1/models")] = Reply(body=_models("z-profilu"))
    warnings: list[str] = []
    profile = {"llm_cleanup": {"enabled": True, "provider": "local", "model": "z-profilu"}}

    provider = ScanPipelineEngine()._select_llm_provider(None, profile, None, warnings)

    assert isinstance(provider, LocalOpenAIProvider)
    assert provider.model_override == "z-profilu"
    assert warnings == []


def test_scan_pipeline_local_unavailable_skips_correction_with_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

    attempts = _forbid_network(monkeypatch)
    _use_settings(monkeypatch, local_llm_url="", local_llm_model="")
    warnings: list[str] = []
    profile = {"llm_cleanup": {"enabled": True, "provider": "local"}}

    provider = ScanPipelineEngine()._select_llm_provider(None, profile, None, warnings)

    assert provider is None
    assert any("local_llm_url" in w and "inny dostawca nie jest używany" in w for w in warnings)
    assert attempts == []


def test_conversion_preset_accepts_local() -> None:
    from pdf2md.scan.profiles import ConversionPreset, resolve_llm_provider_key

    assert ConversionPreset(llm="local").llm == "local"
    assert resolve_llm_provider_key("local") == "local"
