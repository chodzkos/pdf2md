"""Testy trybu maszynowego CLI (E02): `--json`, kody wyjścia i błąd `empty_output`.

Wszystkie silniki są atrapami — bez sieci, GPU i prawdziwych modeli. Atrapa „bez OCR"
(`TextLayerEngine`) czyta wyłącznie warstwę tekstową PDF przez `pypdf` (zależność bazowa),
więc dla skanu `tests/fixtures/test_scan.pdf` uczciwie zwraca pusty Markdown.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pypdf
import pytest
from click.testing import CliRunner, Result
from PIL import Image

from pdf2md.cli.main import cli
from pdf2md.core import config, history
from pdf2md.core.converter import ConversionError
from pdf2md.core.registry import engine_registry
from pdf2md.detection.hardware import HardwareInfo
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.utils.logging import setup_logging as real_setup_logging

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SCAN_PDF = FIXTURES / "test_scan.pdf"
TEXT_PDF = FIXTURES / "test_text_1page.pdf"

#: Zamrożona koperta — identyczna dla każdej komendy i każdego wyniku (także błędu użycia).
ENVELOPE_KEYS = {"schema_version", "pdf2md_version", "command", "ok", "exit_code", "error", "data"}
ERROR_KEYS = {"code", "message"}

FILE_KEYS = {
    "input",
    "input_type",
    "pdf_type",
    "status",
    "output",
    "pages",
    "chars",
    "duration_s",
    "warnings",
    "error",
}
CONVERT_KEYS = {"engine", "llm", "llm_mode", "dry_run", "allow_empty", "plan", "files", "summary"}
CONVERT_SUMMARY_KEYS = {"total", "ok", "failed", "duration_s"}
PLAN_KEYS = {"engine_available", "tools"}
PLAN_TOOLS_KEYS = {"tesseract", "pandoc", "calibre", "ollama"}
SCAN_KEYS = {"engine", "profile", "allow_empty", "file", "chapters", "epub", "report"}
COMPARE_KEYS = {"input", "output_dir", "allow_empty", "engines", "skipped", "summary"}
COMPARE_ENGINE_KEYS = {
    "engine",
    "status",
    "output",
    "duration_s",
    "chars",
    "headings",
    "tables",
    "llm_score",
    "error",
}
COMPARE_SUMMARY_KEYS = {"total", "ok", "failed"}
ENGINE_ROW_KEYS = {
    "key",
    "name",
    "available",
    "status",
    "feasibility",
    "scope",
    "ocr",
    "gpu",
    "llm",
    "license",
    "min_vram_gb",
    "description",
    "hint",
}
ENGINE_STATUSES = {"available", "not_installed", "server_unreachable", "requires_linux"}
LLM_ROW_KEYS = {
    "key",
    "name",
    "available",
    "status",
    "model",
    "requires_api_key",
    "description",
}
LLM_STATUSES = {"ready", "missing_api_key", "unavailable", "not_configured", "not_checked"}
PROFILE_ROW_KEYS = {"name", "valid", "engine", "lang", "llm", "dpi", "ocr", "epub", "error"}
DOCTOR_KEYS = {"system", "gpu", "tools", "ollama", "local_llm", "engines", "api_keys"}
DOCTOR_SYSTEM_KEYS = {"os", "python", "platform"}
DOCTOR_GPU_KEYS = {
    "torch_available",
    "cuda_available",
    "cuda_usable",
    "cuda_version",
    "device",
    "vram_gb",
    "state",
    "summary",
}
DOCTOR_TOOLS_KEYS = {"tesseract", "poppler", "pandoc", "calibre"}
DOCTOR_TESSERACT_KEYS = {"available", "version", "languages"}
DOCTOR_OLLAMA_KEYS = {"available", "models", "model", "model_present"}
DOCTOR_LOCAL_LLM_KEYS = {
    "configured",
    "endpoint",
    "model",
    "api_key",
    "checked",
    "available",
    "models",
    "model_present",
    "error",
}
DOCTOR_API_KEYS = {"anthropic", "openai", "gemini", "local_llm"}


class FakeEngine(ConversionEngine):
    """Silnik-atrapa: stały Markdown, wyjątek albo szum na stdout."""

    def __init__(
        self,
        name: str,
        *,
        markdown: str = "# Tytuł\n\ntekst\n",
        available: bool = True,
        ocr: bool = False,
        raises: Exception | None = None,
        noise: str = "",
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.name = name
        self.description = "atrapa"
        self.supports_ocr = ocr
        self.supports_llm = False
        self.requires_gpu = False
        self._markdown = markdown
        self._available = available
        self._raises = raises
        self._noise = noise
        self._metadata = metadata or {}
        self.calls: list[tuple[str, dict[str, object]]] = []

    def is_available(self) -> bool:
        return self._available

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append((pdf_path, kwargs))
        if self._noise:
            print(self._noise)  # biblioteka silnika pisząca na stdout
        if self._raises is not None:
            raise self._raises
        return ConversionResult(
            markdown=self._markdown,
            engine_used=self.name,
            pages=1,
            metadata=dict(self._metadata),
        )


class TextLayerEngine(ConversionEngine):
    """Atrapa silnika BEZ OCR: zwraca tylko warstwę tekstową PDF (pypdf), jak PyMuPDF4LLM.

    Plik o nazwie zaczynającej się od ``boom`` wywołuje wyjątek silnika (scenariusz batch).
    """

    name = "TextLayer"
    description = "atrapa bez OCR"
    supports_ocr = False
    supports_llm = False

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        if Path(pdf_path).name.startswith("boom"):
            raise RuntimeError("silnik padł")
        reader = pypdf.PdfReader(pdf_path)
        text = "\n\n".join((page.extract_text() or "").strip() for page in reader.pages)
        return ConversionResult(markdown=text, engine_used=self.name, pages=len(reader.pages))


def _fake_dependencies() -> dict[str, Any]:
    return {
        "system": {"os": "Linux", "platform": "Linux-test", "python": "3.13"},
        "gpu": {
            "torch_available": False,
            "cuda_available": False,
            "cuda_usable": False,
            "device_name": "",
            "cuda_version": "",
        },
        "tesseract": {"available": True, "version": "5.3.0", "languages": ["eng", "pol"]},
        "poppler": True,
        "pandoc": False,
        "calibre": False,
        "ollama": {"available": True, "models": ["qwen3:14b", "gemma3:4b"]},
    }


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izoluje config, profile użytkownika, sondy środowiska i rejestr silników."""
    import pdf2md.engines  # noqa: F401 — rejestracja prawdziwych silników PRZED podmianą listy
    from pdf2md.scan import profiles

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr(profiles, "_USER_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(
        "pdf2md.llm.ollama_provider.OllamaProvider.is_available", lambda self: False
    )
    monkeypatch.setattr("pdf2md.cli.main.check_all", _fake_dependencies)
    monkeypatch.setattr(
        "pdf2md.cli.main.detect_hardware",
        lambda: HardwareInfo(state="no_gpu", name="", vram_gb=None, arch="", driver_cuda=""),
    )
    monkeypatch.setattr(engine_registry, "_engines", [TextLayerEngine()])
    return tmp_path


def _use_engines(monkeypatch: pytest.MonkeyPatch, *engines: ConversionEngine) -> None:
    monkeypatch.setattr(engine_registry, "_engines", list(engines))


def _copy(src: Path, dst: Path) -> Path:
    dst.write_bytes(src.read_bytes())
    return dst


def _run(*args: str) -> Result:
    return CliRunner().invoke(cli, list(args))


def _payload(result: Result) -> dict[str, Any]:
    """Cały stdout musi być DOKŁADNIE jednym dokumentem JSON (json.loads odrzuca dopiski)."""
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    assert set(payload) == ENVELOPE_KEYS
    assert payload["schema_version"] == 1
    assert isinstance(payload["pdf2md_version"], str)
    assert payload["exit_code"] == result.exit_code
    assert payload["ok"] is (result.exit_code == 0)
    if payload["ok"]:
        assert payload["error"] is None
    else:
        assert set(payload["error"]) == ERROR_KEYS
        assert isinstance(payload["error"]["code"], str)
        assert isinstance(payload["error"]["message"], str)
    return payload


def _assert_file_entry(entry: dict[str, Any]) -> None:
    assert set(entry) == FILE_KEYS
    assert entry["status"] in {"ok", "error", "planned"}
    assert isinstance(entry["warnings"], list)
    if entry["status"] == "error":
        assert set(entry["error"]) == ERROR_KEYS
    else:
        assert entry["error"] is None


# ── convert ──────────────────────────────────────────────────────────────────


def test_convert_json_success_schema(env: Path) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["command"] == "convert"
    data = payload["data"]
    assert set(data) == CONVERT_KEYS
    assert set(data["summary"]) == CONVERT_SUMMARY_KEYS
    assert data["engine"] == "TextLayer"
    assert data["llm"] is None
    assert data["llm_mode"] == "none"
    assert data["dry_run"] is False
    assert data["allow_empty"] is False
    assert data["plan"] is None
    assert data["summary"]["total"] == 1
    assert data["summary"]["ok"] == 1
    assert data["summary"]["failed"] == 0
    assert isinstance(data["summary"]["duration_s"], float)
    (entry,) = data["files"]
    _assert_file_entry(entry)
    output = env / "tekst.md"
    assert entry == {
        "input": str(pdf),
        "input_type": "pdf",
        "pdf_type": None,
        "status": "ok",
        "output": str(output),
        "pages": 1,
        "chars": len(output.read_text(encoding="utf-8")),
        "duration_s": entry["duration_s"],
        "warnings": [],
        "error": None,
    }
    assert isinstance(entry["duration_s"], float)
    assert "Gillan" in output.read_text(encoding="utf-8")


