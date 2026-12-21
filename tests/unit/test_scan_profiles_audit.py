"""E03 — poprawki po audycie PR #121 (testy regresji na rzeczywistej ścieżce wywołania).

Bez sieci, GPU i prawdziwych modeli: silniki OCR to atrapy w rejestrze, dostawcy LLM to atrapy
liczące każde dotknięcie, a dla Ollamy — PRAWDZIWY adapter z przechwyconym transportem HTTP
(``urllib.request.urlopen``). Izolację (config w tmp, klucze API chmury, blokada gniazd) daje
fixture ``isolated`` z ``test_scan_profiles_local``.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
import yaml
from click.testing import Result

from pdf2md.core import config
from pdf2md.core.registry import llm_registry
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine
from pdf2md.scan import profiles
from pdf2md.scan.correction import CorrectionUsage, correct_page
from pdf2md.scan.profiles import load_profile
from tests.unit.test_scan_profiles_local import (
    PAGES,
    SCAN_PDF,
    FakeOCR,
    Providers,
    _cli_setup,
    _convert,
    _install_engines,
    _install_providers,
    _profile,
    _run,
    _write_user_profile,
    isolated,  # noqa: F401 — fixture autouse: config w tmp, klucze chmury, sieć zablokowana
)

# ── (1) dry-run i wynik JSON `convert -e scan-pipeline` pokazują dostawcę korekty ──


def _json(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


OPENAI_NAME = "OpenAI (GPT)"
OPENAI_MODEL = "gpt-atrapa-1"


def _openai_selection(tmp_path: Path, via: str) -> tuple[str, ...]:
    """Argumenty CLI wskazujące OpenAI jednym z dwóch sposobów: YAML profilu albo flaga."""
    if via == "profil-yaml":
        cleanup = {"enabled": True, "provider": "openai", "model": OPENAI_MODEL, "chunk": "page"}
        _write_user_profile(tmp_path, "chmura", llm_cleanup=cleanup)
        return ("-p", "chmura")
    # profil lokalny (Ollama), dostawca i model nadpisane flagami
    return ("-p", "balanced", "--llm", "openai", "--llm-model", OPENAI_MODEL)


@pytest.mark.parametrize("via", ["profil-yaml", "flaga"])
def test_cli_convert_scan_shows_designated_provider_in_plan_and_used_in_result(
    via: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dostawca wskazany YAML-em profilu albo flagą: plan bez kontaktu, wynik = faktycznie użyty."""
    pdf, paddle, providers = _cli_setup(tmp_path, monkeypatch)
    openai = providers.openai
    base = ("convert", str(pdf), "-e", "scan-pipeline", *_openai_selection(tmp_path, via))

    # ── plan (--dry-run): JSON i tekst pokazują wskazanego dostawcę, bez kontaktu z nim ──
    plan_json = _run(*base, "--dry-run", "--json")
    plan_text = _run(*base, "--dry-run")

    assert plan_json.exit_code == 0, plan_json.output
    plan = _json(plan_json)["data"]
    assert plan["llm"] == OPENAI_NAME
    assert plan["llm_mode"] == "none"  # generyczny post-processing wyłączony
    assert plan["dry_run"] is True
    assert plan_text.exit_code == 0, plan_text.output
    llm_row = next(line for line in plan_text.output.splitlines() if "LLM" in line)
    assert OPENAI_NAME in llm_row
    # żadnego dotknięcia: ani dostępności (`is_available`), ani korekty — u żadnego dostawcy
    assert [provider.log for provider in providers.all()] == [[], [], [], []]
    assert paddle.calls == []

    # ── rzeczywista konwersja: korekta wskazanym dostawcą i końcowy JSON ──
    out = tmp_path / "wynik.md"
    result = _run(*base, "-o", str(out), "--json")

    assert result.exit_code == 0, result.output
    data = _json(result)["data"]
    assert data["llm"] == OPENAI_NAME  # faktycznie użyty
    assert data["llm_mode"] == "none"
    assert data["dry_run"] is False
    assert data["files"][0]["status"] == "ok"
    assert openai.corrections == len(PAGES)
    assert openai.models == [OPENAI_MODEL] * len(PAGES)
    assert "postprocess" not in openai.log  # jedna korekta, bez drugiego post-processingu
    assert out.read_text(encoding="utf-8").count("[skorygowano]") == len(PAGES)
    # nikt poza wskazanym dostawcą nie został dotknięty
    assert providers.ollama.log == []
    assert providers.claude.log == [] and providers.gemini.log == []


