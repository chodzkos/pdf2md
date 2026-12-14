"""Migracja po usunięciu silnika (E05): stare configi, wywołania CLI i profile skanu.

Nazwa usuniętego silnika i jego stare klucze pochodzą wyłącznie z ``pdf2md.core.retired_engines``
— testy nie powtarzają literałów. Silniki są atrapami: bez sieci, GPU i prawdziwych modeli.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from loguru import logger

from pdf2md.cli.main import cli
from pdf2md.core import config
from pdf2md.core.engine_catalog import ENGINE_CATALOG, catalog_entry
from pdf2md.core.registry import engine_registry
from pdf2md.core.retired_engines import (
    LEGACY_CONFIG_KEYS,
    LEGACY_CONFIG_SECTION,
    LOCAL_REPLACEMENT_ENGINE_KEY,
    REPLACEMENT_ENGINE_KEY,
    RETIRED_ENGINE_KEY,
    RETIRED_ENGINE_NAME,
)
from pdf2md.engines.base import ConversionEngine, ConversionResult

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TEXT_PDF = FIXTURES / "test_text_1page.pdf"

#: Wartości starych kluczy wyglądające jak prywatne dane — nie mogą trafić do logu.
LEGACY_VALUES = {
    key: f"/prywatna/sciezka/{index}-tajne" for index, key in enumerate(sorted(LEGACY_CONFIG_KEYS))
}

#: Spellingi, którymi użytkownik mógł wskazać usunięty silnik.
RETIRED_SPELLINGS = (RETIRED_ENGINE_KEY, RETIRED_ENGINE_NAME, RETIRED_ENGINE_KEY.upper())


class RecordingEngine(ConversionEngine):
    """Atrapa silnika zapisująca wywołania."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.description = "atrapa"
        self.supports_ocr = True
        self.supports_llm = False
        self.requires_gpu = False
        self.calls: list[str] = []

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append(pdf_path)
        return ConversionResult(markdown="# wynik\n", engine_used=self.name, pages=1)


def _legacy_toml(default_engine: str = RETIRED_ENGINE_KEY) -> str:
    legacy_lines = "".join(
        f"{key} = {json.dumps(value)}\n" for key, value in sorted(LEGACY_VALUES.items())
    )
    return (
        "[conversion]\n"
        f"default_engine = {json.dumps(default_engine)}\n"
        'default_language = "deu"\n'
        f"\n[{LEGACY_CONFIG_SECTION}]\n"
        f"{legacy_lines}"
    )


@pytest.fixture()
def config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izolowany config.toml w starym formacie (usunięty silnik domyślny + jego sekcja)."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    path = config_dir / "config.toml"
    path.write_text(_legacy_toml(), encoding="utf-8")
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", path)
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr(config, "_legacy_keys_warned", False, raising=False)
    monkeypatch.delenv("DEFAULT_ENGINE", raising=False)
    monkeypatch.chdir(tmp_path)
    return path


@pytest.fixture()
def engines(monkeypatch: pytest.MonkeyPatch) -> list[RecordingEngine]:
    """Rejestr z samymi atrapami: zamiennik, silnik lokalny i silnik tekstowy."""
    import pdf2md.engines  # noqa: F401 — rejestracja prawdziwych silników PRZED podmianą listy

    fakes = [RecordingEngine("PaddleOCR-VL"), RecordingEngine("Surya"), RecordingEngine("Tekst")]
    monkeypatch.setattr(engine_registry, "_engines", list(fakes))
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False, **_: None)
    return fakes


@pytest.fixture()
def warnings_log() -> Iterator[list[str]]:
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    yield messages
    logger.remove(sink_id)


def _run(*args: str) -> Result:
    return CliRunner().invoke(cli, list(args))


def _payload(result: Result) -> dict[str, Any]:
    return json.loads(result.stdout)


def _pdfs(root: Path, *names: str) -> list[Path]:
    paths = []
    for name in names:
        path = root / name
        path.write_bytes(TEXT_PDF.read_bytes())
        paths.append(path)
    return paths


def _assert_actionable(message: str) -> None:
    assert RETIRED_ENGINE_NAME in message
    assert REPLACEMENT_ENGINE_KEY in message
    assert LOCAL_REPLACEMENT_ENGINE_KEY in message


# --- Rejestr i katalog -------------------------------------------------------------------