@pytest.mark.parametrize("with_neighbor", [True, False])
def test_convert_prefers_existing_bracketed_file(env: Path, with_neighbor: bool) -> None:
    pdf = _copy(TEXT_PDF, env / "r[1].pdf")
    if with_neighbor:
        _copy(FIXTURES / "test_text_3pages.pdf", env / "r1.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 0
    (entry,) = _payload(result)["data"]["files"]
    assert entry["input"] == str(pdf)
    assert entry["pages"] == 1
    assert "Gillan" in (env / "r[1].md").read_text(encoding="utf-8")
    assert not (env / "r1.md").exists()


@pytest.mark.parametrize("is_directory", [False, True])
def test_convert_expands_brackets_without_literal_file(env: Path, is_directory: bool) -> None:
    pattern = env / "r[1].pdf"
    if is_directory:
        pattern.mkdir()
    pdf = _copy(TEXT_PDF, env / "r1.pdf")

    result = _run("convert", str(pattern), "--engine", "textlayer", "--json")

    assert result.exit_code == 0
    (entry,) = _payload(result)["data"]["files"]
    assert entry["input"] == str(pdf)


@pytest.mark.skipif(os.name == "nt", reason="Wymaga uprawnień katalogów POSIX")
@pytest.mark.parametrize("directory", ["archiwum[1]", "archiwum*", "z"])
def test_convert_denied_path_stops_before_conversion(env: Path, directory: str) -> None:
    pdf = env / directory / "raport.pdf"
    pdf.parent.mkdir()
    _copy(TEXT_PDF, pdf)
    if directory == "z":
        first = _copy(TEXT_PDF, env / "a.pdf")
        inputs = [str(first), str(pdf.parent / "*.pdf")]
    else:
        neighbor = env / "archiwum1" / "raport.pdf"
        neighbor.parent.mkdir()
        _copy(FIXTURES / "test_text_3pages.pdf", neighbor)
        inputs = [str(pdf)]

    pdf.parent.chmod(0)
    try:
        if os.access(pdf.parent, os.X_OK):
            pytest.skip("Proces może przejść przez katalog mimo chmod 000")
        result = _run("convert", *inputs, "--engine", "textlayer", "--json")
    finally:
        pdf.parent.chmod(0o700)

    assert result.exit_code == 1, result.stdout
    error = _payload(result)["error"]
    assert error["code"] == "io_error"
    assert "Brak dostępu" in error["message"]
    assert inputs[-1] in error["message"]
    assert not list(env.rglob("*.md"))


@pytest.mark.skipif(os.name != "posix", reason="Wymaga uprawnień katalogów POSIX")
@pytest.mark.parametrize("json_mode", [True, False], ids=["json", "text"])
def test_convert_denied_plain_path_stops_before_conversion(
    env: Path, monkeypatch: pytest.MonkeyPatch, json_mode: bool
) -> None:
    monkeypatch.chdir(env)
    engine = FakeEngine("test")
    _use_engines(monkeypatch, engine)
    _copy(TEXT_PDF, env / "r.pdf")
    blocked = env / "z"
    blocked.mkdir()
    _copy(TEXT_PDF, blocked / "q.pdf")

    blocked.chmod(0)
    try:
        if os.access(blocked, os.X_OK):
            pytest.skip("Proces może przejść przez katalog mimo chmod 000")
        flags = ["--json"] if json_mode else []
        result = _run("convert", "r.pdf", "z/q.pdf", "--engine", "test", *flags)
    finally:
        blocked.chmod(0o700)

    assert result.exit_code == 1
    message = "Brak dostępu do ścieżki wejściowej: z/q.pdf"
    if json_mode:
        assert _payload(result)["error"] == {"code": "io_error", "message": message}
    assert message in result.stderr
    assert "Traceback" not in result.output
    assert engine.calls == []
    assert not list(env.rglob("*.md"))


@pytest.mark.skipif(os.name != "posix", reason="Wymaga uprawnień katalogów POSIX")
def test_convert_denied_listing_stops_before_conversion(env: Path) -> None:
    first = _copy(TEXT_PDF, env / "r1.pdf")
    blocked = env / "z"
    blocked.mkdir()
    second = _copy(TEXT_PDF, blocked / "r2.pdf")
    pattern = str(blocked / "*.pdf")

    blocked.chmod(0o111)
    try:
        if os.access(blocked, os.R_OK):
            pytest.skip("Proces może odczytać katalog mimo chmod 0111")
        assert second.read_bytes() == first.read_bytes()
        with pytest.raises(PermissionError):
            os.listdir(blocked)
        result = _run("convert", str(first), pattern, "--engine", "textlayer", "--json")
    finally:
        blocked.chmod(0o700)

    assert result.exit_code == 1, result.stdout
    error = _payload(result)["error"]
    assert error["code"] == "io_error"
    assert pattern in error["message"]
    assert not list(env.rglob("*.md"))


def test_convert_lists_glob_directory_once(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _copy(TEXT_PDF, env / "r1.pdf")
    directory = env / "z"
    directory.mkdir()
    second = _copy(TEXT_PDF, directory / "extra.pdf")
    listings = 0

    # glob używa scandir. Po pierwszym odczycie znika prawo do listowania, nie do plików.
    def list_once(original: Any) -> Any:
        def guarded(path: Any = ".") -> Any:
            nonlocal listings
            if str(path) == str(directory):
                listings += 1
                if listings > 1:
                    raise PermissionError(errno.EACCES, "Permission denied", path)
            return original(path)

        return guarded

    monkeypatch.setattr(os, "listdir", list_once(os.listdir))
    monkeypatch.setattr(os, "scandir", list_once(os.scandir))
    result = _run("convert", str(first), str(directory / "*.pdf"), "-e", "textlayer", "--json")

    assert result.exit_code == 0, result.stdout
    data = _payload(result)["data"]
    assert data["summary"]["total"] == 2
    assert [entry["input"] for entry in data["files"]] == [str(first), str(second)]
    assert first.with_suffix(".md").is_file() and second.with_suffix(".md").is_file()
    assert listings == 1


@pytest.mark.parametrize("missing", [True, False])
def test_convert_ignores_unmatched_glob(env: Path, missing: bool) -> None:
    first = _copy(TEXT_PDF, env / "r1.pdf")
    directory = env / "z"
    if not missing:
        directory.mkdir()
        _copy(TEXT_PDF, directory / ".hidden.pdf")

    result = _run("convert", str(first), str(directory / "*.pdf"), "-e", "textlayer", "--json")

    assert result.exit_code == 0, result.stdout
    (entry,) = _payload(result)["data"]["files"]
    assert entry["input"] == str(first)
    assert first.with_suffix(".md").is_file()


@pytest.mark.skipif(os.name != "posix", reason="Wymaga uprawnień katalogów POSIX")
@pytest.mark.parametrize("loop", [False, True])
def test_convert_skips_glob_below_inaccessible_directory(env: Path, loop: bool) -> None:
    pdf = _copy(TEXT_PDF, env / "r1.pdf")
    blocked = env / "z"
    if loop:
        blocked.symlink_to(blocked)
    else:
        blocked.mkdir(mode=0)
    try:
        if os.access(blocked, os.X_OK):
            pytest.skip("Proces może przejść przez katalog mimo chmod 000")
        result = _run("convert", str(pdf), str(blocked / "*/x.pdf"), "-e", "textlayer", "--json")
    finally:
        if not loop:
            blocked.chmod(0o700)

    assert result.exit_code == 0, result.stdout
    (entry,) = _payload(result)["data"]["files"]
    assert entry["input"] == str(pdf)
    assert pdf.with_suffix(".md").is_file()


@pytest.mark.skipif(os.name != "posix", reason="Wymaga uprawnień katalogów POSIX")
def test_convert_glob_skips_inaccessible_neighbor(env: Path) -> None:
    (env / "a" / "dane").mkdir(parents=True)
    pdf = _copy(TEXT_PDF, env / "a" / "dane" / "a.pdf")
    blocked = env / "b"
    blocked.mkdir()
    blocked.chmod(0o600)
    try:
        if os.access(blocked, os.X_OK):
            pytest.skip("Proces może przejść przez katalog mimo chmod 0600")
        result = _run("convert", str(env / "*/dane/*.pdf"), "-e", "textlayer", "--json")
    finally:
        blocked.chmod(0o700)

    assert result.exit_code == 0, result.stdout
    (entry,) = _payload(result)["data"]["files"]
    assert entry["input"] == str(pdf)
    assert pdf.with_suffix(".md").is_file()


@pytest.mark.skipif(os.name == "nt", reason="Tworzenie dowiązań w Windows wymaga uprawnień")
@pytest.mark.parametrize(
    "target",
    ["r[1].pdf", "brak.pdf", "r1.pdf/dawny", "x" * 256],
    ids=["loop", "broken", "file", "long"],
)
def test_convert_invalid_symlink_does_not_select_neighbor(env: Path, target: str) -> None:
    pdf = env / "r[1].pdf"
    pdf.symlink_to(target)
    _copy(TEXT_PDF, env / "r1.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 1, result.stdout
    error = _payload(result)["error"]
    assert error["code"] == "io_error"
    assert str(pdf) in error["message"]
    assert not list(env.rglob("*.md"))


def test_convert_stat_error_does_not_select_neighbor(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _copy(TEXT_PDF, env / "r[1].pdf")
    _copy(FIXTURES / "test_text_3pages.pdf", env / "r1.pdf")
    original_stat = os.stat

    def failing_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if str(path) == str(pdf):
            raise OSError(errno.EIO, "Input/output error", path)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", failing_stat)
    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 1, result.stdout
    error = _payload(result)["error"]
    assert error["code"] == "io_error"
    assert str(pdf) in error["message"]
    assert not list(env.rglob("*.md"))


@pytest.mark.parametrize("suffix", ["*.pdf", "dir/*.pdf"], ids=["file", "directory"])
def test_convert_skips_glob_too_long_to_stat(env: Path, suffix: str) -> None:
    pdf = _copy(TEXT_PDF, env / "a.pdf")
    pattern = env / ("x" * 256 + suffix)

    result = _run("convert", str(pdf), str(pattern), "--engine", "textlayer", "--json")

    assert result.exit_code == 0
    (entry,) = _payload(result)["data"]["files"]
    assert entry["input"] == str(pdf)
    assert pdf.with_suffix(".md").is_file()


@pytest.fixture()
def windows_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    # Włącz rozwijanie sys.argv także w Click, bez zmiany os.name dla pathlib i pytest.
    monkeypatch.setattr("click.core.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setattr("pdf2md.cli.main._WINDOWS", True)


@pytest.mark.usefixtures("windows_argv")
@pytest.mark.parametrize(
    ("command", "param"),
    [("scan", "pdf"), ("compare", "file"), ("forms", "file"), ("ocr-pdf", "input_pdf")],
)
@pytest.mark.parametrize("prefix", [[], ["--"]])
def test_windows_single_file_preserves_brackets(
    env: Path, monkeypatch: pytest.MonkeyPatch, command: str, param: str, prefix: list[str]
) -> None:
    folder = env / "docs"
    folder.mkdir()
    pdf = _copy(TEXT_PDF, folder / "r[1].pdf")
    _copy(TEXT_PDF, folder / "r1.pdf")
    monkeypatch.setenv("HOME", str(env))
    monkeypatch.setenv("USERPROFILE", str(env))
    monkeypatch.setenv("PDF_DIR", folder.name)
    options = ["-o", "out.pdf"] if command == "ocr-pdf" else []
    monkeypatch.setattr("sys.argv", ["pdf2md", *prefix, command, "~/$PDF_DIR/r[1].pdf", *options])
    # Sprawdź argument po parsowaniu przez Click, bez uruchamiania silników.
    monkeypatch.setattr(cli.commands[command], "callback", lambda **kwargs: Path(kwargs[param]))

    assert cli(standalone_mode=False) == pdf


@pytest.mark.usefixtures("windows_argv")
@pytest.mark.parametrize("command", [["convert"], ["--", "convert"]])
def test_convert_windows_argv_preserves_brackets(
    env: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    # CliRunner przekazuje gotową listę argumentów, więc omija rozwijanie sys.argv przez Click.
    pdf = _copy(TEXT_PDF, env / "r[1].pdf")
    _copy(TEXT_PDF, env / "r1.pdf")
    monkeypatch.setenv("PDF_DIR", str(env))
    monkeypatch.setattr("sys.argv", ["pdf2md", *command, "$PDF_DIR/r[1].pdf", "-e", "textlayer"])

    cli(standalone_mode=False)

    assert pdf.with_suffix(".md").is_file()
    assert not (env / "r1.md").exists()


@pytest.mark.usefixtures("windows_argv")
@pytest.mark.parametrize("option", ["-o", "--output-dir"])
def test_convert_windows_preserves_output_brackets(
    env: Path, monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    pdf = _copy(TEXT_PDF, env / "r.pdf")
    output = env / "out[1]"
    (env / "out1").mkdir()
    args = ["pdf2md", "convert", str(pdf), "-e", "textlayer", option, str(output)]
    monkeypatch.setattr("sys.argv", args)

    cli(standalone_mode=False)

    assert (output / "r.md").is_file()
    assert not (env / "out1" / "r.md").exists()


@pytest.mark.usefixtures("windows_argv")
@pytest.mark.parametrize("positional", [True, False])
def test_convert_windows_expansion_disabled(
    env: Path, monkeypatch: pytest.MonkeyPatch, positional: bool
) -> None:
    pdf = _copy(TEXT_PDF, env / "$PDFCASE.pdf")
    neighbor = _copy(FIXTURES / "test_text_3pages.pdf", env / "neighbour.pdf")
    monkeypatch.setenv("PDFCASE", "neighbour")
    monkeypatch.setattr("sys.argv", ["pdf2md", "convert", str(pdf), "-e", "textlayer"])

    if positional:
        cli.main(None, None, None, False, False)
    else:
        cli.main(standalone_mode=False, windows_expand_args=False)

    assert pdf.with_suffix(".md").is_file()
    assert not neighbor.with_suffix(".md").exists()


@pytest.mark.usefixtures("windows_argv")
@pytest.mark.parametrize("mode", ["default", "disabled", "explicit"])
def test_convert_windows_recursive_glob(
    env: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    (env / "a" / "b").mkdir(parents=True)
    _copy(TEXT_PDF, env / "a" / "one.pdf")
    _copy(TEXT_PDF, env / "a" / "b" / "two.pdf")
    args = ["convert", str(env / "**" / "*.pdf"), "-e", "textlayer"]
    monkeypatch.setattr("sys.argv", ["pdf2md", *args])

    cli.main(
        args=args if mode == "explicit" else None,
        standalone_mode=False,
        windows_expand_args=mode != "disabled",
    )

    assert (env / "a" / "one.md").is_file()
    assert (env / "a" / "b" / "two.md").is_file() == (mode == "default")


def test_convert_expands_pdf_glob(env: Path) -> None:
    first = _copy(TEXT_PDF, env / "r1.pdf")
    second = _copy(TEXT_PDF, env / "r[1].pdf")

    result = _run("convert", str(env / "*.pdf"), "--engine", "textlayer", "--json")

    assert result.exit_code == 0
    files = _payload(result)["data"]["files"]
    assert [entry["input"] for entry in files] == [str(first), str(second)]


def test_convert_scan_without_ocr_is_empty_output_exit_1(env: Path) -> None:
    """Definicja ukończenia E02: skan + silnik bez OCR → kod 1 i `empty_output`."""
    pdf = _copy(SCAN_PDF, env / "skan.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "conversion_failed"
    (entry,) = payload["data"]["files"]
    _assert_file_entry(entry)
    assert entry["status"] == "error"
    assert entry["error"]["code"] == "empty_output"
    assert entry["output"] is None
    assert entry["chars"] == 0
    assert payload["data"]["summary"]["failed"] == 1
    assert not (env / "skan.md").exists()  # wadliwy wynik nie jest zapisywany
    assert "empty_output" in result.stderr  # błąd nie jest przemilczany na stderr


def test_convert_scan_without_ocr_text_mode_exit_1(env: Path) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer")

    assert result.exit_code == 1
    assert "empty_output" in result.output
    assert "Pliki: 0/1" in result.output  # raport tekstowy zachowany
    assert not (env / "skan.md").exists()


def test_convert_allow_empty_writes_empty_result(env: Path) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--allow-empty", "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["data"]["allow_empty"] is True
    (entry,) = payload["data"]["files"]
    assert entry["status"] == "ok"
    assert entry["error"] is None
    assert entry["chars"] == 0
    assert any("empty_output" in warning for warning in entry["warnings"])
    assert (env / "skan.md").read_text(encoding="utf-8").strip() == ""


def test_convert_empty_output_does_not_overwrite_existing_result(env: Path) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    previous = env / "skan.md"
    previous.write_text("# poprzedni dobry wynik\n", encoding="utf-8")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 1
    assert previous.read_text(encoding="utf-8") == "# poprzedni dobry wynik\n"


def test_convert_empty_output_skips_image_extraction(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Referencje obrazów nie mogą „zamaskować" pustego wyniku silnika."""
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    called: list[object] = []
    monkeypatch.setattr("pdf2md.cli.main.extract_pdf_images", lambda *a, **k: called.append(a))

    result = _run("convert", str(pdf), "--engine", "textlayer", "--extract-images", "--json")

    assert result.exit_code == 1
    assert _payload(result)["data"]["files"][0]["error"]["code"] == "empty_output"
    assert called == []


def test_convert_batch_mixed_results(env: Path) -> None:
    ok = _copy(TEXT_PDF, env / "tekst.pdf")
    empty = _copy(SCAN_PDF, env / "skan.pdf")
    boom = _copy(TEXT_PDF, env / "boom.pdf")
    out_dir = env / "out"

    result = _run(
        "convert",
        str(ok),
        str(empty),
        str(boom),
        "--engine",
        "textlayer",
        "--output-dir",
        str(out_dir),
        "--json",
    )

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "conversion_failed"
    data = payload["data"]
    assert [entry["input"] for entry in data["files"]] == [str(ok), str(empty), str(boom)]
    for entry in data["files"]:
        _assert_file_entry(entry)
    assert [entry["status"] for entry in data["files"]] == ["ok", "error", "error"]
    assert data["files"][0]["output"] == str(out_dir / "tekst.md")
    assert data["files"][1]["error"]["code"] == "empty_output"
    assert data["files"][2]["error"]["code"] == "engine_error"
    assert "silnik padł" in data["files"][2]["error"]["message"]
    assert data["summary"]["total"] == 3
    assert data["summary"]["ok"] == 1
    assert data["summary"]["failed"] == 2
    assert sorted(path.name for path in out_dir.iterdir()) == ["tekst.md"]


def test_convert_batch_all_ok_exit_0(env: Path) -> None:
    first = _copy(TEXT_PDF, env / "a.pdf")
    second = _copy(TEXT_PDF, env / "b.pdf")

    result = _run("convert", str(first), str(second), "--engine", "textlayer", "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["data"]["summary"]["total"] == 2
    assert payload["data"]["summary"]["ok"] == 2
    assert payload["data"]["summary"]["failed"] == 0


def _same_name_inputs(
    env: Path, first_name: str = "r.pdf", second_name: str = "r.pdf"
) -> tuple[Path, Path]:
    (env / "x").mkdir()
    (env / "y").mkdir()
    return _copy(TEXT_PDF, env / "x" / first_name), _copy(TEXT_PDF, env / "y" / second_name)


def _assert_output_collision(result: Result, engine: FakeEngine, *paths: Path | str) -> None:
    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["error"]["code"] == "usage_error"
    assert payload["data"] is None
    for path in paths:
        assert str(path) in payload["error"]["message"]
    assert engine.calls == []


@pytest.mark.parametrize("option", ["--output-dir", "-o"])
@pytest.mark.parametrize("mode", ["fresh", "existing", "dry-run"])
def test_convert_same_output_name_is_usage_error(
    env: Path, monkeypatch: pytest.MonkeyPatch, option: str, mode: str
) -> None:
    first, second = _same_name_inputs(env)
    # Plik bez kolizji na początku listy też nie może zostać skonwertowany.
    other = _copy(TEXT_PDF, env / "a.pdf")
    out_dir = env / "out"
    if mode == "existing":
        out_dir.mkdir()
        (out_dir / "r.md").write_text("stary wynik", encoding="utf-8")
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)
    inputs = [str(other), str(first), str(second)]
    args = ["convert", *inputs, "-e", "atrapa", option, str(out_dir), "--json"]
    if mode == "dry-run":
        args.append("--dry-run")

    result = _run(*args)

    _assert_output_collision(result, engine, first, second, out_dir / "r.md")
    if mode == "existing":
        assert [path.name for path in out_dir.iterdir()] == ["r.md"]
        assert (out_dir / "r.md").read_text(encoding="utf-8") == "stary wynik"
    else:
        assert not out_dir.exists()


def test_convert_collision_redacts_password_in_text_mode(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hasło z --password wklejone w nazwy plików nie trafia do tekstowego błędu kolizji."""
    name = f"raport-{SECRET_PASSWORD}.pdf"
    first, second = _same_name_inputs(env, first_name=name, second_name=name)
    out_dir = env / "out"
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)
    # Prawdziwe logowanie: kolizja nie może zostawić logs/ w katalogu roboczym.
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", real_setup_logging)
    monkeypatch.chdir(env)
    before = set(env.rglob("*"))

    options = ("-e", "atrapa", "-o", str(out_dir), "--password", SECRET_PASSWORD)
    result = _run("convert", str(first), str(second), *options)

    assert result.exit_code == 2
    assert result.stdout == ""  # tryb tekstowy: błąd na stderr, bez JSON na stdout
    target = out_dir / "raport-***.md"
    expected = f"Pliki {first} i {second} mają ten sam plik wynikowy: {target}"
    assert expected.replace(SECRET_PASSWORD, "***") in result.stderr
    assert SECRET_PASSWORD not in result.output
    assert set(env.rglob("*")) == before  # żadnego zapisu: ani out/, ani logs/, ani configu
    assert not history.history_db_path().exists()
    assert engine.calls == []


def test_convert_same_stem_without_output_option_is_usage_error(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ścieżka względna i bezwzględna wskazują ten sam plik wynikowy skan.md.
    docs = env / "docs"
    docs.mkdir()
    _copy(SCAN_PDF, docs / "skan.pdf")
    image = docs / "skan.jpg"
    Image.new("RGB", (64, 64), "white").save(image)
    old = docs / "skan.md"
    old.write_text("stary wynik", encoding="utf-8")
    engine = FakeEngine("Atrapa", ocr=True)
    _use_engines(monkeypatch, engine)
    # Prawdziwe logowanie: kolizja nie może zostawić logs/ w katalogu roboczym.
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", real_setup_logging)
    monkeypatch.chdir(docs)

    result = _run("convert", "skan.pdf", str(image), "-e", "atrapa", "--json")

    _assert_output_collision(result, engine, "skan.pdf", image, image.with_suffix(".md"))
    assert old.read_text(encoding="utf-8") == "stary wynik"
    # Żadnego zapisu: ani logs/ obok plików, ani domyślnego configu, ani bazy historii.
    assert sorted(path.name for path in docs.iterdir()) == ["skan.jpg", "skan.md", "skan.pdf"]
    assert sorted(path.name for path in env.iterdir()) == ["docs"]
    assert not history.history_db_path().exists()


@pytest.mark.skipif(os.name == "nt", reason="Tworzenie dowiązań w Windows wymaga uprawnień")
def test_convert_same_output_through_directory_symlink(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (env / "x").mkdir()
    (env / "alias").symlink_to(env / "x", target_is_directory=True)
    pdf = _copy(TEXT_PDF, env / "x" / "r.pdf")
    image = env / "alias" / "r.jpg"
    Image.new("RGB", (64, 64), "white").save(image)
    engine = FakeEngine("Atrapa", ocr=True)
    _use_engines(monkeypatch, engine)

    result = _run("convert", str(pdf), str(image), "-e", "atrapa", "--json")

    _assert_output_collision(result, engine, pdf, image, image.with_suffix(".md"))
    assert sorted(path.name for path in (env / "x").iterdir()) == ["r.jpg", "r.pdf"]


POSIX_SYMLINKS = pytest.mark.skipif(os.name != "posix", reason="Wymaga dowiązań i trybów POSIX")


@POSIX_SYMLINKS
@pytest.mark.parametrize("target_name", ["publikacja.md", "publikacja.txt"])
def test_convert_output_symlink_updates_target_and_keeps_link(
    env: Path, monkeypatch: pytest.MonkeyPatch, target_name: str
) -> None:
    """-o wskazuje dowiązanie: nowa treść trafia do pliku docelowego, dowiązanie zostaje (#172)."""
    pdf = _copy(TEXT_PDF, env / "a.pdf")
    target = env / target_name
    target.write_text("STARA\n", encoding="utf-8")
    target.chmod(0o640)
    link = env / "wynik.md"
    link.symlink_to(target_name)  # dowiązanie względne
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)

    with target.open("rb") as previous:
        result = _run("convert", str(pdf), "-e", "atrapa", "-o", str(link), "--json")
        assert previous.read() == b"STARA\n"  # atomowa podmiana, nie zapis w miejscu

    assert result.exit_code == 0, result.stderr
    (entry,) = _payload(result)["data"]["files"]
    assert entry["status"] == "ok"
    assert entry["output"] == str(link)  # użytkownik widzi podaną ścieżkę
    assert link.is_symlink()
    assert os.readlink(link) == target_name
    # Format według podanej nazwy (.md), także gdy cel ma inne rozszerzenie.
    assert target.read_text(encoding="utf-8") == "# Tytuł\n\ntekst\n"
    assert target.stat().st_mode & 0o777 == 0o640
    assert not list(env.glob(".pdf2md_stage_*"))


@POSIX_SYMLINKS
def test_convert_output_symlink_epub_is_atomic(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(TEXT_PDF, env / "a.pdf")
    target = env / "publikacja.bin"
    target.write_bytes(b"STARA")
    link = env / "wynik.epub"
    link.symlink_to(target.name)
    _use_engines(monkeypatch, FakeEngine("Atrapa"))

    def export(markdown: str, path: Path, *, source_dir: Path, title: str | None) -> Path:
        # Zewnętrzny eksporter rozpoznaje format po nazwie i sam nie zapisuje atomowo.
        assert path.suffix == ".epub"
        path.write_bytes(b"EPUB")
        return path

    monkeypatch.setattr(
        "pdf2md.cli.main.build_epub_exporter", lambda _: SimpleNamespace(export=export)
    )
    with target.open("rb") as previous:
        result = _run("convert", str(pdf), "-e", "atrapa", "-o", str(link), "--json")
        assert previous.read() == b"STARA"

    assert result.exit_code == 0, result.stderr
    assert link.is_symlink()
    assert target.read_bytes() == b"EPUB"


@POSIX_SYMLINKS
@pytest.mark.parametrize("target_name", ["publikacja.md", "nowy/publikacja.md"])
def test_convert_output_broken_symlink_creates_target(
    env: Path, monkeypatch: pytest.MonkeyPatch, target_name: str
) -> None:
    pdf = _copy(TEXT_PDF, env / "a.pdf")
    link = env / "wynik.md"
    link.symlink_to(target_name)
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)

    result = _run("convert", str(pdf), "-e", "atrapa", "-o", str(link), "--json")

    assert result.exit_code == 0, result.stderr
    assert _payload(result)["data"]["files"][0]["output"] == str(link)
    assert link.is_symlink()
    assert os.readlink(link) == target_name
    assert (env / target_name).read_text(encoding="utf-8") == "# Tytuł\n\ntekst\n"


@POSIX_SYMLINKS
@pytest.mark.parametrize(
    ("target_exists", "blocked_by_file"),
    [(True, False), (False, False), (True, True)],
    ids=["missing-dir-existing-target", "missing-dir-missing-target", "file-existing-target"],
)
def test_convert_output_symlink_through_non_directory_is_usage_error(
    env: Path, monkeypatch: pytest.MonkeyPatch, target_exists: bool, blocked_by_file: bool
) -> None:
    """Cel `brak/../cel.md` nie istnieje dla systemu, gdy `brak` nie jest katalogiem (#172)."""
    pdf = _copy(TEXT_PDF, env / "a.pdf")
    target = env / "cel.md"
    if target_exists:
        target.write_text("STARA\n", encoding="utf-8")
    blocker = env / "brak"
    if blocked_by_file:
        blocker.write_text("PLIK\n", encoding="utf-8")
    link = env / "wynik.md"
    link.symlink_to("brak/../cel.md")
    before = sorted(path.name for path in env.iterdir())
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)

    result = _run("convert", str(pdf), "-e", "atrapa", "-o", str(link), "--json")

    assert result.exit_code == 2, result.stdout
    payload = _payload(result)
    assert payload["error"]["code"] == "usage_error"
    assert payload["data"] is None
    assert engine.calls == []
    assert link.is_symlink()
    assert os.readlink(link) == "brak/../cel.md"
    if target_exists:
        assert target.read_text(encoding="utf-8") == "STARA\n"
    if blocked_by_file:
        assert blocker.read_text(encoding="utf-8") == "PLIK\n"
    assert sorted(path.name for path in env.iterdir()) == before


@POSIX_SYMLINKS
@pytest.mark.parametrize("dry_run", [False, True], ids=["convert", "dry-run"])
def test_convert_same_output_through_file_symlink_is_usage_error(
    env: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    first = _copy(TEXT_PDF, env / "a.pdf")
    second = _copy(TEXT_PDF, env / "b.pdf")
    out_dir = env / "out"
    out_dir.mkdir()
    (out_dir / "b.md").write_text("stary wynik", encoding="utf-8")
    (out_dir / "a.md").symlink_to("b.md")
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)
    args = ["convert", str(first), str(second), "-e", "atrapa", "-o", str(out_dir), "--json"]
    if dry_run:
        args.append("--dry-run")

    result = _run(*args)

    _assert_output_collision(result, engine, first, second, out_dir / "b.md")
    assert os.readlink(out_dir / "a.md") == "b.md"
    assert (out_dir / "b.md").read_text(encoding="utf-8") == "stary wynik"
    assert sorted(path.name for path in out_dir.iterdir()) == ["a.md", "b.md"]


@POSIX_SYMLINKS
@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_convert_output_symlink_to_input_is_usage_error(
    env: Path, monkeypatch: pytest.MonkeyPatch, batch: bool
) -> None:
    """Dowiązanie wyniku prowadzące do wejściowego PDF-a nie może go zniszczyć."""
    pdf = _copy(TEXT_PDF, env / "a.pdf")
    original = pdf.read_bytes()
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)
    if batch:
        other = _copy(TEXT_PDF, env / "b.pdf")
        out_dir = env / "out"
        out_dir.mkdir()
        link = out_dir / "b.md"
        link.symlink_to("../a.pdf")
        args = ["convert", str(pdf), str(other), "-e", "atrapa", "-o", str(out_dir), "--json"]
    else:
        link = env / "wynik.md"
        link.symlink_to("a.pdf")
        args = ["convert", str(pdf), "-e", "atrapa", "-o", str(link), "--json"]

    result = _run(*args)

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["error"]["code"] == "usage_error"
    assert str(pdf) in payload["error"]["message"]
    assert engine.calls == []
    assert pdf.read_bytes() == original
    assert link.is_symlink()
    assert not list(env.rglob("a.md"))


@POSIX_SYMLINKS
@pytest.mark.parametrize("chain", [False, True], ids=["self", "chain"])
def test_convert_output_symlink_loop_is_usage_error(
    env: Path, monkeypatch: pytest.MonkeyPatch, chain: bool
) -> None:
    pdf = _copy(TEXT_PDF, env / "a.pdf")
    link = env / "wynik.md"
    if chain:
        link.symlink_to("drugi.md")
        (env / "drugi.md").symlink_to("wynik.md")
    else:
        link.symlink_to("wynik.md")
    links = {path.name: os.readlink(path) for path in env.iterdir() if path.is_symlink()}
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)

    result = _run("convert", str(pdf), "-e", "atrapa", "-o", str(link), "--json")

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["error"]["code"] == "usage_error"
    assert str(link) in payload["error"]["message"]
    assert engine.calls == []
    assert {path.name: os.readlink(path) for path in env.iterdir() if path.is_symlink()} == links
    assert sorted(path.name for path in env.iterdir()) == sorted(["a.pdf", *links])


@POSIX_SYMLINKS
@pytest.mark.parametrize("option", [None, "--output-dir", "-o"], ids=["beside", "output-dir", "o"])
def test_convert_automatic_output_symlink_outside_directory_is_usage_error(
    env: Path, monkeypatch: pytest.MonkeyPatch, option: str | None
) -> None:
    """Automatyczna nazwa wyniku nie może po cichu nadpisać pliku spoza katalogu (#172)."""
    archive = env / "archiwum"  # rozpakowane archiwum z podrzuconym dowiązaniem
    archive.mkdir()
    pdf = _copy(TEXT_PDF, archive / "raport.pdf")
    target = env / "notatki.md"
    target.write_text("WAŻNE\n", encoding="utf-8")
    link = archive / "raport.md"
    link.symlink_to("../notatki.md")  # dowiązanie względne poza katalog
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)
    # Wybrany najwyżej katalog: nazwa raport.md pozostaje automatyczna.
    output = [option, str(archive)] if option else []

    result = _run("convert", str(pdf), "-e", "atrapa", *output, "--json")

    assert result.exit_code == 2, result.stdout
    payload = _payload(result)
    assert payload["error"]["code"] == "usage_error"
    assert payload["data"] is None
    message = payload["error"]["message"]
    assert str(link) in message
    # Podpowiedź jawnego -o; katalog tymczasowy pytest sam zawiera „-o”, więc go pomiń.
    assert "-o" in message.replace(str(env), "")
    assert engine.calls == []
    assert link.is_symlink()
    assert os.readlink(link) == "../notatki.md"
    assert target.read_text(encoding="utf-8") == "WAŻNE\n"
    assert sorted(path.name for path in archive.iterdir()) == ["raport.md", "raport.pdf"]
    assert sorted(path.name for path in env.iterdir()) == ["archiwum", "notatki.md"]


@pytest.mark.parametrize(
    ("system", "first_name", "second_name", "collides"),
    [
        ("Windows", "r.pdf", "R.PDF", True),
        ("Darwin", "r.pdf", "R.PDF", True),
        ("Linux", "r.pdf", "R.PDF", False),
        # Windows nie utożsamia „ß” z „ss” (inaczej niż str.casefold) — to dwa osobne pliki.
        ("Windows", "Straße.pdf", "Strasse.pdf", False),
    ],
    ids=["windows-case", "darwin-case", "linux-case", "windows-sharp-s"],
)
def test_convert_output_name_case_follows_system(
    env: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    first_name: str,
    second_name: str,
    collides: bool,
) -> None:
    first, second = _same_name_inputs(env, first_name=first_name, second_name=second_name)
    out_dir = env / "out"
    outputs = [out_dir / Path(name).with_suffix(".md") for name in (first_name, second_name)]
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)
    monkeypatch.setattr("pdf2md.cli.main.platform.system", lambda: system)
    monkeypatch.setattr(
        "pdf2md.cli.main.detect_pdf_type", lambda path: {"type": "native", "pages": 1}
    )

    # Dry-run: bez zapisu, więc wynik nie zależy od systemu plików maszyny testowej.
    options = ("-e", "atrapa", "-o", str(out_dir), "--dry-run", "--json")
    result = _run("convert", str(first), str(second), *options)

    if collides:
        _assert_output_collision(result, engine, first, second, outputs[1])
    else:
        assert result.exit_code == 0, result.stderr
        files = _payload(result)["data"]["files"]
        assert [entry["output"] for entry in files] == [str(path) for path in outputs]
    assert not out_dir.exists()


def test_convert_output_name_unicode_form_collides_on_darwin(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # „café” z literą złożoną (NFC) i z osobnym akcentem (NFD): na macOS to ten sam plik.
    composed, decomposed = "café.pdf", "cafe\u0301.pdf"
    first, second = _same_name_inputs(env, first_name=composed, second_name=decomposed)
    out_dir = env / "out"
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)
    monkeypatch.setattr("pdf2md.cli.main.platform.system", lambda: "Darwin")

    # Bez --dry-run: kolizja musi zostać wykryta przed konwersją i przed jakimkolwiek zapisem.
    result = _run("convert", str(first), str(second), "-e", "atrapa", "-o", str(out_dir), "--json")

    _assert_output_collision(result, engine, first, second)
    assert not out_dir.exists()
    assert not list(env.rglob("*.md"))


def test_convert_same_name_in_different_directories_still_converts(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _same_name_inputs(env)
    other = _copy(TEXT_PDF, env / "y" / "s.pdf")
    out_dir = env / "out"
    engine = FakeEngine("Atrapa")
    _use_engines(monkeypatch, engine)

    # Wyniki obok plików źródłowych: x/r.md i y/r.md nie kolidują.
    beside = _run("convert", str(first), str(second), "-e", "atrapa", "--json")
    # Wspólny katalog, różne nazwy.
    shared = _run("convert", str(first), str(other), "-e", "atrapa", "-o", str(out_dir), "--json")
    # Ponowienie pojedynczego pliku nadpisuje jego własny wynik.
    (out_dir / "r.md").write_text("stary wynik", encoding="utf-8")
    retry = _run("convert", str(first), "-e", "atrapa", "-o", str(out_dir), "--json")

    for result, total in ((beside, 2), (shared, 2), (retry, 1)):
        assert result.exit_code == 0
        assert _payload(result)["data"]["summary"]["ok"] == total
    retried = (out_dir / "r.md").read_text(encoding="utf-8")
    assert "stary wynik" not in retried
    assert "tekst" in retried
    assert first.with_suffix(".md").is_file()
    assert second.with_suffix(".md").is_file()
    assert sorted(path.name for path in out_dir.iterdir()) == ["r.md", "s.md"]
    assert len(engine.calls) == 5


@pytest.mark.parametrize(
    ("exception", "code"),
    [
        (ConversionError("zły plik"), "conversion_error"),
        (RuntimeError("brak pamięci"), "engine_error"),
        (OSError("dysk pełny"), "io_error"),
        (ValueError("nieoczekiwane"), "internal_error"),
    ],
)
def test_convert_engine_exception_codes(
    env: Path, monkeypatch: pytest.MonkeyPatch, exception: Exception, code: str
) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, FakeEngine("Wybuch", raises=exception))

    result = _run("convert", str(pdf), "--engine", "wybuch", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    (entry,) = payload["data"]["files"]
    _assert_file_entry(entry)
    assert entry["error"] == {"code": code, "message": str(exception)}
    assert str(exception) in result.stderr
    assert not (env / "tekst.md").exists()


def test_convert_unexpected_exception_text_mode_continues_batch(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, FakeEngine("Wybuch", raises=ValueError("nieoczekiwane")))

    result = _run("convert", str(pdf), "--engine", "wybuch")

    assert result.exit_code == 1
    assert "nieoczekiwane" in result.output
    assert "Raport końcowy" in result.output


def test_convert_json_stdout_is_clean_despite_engine_noise(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, FakeEngine("Glosny", noise="SZUM-BIBLIOTEKI"))

    result = _run("convert", str(pdf), "--engine", "glosny", "--verbose", "--json")

    assert result.exit_code == 0
    _payload(result)
    assert "SZUM-BIBLIOTEKI" not in result.stdout
    assert "SZUM-BIBLIOTEKI" in result.stderr  # przekierowane, nie zgubione
    assert "Zapisano" in result.stderr  # komunikaty --verbose idą na stderr


def test_convert_text_mode_stdout_has_no_json(env: Path) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer")

    assert result.exit_code == 0
    assert "Raport końcowy" in result.stdout
    assert "Pliki: 1/1" in result.stdout
    assert "schema_version" not in result.stdout


def test_convert_dry_run_json(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    monkeypatch.setattr(
        "pdf2md.cli.main.detect_pdf_type", lambda path: {"type": "native", "pages": 1}
    )

    result = _run("convert", str(pdf), "--engine", "textlayer", "--dry-run", "--json")

    assert result.exit_code == 0
    data = _payload(result)["data"]
    assert set(data) == CONVERT_KEYS
    assert data["dry_run"] is True
    assert set(data["plan"]) == PLAN_KEYS
    assert set(data["plan"]["tools"]) == PLAN_TOOLS_KEYS
    assert data["plan"]["engine_available"] is True
    assert data["plan"]["tools"] == {
        "tesseract": True,
        "pandoc": False,
        "calibre": False,
        "ollama": True,
    }
    (entry,) = data["files"]
    _assert_file_entry(entry)
    assert entry["status"] == "planned"
    assert entry["pdf_type"] == "native"
    assert entry["pages"] == 1
    assert entry["output"] == str(env / "tekst.md")
    assert entry["chars"] is None
    assert data["summary"]["total"] == 1
    assert data["summary"]["ok"] == 0
    assert not (env / "tekst.md").exists()


# ── błędy użycia i środowiska ────────────────────────────────────────────────


def _usage_cases(tmp: Path) -> dict[str, tuple[list[str], str, str | None]]:
    pdf = _copy(TEXT_PDF, tmp / "tekst.pdf")
    notes = tmp / "notatki.txt"
    notes.write_text("x", encoding="utf-8")
    return {
        "missing-argument": (["convert", "--json"], "usage_error", "convert"),
        "unknown-option": (["convert", str(pdf), "--json", "--bogus"], "usage_error", "convert"),
        "invalid-choice": (
            ["convert", str(pdf), "--json", "--llm", "bogus"],
            "usage_error",
            "convert",
        ),
        "output-and-output-dir": (
            ["convert", str(pdf), "--json", "-e", "textlayer", "-o", "a.md", "--output-dir", "out"],
            "usage_error",
            "convert",
        ),
        "unknown-engine": (
            ["convert", str(pdf), "--json", "--engine", "nieznany"],
            "unknown_engine",
            "convert",
        ),
        "unknown-profile": (
            ["convert", str(pdf), "--json", "--profile", "nie-ma-takiego"],
            "invalid_profile",
            "convert",
        ),
        "file-not-found": (
            ["convert", str(tmp / "brak.pdf"), "--json", "--engine", "textlayer"],
            "file_not_found",
            "convert",
        ),
        "no-input-files": (
            ["convert", str(tmp / "*.nic"), "--json", "--engine", "textlayer"],
            "no_input_files",
            "convert",
        ),
        "unsupported-input": (
            ["convert", str(notes), "--json", "--engine", "textlayer"],
            "unsupported_input",
            "convert",
        ),
        "compare-file-not-found": (
            ["compare", str(tmp / "brak.pdf"), "--json"],
            "file_not_found",
            "compare",
        ),
        "scan-file-not-found": (
            ["scan", str(tmp / "brak.pdf"), "--json"],
            "file_not_found",
            "scan",
        ),
        "scan-unknown-profile": (
            ["scan", str(pdf), "--json", "--profile", "nie-ma-takiego"],
            "invalid_profile",
            "scan",
        ),
        "list-engines-extra-argument": (
            ["list-engines", "--json", "nadmiar"],
            "usage_error",
            "list-engines",
        ),
        "doctor-unknown-option": (["doctor", "--json", "--bogus"], "usage_error", "doctor"),
        "unknown-command": (["nie-ma-komendy", "--json"], "usage_error", None),
    }


USAGE_CASE_IDS = [
    "missing-argument",
    "unknown-option",
    "invalid-choice",
    "output-and-output-dir",
    "unknown-engine",
    "unknown-profile",
    "file-not-found",
    "no-input-files",
    "unsupported-input",
    "compare-file-not-found",
    "scan-file-not-found",
    "scan-unknown-profile",
    "list-engines-extra-argument",
    "doctor-unknown-option",
    "unknown-command",
]


def test_usage_case_ids_cover_all_cases(env: Path) -> None:
    assert sorted(_usage_cases(env)) == sorted(USAGE_CASE_IDS)


@pytest.mark.parametrize("case", USAGE_CASE_IDS)
def test_usage_error_with_json_is_single_json_document_exit_2(env: Path, case: str) -> None:
    args, code, command = _usage_cases(env)[case]

    result = _run(*args)

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["command"] == command
    assert payload["data"] is None
    assert payload["error"]["code"] == code
    assert payload["error"]["message"]
    assert payload["error"]["message"] in result.stderr  # stderr nie jest przemilczany


@pytest.mark.parametrize(
    ("case", "fragment"),
    [
        ("unknown-engine", "Nieznany silnik"),
        ("file-not-found", "Plik nie istnieje"),
        ("output-and-output-dir", "Użyj --output albo --output-dir"),
        ("unsupported-input", "Nieobsługiwany format wejściowy"),
        ("scan-file-not-found", "Plik nie istnieje"),
        ("compare-file-not-found", "Plik nie istnieje"),
    ],
)
def test_usage_error_text_mode_exit_2_keeps_message(env: Path, case: str, fragment: str) -> None:
    args, _code, _command = _usage_cases(env)[case]

    result = _run(*[arg for arg in args if arg != "--json"])

    assert result.exit_code == 2
    assert fragment in result.output
    assert result.stdout == ""  # komunikat błędu na stderr, bez JSON na stdout


def test_convert_image_input_requires_ocr_engine(env: Path) -> None:
    image = env / "zdjecie.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    result = _run("convert", str(image), "--engine", "textlayer", "--json")

    assert result.exit_code == 2
    assert _payload(result)["error"]["code"] == "ocr_required"


def test_convert_encrypted_pdf_requires_password(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _copy(TEXT_PDF, env / "tajny.pdf")
    monkeypatch.setattr("pdf2md.cli.main.is_pdf_encrypted", lambda path: True)

    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["error"]["code"] == "password_required"
    assert "--password" in payload["error"]["message"]


def test_convert_engine_unavailable_is_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, FakeEngine("Brakujacy", available=False))

    result = _run("convert", str(pdf), "--engine", "brakujacy", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["command"] == "convert"
    assert payload["data"] is None
    assert payload["error"]["code"] == "engine_unavailable"
    assert "Silnik nie jest dostępny" in result.stderr


def test_convert_llm_unavailable_is_exit_1(env: Path) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--llm", "ollama", "--json")

    assert result.exit_code == 1
    assert _payload(result)["error"]["code"] == "llm_unavailable"
    assert not (env / "tekst.md").exists()


@pytest.mark.parametrize(
    "args",
    [["history", "--json"], ["forms", "x.pdf", "--json"], ["config", "show", "--json"]],
)
def test_commands_outside_json_scope_are_untouched(env: Path, args: list[str]) -> None:
    """Komendy bez `--json` zachowują się jak dotąd: zwykły błąd Clicka, pusty stdout."""
    result = _run(*args)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "No such option" in result.stderr
    assert "--json" in result.stderr


def test_forms_format_json_is_not_machine_mode(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`forms --format json` to istniejący format danych, nie koperta trybu `--json`."""
    from pdf2md.cli.json_output import json_requested
    from pdf2md.core.forms import FormField, to_json

    pdf = _copy(TEXT_PDF, env / "formularz.pdf")
    fields = [FormField(name="imie", value="Zażółć", field_type="text")]
    monkeypatch.setattr("pdf2md.cli.main.extract_form_fields", lambda path: fields)

    result = _run("forms", str(pdf), "--format", "json")

    assert json_requested(["forms", str(pdf), "--format", "json"]) is False
    assert result.exit_code == 0
    assert result.stdout == to_json(fields) + "\n"
    assert "schema_version" not in result.stdout
    assert json.loads(result.stdout)[0]["name"] == "imie"


def test_forms_missing_file_keeps_exit_1_and_text_error(env: Path) -> None:
    result = _run("forms", str(env / "brak.pdf"), "--format", "json")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Plik nie istnieje" in result.stderr


class _InterruptingEngine(ConversionEngine):
    name = "Przerwany"
    description = "atrapa przerywana przez użytkownika"
    supports_ocr = False
    supports_llm = False

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        print("szum przed przerwaniem")
        raise KeyboardInterrupt


def test_interrupt_with_json_emits_single_document(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, _InterruptingEngine())
    stdout_before = sys.stdout

    result = _run("convert", str(pdf), "--engine", "przerwany", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["command"] == "convert"
    assert payload["data"] is None
    assert payload["error"]["code"] == "interrupted"
    assert "Aborted!" in result.stderr
    assert "szum przed przerwaniem" in result.stderr
    assert sys.stdout is stdout_before  # podmieniony strumień gospodarza przywrócony
    assert not (env / "tekst.md").exists()


def test_interrupt_text_mode_unchanged(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, _InterruptingEngine())

    result = _run("convert", str(pdf), "--engine", "przerwany")

    assert result.exit_code == 1
    assert "Aborted!" in result.output
    assert "schema_version" not in result.stdout


def test_cli_runner_streams_are_respected_not_file_descriptors(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pod CliRunner (podmieniony sys.stdout) deskryptor 1 gospodarza nie jest ruszany."""
    import os

    calls: list[str] = []
    monkeypatch.setattr(os, "dup2", lambda *args, **kwargs: calls.append("dup2"))
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")

    result = _run("convert", str(pdf), "--engine", "textlayer", "--json")

    assert result.exit_code == 0
    _payload(result)
    assert calls == []


SECRET_PASSWORD = "hunter2-TAJNE-haslo"
SECRET_API_KEY = "sk-ant-TAJNY-KLUCZ-1234567890"


def test_json_never_leaks_password_or_api_keys(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nawet gdy wyjątek silnika/SDK zawiera sekret, dokument JSON go nie ujawnia."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET_API_KEY)
    monkeypatch.setattr(config, "_settings_cache", None)
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    leak = RuntimeError(f"auth failed: password={SECRET_PASSWORD} key={SECRET_API_KEY}")
    _use_engines(monkeypatch, FakeEngine("Gadula", raises=leak))

    result = _run(
        "convert", str(pdf), "--engine", "gadula", "--password", SECRET_PASSWORD, "--json"
    )

    assert result.exit_code == 1
    payload = _payload(result)
    message = payload["data"]["files"][0]["error"]["message"]
    assert message == "auth failed: password=*** key=***"
    assert SECRET_PASSWORD not in result.stdout
    assert SECRET_API_KEY not in result.stdout


@pytest.mark.parametrize("source", ["env", "config"])
@pytest.mark.parametrize("name", ["anthropic_api_key", "pdf2md_api_token"])
def test_convert_missing_file_name_does_not_leak_api_key(
    env: Path, monkeypatch: pytest.MonkeyPatch, source: str, name: str
) -> None:
    """Klucz API albo token usługi wklejony w nazwę brakującego pliku nie trafia na stdout ani stderr."""
    config_file = env / "config" / "config.toml"
    if source == "env":
        monkeypatch.setenv(name.upper(), SECRET_API_KEY)
    else:
        monkeypatch.delenv(name.upper(), raising=False)
        config_file.parent.mkdir()
        section = "mcp" if name == "pdf2md_api_token" else "api_keys"
        config_file.write_text(f'[{section}]\n{name} = "{SECRET_API_KEY}"\n', encoding="utf-8")
    before = config_file.read_bytes() if source == "config" else None
    # Prawdziwe logowanie: błąd użycia nie może zostawić logs/ ani domyślnego configu.
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", real_setup_logging)
    monkeypatch.chdir(env)

    result = _run("convert", f"raport-{SECRET_API_KEY}.pdf", "-e", "textlayer", "--json")

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["command"] == "convert"
    assert payload["data"] is None
    assert payload["error"]["code"] == "file_not_found"
    assert "raport-***.pdf" in payload["error"]["message"]
    assert "raport-***.pdf" in result.stderr
    assert SECRET_API_KEY not in result.stdout
    assert SECRET_API_KEY not in result.stderr
    if source == "env":
        assert list(env.iterdir()) == []
    else:
        assert [path.name for path in env.iterdir()] == ["config"]
        assert [path.name for path in config_file.parent.iterdir()] == ["config.toml"]
        assert config_file.read_bytes() == before
    assert not history.history_db_path().exists()


def test_convert_invalid_llm_does_not_leak_api_key(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Klucz API podany jako niedozwolona wartość --llm nie trafia na stdout ani stderr."""
    fake_key = "fake-key-153-test-xyz"
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake_key)
    # Prawdziwe logowanie: błąd użycia nie może zostawić logs/ ani domyślnego configu.
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", real_setup_logging)
    monkeypatch.chdir(env)

    result = _run("convert", "x.pdf", "--llm", fake_key, "--json")

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["command"] == "convert"
    assert payload["data"] is None
    assert payload["error"]["code"] == "usage_error"
    assert "--llm" in payload["error"]["message"]
    assert "***" in payload["error"]["message"]
    assert fake_key not in result.stdout
    assert fake_key not in result.stderr
    assert list(env.iterdir()) == []
    assert not history.history_db_path().exists()


@pytest.mark.parametrize(
    "args",
    [
        ["convert", "--json", "--password", SECRET_PASSWORD],
        ["convert", "brak.pdf", "--json", f"--password={SECRET_PASSWORD}", "-e", "textlayer"],
        ["convert", "x.pdf", "--json", "--password", SECRET_PASSWORD, "--bogus"],
        ["scan", "x.pdf", "--json", "--password", SECRET_PASSWORD],
    ],
)
def test_usage_errors_do_not_echo_password(env: Path, args: list[str]) -> None:
    result = _run(*args)

    assert result.exit_code == 2
    _payload(result)
    assert SECRET_PASSWORD not in result.stdout


def test_wrong_password_error_does_not_contain_password(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prawdziwa ścieżka: zaszyfrowany PDF + złe hasło → komunikat bez wartości hasła."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in PdfReader(TEXT_PDF).pages:
        writer.add_page(page)
    writer.encrypt("wlasciwe-haslo")
    pdf = env / "tajny.pdf"
    with pdf.open("wb") as handle:
        writer.write(handle)

    result = _run(
        "convert", str(pdf), "--engine", "textlayer", "--password", "zle-haslo-XYZ", "--json"
    )

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["data"]["files"][0]["error"]["code"] == "conversion_error"
    assert "zle-haslo-XYZ" not in result.stdout
    assert "zle-haslo-XYZ" not in result.stderr


def test_internal_error_with_json_is_single_json_document(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> dict[str, Any]:
        raise ValueError("sonda padła")

    monkeypatch.setattr("pdf2md.cli.main.check_all", boom)

    result = _run("doctor", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["command"] == "doctor"
    assert payload["data"] is None
    assert payload["error"]["code"] == "internal_error"
    assert "sonda padła" in payload["error"]["message"]
    assert "sonda padła" in result.stderr


def test_json_with_help_prints_help_not_json(env: Path) -> None:
    result = _run("convert", "--json", "--help")

    assert result.exit_code == 0
    assert "--allow-empty" in result.stdout
    assert "--json" in result.stdout


@pytest.mark.parametrize(
    "command",
    ["convert", "scan", "compare", "list-engines", "list-llm", "list-profiles", "doctor"],
)
def test_help_documents_json_option(env: Path, command: str) -> None:
    result = _run(command, "--help")

    assert result.exit_code == 0
    assert "--json" in result.output


@pytest.mark.parametrize("command", ["convert", "scan", "compare"])
def test_help_documents_allow_empty_option(env: Path, command: str) -> None:
    result = _run(command, "--help")

    assert result.exit_code == 0
    assert "--allow-empty" in result.output
    assert "empty_output" in result.output


# ── compare ──────────────────────────────────────────────────────────────────


def test_compare_json_schema_and_engine_errors(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    out_dir = env / "porownanie"
    _use_engines(
        monkeypatch,
        FakeEngine("Dobry", markdown="# A\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n"),
        FakeEngine("Pusty", markdown="  \n"),
        FakeEngine("Wybuch", raises=RuntimeError("silnik padł")),
        FakeEngine("Wylaczony", available=False),
    )

    result = _run("compare", str(pdf), "--output-dir", str(out_dir), "--json")

    # Choć jeden silnik dał wynik (plik zostaje), błąd któregokolwiek silnika = kod 1.
    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "conversion_failed"
    assert payload["command"] == "compare"
    data = payload["data"]
    assert set(data) == COMPARE_KEYS
    assert set(data["summary"]) == COMPARE_SUMMARY_KEYS
    assert data["input"] == str(pdf)
    assert data["output_dir"] == str(out_dir)
    assert data["allow_empty"] is False
    assert data["skipped"] == ["Wylaczony"]
    assert data["summary"] == {"total": 3, "ok": 1, "failed": 2}
    good, empty, boom = data["engines"]
    for row in data["engines"]:
        assert set(row) == COMPARE_ENGINE_KEYS
    assert good == {
        "engine": "Dobry",
        "status": "ok",
        "output": str(out_dir / "tekst_Dobry.md"),
        "duration_s": good["duration_s"],
        "chars": 39,
        "headings": 1,
        "tables": 1,
        "llm_score": None,
        "error": None,
    }
    assert empty["status"] == "error"
    assert empty["error"]["code"] == "empty_output"
    assert empty["output"] is None
    assert boom["status"] == "error"
    assert boom["error"] == {"code": "engine_error", "message": "silnik padł"}
    assert sorted(path.name for path in out_dir.iterdir()) == ["tekst_Dobry.md"]


def test_compare_skipped_engine_alone_is_not_a_failure(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(
        monkeypatch,
        FakeEngine("Dobry"),
        FakeEngine("Drugi"),
        FakeEngine("Wylaczony", available=False),
    )

    result = _run("compare", str(pdf), "--json")

    assert result.exit_code == 0
    data = _payload(result)["data"]
    assert data["skipped"] == ["Wylaczony"]
    assert data["summary"] == {"total": 2, "ok": 2, "failed": 0}


def test_compare_text_mode_partial_failure_is_exit_1_and_keeps_results(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    out_dir = env / "porownanie"
    _use_engines(
        monkeypatch,
        FakeEngine("Dobry"),
        FakeEngine("Wybuch", raises=RuntimeError("silnik padł")),
        FakeEngine("Wylaczony", available=False),
    )

    result = _run("compare", str(pdf), "--output-dir", str(out_dir))

    assert result.exit_code == 1
    assert "Porównanie silników" in result.output  # tabela nadal wypisana
    assert "Nieudane silniki: 1 z 2" in result.output
    assert (out_dir / "tekst_Dobry.md").exists()  # udany wynik zostaje


def test_compare_text_mode_skipped_only_is_exit_0(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, FakeEngine("Dobry"), FakeEngine("Wylaczony", available=False))

    result = _run("compare", str(pdf))

    assert result.exit_code == 0
    assert "Pominięto" in result.output


def test_compare_all_engines_empty_is_exit_1(env: Path) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")

    result = _run("compare", str(pdf), "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "conversion_failed"
    assert payload["data"]["engines"][0]["error"]["code"] == "empty_output"
    assert payload["data"]["summary"] == {"total": 1, "ok": 0, "failed": 1}
    assert not (env / "skan_TextLayer.md").exists()


def test_compare_allow_empty_accepts_empty_result(env: Path) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")

    result = _run("compare", str(pdf), "--allow-empty", "--json")

    assert result.exit_code == 0
    data = _payload(result)["data"]
    assert data["allow_empty"] is True
    assert data["engines"][0]["status"] == "ok"
    assert data["engines"][0]["chars"] == 0
    assert (env / "skan_TextLayer.md").exists()


def test_compare_no_available_engines_is_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")
    _use_engines(monkeypatch, FakeEngine("Wylaczony", available=False))

    result = _run("compare", str(pdf), "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["data"] is None
    assert payload["error"]["code"] == "engine_unavailable"


def test_compare_text_mode_marks_empty_output(env: Path) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")

    result = _run("compare", str(pdf))

    assert result.exit_code == 1
    assert "empty_output" in result.output
    assert "Porównanie silników" in result.output


# ── scan ─────────────────────────────────────────────────────────────────────


def _scan_engine(tmp: Path, **kwargs: Any) -> FakeEngine:
    metadata = {
        "book_md_path": str(tmp / "output" / "book.md"),
        "epub_path": "",
        "report_path": str(tmp / "output" / "report.json"),
        "chapters": 2,
    }
    return FakeEngine("Scan Pipeline", ocr=True, metadata=metadata, **kwargs)


def test_scan_json_schema(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    engine = _scan_engine(env, markdown="# Rozdział\n\ntekst\n")
    _use_engines(monkeypatch, engine)

    result = _run("scan", str(pdf), "--profile", "fast", "-o", str(env / "output"), "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["command"] == "scan"
    data = payload["data"]
    assert set(data) == SCAN_KEYS
    _assert_file_entry(data["file"])
    assert data["engine"] == "Scan Pipeline"
    assert data["profile"] == "fast"
    assert data["allow_empty"] is False
    assert data["chapters"] == 2
    assert data["epub"] is None
    assert data["report"] == str(env / "output" / "report.json")
    assert data["file"]["status"] == "ok"
    assert data["file"]["input"] == str(pdf)
    assert data["file"]["output"] == str(env / "output" / "book.md")
    assert data["file"]["pages"] == 1
    assert data["file"]["chars"] == len("# Rozdział\n\ntekst\n")
    assert engine.calls[0][1]["output_dir"] == str(env / "output")


def test_scan_empty_output_is_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    _use_engines(monkeypatch, _scan_engine(env, markdown="\n"))

    result = _run("scan", str(pdf), "--profile", "fast", "-o", str(env / "output"), "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "conversion_failed"
    assert payload["data"]["file"]["status"] == "error"
    assert payload["data"]["file"]["error"]["code"] == "empty_output"
    assert "empty_output" in result.stderr


@pytest.mark.parametrize("flag", [[], ["--allow-empty"]])
def test_scan_passes_allow_empty_to_engine(
    env: Path, monkeypatch: pytest.MonkeyPatch, flag: list[str]
) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    engine = _scan_engine(env, markdown="# Rozdział\n")
    _use_engines(monkeypatch, engine)

    result = _run("scan", str(pdf), "--profile", "fast", "--json", *flag)

    assert result.exit_code == 0
    assert engine.calls[0][1]["allow_empty"] is bool(flag)


def _real_scan_pipeline(pages: list[str]) -> ConversionEngine:
    """Prawdziwy ScanPipelineEngine z atrapą OCR (bez LLM/GPU) — do testu CLI end-to-end."""
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

    class _FakeOCR(ConversionEngine):
        name = "FakeOCR"
        description = "atrapa OCR"
        supports_ocr = True
        supports_llm = False

        def is_available(self) -> bool:
            return True

        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
            md_pages.mkdir(parents=True, exist_ok=True)
            for index, text in enumerate(pages, 1):
                (md_pages / f"page_{index:04d}.md").write_text(text, encoding="utf-8")
            return ConversionResult(markdown="", engine_used=self.name, pages=len(pages))

    class _Pipeline(ScanPipelineEngine):
        def is_available(self) -> bool:
            return True

        def is_available_for(self, profile: object) -> bool:
            return True

        def _select_ocr_engine(
            self, explicit: object, profile: dict[str, object], warnings: list[str]
        ) -> Any:
            return _FakeOCR()

        def _select_llm_provider(
            self, explicit: object, profile: dict[str, object], model: object, warnings: list[str]
        ) -> Any:
            return None

    return _Pipeline()


def test_scan_empty_output_keeps_existing_book_and_reports_truthfully(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pusty skan nie nadpisuje poprawnego book.md; komunikat „nie zapisano" jest prawdziwy."""
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    out = env / "output"
    out.mkdir()
    (out / "book.md").write_text("# Poprzednia dobra książka\n", encoding="utf-8")
    (out / "report.html").write_text("<html>stary raport</html>", encoding="utf-8")
    _use_engines(monkeypatch, _real_scan_pipeline(["", " \n"]))

    result = _run("scan", str(pdf), "--profile", "fast", "-o", str(out), "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    entry = payload["data"]["file"]
    assert entry["error"]["code"] == "empty_output"
    assert entry["output"] is None
    assert payload["data"]["epub"] is None
    assert payload["data"]["report"] is None
    assert (out / "book.md").read_text(encoding="utf-8") == "# Poprzednia dobra książka\n"
    assert (out / "report.html").read_text(encoding="utf-8") == "<html>stary raport</html>"
    assert sorted(path.name for path in out.iterdir()) == ["book.md", "report.html"]
    entries = history.list_recent()
    assert entries[0].status == "error"
    assert "empty_output" in entries[0].error_msg


def test_scan_empty_output_text_mode_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    _use_engines(monkeypatch, _scan_engine(env, markdown=""))

    result = _run("scan", str(pdf), "--profile", "fast", "-o", str(env / "output"))

    assert result.exit_code == 1
    assert "empty_output" in result.output


def test_scan_allow_empty_is_exit_0(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    _use_engines(monkeypatch, _scan_engine(env, markdown=""))

    result = _run(
        "scan", str(pdf), "--profile", "fast", "-o", str(env / "output"), "--allow-empty", "--json"
    )

    assert result.exit_code == 0
    data = _payload(result)["data"]
    assert data["allow_empty"] is True
    assert data["file"]["status"] == "ok"
    assert any("empty_output" in warning for warning in data["file"]["warnings"])


def test_scan_engine_exception_is_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    _use_engines(monkeypatch, _scan_engine(env, raises=RuntimeError("OCR padł")))

    result = _run("scan", str(pdf), "--profile", "fast", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "conversion_failed"
    assert payload["data"]["file"]["error"] == {"code": "engine_error", "message": "OCR padł"}
    assert "OCR padł" in result.stderr


def test_scan_engine_unavailable_is_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    _use_engines(monkeypatch, _scan_engine(env, available=False))

    result = _run("scan", str(pdf), "--profile", "fast", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["data"] is None
    assert payload["error"]["code"] == "engine_unavailable"


def test_scan_text_mode_panel_kept(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _copy(SCAN_PDF, env / "skan.pdf")
    _use_engines(monkeypatch, _scan_engine(env, markdown="# Rozdział\n"))

    result = _run("scan", str(pdf), "--profile", "fast", "-o", str(env / "output"))

    assert result.exit_code == 0
    assert "Scan Pipeline" in result.stdout
    assert "Profil: fast" in result.stdout
    assert "schema_version" not in result.stdout


# ── list-engines / list-llm / list-profiles / doctor ─────────────────────────


def _assert_engine_rows(rows: list[dict[str, Any]]) -> None:
    from pdf2md.core.engine_catalog import ENGINE_CATALOG

    assert [row["key"] for row in rows] == [str(item["key"]) for item in ENGINE_CATALOG]
    for row in rows:
        assert set(row) == ENGINE_ROW_KEYS
        assert row["status"] in ENGINE_STATUSES
        assert row["available"] is (row["status"] == "available")
        for key in ("available", "ocr", "gpu", "llm"):
            assert isinstance(row[key], bool)
        for key in ("key", "name", "feasibility", "scope", "license", "description", "hint"):
            assert isinstance(row[key], str)
        assert isinstance(row["min_vram_gb"], (int, float))


def test_list_engines_json_schema(env: Path) -> None:
    result = _run("list-engines", "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["command"] == "list-engines"
    assert set(payload["data"]) == {"engines"}
    _assert_engine_rows(payload["data"]["engines"])


def test_list_engines_text_mode_unchanged(env: Path) -> None:
    result = _run("list-engines")

    assert result.exit_code == 0
    assert "Silniki konwersji" in result.stdout
    assert "schema_version" not in result.stdout


def test_list_llm_json_schema(env: Path) -> None:
    result = _run("list-llm", "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["command"] == "list-llm"
    assert set(payload["data"]) == {"providers"}
    providers = payload["data"]["providers"]
    assert {row["key"] for row in providers} == {"ollama", "anthropic", "openai", "gemini", "local"}
    for row in providers:
        assert set(row) == LLM_ROW_KEYS
        assert row["status"] in LLM_STATUSES
        assert row["available"] is (row["status"] == "ready")
        assert isinstance(row["requires_api_key"], bool)
        assert isinstance(row["model"], str)
    by_key = {row["key"]: row for row in providers}
    assert by_key["ollama"]["status"] == "unavailable"
    assert by_key["anthropic"]["status"] == "missing_api_key"
    # Pusty local_llm_url (domyślnie) → nieskonfigurowany, bez połączenia.
    assert by_key["local"]["status"] == "not_configured"


def test_list_profiles_json_schema(env: Path) -> None:
    user_dir = env / "profiles"
    user_dir.mkdir()
    (user_dir / "zepsuty.yaml").write_text("name: zepsuty\nnieznany_klucz: 1\n", encoding="utf-8")

    result = _run("list-profiles", "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["command"] == "list-profiles"
    assert set(payload["data"]) == {"profiles"}
    rows = {row["name"]: row for row in payload["data"]["profiles"]}
    assert {"fast", "balanced", "premium", "zepsuty"} <= set(rows)
    for row in rows.values():
        assert set(row) == PROFILE_ROW_KEYS
        assert isinstance(row["valid"], bool)
    fast = rows["fast"]
    assert fast["valid"] is True
    assert fast["error"] is None
    assert isinstance(fast["dpi"], int)
    assert isinstance(fast["epub"], bool)
    broken = rows["zepsuty"]
    assert broken["valid"] is False
    assert isinstance(broken["error"], str) and broken["error"]
    assert broken["dpi"] is None


def test_doctor_json_schema(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-TAJNY-KLUCZ-1234567890")
    monkeypatch.setattr(config, "_settings_cache", None)

    result = _run("doctor", "--json")

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["command"] == "doctor"
    data = payload["data"]
    assert set(data) == DOCTOR_KEYS
    assert set(data["system"]) == DOCTOR_SYSTEM_KEYS
    assert set(data["gpu"]) == DOCTOR_GPU_KEYS
    assert set(data["tools"]) == DOCTOR_TOOLS_KEYS
    assert set(data["tools"]["tesseract"]) == DOCTOR_TESSERACT_KEYS
    assert set(data["ollama"]) == DOCTOR_OLLAMA_KEYS
    assert set(data["api_keys"]) == DOCTOR_API_KEYS
    assert data["system"]["platform"] == "Linux-test"
    assert data["gpu"]["state"] == "no_gpu"
    assert data["gpu"]["torch_available"] is False
    assert data["gpu"]["cuda_version"] is None
    assert data["gpu"]["device"] is None
    assert data["gpu"]["vram_gb"] is None
    assert isinstance(data["gpu"]["summary"], str)
    assert data["tools"] == {
        "tesseract": {"available": True, "version": "5.3.0", "languages": ["eng", "pol"]},
        "poppler": True,
        "pandoc": False,
        "calibre": False,
    }
    assert set(data["local_llm"]) == DOCTOR_LOCAL_LLM_KEYS
    assert data["ollama"] == {
        "available": True,
        "models": ["gemma3:4b", "qwen3:14b"],
        "model": "qwen3:14b",
        "model_present": True,
    }
    assert data["local_llm"]["configured"] is False
    assert data["local_llm"]["checked"] is False
    assert data["api_keys"]["anthropic"] is True
    assert data["api_keys"]["openai"] is False
    _assert_engine_rows(data["engines"])
    # Sekret nie wycieka do JSON ani w całości, ani jako fragment maski.
    assert "TAJNY" not in result.stdout
    assert "sk-ant" not in result.stdout


def test_doctor_text_mode_unchanged(env: Path) -> None:
    result = _run("doctor", "--plain")

    assert result.exit_code == 0
    assert "pdf2md doctor" in result.stdout
    assert "Klucze API" in result.stdout
    assert "schema_version" not in result.stdout


# ── dokumentacja ↔ zamrożony schemat ─────────────────────────────────────────

ENVELOPE_ERROR_CODES = {
    "usage_error",
    "file_not_found",
    "no_input_files",
    "unsupported_input",
    "unknown_engine",
    "retired_engine",
    "invalid_profile",
    "unknown_llm",
    "password_required",
    "ocr_required",
    "engine_unavailable",
    "llm_unavailable",
    "io_error",
    "conversion_failed",
    "internal_error",
    "interrupted",
}
FILE_ERROR_CODES = {
    "empty_output",
    "conversion_error",
    "engine_error",
    "io_error",
    "internal_error",
}
ALL_SCHEMA_KEYS = (
    ENVELOPE_KEYS
    | ERROR_KEYS
    | FILE_KEYS
    | CONVERT_KEYS
    | CONVERT_SUMMARY_KEYS
    | PLAN_KEYS
    | PLAN_TOOLS_KEYS
    | SCAN_KEYS
    | COMPARE_KEYS
    | COMPARE_ENGINE_KEYS
    | COMPARE_SUMMARY_KEYS
    | ENGINE_ROW_KEYS
    | LLM_ROW_KEYS
    | PROFILE_ROW_KEYS
    | DOCTOR_KEYS
    | DOCTOR_SYSTEM_KEYS
    | DOCTOR_GPU_KEYS
    | DOCTOR_TOOLS_KEYS
    | DOCTOR_TESSERACT_KEYS
    | DOCTOR_OLLAMA_KEYS
    | DOCTOR_LOCAL_LLM_KEYS
    | DOCTOR_API_KEYS
)


def test_usage_md_documents_schema_and_exact_codes() -> None:
    """docs/USAGE.md opisuje każdy klucz zamrożonego schematu, każdy kod i `--allow-empty`."""
    usage = (Path(__file__).resolve().parents[2] / "docs" / "USAGE.md").read_text(encoding="utf-8")

    missing = sorted(
        name
        for name in ALL_SCHEMA_KEYS
        | ENVELOPE_ERROR_CODES
        | FILE_ERROR_CODES
        | ENGINE_STATUSES
        | LLM_STATUSES
        if f"`{name}`" not in usage
    )
    assert missing == []
    assert "--allow-empty" in usage
    assert "--json" in usage


def test_help_tab_documents_json_codes_and_allow_empty() -> None:
    import importlib.resources

    cli_help = (importlib.resources.files("pdf2md") / "help_docs" / "cli.md").read_text(
        encoding="utf-8"
    )

    assert "--json" in cli_help
    assert "--allow-empty" in cli_help
    for code in ENVELOPE_ERROR_CODES | FILE_ERROR_CODES:
        assert f"`{code}`" in cli_help


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        # Wartość opcji nie jest flagą (metadane opcji Click: --llm-model/-o biorą wartość).
        (["convert", "f.pdf", "--llm-model", "--help", "--json"], True),
        (["convert", "f.pdf", "--llm-model", "--version", "--json"], True),
        (["convert", "f.pdf", "--llm-model", "--", "--json"], True),
        (["convert", "f.pdf", "--llm-model", "--json"], False),  # --json jest tu wartością
        (["convert", "f.pdf", "--llm-model", "--json", "--json"], True),
        (["compare", "f.pdf", "--llm-model", "--help", "--json"], True),
        # Długa opcja z `=`.
        (["convert", "f.pdf", "--llm-model=--help", "--json"], True),
        (["convert", "f.pdf", "--llm-model=x", "--help", "--json"], True),
        # Krótkie aliasy: osobna wartość, wartość doklejona, zbitka flag.
        (["convert", "f.pdf", "-o", "--json"], False),
        (["convert", "f.pdf", "-o", "--help", "--json"], True),
        (["convert", "f.pdf", "-o--help", "--json"], True),
        (["convert", "f.pdf", "-vo", "--help", "--json"], True),
        (["convert", "f.pdf", "-v", "--help", "--json"], True),
        # Wykrycie żądania JSON nie przewiduje, czy Click wykona callback pomocy/wersji.
        (["convert", "f.pdf", "--json", "--help"], True),
        (["convert", "--help", "--json"], True),
        (["--version", "convert", "--json"], True),
        (["--help"], False),
        # Granica `--`: dalej są tylko argumenty pozycyjne.
        (["convert", "f.pdf", "--", "--json"], False),
        (["convert", "--json", "--", "--help"], True),
        # Błędy parsera nadal w trybie maszynowym.
        (["convert", "f.pdf", "--bogus", "--json"], True),
        (["convert", "--json"], True),
        (["nosuch", "--json"], True),
        (["--json"], True),
        # Komendy spoza zakresu.
        (["forms", "x.pdf", "--json"], False),
        (["config", "show", "--json"], False),
    ],
)
def test_json_mode_detection_follows_click_option_metadata(args: list[str], expected: bool) -> None:
    from pdf2md.cli.json_output import JsonAwareGroup

    assert isinstance(cli, JsonAwareGroup)
    assert cli._json_mode(args) is expected


@pytest.mark.parametrize("value", ["--help", "--version", "--"])
def test_flag_like_option_value_keeps_json_mode_end_to_end(env: Path, value: str) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")

    result = _run("convert", str(pdf), "-e", "textlayer", "--llm-model", value, "--json")

    assert result.exit_code == 0, result.stderr
    payload = _payload(result)
    assert payload["command"] == "convert"
    assert payload["data"]["files"][0]["status"] == "ok"


def test_json_as_option_value_is_not_a_flag(env: Path) -> None:
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")

    result = _run("convert", str(pdf), "-e", "textlayer", "--llm-model", "--json")

    assert result.exit_code == 0, result.stderr
    assert "schema_version" not in result.stdout


def test_detection_does_not_run_option_callbacks(env: Path) -> None:
    """Rozpoznanie trybu czyta tylko metadane opcji — nie parsuje Clickiem i nie woła
    callbacków (eager `--version` jako wartość nie wypisuje wersji)."""
    pdf = _copy(TEXT_PDF, env / "tekst.pdf")

    result = _run("convert", str(pdf), "-e", "textlayer", "--llm-model", "--version", "--json")

    assert "pdf2md, version" not in result.stdout + result.stderr
    assert _payload(result)["ok"] is True