def test_cli_convert_scan_dry_run_shows_no_provider_when_correction_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)
    base = ("convert", str(pdf), "-e", "scan-pipeline", "--dry-run", "--json")

    assert _json(_run(*base, "-p", "balanced", "--llm", "none"))["data"]["llm"] is None
    assert _json(_run(*base))["data"]["llm"] is None  # bez profilu nie ma korekty
    assert providers.ollama.log == []
    providers.assert_no_cloud_contact()


class BlankPagesOCR(ConversionEngine):
    """Atrapa OCR dająca wyłącznie puste strony — ``correct_page`` nie woła dla nich LLM."""

    description = "atrapa OCR (puste strony)"
    supports_ocr = True
    supports_llm = False
    requires_gpu = False

    def __init__(self, name: str, *, write_pages: bool) -> None:
        self.name = name
        self._write_pages = write_pages

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        blank = ["  \n", "\n\n"]
        if self._write_pages:  # ścieżka wsadowa (md_pages); bez tego — korekta w pamięci
            md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
            md_pages.mkdir(parents=True, exist_ok=True)
            for index, text in enumerate(blank, 1):
                (md_pages / f"page_{index:04d}.md").write_text(text, encoding="utf-8")
        return ConversionResult(
            markdown="\n\n---\n\n".join(blank), engine_used=self.name, pages=len(blank)
        )