def test_retired_engine_is_not_registered_nor_in_catalog() -> None:
    import pdf2md.engines  # noqa: F401

    assert catalog_entry(RETIRED_ENGINE_KEY) is None
    assert all(item["key"] != RETIRED_ENGINE_KEY for item in ENGINE_CATALOG)
    for engine in engine_registry.get_all():
        assert engine.name.lower() != RETIRED_ENGINE_KEY


def test_settings_have_no_legacy_fields_and_default_toml_has_no_legacy_section() -> None:
    assert LEGACY_CONFIG_KEYS.isdisjoint(config.Settings.model_fields)
    default = tomllib.loads(config._DEFAULT_TOML)
    assert LEGACY_CONFIG_SECTION not in default
    flat_keys = {key for section in default.values() for key in section}
    assert LEGACY_CONFIG_KEYS.isdisjoint(flat_keys)


# --- Odczyt starego configu --------------------------------------------------------------


def test_legacy_keys_ignored_with_single_warning_without_values(
    config_file: Path, warnings_log: list[str]
) -> None:
    before = config_file.read_bytes()
    before_mtime = config_file.stat().st_mtime_ns

    settings = config.get_settings()
    config._settings_cache = None
    config.get_settings()  # drugi odczyt w tym samym procesie — bez kolejnego ostrzeżenia

    assert settings.default_language == "deu"  # reszta configu działa
    assert settings.default_engine == RETIRED_ENGINE_KEY  # bez cichej podmiany
    legacy = [message for message in warnings_log if any(k in message for k in LEGACY_CONFIG_KEYS)]
    assert len(legacy) == 1
    for key in LEGACY_CONFIG_KEYS:
        assert key in legacy[0]
    for value in LEGACY_VALUES.values():
        assert all(value not in message for message in warnings_log)
    # Odczyt nie przepisuje pliku.
    assert config_file.read_bytes() == before
    assert config_file.stat().st_mtime_ns == before_mtime


def test_legacy_key_outside_its_section_is_also_ignored(
    config_file: Path, warnings_log: list[str]
) -> None:
    key = sorted(LEGACY_CONFIG_KEYS)[0]
    config_file.write_text(f'[conversion]\n{key} = "x-tajne"\n', encoding="utf-8")

    settings = config.get_settings()

    assert not hasattr(settings, key)
    assert sum(key in message for message in warnings_log) == 1
    assert all("x-tajne" not in message for message in warnings_log)


def test_top_level_legacy_scalar_key_is_warned_once_without_value(
    config_file: Path, warnings_log: list[str]
) -> None:
    key = sorted(LEGACY_CONFIG_KEYS)[0]
    config_file.write_text(
        f'{key} = "x-tajne"\n\n[conversion]\ndefault_language = "deu"\n', encoding="utf-8"
    )

    settings = config.get_settings()

    assert not hasattr(settings, key)
    assert settings.default_language == "deu"
    assert sum(key in message for message in warnings_log) == 1
    assert all("x-tajne" not in message for message in warnings_log)


def test_config_without_legacy_keys_logs_no_legacy_warning(
    config_file: Path, warnings_log: list[str]
) -> None:
    config_file.write_text('[conversion]\ndefault_engine = "pymupdf4llm"\n', encoding="utf-8")

    config.get_settings()

    assert not [m for m in warnings_log if any(k in m for k in LEGACY_CONFIG_KEYS)]


# --- CLI: convert (także batch), bench --------------------------------------------------


def test_convert_batch_with_retired_default_fails_with_json_error_and_converts_nothing(
    config_file: Path, engines: list[RecordingEngine], tmp_path: Path
) -> None:
    first, second = _pdfs(tmp_path, "a.pdf", "b.pdf")

    result = _run("convert", str(first), str(second), "--json")

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["command"] == "convert"
    assert payload["ok"] is False
    assert payload["exit_code"] == 2
    assert payload["data"] is None
    assert payload["error"]["code"] == "retired_engine"
    message = payload["error"]["message"]
    _assert_actionable(message)
    assert f"pdf2md config set default_engine {REPLACEMENT_ENGINE_KEY}" in message
    assert f"--engine {REPLACEMENT_ENGINE_KEY}" in message
    assert all(engine.calls == [] for engine in engines)
    assert not first.with_suffix(".md").exists()
    assert not second.with_suffix(".md").exists()


def test_convert_dry_run_with_retired_default_does_not_plan_another_engine(
    config_file: Path, engines: list[RecordingEngine], tmp_path: Path
) -> None:
    (pdf,) = _pdfs(tmp_path, "a.pdf")

    result = _run("convert", str(pdf), "--dry-run", "--json")

    assert result.exit_code == 2
    assert _payload(result)["error"]["code"] == "retired_engine"