@pytest.mark.parametrize("via", ["profil-yaml", "flaga"])
@pytest.mark.parametrize("write_pages", [True, False], ids=["wsadowo", "w-pamieci"])
def test_cli_convert_scan_json_reports_null_when_no_page_was_sent_to_provider(
    write_pages: bool, via: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dostawca wskazany i dostępny, ale żadna strona do niego nie trafiła → `llm: null`."""
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)
    _install_engines(
        monkeypatch,
        BlankPagesOCR("PaddleOCR-VL", write_pages=write_pages),
        FakeOCR("Marker", available=False),
        ScanPipelineEngine(),
    )
    selection = _openai_selection(tmp_path, via)

    result = _run(
        "convert",
        str(pdf),
        "-e",
        "scan-pipeline",
        *selection,
        "--allow-empty",
        "-o",
        str(tmp_path / "wynik.md"),
        "--json",
    )

    assert result.exit_code == 0, result.output
    assert providers.openai.corrections == 0  # puste strony nie są wysyłane do LLM
    assert _json(result)["data"]["llm"] is None  # więc dostawca nie jest raportowany jako użyty


def test_cli_convert_scan_json_reports_null_when_correction_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch, ollama_available=False)

    result = _run(
        "convert",
        str(pdf),
        "-e",
        "scan-pipeline",
        "-p",
        "balanced",
        "-o",
        str(tmp_path / "wynik.md"),
        "--json",
    )

    assert result.exit_code == 0, result.output
    data = _json(result)["data"]
    assert data["llm"] is None  # wskazany dostawca niedostępny → korekta pominięta
    assert any("pomijam korektę" in w for w in data["files"][0]["warnings"])
    assert providers.ollama.corrections == 0
    providers.assert_no_cloud_contact()


# ── (2) dostępność liczona dla profilu/kandydatów RZECZYWISTEGO wywołania ──


class PlainEngine(ConversionEngine):
    """Atrapa silnika zwracającego Markdown wprost (bez ``md_pages``), np. Marker."""

    description = "atrapa silnika"
    supports_ocr = True
    supports_llm = False
    requires_gpu = False

    def __init__(self, name: str, *, available: bool = True) -> None:
        self.name = name
        self._available = available
        self.calls: list[dict[str, object]] = []

    def is_available(self) -> bool:
        return self._available

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append(dict(kwargs))
        return ConversionResult(markdown="# Tytuł\n\nTreść.", engine_used=self.name, pages=1)


def _only_docling_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, PlainEngine, list[FakeOCR], Providers]:
    """Sprawny jest wyłącznie Docling; silnik z profilu `balanced` i zapasowy Marker — nie.

    Do E12 sprawny był tu Marker, a zapasowym silnikiem — usunięta Surya 0.17.
    """
    docling = PlainEngine("Docling")
    dead = [FakeOCR("PaddleOCR-VL", available=False), FakeOCR("Marker", available=False)]
    _install_engines(monkeypatch, docling, *dead, ScanPipelineEngine())
    providers = _install_providers(monkeypatch)
    pdf = tmp_path / "skan.pdf"
    pdf.write_bytes(SCAN_PDF.read_bytes())
    monkeypatch.chdir(tmp_path)
    return pdf, docling, dead, providers


def test_cli_convert_scan_dry_run_availability_follows_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, _, _ = _only_docling_setup(tmp_path, monkeypatch)
    args = ("convert", str(pdf), "-e", "scan-pipeline", "-p", "balanced", "--dry-run")

    as_json = _run(*args, "--json")
    as_text = _run(*args)

    assert as_json.exit_code == 0, as_json.output
    assert _json(as_json)["data"]["plan"]["engine_available"] is False
    assert as_text.exit_code == 0, as_text.output
    available_row = next(line for line in as_text.output.splitlines() if "Silnik dostępny" in line)
    assert "nie" in available_row and "tak" not in available_row


def test_cli_convert_scan_dry_run_availability_true_when_profile_engine_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, _ = _cli_setup(tmp_path, monkeypatch)  # PaddleOCR-VL sprawny, Marker nie
    args = ("convert", str(pdf), "-e", "scan-pipeline", "--dry-run", "--json")

    assert _json(_run(*args, "-p", "balanced"))["data"]["plan"]["engine_available"] is True
    # bez profilu jedynym kandydatem jest zapasowy Marker — a ten nie działa
    assert _json(_run(*args))["data"]["plan"]["engine_available"] is False


def test_cli_convert_scan_does_not_start_when_profile_has_no_runnable_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, docling, dead, providers = _only_docling_setup(tmp_path, monkeypatch)

    result = _run(
        "convert",
        str(pdf),
        "-e",
        "scan-pipeline",
        "-p",
        "balanced",
        "-o",
        str(tmp_path / "wynik.md"),
        "--json",
    )

    assert result.exit_code == 1
    document = _json(result)
    assert document["error"]["code"] == "engine_unavailable"
    assert not (document["data"] or {}).get("files")  # żaden plik nie został ruszony
    assert docling.calls == [] and all(engine.calls == [] for engine in dead)
    assert providers.ollama.log == []  # nic nie ruszyło, także dostawca korekty
    assert not (tmp_path / "wynik.md").exists()


def test_cli_compare_skips_unrunnable_scan_pipeline_and_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`compare` woła pipeline BEZ profilu (kandydat: tylko Marker) — niewykonalny = pominięty."""
    pdf, docling, _, providers = _only_docling_setup(tmp_path, monkeypatch)

    result = _run("compare", str(pdf), "--output-dir", str(tmp_path / "cmp"), "--json")

    assert result.exit_code == 0, result.output
    data = _json(result)["data"]
    assert [(e["engine"], e["status"]) for e in data["engines"]] == [("Docling", "ok")]
    assert ScanPipelineEngine.name in data["skipped"]
    assert data["summary"] == {"total": 1, "ok": 1, "failed": 0}
    assert len(docling.calls) == 1
    providers.assert_no_cloud_contact()


def test_cli_compare_runs_scan_pipeline_when_fallback_engine_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)
    _install_engines(monkeypatch, FakeOCR("Marker"), ScanPipelineEngine())

    result = _run("compare", str(pdf), "--output-dir", str(tmp_path / "cmp"), "--json")

    data = _json(result)["data"]
    assert ScanPipelineEngine.name not in data["skipped"]
    assert ScanPipelineEngine.name in [e["engine"] for e in data["engines"]]
    assert providers.ollama.log == []  # bez profilu nie ma korekty
    providers.assert_no_cloud_contact()


# ── (3) Ollama: prawdziwy adapter, przechwycony transport HTTP ──


class _FakeHttpResponse:
    status = 200

    def __init__(self, body: dict[str, object]) -> None:
        self._body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class OllamaTransport:
    """Atrapa transportu: przechwytuje KAŻDE ``urllib.request.urlopen`` adaptera Ollamy."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, request: Any, *_args: object, **_kwargs: object) -> _FakeHttpResponse:
        if isinstance(request, str):  # GET /api/tags (is_available)
            self.requests.append((urlparse(request).path, {}))
            return _FakeHttpResponse({"models": []})
        path = urlparse(request.full_url).path
        body: dict[str, Any] = json.loads(request.data)
        self.requests.append((path, body))
        if path == "/api/chat":
            page = str(body["messages"][-1]["content"])
            return _FakeHttpResponse({"message": {"content": f"{page} [skorygowano]"}})
        return _FakeHttpResponse({})

    def bodies(self, path: str) -> list[dict[str, Any]]:
        return [body for seen, body in self.requests if seen == path]


def _real_ollama_setup(
    monkeypatch: pytest.MonkeyPatch, transport: OllamaTransport | None = None
) -> OllamaTransport:
    from pdf2md.llm.ollama_provider import OllamaProvider

    providers = _install_providers(monkeypatch)
    monkeypatch.setattr(llm_registry, "_providers", [*providers.cloud, OllamaProvider()])
    transport = transport or OllamaTransport()
    monkeypatch.setattr(urllib.request, "urlopen", transport)
    return transport


NON_DEFAULT_MODEL = "bielik:11b"


def _ollama_profile() -> dict[str, object]:
    cleanup = {"enabled": True, "provider": "ollama", "model": NON_DEFAULT_MODEL, "chunk": "page"}
    return _profile("balanced", llm_cleanup=cleanup)


def test_ollama_release_uses_the_same_non_default_model_as_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _real_ollama_setup(monkeypatch)
    _install_engines(monkeypatch, FakeOCR("PaddleOCR-VL"), FakeOCR("Marker", available=False))
    assert config.get_settings().ollama_model != NON_DEFAULT_MODEL

    result = _convert(tmp_path, profile=_ollama_profile())

    chats = transport.bodies("/api/chat")
    assert [body["model"] for body in chats] == [NON_DEFAULT_MODEL] * len(PAGES)
    assert transport.bodies("/api/generate") == [{"model": NON_DEFAULT_MODEL, "keep_alive": 0}]
    assert transport.requests[-1][0] == "/api/generate"  # zwolnienie PO ostatniej korekcie
    assert "[skorygowano]" in result.markdown


def test_ollama_in_memory_correction_also_releases_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Silnik OCR bez ``md_pages`` → korekta w pamięci; model też musi zostać zwolniony."""
    transport = _real_ollama_setup(monkeypatch)

    class NoPagesOCR(PlainEngine):
        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            self.calls.append(dict(kwargs))
            return ConversionResult(
                markdown="\n\n---\n\n".join(PAGES), engine_used=self.name, pages=len(PAGES)
            )

    _install_engines(monkeypatch, NoPagesOCR("PaddleOCR-VL"), FakeOCR("Marker", available=False))

    result = _convert(tmp_path, profile=_ollama_profile())

    chats = transport.bodies("/api/chat")
    assert [body["model"] for body in chats] == [NON_DEFAULT_MODEL] * len(PAGES)
    assert transport.bodies("/api/generate") == [{"model": NON_DEFAULT_MODEL, "keep_alive": 0}]
    assert transport.requests[-1][0] == "/api/generate"
    assert "[skorygowano]" in result.markdown