def test_convert_with_retired_default_human_output_is_actionable(
    config_file: Path, engines: list[RecordingEngine], tmp_path: Path
) -> None:
    (pdf,) = _pdfs(tmp_path, "a.pdf")

    result = _run("convert", str(pdf))

    assert result.exit_code == 2
    assert "config set default_engine" in result.output
    assert all(engine.calls == [] for engine in engines)


@pytest.mark.parametrize("spelling", RETIRED_SPELLINGS)
def test_convert_explicit_retired_engine_is_rejected(
    config_file: Path, engines: list[RecordingEngine], tmp_path: Path, spelling: str
) -> None:
    config_file.write_text('[conversion]\ndefault_engine = "Tekst"\n', encoding="utf-8")
    (pdf,) = _pdfs(tmp_path, "a.pdf")

    result = _run("convert", str(pdf), "--engine", spelling, "--json")

    assert result.exit_code == 2
    assert _payload(result)["error"]["code"] == "retired_engine"
    assert all(engine.calls == [] for engine in engines)


def test_explicit_engine_overrides_retired_default(
    config_file: Path, engines: list[RecordingEngine], tmp_path: Path
) -> None:
    first, second = _pdfs(tmp_path, "a.pdf", "b.pdf")
    replacement = engines[0]

    result = _run("convert", str(first), str(second), "--engine", REPLACEMENT_ENGINE_KEY, "--json")

    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert payload["ok"] is True
    assert payload["data"]["engine"] == replacement.name
    assert replacement.calls == [str(first), str(second)]
    assert all(engine.calls == [] for engine in engines[1:])


@pytest.mark.parametrize("spelling", RETIRED_SPELLINGS)
def test_bench_retired_engine_is_rejected(
    config_file: Path, engines: list[RecordingEngine], tmp_path: Path, spelling: str
) -> None:
    corpus = tmp_path / "korpus"
    corpus.mkdir()
    _pdfs(corpus, "a.pdf")
    (corpus / "a.txt").write_text("wzorzec", encoding="utf-8")

    result = _run("bench", str(corpus), "-e", spelling, "--json")

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["error"]["code"] == "retired_engine"
    _assert_actionable(payload["error"]["message"])
    assert all(engine.calls == [] for engine in engines)


# --- CLI: config (naprawa) ---------------------------------------------------------------


def test_config_set_default_engine_recovers_from_retired_default(
    config_file: Path, engines: list[RecordingEngine]
) -> None:
    result = _run("config", "set", "default_engine", REPLACEMENT_ENGINE_KEY)

    assert result.exit_code == 0, result.output
    saved = tomllib.loads(config_file.read_text(encoding="utf-8"))
    assert saved["conversion"]["default_engine"] == REPLACEMENT_ENGINE_KEY
    assert saved["conversion"]["default_language"] == "deu"
    assert LEGACY_CONFIG_SECTION not in saved


@pytest.mark.parametrize("spelling", RETIRED_SPELLINGS)
def test_config_set_rejects_retired_engine_as_default(
    config_file: Path, engines: list[RecordingEngine], spelling: str
) -> None:
    config_file.write_text('[conversion]\ndefault_engine = "Tekst"\n', encoding="utf-8")
    before = config_file.read_bytes()

    result = _run("config", "set", "default_engine", spelling)

    assert result.exit_code != 0
    _assert_actionable(result.output)
    assert config_file.read_bytes() == before


def test_config_set_legacy_key_is_explained_and_not_saved(
    config_file: Path, engines: list[RecordingEngine]
) -> None:
    before = config_file.read_bytes()
    key = sorted(LEGACY_CONFIG_KEYS)[0]

    result = _run("config", "set", key, "1")

    assert result.exit_code != 0
    assert RETIRED_ENGINE_NAME in result.output
    assert "usunięt" in result.output
    assert config_file.read_bytes() == before


# --- Profile skanu -----------------------------------------------------------------------


@pytest.mark.parametrize("spelling", RETIRED_SPELLINGS)
def test_scan_profile_with_retired_engine_names_replacement(spelling: str) -> None:
    from pdf2md.scan.profiles import ProfileError, resolve_ocr_engine_key, scan_ocr_engine_keys

    assert RETIRED_ENGINE_KEY not in scan_ocr_engine_keys()
    with pytest.raises(ProfileError) as excinfo:
        resolve_ocr_engine_key(spelling)
    _assert_actionable(str(excinfo.value))