# ── (4) sekcja profilu podana wprost jest zgłaszana także z wartościami `false` ──


def _write_yaml_profile(tmp_path: Path, name: str, body: dict[str, object]) -> None:
    user_dir = tmp_path / "profiles"
    user_dir.mkdir(exist_ok=True)
    (user_dir / f"{name}.yaml").write_text(yaml.safe_dump({"name": name, **body}), encoding="utf-8")


_BARE_PROFILE: dict[str, object] = {
    "ocr": {"engine": "paddleocr-vl"},
    "output": {"markdown": True, "epub": False},
}


def _unsupported_line(warnings: list[str]) -> str:
    return next((w for w in warnings if w.startswith("unsupported_profile_settings:")), "")


def test_cli_scan_explicit_false_postprocess_is_reported_as_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, _ = _cli_setup(tmp_path, monkeypatch)
    _write_yaml_profile(
        tmp_path, "bez-dzielenia", {**_BARE_PROFILE, "postprocess": {"fix_hyphenation": False}}
    )

    result = _run("scan", str(pdf), "-p", "bez-dzielenia", "-o", str(tmp_path / "out"), "--json")

    assert result.exit_code == 0, result.output
    line = _unsupported_line(_json(result)["data"]["file"]["warnings"])
    assert "postprocess" in line
    # sekcje niepodane w YAML nie są zgłaszane
    for absent in ("preprocess", "layout", "validation", "llm_cleanup", "ocr.", "output."):
        assert absent not in line


def test_cli_scan_explicit_false_validation_is_reported_as_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, _ = _cli_setup(tmp_path, monkeypatch)
    _write_yaml_profile(
        tmp_path, "bez-walidacji", {**_BARE_PROFILE, "validation": {"rerun_bad_pages": False}}
    )

    result = _run("scan", str(pdf), "-p", "bez-walidacji", "-o", str(tmp_path / "out"), "--json")

    assert result.exit_code == 0, result.output
    line = _unsupported_line(_json(result)["data"]["file"]["warnings"])
    assert "validation" in line and "postprocess" not in line


def test_cli_profile_without_optional_sections_has_no_unsupported_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Profil z YAML bez sekcji opcjonalnych: wartości domyślne modelu nie udają ustawień."""
    pdf, paddle, _ = _cli_setup(tmp_path, monkeypatch)
    _write_yaml_profile(tmp_path, "goly", dict(_BARE_PROFILE))

    scan = _run("scan", str(pdf), "-p", "goly", "-o", str(tmp_path / "out"), "--json")
    convert = _run(
        "convert",
        str(pdf),
        "-e",
        "scan-pipeline",
        "-p",
        "goly",
        "-o",
        str(tmp_path / "wynik.md"),
        "--json",
    )

    assert scan.exit_code == 0, scan.output
    assert _unsupported_line(_json(scan)["data"]["file"]["warnings"]) == ""
    assert convert.exit_code == 0, convert.output
    assert _unsupported_line(_json(convert)["data"]["files"][0]["warnings"]) == ""
    # wartości domyślne modelu profilu nadal docierają do silnika (CLI: model_dump())
    assert [call["dpi"] for call in paddle.calls] == [400, 400]
    assert not (tmp_path / "out" / "book.epub").exists()


def test_unsupported_profile_settings_explicit_false_sections() -> None:
    explicit = load_profile("fast").model_dump()
    assert "postprocess" not in profiles.unsupported_profile_settings(explicit)

    explicit["postprocess"] = profiles.Postprocess(fix_hyphenation=False).model_dump()
    explicit["validation"] = {"detect_low_confidence_pages": False}
    found = profiles.unsupported_profile_settings(explicit)

    assert "postprocess" in found and "validation" in found
    # `preprocess` z samymi `false` zgadza się z działaniem pipeline'u (nic nie robi) — bez uwagi
    only_false = {"preprocess": {"deskew": False, "denoise": False}}
    assert profiles.unsupported_profile_settings(only_false) == []


# ── (5) błąd zapisu w pipeline: `--json` nadal wskazuje faktycznie użytego dostawcę ──

WRITE_ERROR = "brak miejsca na urządzeniu"


class PagesOCR(ConversionEngine):
    """Atrapa OCR z zadanymi stronami: z ``md_pages`` (korekta wsadowa) albo bez (w pamięci)."""

    description = "atrapa OCR (zadane strony)"
    supports_ocr = True
    supports_llm = False
    requires_gpu = False

    def __init__(self, name: str, pages: list[str], *, write_pages: bool = True) -> None:
        self.name = name
        self._pages = pages
        self._write_pages = write_pages

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        if self._write_pages:
            md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
            md_pages.mkdir(parents=True, exist_ok=True)
            for index, text in enumerate(self._pages, 1):
                (md_pages / f"page_{index:04d}.md").write_text(text, encoding="utf-8")
        return ConversionResult(
            markdown="\n\n---\n\n".join(self._pages), engine_used=self.name, pages=len(self._pages)
        )


def _fail_book_md_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zapis wyniku po korekcie kończy się ``OSError`` (np. pełny dysk).

    ``convert -e scan-pipeline`` nie pisze już ``book.md`` — jedynym zapisem jest dokument
    ``-o`` (``_export_result``); ``scan`` dalej pisze ``book.md`` (``export_markdown``).
    """

    def _raise(*_args: object, **_kwargs: object) -> str:
        raise OSError(WRITE_ERROR)

    monkeypatch.setattr("pdf2md.scan.export.export_markdown", _raise)
    monkeypatch.setattr("pdf2md.cli.main._export_result", _raise)


def _convert_scan_json(pdf: Path, tmp_path: Path, *selection: str) -> Result:
    out = str(tmp_path / "wynik.md")
    return _run("convert", str(pdf), "-e", "scan-pipeline", *selection, "-o", out, "--json")


def _assert_io_error(result: Result) -> dict[str, Any]:
    assert result.exit_code == 1, result.output
    document = _json(result)
    assert document["ok"] is False and document["exit_code"] == 1
    entry = document["data"]["files"][0]
    assert entry["status"] == "error"
    assert entry["error"]["code"] == "io_error"
    assert WRITE_ERROR in entry["error"]["message"]
    data: dict[str, Any] = document["data"]
    return data


def test_cli_convert_scan_json_keeps_used_provider_when_pipeline_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenAI skorygował stronę, potem zapis `book.md` padł: `io_error`, a `llm` = OpenAI."""
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)
    _install_engines(
        monkeypatch,
        PagesOCR("PaddleOCR-VL", [PAGES[0]]),
        FakeOCR("Marker", available=False),
        ScanPipelineEngine(),
    )
    _fail_book_md_write(monkeypatch)

    result = _convert_scan_json(pdf, tmp_path, *_openai_selection(tmp_path, "flaga"))

    data = _assert_io_error(result)
    assert providers.openai.corrections == 1  # strona FAKTYCZNIE poszła do OpenAI
    assert providers.openai.models == [OPENAI_MODEL]
    assert data["llm"] == OPENAI_NAME
    assert data["llm_mode"] == "none"
    assert not (tmp_path / "wynik.md").exists()
    assert providers.ollama.log == []


def test_cli_convert_scan_json_keeps_null_provider_when_skipped_and_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Korekta pominięta + błąd zapisu → `llm: null`, także tuż po przebiegu z użytym OpenAI."""
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch, ollama_available=False)
    _fail_book_md_write(monkeypatch)

    # ten sam silnik w rejestrze: najpierw przebieg, w którym OpenAI faktycznie korygował
    used = _convert_scan_json(pdf, tmp_path, *_openai_selection(tmp_path, "flaga"))
    assert _assert_io_error(used)["llm"] == OPENAI_NAME

    unavailable = _convert_scan_json(pdf, tmp_path, "-p", "balanced")  # Ollama niedostępna
    disabled = _convert_scan_json(pdf, tmp_path, "-p", "balanced", "--llm", "none")

    assert _assert_io_error(unavailable)["llm"] is None
    assert _assert_io_error(disabled)["llm"] is None
    assert providers.ollama.corrections == 0
    assert providers.openai.corrections == len(PAGES)  # tylko pierwszy przebieg


def _fail_corrected_dir_mkdir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Utworzenie ``work/corrected/`` pada — korekta kończy się PRZED pierwszym wywołaniem LLM."""
    original = Path.mkdir

    def _mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == "corrected":
            raise OSError(WRITE_ERROR)
        original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _mkdir)


def test_cli_convert_scan_json_reports_no_provider_when_correction_fails_before_first_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Strony z tekstem i wskazany OpenAI, ale błąd przed pierwszą korektą → `llm: null`."""
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)
    assert all(page.strip() for page in PAGES)  # plan „strony do korekty” jest niepusty
    _fail_corrected_dir_mkdir(monkeypatch)

    result = _convert_scan_json(pdf, tmp_path, *_openai_selection(tmp_path, "flaga"))

    data = _assert_io_error(result)
    assert providers.openai.corrections == 0  # nic nie poszło do chmury…
    assert data["llm"] is None  # …więc wynik nie może jej raportować
    assert providers.ollama.log == []


def test_ollama_is_not_unloaded_when_correction_fails_before_first_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ten sam błąd z Ollamą: model nie był ładowany — ani korekty, ani zwolnienia."""
    transport = _real_ollama_setup(monkeypatch)
    _install_engines(
        monkeypatch, PagesOCR("PaddleOCR-VL", PAGES), FakeOCR("Marker", available=False)
    )
    _fail_corrected_dir_mkdir(monkeypatch)
    usage = CorrectionUsage()

    with pytest.raises(OSError, match=WRITE_ERROR):
        _convert(tmp_path, profile=_ollama_profile(), llm_usage=usage)

    assert usage.provider is None and not usage.started
    assert transport.bodies("/api/chat") == []
    assert transport.bodies("/api/generate") == []


def test_correction_usage_is_marked_only_by_actual_llm_call() -> None:
    """`CorrectionUsage` ustawia pierwsze faktyczne `provider.correct`, nie puste strony."""
    provider = Providers().openai
    usage = CorrectionUsage()

    assert correct_page("  \n", provider, usage) == "  \n"
    assert usage.provider is None and not usage.started

    correct_page(PAGES[0], provider, usage)
    assert usage.provider == OPENAI_NAME and usage.started
    assert provider.corrections == 1


# ── (6) Ollama: zwolnienie modelu dokładnie raz, tylko gdy korekta ruszyła ──


class FlakyOllamaTransport(OllamaTransport):
    """Transport z usterkami: błąd zwolnienia modelu i/albo błąd N-tej korekty (``/api/chat``)."""

    def __init__(self, *, fail_unload: bool = False, fail_chat_at: int = 0) -> None:
        super().__init__()
        self._fail_unload = fail_unload
        self._fail_chat_at = fail_chat_at

    def __call__(self, request: Any, *args: object, **kwargs: object) -> _FakeHttpResponse:
        response = super().__call__(request, *args, **kwargs)  # żądanie jest już zapisane
        path = self.requests[-1][0]
        if path == "/api/generate" and self._fail_unload:
            raise urllib.error.URLError("zwolnienie modelu nie powiodło się")
        if path == "/api/chat" and len(self.bodies("/api/chat")) == self._fail_chat_at:
            raise urllib.error.URLError("korekta przerwana")
        return response


def _fail_corrected_page_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zapis skorygowanej strony (``work/corrected/``) kończy się ``OSError``."""
    original = Path.write_text

    def _write_text(self: Path, *args: Any, **kwargs: Any) -> int:
        if self.parent.name == "corrected":
            raise OSError(WRITE_ERROR)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _write_text)


_UNLOAD = [{"model": NON_DEFAULT_MODEL, "keep_alive": 0}]
_BOTH_PATHS = pytest.mark.parametrize("write_pages", [True, False], ids=["wsadowo", "w-pamieci"])
_UNLOAD_OUTCOMES = pytest.mark.parametrize(
    "fail_unload", [False, True], ids=["zwolnienie-ok", "zwolnienie-pada"]
)


@_BOTH_PATHS
@_UNLOAD_OUTCOMES
def test_ollama_unloads_bound_model_once_when_write_fails_after_correction(
    fail_unload: bool, write_pages: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Korekta ruszyła, zapis padł: jedno zwolnienie związanego modelu, błąd zapisu nietknięty."""
    transport = _real_ollama_setup(monkeypatch, FlakyOllamaTransport(fail_unload=fail_unload))
    _install_engines(
        monkeypatch,
        PagesOCR("PaddleOCR-VL", PAGES, write_pages=write_pages),
        FakeOCR("Marker", available=False),
    )
    if write_pages:
        _fail_corrected_page_write(monkeypatch)  # zapis strony po pierwszej korekcie
    else:
        _fail_book_md_write(monkeypatch)  # w pamięci nie ma plików stron — pada `book.md`
    assert config.get_settings().ollama_model != NON_DEFAULT_MODEL

    with pytest.raises(OSError, match=WRITE_ERROR) as excinfo:
        _convert(tmp_path, profile=_ollama_profile())

    assert not isinstance(excinfo.value, urllib.error.URLError)  # błąd zwolnienia nie przykrywa
    chats = transport.bodies("/api/chat")
    assert chats and {body["model"] for body in chats} == {NON_DEFAULT_MODEL}
    assert len(chats) == (1 if write_pages else len(PAGES))
    assert transport.bodies("/api/generate") == _UNLOAD
    assert transport.requests[-1][0] == "/api/generate"


@_BOTH_PATHS
@_UNLOAD_OUTCOMES
def test_ollama_unloads_bound_model_once_when_correction_itself_fails(
    fail_unload: bool, write_pages: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Druga korekta pada: model załadowany pierwszą jest zwalniany raz, błąd korekty zostaje."""
    transport = _real_ollama_setup(
        monkeypatch, FlakyOllamaTransport(fail_unload=fail_unload, fail_chat_at=2)
    )
    _install_engines(
        monkeypatch,
        PagesOCR("PaddleOCR-VL", PAGES, write_pages=write_pages),
        FakeOCR("Marker", available=False),
    )

    with pytest.raises(urllib.error.URLError, match="korekta przerwana"):
        _convert(tmp_path, profile=_ollama_profile())

    assert len(transport.bodies("/api/chat")) == 2
    assert transport.bodies("/api/generate") == _UNLOAD
    assert transport.requests[-1][0] == "/api/generate"


@_BOTH_PATHS
def test_ollama_blank_pages_send_neither_chat_nor_unload(
    write_pages: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same puste strony: model nie był ładowany, więc nie ma ani korekty, ani zwolnienia."""
    transport = _real_ollama_setup(monkeypatch)
    _install_engines(
        monkeypatch,
        BlankPagesOCR("PaddleOCR-VL", write_pages=write_pages),
        FakeOCR("Marker", available=False),
    )

    result = _convert(tmp_path, profile=_ollama_profile(), allow_empty=True)

    assert result.metadata["llm_provider"] is None
    assert transport.bodies("/api/chat") == []
    assert transport.bodies("/api/generate") == []
    assert {path for path, _ in transport.requests} <= {"/api/tags"}  # tylko dostępność


@_BOTH_PATHS
def test_ollama_blank_page_among_text_pages_is_not_sent_and_unload_is_single(
    write_pages: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _real_ollama_setup(monkeypatch)
    pages = ["  \n", *PAGES, "\n"]
    _install_engines(
        monkeypatch,
        PagesOCR("PaddleOCR-VL", pages, write_pages=write_pages),
        FakeOCR("Marker", available=False),
    )

    _convert(tmp_path, profile=_ollama_profile())

    chats = transport.bodies("/api/chat")
    assert [body["messages"][-1]["content"] for body in chats] == PAGES
    assert transport.bodies("/api/generate") == _UNLOAD
    assert transport.requests[-1][0] == "/api/generate"
