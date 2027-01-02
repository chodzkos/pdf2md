"""Interfejs wiersza poleceń pdf2md."""

from __future__ import annotations

import errno
import fnmatch
import glob
import importlib
import importlib.metadata
import ntpath
import os
import platform
import shlex
import stat
import subprocess
import sys
import time
import tomllib
import unicodedata
from collections.abc import Sequence
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

import click
from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table
from rich.text import Text

from pdf2md import __version__
from pdf2md.cli.json_output import (
    EXIT_FAILED,
    CliError,
    CliUsageError,
    JsonAwareGroup,
    current_secrets,
    emit_result,
    error_dict,
    log_unexpected,
    redact_message,
    register_secrets,
    show_command_help,
)
from pdf2md.core import config as config_module
from pdf2md.core import history as conversion_history
from pdf2md.core.bench import (
    Corpus,
    EngineBench,
    ItemResult,
    bench_engine,
    discover_corpus,
    reference_score,
)
from pdf2md.core.compare import EngineComparison, compare_engines, make_llm_scorer
from pdf2md.core.config import (
    MINERU_TIER_ALIAS,
    Settings,
    get_settings,
    mineru_tier_from_backend,
    update_settings,
)
from pdf2md.core.converter import (
    EMPTY_OUTPUT_CODE,
    ConversionError,
    Converter,
    empty_output_message,
    empty_output_warning,
    error_code_for,
)
from pdf2md.core.encryption import is_pdf_encrypted
from pdf2md.core.engine_catalog import ENGINE_CATALOG
from pdf2md.core.forms import extract_form_fields
from pdf2md.core.forms import render as render_form_fields
from pdf2md.core.image_extraction import (
    append_image_references,
    extract_pdf_images,
    image_output_dir,
)
from pdf2md.core.input_types import document_title, is_image_input, is_supported_input
from pdf2md.core.ocr_pdf import DEFAULT_LANG as OCR_PDF_DEFAULT_LANG
from pdf2md.core.ocr_pdf import INSTALL_HINT as OCR_PDF_INSTALL_HINT
from pdf2md.core.ocr_pdf import POLISH_PACK_HINT, OcrPdfError, ocrmypdf_version, run_ocr_pdf
from pdf2md.core.quality import MissingDependencyError, require_rapidfuzz
from pdf2md.core.registry import engine_registry, llm_registry
from pdf2md.core.retired_engines import (
    RETIRED_ENGINE_NAME,
    is_legacy_config_key,
    retired_engine_cli_message,
    retired_engine_notice,
    retired_engine_replacement,
)
from pdf2md.core.staging import (
    SAME_FILE_MESSAGE,
    StagedOutput,
    atomic_write_file,
    atomic_write_text,
    commit_output,
    same_file,
)
from pdf2md.detection.dependencies import check_all
from pdf2md.detection.hardware import HardwareInfo, detect_hardware, is_compute_cap_too_old
from pdf2md.detection.pdf_type import detect_pdf_type
from pdf2md.engines.base import ConversionEngine
from pdf2md.exporters import EPUB_BACKENDS, MarkdownExporter, build_epub_exporter
from pdf2md.llm import PROVIDER_ALIASES, normalize_provider_key, provider_key_of
from pdf2md.llm.base import LLMProvider
from pdf2md.llm.local_provider import LocalOpenAIProvider
from pdf2md.scan.correction import CorrectionUsage
from pdf2md.service import WorkerAlreadyRunningError
from pdf2md.utils.logging import setup_logging

if TYPE_CHECKING:
    from pdf2md.scan.profiles import Profile

console = Console()
#: Konsola trybu `--json`: komunikaty dla człowieka idą na stderr, stdout zostaje dla JSON.
err_console = Console(stderr=True)

JSON_HELP = (
    "Tryb maszynowy: na stdout wyłącznie jeden dokument JSON (schemat: docs/USAGE.md), "
    "dzienniki na stderr. Kody wyjścia: 0 — sukces, 1 — niepowodzenie, 2 — błąd użycia."
)
ALLOW_EMPTY_HELP = (
    "Dopuść pusty wynik. Domyślnie pusty Markdown to błąd empty_output "
    "(kod wyjścia 1, wynik nie jest zapisywany)."
)
ALLOW_EMPTY_HINT = "Opcja --allow-empty dopuszcza pusty wynik."

#: Kod błędu (`--json`, wyjście 2): wskazano silnik usunięty z pdf2md (`--engine`/`default_engine`).
RETIRED_ENGINE_CODE = "retired_engine"

LLM_CHOICES = ("none", "ollama", "local", "claude", "openai", "gemini")
LLM_MODES = ("none", "whole_document", "by_page", "by_chunk", "by_heading")


#: Komendy logujące tylko na stderr — bez pliku logs/pdf2md.log w katalogu roboczym.
STDERR_LOG_COMMANDS = frozenset({"bench", "mcp", "serve"})


def _setup_command_logging(command: str | None, verbose: bool = False) -> None:
    if command in STDERR_LOG_COMMANDS:
        setup_logging(verbose=verbose, file_log=False)
    else:
        setup_logging(verbose=verbose)


def _mcp_settings() -> Settings:
    """Ustawienia dla `pdf2md mcp`: uszkodzony config.toml, `.env` nie w UTF-8 albo błędne
    ustawienie MCP → odmowa.

    Inne komendy plik odtwarzają, a błędne ustawienia MCP pomijają. Komunikat podaje zmienną
    albo plik, nigdy wartość (może być sekretem).
    """
    try:
        settings = config_module.load_mcp_settings()
    except config_module.DotEnvEncodingError as exc:
        raise CliError(
            f"Plik {exc.env_file} nie jest poprawnym tekstem UTF-8. Serwer MCP nie startuje — "
            "zapisz plik .env w kodowaniu UTF-8.",
            "invalid_config",
        ) from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise CliError(
            f"Plik konfiguracji {config_module._CONFIG_FILE} nie jest poprawnym TOML-em. "
            "Serwer MCP nie startuje i nie zmienia pliku — popraw go w edytorze tekstu.",
            "invalid_config",
        ) from None
    if settings.mcp_errors:
        details = "; ".join(f"{source}: {why}" for source, why in settings.mcp_errors.items())
        raise CliError(
            f"Nieprawidłowe ustawienia serwera MCP — {details}. Serwer MCP nie startuje.",
            "invalid_config",
        )
    return settings


def _startup(verbose: bool = False, command: str | None = None) -> Settings:
    _setup_command_logging(command, verbose)
    settings = _mcp_settings() if command == "mcp" else get_settings()
    importlib.import_module("pdf2md.engines")
    importlib.import_module("pdf2md.llm")
    return settings


def _normalize_name(name: str) -> str:
    return name.lower().replace(" ", "").replace("-", "").replace("_", "")


def _find_engine(name: str) -> ConversionEngine | None:
    wanted = _normalize_name(name)
    for engine in engine_registry.get_all():
        if _normalize_name(engine.name) == wanted:
            return engine
    for engine in engine_registry.get_all():
        if _normalize_name(engine.name).startswith(wanted):
            return engine
    return None


def _provider_key(provider: LLMProvider) -> str:
    # Jawny `key` wygrywa z nazwą: „…zgodne z OpenAI” to dostawca `local`, nie `openai`.
    return provider_key_of(provider)


def _find_provider(name: str) -> LLMProvider | None:
    if name == "none":
        return None
    wanted = normalize_provider_key(name)
    for provider in llm_registry.get_all():
        if _provider_key(provider) == wanted:
            return provider
    return None


def _package_installed(package_name: str) -> bool:
    if not package_name:
        # Silnik-usługa bez pakietu (vlm-endpoint) — dostępność zna tylko obiekt silnika.
        return False
    try:
        importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def _record_history_safely(
    *,
    input_path: str | Path,
    engine: str,
    llm_provider: LLMProvider | None,
    llm_mode: str,
    output_path: str | Path | None,
    status: conversion_history.HistoryStatus,
    duration_s: float,
    error_msg: str | None = None,
) -> None:
    conversion_history.record_safely(
        input_path=input_path,
        engine=engine,
        llm_provider=llm_provider.name if llm_provider is not None else "none",
        llm_mode=llm_mode,
        output_path=output_path,
        status=status,
        duration_s=duration_s,
        error_msg=error_msg,
    )


def _catalog_entry_for_engine(engine_name: str) -> dict[str, object] | None:
    normalized = _normalize_name(engine_name)
    for item in ENGINE_CATALOG:
        if _normalize_name(str(item["name"])) == normalized or str(item["key"]) == normalized:
            return item
    return None


def _engine_available(item: dict[str, object]) -> bool:
    engine = _find_engine(str(item["key"]))
    if engine is not None:
        return bool(engine.is_available())
    return _package_installed(str(item["package"]))


def _engine_ocr(item: dict[str, object]) -> bool:
    """Efektywna zdolność OCR (np. PyMuPDF4LLM z ``ocr-lite``); bez obiektu silnika — katalog.

    ``supports_ocr`` silników czyta tylko metadane pakietów, niczego ciężkiego nie importuje.
    Katalogowe ``ocr`` zostaje stałe: od niego zależy walidacja profilu skanu.
    """
    engine = _find_engine(str(item["key"]))
    return bool(engine.supports_ocr) if engine is not None else bool(item["ocr"])


def _invalid_name(exc: OSError) -> bool:
    # Windows: ERROR_INVALID_NAME (np. *.pdf) lub ERROR_FILENAME_EXCED_RANGE.
    return exc.errno == errno.ENAMETOOLONG or getattr(exc, "winerror", None) in (123, 206)


def _is_literal_file(pattern: str) -> bool:
    # isfile() ukrywa błędy odczytu. Rozwinięcie wzorca mogłoby wtedy wybrać inny plik.
    try:
        return stat.S_ISREG(os.stat(pattern).st_mode)
    except ValueError:
        return False
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as exc:
        if not _invalid_name(exc):
            raise
    if os.path.islink(pattern):
        raise CliError(f"Zerwane dowiązanie: {pattern}", "io_error")
    return False


def _input_access_error(path: str | Path) -> CliError:
    return CliError(f"Brak dostępu do ścieżki wejściowej: {path}", "io_error")


def _expand_pattern(pattern: str, *, recursive: bool) -> list[str]:
    directory, basename = os.path.split(pattern)
    try:
        if not glob.has_magic(pattern) or _is_literal_file(pattern):
            return [pattern]
        # glob ukrywa błędy listowania, więc dopasuj nazwy z tego samego odczytu.
        if not glob.has_magic(directory):
            names = os.listdir(directory or os.curdir)
            if not (recursive and basename == "**"):
                if not basename.startswith("."):
                    names = [name for name in names if not name.startswith(".")]
                matches = fnmatch.filter(names, basename)
                return sorted(os.path.join(directory, name) for name in matches)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as exc:
        if _invalid_name(exc):
            return []
        # Dla z/*/x.pdf niedostępne z oznacza brak dopasowań. Po błędzie stat
        # nie wolno jednak wybrać innego pliku zamiast dosłownej ścieżki.
        if (
            ("*" in directory or "?" in directory)
            and exc.errno in (errno.EACCES, errno.EPERM, errno.ELOOP)
            and not any(glob.iglob(pattern, recursive=recursive))
        ):
            return []
        if isinstance(exc, PermissionError):
            raise _input_access_error(pattern) from exc
        message = f"Nie można sprawdzić ścieżki wejściowej: {pattern} ({exc.strerror or exc})"
        raise CliError(message, "io_error") from exc
    return sorted(glob.glob(pattern, recursive=recursive))


def _expand_files(patterns: tuple[str, ...], *, recursive: bool = False) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for pattern in patterns:
        for match in _expand_pattern(pattern, recursive=recursive):
            path = Path(match)
            if path not in seen:
                seen.add(path)
                files.append(path)
    return files


def _input_exists(path: Path) -> bool:
    try:
        return path.exists()
    except PermissionError as exc:
        raise _input_access_error(path) from exc


def _resolve_output_paths(
    files: list[Path],
    output: str | None,
    output_dir: str | None,
) -> dict[Path, Path]:
    if output and output_dir:
        raise CliUsageError("Użyj --output albo --output-dir, nie obu naraz.", "usage_error")

    if output_dir:
        out_dir = Path(output_dir)
        return {path: out_dir / f"{path.stem}.md" for path in files}

    if output:
        out = Path(output)
        if len(files) == 1 and out.suffix.lower() in {".md", ".epub"}:
            return {files[0]: out}
        return {path: out / f"{path.stem}.md" for path in files}

    return {path: path.with_suffix(".md") for path in files}


def _real_output_target(path: Path) -> Path:
    """Rzeczywista ścieżka celu zapisu; końcowe nieistniejące nazwy są dozwolone.

    O tym, czy ścieżkę da się przejść, rozstrzyga `stat()`: `realpath` skraca
    `brak/../cel.md` do `cel.md`, choć system takiej ścieżki nie otworzy. Błąd inny niż
    brak pliku (pętla, składnik niebędący katalogiem) oraz `..` za brakującą nazwą to `OSError`.
    """
    missing: list[str] = []
    while True:
        try:
            path.stat()
        except FileNotFoundError:
            if os.path.islink(path):
                # Zerwane dowiązanie: jeden krok względem jego katalogu.
                path = path.parent / path.readlink()
            elif path.name in ("", ".."):
                raise
            else:
                missing.append(path.name)
                path = path.parent
        else:
            return path.resolve(strict=True).joinpath(*reversed(missing))


def _resolve_output_symlinks(output_paths: dict[Path, Path]) -> dict[Path, Path]:
    """Rzeczywiste cele zapisu dla wyników podanych jako dowiązanie symboliczne.

    Zwraca tylko wpisy, w których wynik jest dowiązaniem: zapis idzie do pliku, na który
    ono wskazuje (także jeszcze nieistniejącego), a samo dowiązanie zostaje.
    """
    real_paths: dict[Path, Path] = {}
    for source, target in output_paths.items():
        if not os.path.islink(target):
            continue
        try:
            real = _real_output_target(target)
        except OSError:
            raise CliUsageError(
                f"Nie można ustalić pliku wynikowego: {target} to dowiązanie zapętlone albo "
                "niedostępne. Podaj inną ścieżkę wyjściową.",
                "usage_error",
            ) from None
        if real.exists() and not real.is_file():
            raise CliUsageError(f"Dowiązanie {target} nie wskazuje zwykłego pliku.", "usage_error")
        for candidate in output_paths:
            if same_file(candidate, real):
                raise CliUsageError(SAME_FILE_MESSAGE.format(path=candidate), "usage_error")
        real_paths[source] = real
    return real_paths


def _reject_output_collisions(output_paths: dict[Path, Path], real_paths: dict[Path, Path]) -> None:
    """Dwa wejścia nie mogą trafić do jednego pliku wynikowego."""
    if len(output_paths) < 2:
        return
    system = platform.system()
    owners: dict[str, Path] = {}
    for source, target in output_paths.items():
        # Dla dowiązania porównujemy ten sam cel, który dostanie eksporter.
        key = str(real_paths[source]) if source in real_paths else os.path.realpath(target)
        # Normalizowany jest tylko klucz porównania; ścieżki zostają dosłowne.
        if system == "Darwin":
            # macOS domyślnie utożsamia wielkość liter i postać Unicode (NFC/NFD).
            key = unicodedata.normalize("NFD", key).casefold()
        elif system == "Windows":
            # Reguły Windows, nie casefold: „ß” i „ss” to tam różne nazwy.
            key = ntpath.normcase(key)
        if key in owners:
            raise CliUsageError(
                f"Pliki {owners[key]} i {source} mają ten sam plik wynikowy: {target}. "
                "Zmień nazwę jednego z plików albo wybierz osobne katalogi wyjściowe.",
                "usage_error",
            )
        owners[key] = source


def _reject_retired_engine(engine_name: str) -> None:
    """Usunięty silnik → błąd użycia z zamiennikiem; nigdy cicha podmiana innym silnikiem."""
    message = retired_engine_cli_message(engine_name)
    if message is not None:
        raise CliUsageError(message, RETIRED_ENGINE_CODE)


def _select_engine(engine_name: str) -> ConversionEngine:
    _reject_retired_engine(engine_name)
    engine = _find_engine(engine_name)
    if engine is None:
        available = ", ".join(engine.name for engine in engine_registry.get_all()) or "brak"
        raise CliUsageError(
            f"Nieznany silnik: {engine_name}. Zarejestrowane silniki: {available}",
            "unknown_engine",
        )
    return engine


def _load_conversion_profile(profile_name: str) -> Profile:
    from pdf2md.scan.profiles import ProfileError, load_profile

    try:
        return load_profile(profile_name)
    except ProfileError as exc:
        raise CliUsageError(str(exc), "invalid_profile") from exc


def _validated_scan_profile(profile: Profile) -> dict[str, object]:
    """Profil jako dane dla Scan Pipeline; nieznany silnik OCR/dostawca → błąd użycia z listą."""
    from pdf2md.scan.profiles import ProfileError, validate_scan_profile

    data: dict[str, object] = profile.model_dump()
    try:
        validate_scan_profile(data)
    except ProfileError as exc:
        raise CliUsageError(str(exc), "invalid_profile") from exc
    return data


def _engine_runnable(engine: ConversionEngine, profile: dict[str, object] | None = None) -> bool:
    """Czy TO wywołanie silnika da się wykonać (a nie: czy silnik bywa dostępny).

    Scan Pipeline liczy dostępność dla profilu, z którym zostanie faktycznie uruchomiony:
    silnik OCR z profilu albo zapasowy Marker; bez profilu (`convert` bez `--profile`,
    `compare`) jedynym kandydatem jest silnik zapasowy. Pozostałe silniki: `is_available()`.
    """
    available_for = getattr(engine, "is_available_for", None)
    if getattr(engine, "accepts_scan_profile", False) is True and callable(available_for):
        return bool(available_for(profile))
    return bool(engine.is_available())


def _profile_value(profile: Profile | None, field_name: str) -> str | None:
    if profile is None:
        return None
    value = getattr(profile.conversion, field_name)
    return value if value not in (None, "") else None


def _validate_input_formats(paths: list[Path]) -> None:
    for path in paths:
        if not is_supported_input(path):
            raise CliUsageError(
                f"Nieobsługiwany format wejściowy: {path}. Obsługiwane: PDF, JPG, PNG, TIFF.",
                "unsupported_input",
            )


def _image_page_count(path: Path) -> int:
    from PIL import Image, ImageSequence

    with Image.open(path) as image:
        return sum(1 for _ in ImageSequence.Iterator(image))


def _select_llm(llm_name: str, llm_model: str | None) -> LLMProvider | None:
    provider = _find_provider(llm_name)
    if provider is None:
        if llm_name == "none":
            return None
        # Znane nazwy/aliasy z jednej wspólnej mapy (pdf2md.llm) — bez gołego KeyError,
        # zwłaszcza gdy nazwa providera przychodzi z profilu (nie z click.Choice --llm).
        known = ", ".join(sorted(PROVIDER_ALIASES))
        raise CliUsageError(
            f"Nieznany dostawca LLM: {llm_name}. Znane: none, {known}.", "unknown_llm"
        )

    # Override modelu per-uruchomienie: jawnie związany z providerem (bind_model),
    # bez utrwalania w Settings/config.toml (spójna ścieżka z GUI). Wiązanie PRZED sprawdzeniem
    # dostępności — `local` bez modelu w configu jest gotowy dopiero z `--llm-model`.
    if isinstance(provider, LocalOpenAIProvider):
        bound = provider.bind_model(llm_model)
        reason = bound.availability_error()  # jedna sonda, od razu z powodem
        if reason is not None:
            raise CliError(
                redact_message(f"Dostawca LLM nie jest gotowy: {bound.name} — {reason}"),
                "llm_unavailable",
            )
        return bound
    if not provider.is_available():
        raise CliError(f"Dostawca LLM nie jest gotowy: {provider.name}", "llm_unavailable")
    return provider.bind_model(llm_model)


def _invalid_config_message(exc: ValidationError) -> str:
    """Błąd wczytania config.toml: pole i powód, NIGDY wartość (może być sekretem)."""
    first = exc.errors()[0]
    loc = first.get("loc")
    field = str(loc[0]) if loc else "?"
    return (
        f"Nieprawidłowa konfiguracja w {config_module._CONFIG_FILE}: {field}: {first['msg']}. "
        "Popraw ten plik w edytorze tekstu."
    )


def _is_secret_key(key: str) -> bool:
    """Czy klucz konfiguracji to sekret (klucz API albo token usługi) — nigdy na ekran."""
    return key.endswith(("_api_key", "_api_token"))


def _mask_secret(secret: str) -> str:
    if not secret:
        return "brak"
    if len(secret) <= 8:
        return "***"
    return f"{secret[:4]}...{secret[-4:]}"


def _coerce_config_value(field_name: str, value: str, settings: Settings) -> object:
    current = getattr(settings, field_name)
    if isinstance(current, bool):
        lowered = value.lower()
        if lowered in {"1", "true", "yes", "tak", "on"}:
            return True
        if lowered in {"0", "false", "no", "nie", "off"}:
            return False
        raise click.ClickException(f"Wartość dla {field_name} musi być bool: true/false")
    # bool przed int przed float: bool jest podklasą int, a int podklasą docelową float —
    # kolejność testów isinstance MUSI iść od najwęższego typu do najszerszego.
    if isinstance(current, int):
        try:
            return int(value)
        except ValueError as exc:
            raise click.ClickException(
                f"Wartość dla {field_name} musi być liczbą całkowitą"
            ) from exc
    if isinstance(current, float):
        try:
            return float(value)
        except ValueError as exc:
            raise click.ClickException(
                f"Wartość dla {field_name} musi być liczbą zmiennoprzecinkową"
            ) from exc
    return value


def _normalize_config_key(key: str) -> str:
    aliases = {
        "llm.enabled": "llm_enabled",
        "llm.provider": "llm_provider",
        "llm.mode": "llm_mode",
        "conversion.default_engine": "default_engine",
        "conversion.default_output_dir": "default_output_dir",
        "conversion.default_language": "default_language",
        "api_keys.anthropic_api_key": "anthropic_api_key",
        "api_keys.openai_api_key": "openai_api_key",
        "api_keys.gemini_api_key": "gemini_api_key",
        "marker.marker_mode": "marker_mode",
        "marker.marker_device": "marker_device",
        "marker.marker_workers": "marker_workers",
        "marker.marker_max_pages": "marker_max_pages",
        "docling.docling_device": "docling_device",
        "docling.docling_ocr_engine": "docling_ocr_engine",
        "docling.docling_pipeline": "docling_pipeline",
    }
    normalized = key.strip().replace("-", "_")
    if normalized in aliases:
        return aliases[normalized]
    if "." in normalized:
        return normalized.split(".")[-1]
    return normalized


# Wspólny opis minimum karty — reużywany w stanach no_gpu i arch_too_old (spójność komunikatu).
MIN_CARD = (
    "Silniki wymagające CUDA potrzebują karty NVIDIA Turing (compute 7.5) lub nowszej: "
    "GTX 16-series (GTX 1650/1660), RTX 20-series (RTX 2060+), lub dowolna RTX 30/40/50-series. "
    "Starsze (GTX 10-series Pascal i wcześniejsze) nie są obsługiwane przez build cu130."
)


def _hardware_summary(hw: HardwareInfo, cuda_version: str) -> str:
    """Buduje wykonalny, gradacyjny opis sprzętu do sekcji GPU w doctorze (komunikat per stan)."""
    name = hw.name or "GPU"
    vram = f"{hw.vram_gb:.0f} GB" if hw.vram_gb is not None else "nieznany VRAM"
    if hw.state == "ok":
        version = cuda_version or "?"
        vram_ok = f"{hw.vram_gb:.0f}" if hw.vram_gb is not None else "?"
        return f"✅ CUDA {version} · {hw.name} · {vram_ok} GB · {hw.arch}"
    if hw.state == "arch_too_old":
        cap = f"compute {hw.compute_cap}" if hw.compute_cap else "architektura sprzed Turinga"
        return (
            f"⚠️ Karta {name} ({vram}, {cap}) jest ZBYT STARA na tryb GPU — build cu130 wymaga "
            "≥ sm_75 (Turing). GPU niedostępne, działa tylko CPU. Aktualizacja sterownika NIE "
            f"pomoże (architektura za stara). {MIN_CARD} (INSTALL.md §12.)"
        )
    if hw.state == "driver_too_old":
        return (
            f"⚠️ Karta {name} ({vram}) wykryta, ale sterownik wspiera tylko CUDA {hw.driver_cuda}. "
            "Zaktualizuj sterownik NVIDIA do wersji z CUDA 13 "
            "(https://www.nvidia.com/Download/index.aspx). Bez aktualizacji — tryb CPU."
        )
    if hw.state == "no_torch":
        msg = (
            "ℹ️ PyTorch nie jest zainstalowany w tym środowisku — uruchom z venv pdf2md albo "
            "zainstaluj zależności: `uv sync --extra engines-core`. (Do tego czasu tryb CPU.)"
        )
        # Gdy znamy compute_cap karty (z nvidia-smi) i jest za stara — ostrzeż, by nie tracić
        # czasu na instalację torcha „pod GPU"; silniki CUDA i tak nie ruszą na tej architekturze.
        if is_compute_cap_too_old(hw.compute_cap):
            msg += (
                f" Uwaga: wykryta karta ({name}, compute {hw.compute_cap}) i tak jest zbyt stara "
                "na GPU — silniki CUDA nie ruszą nawet po instalacji torcha; nadają się tylko "
                "silniki CPU."
            )
        return msg
    if hw.state == "no_gpu":
        return (
            "ℹ️ Brak karty NVIDIA — tryb CPU. Silniki CPU (PyMuPDF4LLM, Marker, Docling) działają; "
            f"silniki wymagające CUDA są niedostępne. {MIN_CARD}"
        )
    return f"⚠️ Karta {name} wykryta, ale CUDA niedostępna dla torcha (przyczyna nieustalona). Tryb CPU."


def _min_vram_gb(item: dict[str, object]) -> float:
    """Orientacyjny próg VRAM silnika w GiB (0 = silnik działa na CPU)."""
    value = item.get("min_vram_gb", 0)
    return float(value) if isinstance(value, (int, float)) else 0.0


def _engine_is_server_backed(item: dict[str, object]) -> bool:
    """Czy silnik działa jako klient HTTP zewnętrznego serwera VLM (a nie lokalny proces).

    Dotyczy silników z flagą ``server_backed`` w katalogu (PaddleOCR-VL): inferencja żyje na
    serwerze i lokalne GPU nie jest wymagane, więc silnik jest wykonalny także spod natywnego
    Windows (serwer stoi w WSL2/Linux).
    """
    return bool(item.get("server_backed"))


def _engine_feasibility(item: dict[str, object], hw: HardwareInfo) -> str:
    """Wykonalność silnika względem wykrytego sprzętu (✅ / ⚠️ / ❌).

    Progi VRAM są SZACUNKAMI — stąd pas „⚠️ na granicy" zamiast twardego „nie" tam, gdzie da
    się docisnąć dostrajaniem. Wymiary systemu:

    * silnik-usługa (klient HTTP serwera vLLM: PaddleOCR-VL) jest wykonalny niezależnie od OS
      — liczy się osiągalność serwera, nie lokalne GPU;
    * lokalny proces vLLM (MinerU) pod natywnym Windows nie ruszy, choćby VRAM starczał.
    """
    # Silnik-usługa: pytamy realny silnik o osiągalność serwera (klient działa też z Windows).
    if _engine_is_server_backed(item):
        engine = _find_engine(str(item["key"]))
        is_configured = getattr(engine, "is_configured", None)
        if callable(is_configured) and not is_configured():
            # Pusty adres serwera = silnik wyłączony; bez pingu (żadnych połączeń).
            return "⚠️ nieskonfigurowany — ustaw adres serwera, zob. docs/ENGINES.md"
        if engine is not None and engine.is_available():
            return "✅ serwer osiągalny"
        # Serwer nieosiągalny — to klient, więc podpowiedź o SERWERZE, nie o lokalnym CUDA/VRAM.
        return "⚠️ wymaga serwera vLLM (Linux/WSL2) — uruchom serwer, zob. INSTALL.md"

    # Lokalny proces oparty na vLLM pod natywnym Windows nie ruszy, choćby VRAM starczał.
    if item.get("linux_only_local") and platform.system() != "Linux":
        return "❌ wymaga Linux/WSL"

    min_vram = _min_vram_gb(item)
    requires_gpu = bool(item.get("gpu"))

    if min_vram == 0:
        return "✅ CPU"

    if hw.state == "ok" and hw.vram_gb is not None:
        vram = hw.vram_gb
        if vram >= min_vram:
            return "✅ zmieści się"
        if vram >= min_vram * 0.7:
            return "⚠️ na granicy (dostraja --gpu_memory_utilization / --max_model_len)"
        return f"❌ za mało VRAM (~{min_vram:.0f} GB, masz {vram:.0f})"

    # Brak działającego GPU — podpowiedź MUSI pasować do przyczyny (ta sama co „Ocena sprzętu").
    if requires_gpu:
        reason = {
            "arch_too_old": "karta za stara na GPU",
            "driver_too_old": "zaktualizuj sterownik",
            "no_torch": "zainstaluj torch / zły venv",
            "no_gpu": "brak karty",
        }.get(hw.state)
        if reason is not None:
            return f"❌ wymaga CUDA ({reason})"
        return "❌ wymaga działającego CUDA"
    # Silnik z fallbackiem CPU (Marker/Docling/MinerU-pipeline) — działa, tylko wolno.
    return "✅ CPU (wolno)"


def _env_flag(name: str) -> bool:
    """Czyta flagę bool ze zmiennej środowiskowej (1/true/yes/on = włączona)."""
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _plain_console() -> Console:
    """Konsola pod stabilne snapshoty: bez ANSI/kolorów i ze stałą szerokością.

    Treść (statusy, wersje, emoji) bez zmian — deterministyczna jest tylko prezentacja:
    brak kolorów eliminuje sekwencje ANSI, a stała szerokość usuwa zależność od terminala.
    """
    return Console(no_color=True, highlight=False, force_terminal=False, width=100)


def _literal_title(title: str) -> Text:
    """Tytuł tabeli z danymi użytkownika: dosłowny, w domyślnym stylu tytułu."""
    return Text(title, style="table.title")


def _engine_status(item: dict[str, object]) -> str:
    """Status silnika jako stabilny kod: available / server_unreachable / requires_linux /
    not_installed (wspólny dla tabeli tekstowej i `--json`)."""
    if _engine_available(item):
        return "available"
    if _engine_is_server_backed(item):
        # Silnik-usługa (klient HTTP vLLM): niedostępny = serwer nieosiągalny, nie brak Linuksa.
        return "server_unreachable"
    if item.get("linux_only_local") and platform.system() != "Linux":
        # Lokalny proces na vLLM — pod natywnym Windows nie ruszy; hint instalacji mylił.
        return "requires_linux"
    return "not_installed"


def _engine_rows(hw: HardwareInfo) -> list[dict[str, Any]]:
    """Katalog silników ze stanem środowiska — dane komend `list-engines`/`doctor` w `--json`."""
    rows: list[dict[str, Any]] = []
    for item in ENGINE_CATALOG:
        status = _engine_status(item)
        rows.append(
            {
                "key": str(item["key"]),
                "name": str(item["name"]),
                "available": status == "available",
                "status": status,
                "feasibility": _engine_feasibility(item, hw),
                "scope": str(item["scope"]),
                "ocr": _engine_ocr(item),
                "gpu": bool(item.get("gpu")),
                "llm": bool(item["llm"]),
                "license": str(item["license"]),
                "min_vram_gb": _min_vram_gb(item),
                "description": str(item["description"]),
                "hint": str(item["hint"]),
            }
        )
    return rows


def _print_engine_table(hw: HardwareInfo | None = None, out: Console | None = None) -> None:
    out = out or console
    if hw is None:
        hw = detect_hardware()
    table = Table(title="Silniki konwersji")
    table.add_column("Nazwa")
    table.add_column("Status")
    table.add_column("Wykonalność")
    table.add_column("Core/Opc.")
    table.add_column("OCR")
    table.add_column("GPU")
    table.add_column("LLM")
    table.add_column("Licencja")
    table.add_column("Opis")

    for row in _engine_rows(hw):
        description = row["description"]
        if row["status"] == "available":
            status = "✅ Dostępny"
        elif row["status"] == "server_unreachable":
            status = "❌ Niedostępny (serwer nieosiągalny)"
            description = (
                f"{description}\nUWAGA: silnik-usługa (klient HTTP serwera vLLM) — uruchom serwer "
                "(Linux/WSL2), zob. INSTALL.md. Sam klient działa też pod Windows."
            )
        elif row["status"] == "requires_linux":
            status = "❌ Niedostępny (wymaga Linux/WSL)"
            description = (
                f"{description}\nUWAGA: lokalny proces oparty na vLLM — działa tylko pod "
                "Linux/WSL, nie pod natywnym Windows."
            )
        else:
            status = "❌ Niezainstalowany"
            description = f"{description}\nHint: {row['hint']}"
        table.add_row(
            row["name"],
            status,
            row["feasibility"],
            row["scope"],
            "tak" if row["ocr"] else "nie",
            "wymagane" if row["gpu"] else "nie",
            "tak" if row["llm"] else "nie",
            row["license"],
            description,
        )
    out.print(table)


_LLM_STATUS_LABELS = {
    "missing_api_key": "⚠️ Brak klucza API",
    "not_configured": "⚪ Nieskonfigurowany",
    "not_checked": "⚪ Niesprawdzony (adres w sieci)",
    "ready": "✅ Gotowy",
    "unavailable": "❌ Niedostępny",
}


def _llm_status_code(provider: LLMProvider, settings: Settings) -> str:
    """Status dostawcy LLM jako stabilny kod.

    ``ready`` / ``missing_api_key`` / ``unavailable``; dla dostawcy ``local`` także
    ``not_configured`` (brak adresu albo modelu — bez połączenia) i ``not_checked`` (adres
    spoza tego komputera — bez domyślnej sondy; sprawdzi go ``doctor --probe-remote``).
    """
    if isinstance(provider, LocalOpenAIProvider):
        if provider.config_problem() is not None:
            return "not_configured"
        if not provider.probe_allowed_by_default():
            return "not_checked"
    key = _provider_key(provider)
    api_key = {
        "anthropic": settings.anthropic_api_key,
        "openai": settings.openai_api_key,
        "gemini": settings.gemini_api_key,
    }.get(key, "")
    if provider.requires_api_key and not api_key:
        return "missing_api_key"
    return "ready" if provider.is_available() else "unavailable"


def _llm_rows(settings: Settings) -> list[dict[str, Any]]:
    """Dostawcy LLM ze stanem — dane komendy `list-llm` (tabela tekstowa i `--json`)."""
    model_by_key = {
        "ollama": settings.ollama_model,
        "anthropic": settings.anthropic_model,
        "openai": settings.openai_model,
        "gemini": settings.gemini_model,
        "local": settings.local_llm_model,
    }
    rows: list[dict[str, Any]] = []
    for provider in llm_registry.get_all():
        key = _provider_key(provider)
        status = _llm_status_code(provider, settings)
        rows.append(
            {
                "key": key,
                "name": provider.name,
                "available": status == "ready",
                "status": status,
                "model": model_by_key.get(key) or provider.default_model,
                "requires_api_key": bool(provider.requires_api_key),
                "description": provider.description,
            }
        )
    return rows


def _print_llm_table(settings: Settings) -> None:
    table = Table(title="Dostawcy LLM")
    table.add_column("Nazwa")
    table.add_column("Status")
    table.add_column("Model")
    table.add_column("API key")
    table.add_column("Opis")

    for row in _llm_rows(settings):
        api_key = "wymagany" if row["requires_api_key"] else "nie"
        table.add_row(
            row["name"],
            _LLM_STATUS_LABELS[row["status"]],
            Text(str(row["model"] or "")),
            api_key,
            row["description"],
        )
    console.print(table)


def _print_dry_run(
    files: list[Path],
    output_paths: dict[Path, Path],
    engine: ConversionEngine,
    llm_name: str,
    engine_available: bool,
) -> None:
    deps = check_all()
    for path in files:
        table = Table(title=_literal_title(f"Plan konwersji: {path}"))
        table.add_column("Pole")
        table.add_column("Wartość", overflow="fold")
        if is_image_input(path):
            table.add_row("Typ wejścia", "obraz")
            table.add_row("Strony/klatki", str(_image_page_count(path)))
        else:
            pdf_info = detect_pdf_type(str(path))
            table.add_row("Typ PDF", str(pdf_info["type"]))
            table.add_row("Strony", str(pdf_info["pages"]))
        table.add_row("Silnik", engine.name)
        table.add_row("Silnik dostępny", "tak" if engine_available else "nie")
        table.add_row("LLM", Text(llm_name))
        table.add_row("Wyjście", Text(str(output_paths[path])))
        table.add_row(
            "Tesseract",
            "tak" if deps["tesseract"]["available"] else "nie",
        )
        table.add_row("Pandoc", "tak" if deps["pandoc"] else "nie")
        table.add_row("Calibre", "tak" if deps["calibre"] else "nie")
        table.add_row("Ollama", "tak" if deps["ollama"]["available"] else "nie")
        console.print(table)


def _print_comparison(
    source: Path,
    results: list[EngineComparison],
    unavailable: list[str],
    *,
    scored: bool,
    out: Console | None = None,
) -> None:
    out = out or console
    table = Table(title=_literal_title(f"Porównanie silników: {source.name}"))
    table.add_column("Silnik")
    table.add_column("Status", justify="center")
    table.add_column(Text("Czas [s]"), justify="right")
    table.add_column("Znaki", justify="right")
    table.add_column("Nagłówki", justify="right")
    table.add_column("Tabele", justify="right")
    if scored:
        table.add_column("Ocena LLM", justify="right")
    table.add_column("Plik")
    for result in results:
        row: list[str | Text]
        if result.status == "ok" and result.metrics is not None:
            row = [
                result.engine,
                "[green]✓[/]",
                f"{result.duration_s:.2f}",
                str(result.metrics.chars),
                str(result.metrics.headings),
                str(result.metrics.tables),
            ]
            if scored:
                row.append("—" if result.llm_score is None else str(result.llm_score))
            row.append(Text(result.output_path.name) if result.output_path else "—")
        else:
            row = [result.engine, "[red]✗[/]", f"{result.duration_s:.2f}", "—", "—", "—"]
            if scored:
                row.append("—")
            row.append(Text((result.error or "")[:60], style="red"))
        table.add_row(*row)
    out.print(table)
    if unavailable:
        out.print(f"[dim]Pominięto (niedostępne): {', '.join(unavailable)}[/]")


def _export_result(
    markdown: str,
    output_path: Path,
    epub_backend: str = "pandoc",
    source: Path | None = None,
    real_path: Path | None = None,
) -> Path:
    """Zapisuje wynik; ``real_path`` to cel dowiązania podanego jako ``output_path``.

    Format wynika z podanej nazwy, zapis (atomowy, obok rzeczywistego pliku) idzie do
    ``real_path``, a zwracana jest ścieżka podana przez użytkownika. Tytuł EPUB pochodzi
    z pliku wejściowego (``source``), nie z nazwy wyniku.
    """
    if output_path.suffix.lower() == ".epub":
        export_epub = partial(
            build_epub_exporter(epub_backend).export,
            markdown,
            source_dir=output_path.parent,
            title=document_title(source) if source is not None else None,
        )
        if real_path is None:
            return export_epub(output_path)

        def write_epub(tmp: Path) -> None:
            # Pandoc i Calibre wybierają format po rozszerzeniu i zapisują w miejscu.
            epub = tmp.with_suffix(".epub")
            export_epub(epub)
            if epub != tmp:
                epub.replace(tmp)

        atomic_write_file(real_path, write_epub)
    else:
        MarkdownExporter().export(markdown, real_path or output_path)
    return output_path


def _detect_os_label() -> str:
    system = platform.system()
    if system == "Linux":
        try:
            version = Path("/proc/version").read_text(encoding="utf-8").lower()
            if "microsoft" in version or "wsl" in version:
                return "WSL/Linux"
        except OSError:
            pass
    return system


def _ollama_model_report(ollama: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Model Ollamy z configu i czy jest na serwerze — z listy już pobranej przez `check_all`.

    ``model_present`` = ``None``, gdy serwer nie odpowiedział (nie wiadomo); bez nowego połączenia.
    """
    models = sorted(str(model) for model in ollama.get("models", []))
    configured = settings.ollama_model.strip() or None
    present: bool | None = None
    if configured is not None and ollama.get("available"):
        # Ollama dopisuje `:latest` do nazwy bez tagu — `qwen3` i `qwen3:latest` to ten sam model.
        wanted = configured if ":" in configured else f"{configured}:latest"
        present = configured in models or wanted in models
    return {
        "available": bool(ollama.get("available")),
        "models": models,
        "model": configured,
        "model_present": present,
    }


def _local_llm_report(probe_remote: bool) -> dict[str, Any]:
    """Stan dostawcy `local` dla `doctor`: sonda tylko dla adresu lokalnego albo na żądanie."""
    provider = next(
        (p for p in llm_registry.get_all() if isinstance(p, LocalOpenAIProvider)),
        LocalOpenAIProvider(),
    )
    probe = provider.configured() and (probe_remote or provider.probe_allowed_by_default())
    data = provider.report(probe=probe)
    if isinstance(data.get("error"), str):
        data["error"] = redact_message(data["error"])
    return data


def _model_presence_label(report: dict[str, Any]) -> str:
    """„model — ✅ jest na serwerze / ❌ brak / ❔ nie sprawdzono” dla tekstowego `doctor`."""
    model = report.get("model")
    if not model:
        return "nie ustawiono"
    present = report.get("model_present")
    if present is True:
        return f"{model} — ✅ jest na serwerze"
    if present is False:
        return f"{model} — ❌ brak na serwerze"
    return f"{model} — ❔ nie sprawdzono (serwer nie odpowiada)"


def _local_llm_panel_text(report: dict[str, Any]) -> str:
    """Treść panelu dostawcy `local` w tekstowym `doctor` (bez sekretów)."""
    if not report["configured"]:
        return "Status: ⚪ wyłączony (pusty local_llm_url — żadnych połączeń)"
    lines = [f"Adres: {report['endpoint']}"]
    if not report["checked"] and report["error"] is None:
        lines.append(
            "Status: ⚪ nie sprawdzono — adres spoza tego komputera "
            "(użyj `pdf2md doctor --probe-remote`)"
        )
    elif report["available"]:
        lines.append("Status: ✅ odpowiada na /v1/models")
        lines.append(f"Modele: {', '.join(report['models']) or 'brak'}")
    else:
        lines.append(f"Status: ❌ {report['error']}")
    if report["checked"] and report["available"]:
        lines.append(f"Model z configu: {_model_presence_label(report)}")
    else:
        lines.append(f"Model z configu: {report['model'] or 'nie ustawiono'}")
    lines.append(f"Klucz API: {'ustawiony' if report['api_key'] else 'brak'}")
    return "\n".join(lines)


def _doctor_data(
    deps: dict[str, Any],
    hw: HardwareInfo,
    settings: Settings,
    local_llm: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dane `doctor --json`. Klucze API: wyłącznie informacja „ustawiony" (bez maski sekretu)."""
    gpu = deps["gpu"]
    tesseract = deps["tesseract"]
    ollama = deps["ollama"]
    system = deps.get("system", {})
    if local_llm is None:
        local_llm = _local_llm_report(probe_remote=False)
    return {
        "system": {
            "os": _detect_os_label(),
            "python": sys.version.split()[0],
            "platform": str(system.get("platform", "")),
        },
        "gpu": {
            "torch_available": bool(gpu.get("torch_available")),
            "cuda_available": bool(gpu.get("cuda_available")),
            "cuda_usable": bool(gpu.get("cuda_usable")),
            "cuda_version": str(gpu.get("cuda_version") or hw.driver_cuda or "") or None,
            "device": str(gpu.get("device_name") or hw.name or "") or None,
            "vram_gb": hw.vram_gb,
            "state": hw.state,
            "summary": _hardware_summary(hw, str(gpu.get("cuda_version") or "")),
        },
        "tools": {
            "tesseract": {
                "available": bool(tesseract["available"]),
                "version": str(tesseract.get("version") or "") or None,
                "languages": sorted(str(lang) for lang in tesseract.get("languages", [])),
            },
            "poppler": bool(deps["poppler"]),
            "pandoc": bool(deps["pandoc"]),
            "calibre": bool(deps["calibre"]),
        },
        "ollama": _ollama_model_report(ollama, settings),
        "local_llm": local_llm,
        "engines": _engine_rows(hw),
        "api_keys": {
            "anthropic": bool(settings.anthropic_api_key),
            "openai": bool(settings.openai_api_key),
            "gemini": bool(settings.gemini_api_key),
            "local_llm": bool(settings.local_llm_api_key),
        },
    }


def _human_console(json_mode: bool) -> Console:
    """Konsola komunikatów dla człowieka: stdout w trybie tekstowym, stderr przy `--json`."""
    return err_console if json_mode else console


def _file_entry(
    path: Path,
    *,
    status: str,
    output: Path | str | None = None,
    pages: int | None = None,
    chars: int | None = None,
    duration_s: float = 0.0,
    warnings: list[str] | None = None,
    error: dict[str, str] | None = None,
    pdf_type: str | None = None,
) -> dict[str, Any]:
    """Wpis pojedynczego pliku w `--json` (`convert.files[]`, `scan.file`) — stały zestaw kluczy."""
    return {
        "input": str(path),
        "input_type": "image" if is_image_input(path) else "pdf",
        "pdf_type": pdf_type,
        "status": status,
        "output": str(output) if output else None,
        "pages": pages,
        "chars": chars,
        "duration_s": round(duration_s, 3),
        "warnings": list(warnings or []),
        "error": error,
    }


def _report_file_error(json_mode: bool, label: str, message: str) -> None:
    """Zgłasza błąd pliku/silnika człowiekowi: Rich na stdout, a przy `--json` czysty stderr."""
    if json_mode:
        # Bez Rich: komunikat w jednym wierszu (bez zawijania), żeby dało się go grepować.
        click.echo(f"Błąd: {label}: {message}", err=True)
    else:
        console.print(Text.assemble(("Błąd:", "red"), f" {label}: {message}"))


def _conversion_failed(failed: int, total: int, unit: str = "plików") -> dict[str, str]:
    return error_dict("conversion_failed", f"Nieudane: {failed} z {total} {unit}.")


class _CliGroup(JsonAwareGroup):
    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        if args is None and _WINDOWS and windows_expand_args:
            command = self._command_name(sys.argv[1:])
            if command in {"convert", "scan", "compare", "forms", "ocr-pdf"}:
                # Zachowaj ~ i zmienne, ale nie pozwól Click zamienić r[1].pdf na r1.pdf.
                args = [os.path.expandvars(os.path.expanduser(arg)) for arg in sys.argv[1:]]
            if command == "convert":
                # Tylko przy rozwijaniu sys.argv Click obsługiwał rekursywne **.
                obj = extra.get("obj")
                extra["obj"] = dict(obj if isinstance(obj, dict) else {}, recursive_glob=True)
        return super().main(
            args,
            prog_name,
            complete_var,
            standalone_mode=standalone_mode,
            windows_expand_args=windows_expand_args,
            **extra,
        )


@click.group(cls=_CliGroup)
@click.version_option(__version__, prog_name="pdf2md")
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Konwerter PDF do Markdown z obsługą wielu silników i modeli LLM."""
    ctx.ensure_object(dict)
    # `convert` inicjalizuje się sam, dopiero po sprawdzeniu wejść i kolizji wyników:
    # błąd użycia nie może zostawić katalogu logs/ ani domyślnego configu.
    if ctx.invoked_subcommand != "convert":
        _initialize_cli(ctx, ctx.invoked_subcommand)


def _initialize_cli(ctx: click.Context, command: str | None) -> Settings:
    """Logowanie, config i rejestry; ustawienia trafiają do wspólnego ``ctx.obj``."""
    try:
        settings = _startup(verbose=False, command=command)
    except ValidationError as exc:
        # Bez śladu wyjątku: tekst ValidationError zawiera `input_value`, czyli np. adres
        # local_llm_url z danymi logowania — pokazujemy tylko pole i powód.
        raise CliError(_invalid_config_message(exc), "invalid_config") from None
    ctx.obj["settings"] = settings
    # Klucze API nigdy nie mogą trafić do komunikatów dokumentu `--json` (np. z wyjątku SDK).
    register_secrets(ctx, config_module.api_key_values(settings))
    return settings


@cli.command()
@click.argument("files", nargs=-1, required=True)
@click.option("--engine", "-e", help="Silnik konwersji, np. pymupdf4llm albo marker.")
@click.option("--profile", "-p", "profile_name", help="Profil/preset konwersji YAML.")
@click.option("--output", "-o", help="Plik wyjściowy .md/.epub albo katalog dla wielu plików.")
@click.option("--output-dir", help="Katalog dla wyników batch.")
@click.option(
    "--llm",
    "llm_name",
    type=click.Choice(LLM_CHOICES),
    default=None,
    help="Dostawca LLM (nadpisuje profil; domyślnie none).",
)
@click.option("--llm-model", help="Model LLM nadpisujący config tylko dla tego uruchomienia.")
@click.option(
    "--llm-mode",
    type=click.Choice(LLM_MODES),
    default=None,
    help="Tryb post-processingu LLM (nadpisuje profil; domyślnie none).",
)
@click.option("--lang", default=None, help="Język OCR (nadpisuje profil; domyślnie pol+eng).")
@click.option(
    "--epub-backend",
    type=click.Choice(EPUB_BACKENDS),
    default=None,
    help="Backend eksportu EPUB (nadpisuje config); fallback na Pandoc gdy Calibre brak.",
)
@click.option(
    "--extract-images",
    is_flag=True,
    help="Wyciągnij obrazy z PDF do <output>_images i dodaj referencje Markdown.",
)
@click.option(
    "--image-min-size",
    type=click.IntRange(min=1),
    default=100,
    show_default=True,
    help="Minimalna szerokość i wysokość obrazu do ekstrakcji, w pikselach.",
)
@click.option("--password", help="Hasło do zaszyfrowanych PDF-ów w tym uruchomieniu.")
@click.option("--dry-run", is_flag=True, help="Pokaż plan bez konwersji.")
@click.option("--allow-empty", is_flag=True, help=ALLOW_EMPTY_HELP)
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
@click.option("--verbose", "-v", is_flag=True, help="Szczegółowy output.")
@click.pass_context
def convert(
    ctx: click.Context,
    files: tuple[str, ...],
    engine: str | None,
    profile_name: str | None,
    output: str | None,
    output_dir: str | None,
    llm_name: str | None,
    llm_model: str | None,
    llm_mode: str | None,
    lang: str | None,
    epub_backend: str | None,
    extract_images: bool,
    image_min_size: int,
    password: str | None,
    dry_run: bool,
    allow_empty: bool,
    json_mode: bool,
    verbose: bool,
) -> None:
    """Konwertuje jeden lub wiele plików PDF do Markdown.

    Kody wyjścia: 0 — wszystkie pliki udane, 1 — co najmniej jeden plik nieudany
    (w tym pusty wynik: empty_output), 2 — błąd użycia.
    """
    out = _human_console(json_mode)
    try:
        input_files = _expand_files(files, recursive=ctx.obj.get("recursive_glob", False))
        if not input_files:
            raise CliUsageError("Nie znaleziono plików wejściowych.", "no_input_files")

        missing = [str(path) for path in input_files if not _input_exists(path)]
        if missing:
            raise CliUsageError(f"Plik nie istnieje: {missing[0]}", "file_not_found")
        _validate_input_formats(input_files)

        output_paths = _resolve_output_paths(input_files, output, output_dir)
        real_output_paths = _resolve_output_symlinks(output_paths)
        _reject_output_collisions(output_paths, real_output_paths)
        for source in real_output_paths:
            # Za dowiązaniem idziemy tylko wtedy, gdy użytkownik sam wskazał je przez -o;
            # nazwa wyliczona z wejścia nie może wyprowadzić zapisu poza katalog wyników.
            target = output_paths[source]
            if not output or target != Path(output):
                raise CliUsageError(
                    f"Plik wynikowy {target} jest dowiązaniem symbolicznym. Aby zapisać wynik "
                    "w pliku, na który wskazuje, podaj to dowiązanie jawnie: -o <plik>.",
                    "usage_error",
                )
    except Exception as exc:
        # Ścieżka w komunikacie może zawierać klucz API. Klucze czytamy dopiero tutaj,
        # samym odczytem: bez logs/, bez tworzenia i bez walidacji configu.
        register_secrets(ctx, config_module.peek_api_keys())
        # JSON redaguje JsonAwareGroup (oba kanały); w trybie tekstowym zgłaszamy kopię
        # z zamaskowanym komunikatem — ClickException.message jest finalne.
        if not json_mode and isinstance(exc, CliError):
            if password:
                register_secrets(ctx, [password])
            raise type(exc)(redact_message(exc.message), exc.code) from None
        raise

    # Dopiero teraz pierwsze zapisy: logs/ i domyślny config.
    settings = _initialize_cli(ctx, "convert")
    if verbose:
        setup_logging(verbose=True)
    conversion_profile = _load_conversion_profile(profile_name) if profile_name else None
    engine_name = engine or _profile_value(conversion_profile, "engine") or settings.default_engine
    selected_engine = _select_engine(engine_name)
    scan_kwargs: dict[str, object] = {}
    is_scan_engine = getattr(selected_engine, "accepts_scan_profile", False) is True
    if is_scan_engine:
        # Scan Pipeline sam steruje korektą LLM (sekcja `llm_cleanup` profilu). Przekazujemy mu
        # profil i WYŁĄCZNIE jawnie podane flagi — wartości domyślne (`none`) ani preset
        # `conversion.llm` nie mogą nadpisać profilu; generyczny post-processing jest wyłączony.
        if conversion_profile is not None:
            scan_kwargs["profile"] = _validated_scan_profile(conversion_profile)
        if llm_name is not None:
            scan_kwargs["llm_provider"] = llm_name
        if llm_model:
            scan_kwargs["llm_model"] = llm_model
        llm_name, llm_model, llm_mode = "none", None, "none"
    lang = lang or _profile_value(conversion_profile, "lang") or "pol+eng"
    llm_name = llm_name or _profile_value(conversion_profile, "llm") or "none"
    llm_model = llm_model or _profile_value(conversion_profile, "llm_model")
    llm_mode = llm_mode or _profile_value(conversion_profile, "llm_mode") or "none"
    selected_epub_backend = epub_backend or settings.epub_backend

    # Dostępność i dostawca korekty liczone dla TEGO wywołania (profil + jawne flagi).
    scan_profile = cast("dict[str, object] | None", scan_kwargs.get("profile"))
    engine_available = _engine_runnable(selected_engine, scan_profile)

    def _json_data(
        entries: list[dict[str, Any]],
        *,
        llm: str | None,
        plan: dict[str, Any] | None,
        elapsed: float,
    ) -> dict[str, Any]:
        ok_count = sum(1 for entry in entries if entry["status"] == "ok")
        failed_count = sum(1 for entry in entries if entry["status"] == "error")
        return {
            "engine": selected_engine.name,
            "llm": llm,
            "llm_mode": llm_mode,
            "dry_run": dry_run,
            "allow_empty": allow_empty,
            "plan": plan,
            "files": entries,
            "summary": {
                "total": len(entries),
                "ok": ok_count,
                "failed": failed_count,
                "duration_s": round(elapsed, 3),
            },
        }

    if dry_run:
        # Scan Pipeline: plan pokazuje dostawcę korekty WSKAZANEGO przez profil/flagę — sama
        # nazwa z rejestru, bez sprawdzania dostępności (żadnego kontaktu z dostawcą).
        planned_llm: str | None = None
        if is_scan_engine:
            planned_llm = cast(Any, selected_engine).planned_llm_provider(
                scan_profile, scan_kwargs.get("llm_provider")
            )
        if not json_mode:
            _print_dry_run(
                input_files,
                output_paths,
                selected_engine,
                (planned_llm or "none") if is_scan_engine else llm_name,
                engine_available,
            )
            return
        deps = check_all()
        planned: list[dict[str, Any]] = []
        for path in input_files:
            if is_image_input(path):
                pdf_type, pages = None, _image_page_count(path)
            else:
                pdf_info = detect_pdf_type(str(path))
                pdf_type, pages = str(pdf_info["type"]), int(pdf_info["pages"])
            planned.append(
                _file_entry(
                    path,
                    status="planned",
                    output=output_paths[path],
                    pages=pages,
                    pdf_type=pdf_type,
                )
            )
        plan = {
            "engine_available": engine_available,
            "tools": {
                "tesseract": bool(deps["tesseract"]["available"]),
                "pandoc": bool(deps["pandoc"]),
                "calibre": bool(deps["calibre"]),
                "ollama": bool(deps["ollama"]["available"]),
            },
        }
        emit_result(_json_data(planned, llm=planned_llm, plan=plan, elapsed=0.0))
        return

    if password is None:
        encrypted = [
            str(path) for path in input_files if not is_image_input(path) and is_pdf_encrypted(path)
        ]
        if encrypted:
            raise CliUsageError(
                f"PDF zaszyfrowany: {encrypted[0]}. Podaj hasło flagą --password.",
                "password_required",
            )
    else:
        # Hasło jest sekretem całego wywołania — także gdy przyszło inaczej niż jako
        # dosłowne `--password WARTOŚĆ` w argumentach (maskowanie: JSON, stderr, historia).
        register_secrets(click.get_current_context(), [password])

    if any(is_image_input(path) for path in input_files) and not selected_engine.supports_ocr:
        raise CliUsageError(
            f"Wejście obrazowe wymaga silnika OCR, a '{selected_engine.name}' go nie obsługuje.",
            "ocr_required",
        )

    if not engine_available:
        detail = (
            " — żaden silnik OCR z profilu ani zapasowy (Marker) nie jest dostępny "
            "(zob. `pdf2md doctor`, docs/SCAN_PROFILES.md)"
            if is_scan_engine
            else ""
        )
        raise CliError(
            f"Silnik nie jest dostępny: {selected_engine.name}{detail}", "engine_unavailable"
        )

    llm_provider = _select_llm(llm_name, llm_model)
    #: Scan Pipeline: dostawca korekty FAKTYCZNIE użyty przez silnik — z `CorrectionUsage`
    #: konwersji pliku (ustawiany przy pierwszym wywołaniu LLM, więc znany także po błędzie
    #: pliku); zostaje ``None``, gdy korekta była wyłączona, pominięta albo nie ruszyła.
    scan_llm_used: str | None = None
    converter = Converter()
    total_start = time.monotonic()
    converted = 0
    failures: list[str] = []
    entries: list[dict[str, Any]] = []

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        TimeElapsedColumn(),
        console=out,
    ) as progress:
        for path in input_files:
            task_id = progress.add_task(f"Konwertuję {escape(path.name)}", total=None)
            engine_kwargs: dict[str, object] = dict(scan_kwargs)
            scan_usage = CorrectionUsage()
            if is_scan_engine:
                engine_kwargs["llm_usage"] = scan_usage
            if selected_engine.supports_ocr:
                engine_kwargs["lang"] = lang
            output_path = output_paths[path]
            file_start = time.monotonic()
            staged: StagedOutput | None = None
            try:
                engine_options: dict[str, object] = {}
                if selected_engine.name.lower() in {"docling", "marker"} or is_scan_engine:
                    # Scan Pipeline: katalog roboczy i ilustracje obok wyniku (nie w CWD).
                    engine_options["output_path"] = str(output_path)
                # defer_commit: dokument zapisuje dopiero _export_result — obrazy silnika
                # (Docling) czekają w katalogu tymczasowym i wchodzą razem z dokumentem.
                result = converter.convert(
                    str(path),
                    selected_engine,
                    llm=llm_provider,
                    llm_mode=llm_mode,
                    engine_kwargs=engine_kwargs,
                    engine_options=engine_options,
                    record_history=False,
                    password=password,
                    allow_empty=allow_empty,
                    defer_commit=True,
                )
                staged, result.staged_output = result.staged_output, None
                warnings = list(result.warnings)
                if not result.markdown.strip():
                    # Sprawdzane PRZED ekstrakcją obrazów — same referencje ![]() nie mogą
                    # zamaskować pustego wyniku silnika.
                    if not allow_empty:
                        message = f"{empty_output_message(selected_engine.name)} {ALLOW_EMPTY_HINT}"
                        _record_history_safely(
                            input_path=path,
                            engine=selected_engine.name,
                            llm_provider=llm_provider,
                            llm_mode=llm_mode,
                            output_path=output_path,
                            status="error",
                            duration_s=time.monotonic() - file_start,
                            error_msg=message,
                        )
                        failures.append(f"{path}: {message}")
                        entries.append(
                            _file_entry(
                                path,
                                status="error",
                                pages=result.pages,
                                chars=0,
                                duration_s=time.monotonic() - file_start,
                                warnings=warnings,
                                error=error_dict(EMPTY_OUTPUT_CODE, message),
                            )
                        )
                        _report_file_error(json_mode, str(path), message)
                        continue
                    if not any(w.startswith(f"{EMPTY_OUTPUT_CODE}:") for w in warnings):
                        warnings.append(
                            empty_output_warning(selected_engine.name, allow_empty=True)
                        )
                if extract_images and not is_image_input(path):
                    images = extract_pdf_images(
                        path,
                        image_output_dir(output_path),
                        min_size=image_min_size,
                    )
                    result.markdown = append_image_references(
                        result.markdown,
                        images,
                        output_path,
                    )
                    if verbose:
                        out.print(f"[cyan]Obrazy:[/] wyciągnięto {len(images)}")
                # Jeden zestaw: obrazy silnika są publikowane tuż przed eksportem (EPUB czyta
                # je z katalogu wyniku), a błąd eksportu wycofuje publikację.
                export = partial(
                    _export_result, result.markdown, output_path, selected_epub_backend, path
                )
                if path in real_output_paths:
                    export = partial(export, real_path=real_output_paths[path])
                exported_path = commit_output(staged, export)
                _record_history_safely(
                    input_path=path,
                    engine=selected_engine.name,
                    llm_provider=llm_provider,
                    llm_mode=llm_mode,
                    output_path=exported_path,
                    status="ok",
                    duration_s=time.monotonic() - file_start,
                )
                converted += 1
                entries.append(
                    _file_entry(
                        path,
                        status="ok",
                        output=exported_path,
                        pages=result.pages,
                        chars=len(result.markdown),
                        duration_s=time.monotonic() - file_start,
                        warnings=warnings,
                    )
                )
                if not json_mode:
                    # Ostrzeżenia stron (np. brak potwierdzenia w obrazie) widać też bez --json.
                    for warning in warnings:
                        out.print(f"[yellow]Uwaga:[/] {escape(path.name)}: {escape(warning)}")
                if verbose:
                    out.print(f"[green]Zapisano:[/] {escape(str(exported_path))}")
            except Exception as exc:
                # Każdy wyjątek pliku (także nieoczekiwany) kończy TEN plik błędem, a batch
                # leci dalej — inaczej `--json` nie dałby dokumentu z wynikami pozostałych.
                if not isinstance(exc, (ConversionError, RuntimeError, OSError)):
                    log_unexpected(
                        exc, f"Nieobsłużony błąd konwersji pliku {path}", current_secrets()
                    )
                # Komunikat wyjątku jest maskowany RAZ, tutaj — zanim trafi do JSON, historii,
                # stderr i końcowego `Error:` (hasło z --password, klucze API; bez progu).
                error_message = redact_message(str(exc))
                entries.append(
                    _file_entry(
                        path,
                        status="error",
                        duration_s=time.monotonic() - file_start,
                        error=error_dict(error_code_for(exc), error_message),
                    )
                )
                _record_history_safely(
                    input_path=path,
                    engine=selected_engine.name,
                    llm_provider=llm_provider,
                    llm_mode=llm_mode,
                    output_path=output_path,
                    status="error",
                    duration_s=time.monotonic() - file_start,
                    error_msg=error_message,
                )
                failures.append(f"{path}: {error_message}")
                _report_file_error(json_mode, str(path), error_message)
            finally:
                scan_llm_used = scan_llm_used or scan_usage.provider
                if staged is not None:
                    staged.discard()  # po zatwierdzeniu nic nie robi; inaczej sprząta
                progress.remove_task(task_id)

    elapsed = time.monotonic() - total_start
    if json_mode:
        llm_used = llm_provider.name if llm_provider is not None else None
        if is_scan_engine:
            llm_used = scan_llm_used
        emit_result(
            _json_data(entries, llm=llm_used, plan=None, elapsed=elapsed),
            exit_code=EXIT_FAILED if failures else 0,
            error=_conversion_failed(len(failures), len(input_files)) if failures else None,
        )
        return
    console.print(
        Panel(
            f"Pliki: {converted}/{len(input_files)}\n"
            f"Czas: {elapsed:.2f}s\n"
            f"Silnik: {selected_engine.name}",
            title="Raport końcowy",
        )
    )
    if failures:
        raise CliError("; ".join(failures), "conversion_failed")


@cli.command()
@click.argument("file", nargs=1, required=True)
@click.option("--output-dir", help="Katalog na wyniki per silnik (domyślnie obok pliku).")
@click.option("--lang", default="pol+eng", show_default=True, help="Język OCR dla silników OCR.")
@click.option(
    "--llm-score",
    is_flag=True,
    help="Oceń jakość każdego wyniku przez LLM (0-100). Domyślnie wyłączone.",
)
@click.option(
    "--llm",
    "llm_name",
    type=click.Choice(LLM_CHOICES),
    default=None,
    help="Dostawca LLM do --llm-score (domyślnie pierwszy dostępny).",
)
@click.option("--llm-model", help="Model LLM do --llm-score.")
@click.option("--allow-empty", is_flag=True, help=ALLOW_EMPTY_HELP)
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
@click.option("--verbose", "-v", is_flag=True, help="Szczegółowy output.")
@click.pass_context
def compare(
    ctx: click.Context,
    file: str,
    output_dir: str | None,
    lang: str,
    llm_score: bool,
    llm_name: str | None,
    llm_model: str | None,
    allow_empty: bool,
    json_mode: bool,
    verbose: bool,
) -> None:
    """Konwertuje plik WSZYSTKIMI dostępnymi silnikami i porównuje metryki.

    Kody wyjścia: 0 — wszystkie uruchomione silniki dały wynik, 1 — co najmniej
    jeden silnik zakończył się błędem (pusty wynik to błąd empty_output; udane
    wyniki zostają zapisane), 2 — błąd użycia. Silniki pominięte jako niedostępne
    nie są błędem.
    """
    out = _human_console(json_mode)
    if verbose:
        setup_logging(verbose=True)
    path = Path(file)
    if not path.exists():
        raise CliUsageError(f"Plik nie istnieje: {file}", "file_not_found")
    _validate_input_formats([path])

    # `compare` uruchamia każdy silnik bez profilu — niewykonalne w TYM wywołaniu (np. Scan
    # Pipeline bez sprawnego silnika zapasowego) są pomijane, a nie raportowane jako błąd.
    available = [engine for engine in engine_registry.get_all() if _engine_runnable(engine)]
    unavailable = [engine.name for engine in engine_registry.get_all() if engine not in available]
    if is_image_input(path):
        usable = [engine for engine in available if engine.supports_ocr]
        unavailable += [
            f"{engine.name} (bez OCR)" for engine in available if not engine.supports_ocr
        ]
    else:
        usable = available
    if not usable:
        raise CliError("Brak dostępnych silników do porównania.", "engine_unavailable")

    out_dir = Path(output_dir) if output_dir else path.parent

    llm_scorer = None
    if llm_score:
        if llm_name and llm_name != "none":
            provider: LLMProvider | None = _select_llm(llm_name, llm_model)
        else:
            # Automatycznie tylko dostawcy z `auto_select` — `local` (i jego adres) wyłącznie
            # wskazany wprost; jego is_available() nie jest tu nawet wołane.
            candidates = [
                candidate
                for candidate in llm_registry.get_all()
                if candidate.auto_select and candidate.is_available()
            ]
            provider = candidates[0].bind_model(llm_model) if candidates else None
        if provider is None:
            out.print("[yellow]Uwaga:[/] --llm-score pominięte — brak dostępnego dostawcy LLM.")
        else:
            llm_scorer = make_llm_scorer(provider)
            if verbose:
                out.print(f"[cyan]Ocena LLM:[/] {provider.name}")

    converter = Converter()
    results: list[EngineComparison] = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        TimeElapsedColumn(),
        console=out,
    ) as progress:
        for engine in usable:
            task_id = progress.add_task(f"Konwertuję {engine.name}", total=None)
            results.extend(
                compare_engines(
                    path,
                    [engine],
                    out_dir,
                    lang=lang,
                    converter=converter,
                    llm_scorer=llm_scorer,
                    allow_empty=allow_empty,
                )
            )
            progress.remove_task(task_id)

    # Kod 1, gdy KTÓRYKOLWIEK uruchomiony silnik zakończył się błędem — udane wyniki zostają
    # na dysku. Silniki pominięte jako niedostępne (`unavailable`) błędem nie są.
    ok_count = sum(1 for result in results if result.status == "ok")
    failed_count = len(results) - ok_count
    if json_mode:
        for result in results:
            if result.status == "error":
                _report_file_error(True, result.engine, redact_message(result.error or ""))
        data = {
            "input": str(path),
            "output_dir": str(out_dir),
            "allow_empty": allow_empty,
            "engines": [
                {
                    "engine": result.engine,
                    "status": result.status,
                    "output": str(result.output_path) if result.output_path else None,
                    "duration_s": round(result.duration_s, 3),
                    "chars": result.metrics.chars if result.metrics else None,
                    "headings": result.metrics.headings if result.metrics else None,
                    "tables": result.metrics.tables if result.metrics else None,
                    "llm_score": result.llm_score,
                    "error": (
                        error_dict(result.error_code or "internal_error", result.error or "")
                        if result.status == "error"
                        else None
                    ),
                }
                for result in results
            ],
            "skipped": unavailable,
            "summary": {"total": len(results), "ok": ok_count, "failed": failed_count},
        }
        emit_result(
            data,
            exit_code=EXIT_FAILED if failed_count else 0,
            error=(
                _conversion_failed(failed_count, len(results), "silników") if failed_count else None
            ),
        )
        return

    _print_comparison(path, results, unavailable, scored=llm_scorer is not None)
    for result in results:
        if result.status == "error":
            console.print(
                Text.assemble((f"Błąd ({result.engine}):", "red"), " ", str(result.error))
            )

    if not ok_count:
        raise CliError("Żaden silnik nie skonwertował pliku.", "conversion_failed")
    if failed_count:
        raise CliError(
            f"Nieudane silniki: {failed_count} z {len(results)} (udane wyniki zostały zapisane).",
            "conversion_failed",
        )


#: Silnik `bench` bez `--engine`: lokalny, bez OCR i bez połączeń sieciowych. Celowo nie
#: `default_engine` z configu — ten może wskazywać silnik serwerowy albo zdalny endpoint.
BENCH_DEFAULT_ENGINE = "pymupdf4llm"


def _rate(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%".replace(".", ",")


def _bench_result_row(result: ItemResult) -> dict[str, Any]:
    ref_chars, polish_total = reference_score(result.item)
    score = result.score
    return {
        "input": result.item.relative,
        "input_type": result.item.input_type,
        "status": result.status,
        "reason": result.reason,
        "pages": result.pages,
        "duration_s": round(result.duration_s, 3),
        "ref_chars": ref_chars,
        "edit_distance": score.edit_distance if score else None,
        "polish_total": polish_total,
        "polish_correct": score.polish_correct if score else None,
        "cer": _rate(score.cer) if score else None,
        "polish_accuracy": _rate(score.polish_accuracy) if score else None,
        "error": (
            error_dict(result.error_code or "internal_error", redact_message(result.error or ""))
            if result.status == "error"
            else None
        ),
    }


def _bench_engine_row(bench: EngineBench) -> dict[str, Any]:
    error: dict[str, str] | None = None
    if bench.status == "unavailable":
        error = error_dict("engine_unavailable", f"Silnik nie jest dostępny: {bench.engine}")
    elif bench.status == "failed":
        error = _conversion_failed(len(bench.errors), len(bench.results), "dokumentów")
    score = bench.score
    seconds_per_page = bench.seconds_per_page
    return {
        "engine": bench.engine,
        "status": bench.status,
        "cer": _rate(score.cer),
        "polish_accuracy": _rate(score.polish_accuracy),
        "duration_s": round(bench.duration_s, 3),
        "seconds_per_page": None if seconds_per_page is None else round(seconds_per_page, 3),
        "pages": bench.pages,
        "measured": len(bench.measured),
        "errors": len(bench.errors),
        "skipped": len(bench.skipped),
        "error": error,
        "results": [_bench_result_row(result) for result in bench.results],
    }


def _print_bench(corpus: Corpus, benches: list[EngineBench], out: Console) -> None:
    table = Table(title=_literal_title(f"Pomiar jakości: {corpus.root} ({len(corpus.items)} dok.)"))
    table.add_column("Silnik", no_wrap=True)
    for column in ("Błąd znakowy", "Polskie znaki", "Czas [s]", "s/stronę", "Strony", "Błędy"):
        table.add_column(Text(column), justify="right")
    for bench in benches:
        score = bench.score
        per_page = bench.seconds_per_page
        table.add_row(
            bench.engine,
            _percent(score.cer),
            _percent(score.polish_accuracy),
            f"{bench.duration_s:.2f}",
            "—" if per_page is None else f"{per_page:.2f}",
            str(bench.pages),
            "[yellow]niedostępny[/]" if bench.status == "unavailable" else str(len(bench.errors)),
        )
    out.print(table)
    for bench in benches:
        if bench.skipped:
            reasons = ", ".join(sorted({result.reason or "" for result in bench.skipped}))
            skipped = f"{bench.engine}: pominięto {len(bench.skipped)} dok. ({reasons})"
            out.print(Text(skipped, style="dim"))
    for skip in corpus.skipped:
        out.print(Text(f"Pominięto {skip.relative}: {skip.reason}", style="dim"))


@cli.command()
@click.argument("corpus_dir", metavar="KATALOG", nargs=1, required=True)
@click.option(
    "--engine",
    "-e",
    "engine_names",
    multiple=True,
    help=(
        f"Silnik do pomiaru (można powtarzać). Domyślnie tylko {BENCH_DEFAULT_ENGINE} — "
        "lokalny, bez połączeń sieciowych."
    ),
)
@click.option("--lang", default="pol+eng", show_default=True, help="Język OCR dla silników OCR.")
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
@click.option("--verbose", "-v", is_flag=True, help="Szczegółowy output.")
def bench(
    corpus_dir: str, engine_names: tuple[str, ...], lang: str, json_mode: bool, verbose: bool
) -> None:
    """Mierzy jakość silników na korpusie: dokument + wzorzec .txt o tej samej nazwie.

    Wynik na silnik: błąd znakowy, trafność polskich znaków, czas, liczba stron i błędy.
    Katalog jest przeszukiwany rekurencyjnie; nic nie jest w nim zapisywane. Kody wyjścia:
    0 — wszystkie dokumenty zmierzone (pominięte nie są błędem), 1 — błąd dokumentu,
    niedostępny silnik albo brak dodatku bench, 2 — błąd użycia.
    """
    out = _human_console(json_mode)
    if verbose:
        _setup_command_logging("bench", verbose=True)
    root = Path(corpus_dir)
    if not root.exists():
        raise CliUsageError(f"Katalog nie istnieje: {corpus_dir}", "file_not_found")
    if not root.is_dir():
        raise CliUsageError(f"To nie jest katalog korpusu: {corpus_dir}", "usage_error")

    engines: list[ConversionEngine] = []
    for name in engine_names or (BENCH_DEFAULT_ENGINE,):
        _reject_retired_engine(name)
        wanted = _normalize_name(name)
        candidates = engine_registry.get_all()
        engine = next((e for e in candidates if _normalize_name(e.name) == wanted), None)
        if engine is None and wanted == "scanpipeline":
            engine = next(
                (e for e in candidates if getattr(e, "accepts_scan_profile", False)), None
            )
        if engine is None or not wanted:
            names = ", ".join(e.name for e in candidates)
            raise CliUsageError(
                f"Nieznany silnik: {name!r}. Podaj pełną nazwę: {names}.", "unknown_engine"
            )
        if engine not in engines:
            engines.append(engine)

    corpus = discover_corpus(root)
    if not corpus.items:
        details = ", ".join(f"{skip.relative} ({skip.reason})" for skip in corpus.skipped)
        raise CliUsageError(
            f"Brak par dokument + wzorzec .txt w katalogu: {corpus_dir}"
            + (f". Pominięte: {details}" if details else ""),
            "empty_corpus",
        )
    try:
        require_rapidfuzz()
    except MissingDependencyError as exc:
        raise CliError(str(exc), "missing_dependency") from exc

    converter = Converter()
    benches: list[EngineBench] = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        TimeElapsedColumn(),
        console=out,
    ) as progress:
        for engine in engines:
            if not _engine_runnable(engine):
                benches.append(EngineBench(engine=engine.name, available=False))
                continue
            task_id = progress.add_task(f"Mierzę {engine.name}", total=None)
            benches.append(bench_engine(engine, corpus, lang=lang, converter=converter))
            progress.remove_task(task_id)

    for engine_bench in benches:
        for result in engine_bench.errors:
            _report_file_error(
                json_mode,
                f"{engine_bench.engine}: {result.item.relative}",
                redact_message(result.error or ""),
            )
        if engine_bench.status == "unavailable":
            _report_file_error(json_mode, engine_bench.engine, "silnik nie jest dostępny")

    failed = [item for item in benches if item.status == "failed"]
    unavailable = [item for item in benches if item.status == "unavailable"]
    error: dict[str, str] | None = None
    if failed:
        errors = sum(len(item.errors) for item in failed)
        total = sum(len(item.results) for item in benches)
        error = error_dict("conversion_failed", f"Nieudane pomiary: {errors} z {total}.")
    elif unavailable:
        names = ", ".join(item.engine for item in unavailable)
        error = error_dict("engine_unavailable", f"Niedostępne silniki: {names}.")

    if json_mode:
        data = {
            "corpus": str(root),
            "lang": lang,
            "items": len(corpus.items),
            "skipped": [{"input": skip.relative, "reason": skip.reason} for skip in corpus.skipped],
            "engines": [_bench_engine_row(item) for item in benches],
            "summary": {
                "engines": len(benches),
                "ok": sum(1 for item in benches if item.status == "ok"),
                "failed": len(failed),
                "unavailable": len(unavailable),
            },
        }
        emit_result(data, exit_code=EXIT_FAILED if error else 0, error=error)
        return

    _print_bench(corpus, benches, console)
    if error is not None:
        raise CliError(error["message"], error["code"])


def _forms_output_target(source: Path, output: Path) -> Path:
    """Jak w convert: sprawdź dowiązanie przed same_file (pętla) i zachowaj je przy zapisie."""
    targets = _resolve_output_symlinks({source: output})
    if source in targets:
        return targets[source]  # sprawdzone także pod kątem kolizji z wejściem
    try:
        if same_file(source, output):
            raise CliUsageError(SAME_FILE_MESSAGE.format(path=source), "same_file")
    except RuntimeError as exc:  # Python < 3.13: pętla w katalogu nadrzędnym w Path.resolve()
        raise click.ClickException(f"Zapętlone dowiązanie w ścieżce: {output}") from exc
    return output


@cli.command()
@click.argument("file", nargs=1, required=True)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["md", "json", "csv"]),
    default="md",
    show_default=True,
    help="Format wyjścia pól formularza.",
)
@click.option("--output", "-o", help="Plik wyjściowy (domyślnie stdout).")
def forms(file: str, output_format: str, output: str | None) -> None:
    """Wyciąga pola formularza PDF (nazwa + wartość) do JSON/CSV/Markdown."""
    path = Path(file)
    if not path.exists():
        raise click.ClickException(f"Plik nie istnieje: {file}")
    if path.suffix.lower() != ".pdf":
        raise click.ClickException("Komenda forms obsługuje tylko pliki PDF.")
    # Przed odczytem i jakimkolwiek zapisem — także gdy PDF nie ma pól (#162).
    out_path = Path(output) if output else None
    if out_path is not None:
        _forms_output_target(path, out_path)

    try:
        fields = extract_form_fields(path)
    except Exception as exc:  # pypdf może rzucić na uszkodzonym/zaszyfrowanym PDF
        raise click.ClickException(f"Nie udało się odczytać formularza: {exc}") from exc

    if not fields:
        click.echo("Brak pól formularza w tym PDF.", err=True)
        return

    rendered = render_form_fields(fields, output_format)
    if out_path is not None:
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            # Dopiero po mkdir ścieżka typu nowy/../alias może prowadzić do dowiązania.
            target = _forms_output_target(path, out_path)
            if target.exists():
                # os.replace zastąpiłby np. potok FIFO zwykłym plikiem.
                if not target.is_file():
                    raise click.ClickException(f"Wyjście {out_path} nie wskazuje zwykłego pliku.")
                # os.replace wymaga tylko prawa zapisu do katalogu, więc podmieniłby też plik
                # tylko do odczytu — sprawdź prawo zapisu do samego pliku (bez zmiany treści).
                os.close(os.open(target, os.O_WRONLY))
            atomic_write_text(target, rendered)
        except OSError as exc:
            raise click.ClickException(
                f"Nie udało się zapisać wyniku do {out_path}: {exc.strerror or exc}"
            ) from exc
        console.print(f"[green]Zapisano:[/] {escape(str(out_path))} ({len(fields)} pól)")
    else:
        click.echo(rendered)


@cli.command("ocr-pdf")
@click.argument("input_pdf", metavar="WEJŚCIE", nargs=1, required=True)
@click.option(
    "--output",
    "-o",
    required=True,
    metavar="WYJŚCIE",
    help="Plik PDF z warstwą tekstu. Musi być innym plikiem niż wejście.",
)
@click.option(
    "--lang",
    default=OCR_PDF_DEFAULT_LANG,
    show_default=True,
    help="Języki OCR w formacie Tesseracta, połączone znakiem +.",
)
def ocr_pdf_cmd(input_pdf: str, output: str, lang: str) -> None:
    """Tworzy kopię PDF z warstwą tekstu OCR (OCRmyPDF; dodatek ocr-pdf).

    Wejście nie jest zmieniane. Strony, które już mają tekst, przechodzą bez OCR i bez
    ponownej rasteryzacji. Przy błędzie poprzedni plik wyjściowy zostaje bez zmian.
    """
    try:
        result = run_ocr_pdf(input_pdf, output, lang=lang)
    except OcrPdfError as exc:
        error_cls = CliUsageError if exc.usage else CliError
        raise error_cls(exc.message, exc.code) from exc
    console.print(f"[green]Zapisano:[/] {escape(str(result.output))} (stron: {result.pages})")


_WINDOWS = os.name == "nt"


def _split_command(command: str) -> list[str]:
    """Dzieli polecenie z ``EDITOR`` lub ``--gate-command`` na argumenty zależnie od systemu.

    W POSIX jak ``shlex.split``. W Windows ukośnik wsteczny jest zwykłym znakiem (ścieżki
    ``C:\\katalog\\bramka.exe`` zostają całe), a cudzysłowy nadal łączą argument ze spacjami.
    """
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if _WINDOWS:
        lexer.escape = ""
    return list(lexer)


def _parse_gate_command(command: str | None) -> list[str] | None:
    """Argumenty ``--gate-command`` albo ``None``, gdy opcji nie podano.

    Podana wartość musi dać się podzielić i zaczynać od nazwy programu — inaczej błąd użycia
    (pusta wartość nie może po cichu wyłączyć bramki).
    """
    if command is None:
        return None
    try:
        argv = _split_command(command)
    except ValueError as exc:
        raise CliUsageError(
            "Opcja --gate-command: polecenia nie da się podzielić na argumenty "
            "(niedomknięty cudzysłów albo urwany znak ucieczki).",
            "invalid_serve_options",
        ) from exc
    if not argv or not argv[0].strip():
        raise CliUsageError(
            "Opcja --gate-command wymaga niepustego polecenia: "
            "pierwszym argumentem musi być nazwa programu.",
            "invalid_serve_options",
        )
    return argv


@cli.command()
@click.option(
    "--data-dir",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Katalog danych usługi: baza zadań, przesłane pliki i wyniki.",
)
@click.option("--host", default="127.0.0.1", show_default=True, help="Adres nasłuchu.")
@click.option("--port", default=8642, show_default=True, type=click.IntRange(1, 65535))
@click.option(
    "--allowed-host",
    "allowed_hosts",
    multiple=True,
    metavar="HOST[:PORT]",
    help=(
        "Dozwolona wartość nagłówka Host, dokładnie tak, jak wysyła ją klient (można powtarzać). "
        "Domyślnie adres nasłuchu i localhost z portem."
    ),
)
@click.option(
    "--max-upload-mb",
    default=200,
    show_default=True,
    type=click.IntRange(min=1),
    help="Największy przyjmowany plik.",
)
@click.option(
    "--gate-command",
    metavar="POLECENIE",
    help="Bramka zasobów dla ciężkich silników: kod wyjścia 0 = wolno (docs/SERVICE.md).",
)
@click.option(
    "--retention-days",
    type=click.IntRange(min=1),
    help="Usuwaj z bazy zadania zakończone dawniej niż tyle dni (bez plików).",
)
def serve(
    data_dir: Path,
    host: str,
    port: int,
    allowed_hosts: tuple[str, ...],
    max_upload_mb: int,
    gate_command: str | None,
    retention_days: int | None,
) -> None:
    """Uruchamia API HTTP z kolejką zadań (dodatek server).

    Token dostępu jest czytany wyłącznie ze zmiennej PDF2MD_SERVE_TOKEN. Nasłuch poza
    adresem lokalnym wymaga tokenu i listy --allowed-host.
    """
    try:
        server_app = importlib.import_module("pdf2md.server.app")
    except ImportError as exc:
        if (exc.name or "").split(".")[0] not in {"fastapi", "uvicorn", "starlette"}:
            raise
        raise CliError(
            "Komenda serve wymaga dodatku server (FastAPI, uvicorn). "
            "Zainstaluj: uv sync --extra server",
            "server_not_installed",
        ) from exc
    token = os.environ.get(server_app.TOKEN_ENV, "").strip() or None
    try:
        hosts = server_app.default_allowed_hosts(host, port, allowed_hosts, token=token)
    except ValueError as exc:
        raise CliUsageError(str(exc), "invalid_serve_options") from exc
    gate_argv = _parse_gate_command(gate_command)
    try:
        server_app.serve(
            data_dir,
            host=host,
            port=port,
            allowed_hosts=hosts,
            token=token,
            max_upload_bytes=max_upload_mb * 1024 * 1024,
            gate_command=gate_argv,
            retention=timedelta(days=retention_days) if retention_days else None,
        )
    except WorkerAlreadyRunningError as exc:
        raise CliError(str(exc), "worker_already_running") from exc


@cli.command("mcp")
@click.pass_context
def mcp_cmd(ctx: click.Context) -> None:
    """Uruchamia serwer MCP na stdio (dodatek mcp) — klient usługi `pdf2md serve`.

    Adres i token usługi: klucze pdf2md_api_url i pdf2md_api_token w konfiguracji albo
    zmienne PDF2MD_API_URL i PDF2MD_API_TOKEN. Standardowe wyjście należy do protokołu.
    """
    try:
        mcp_app = importlib.import_module("pdf2md.mcp_server.app")
    except ImportError as exc:
        if (exc.name or "").split(".")[0] not in {"mcp", "httpx"}:
            raise
        raise CliError(
            "Komenda mcp wymaga dodatku mcp (SDK MCP, httpx). Zainstaluj: uv sync --extra mcp",
            "mcp_not_installed",
        ) from exc
    mcp_app.run(ctx.obj["settings"])


@cli.command("list-engines")
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
def list_engines(json_mode: bool) -> None:
    """Wyświetla dostępne i znane silniki konwersji."""
    if json_mode:
        emit_result({"engines": _engine_rows(detect_hardware())})
        return
    _print_engine_table()


@cli.command("list-llm")
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
@click.pass_context
def list_llm(ctx: click.Context, json_mode: bool) -> None:
    """Wyświetla status dostawców LLM."""
    settings: Settings = ctx.obj["settings"]
    if json_mode:
        emit_result({"providers": _llm_rows(settings)})
        return
    _print_llm_table(settings)


def _profile_rows() -> list[dict[str, Any]]:
    """Profile/presety jako dane `list-profiles --json`; błędny profil ma `valid: false`."""
    from pdf2md.scan.profiles import list_profiles, load_profile

    rows: list[dict[str, Any]] = []
    for name in list_profiles():
        try:
            profile = load_profile(name)
        except Exception as exc:
            rows.append(
                {
                    "name": name,
                    "valid": False,
                    "engine": None,
                    "lang": None,
                    "llm": None,
                    "dpi": None,
                    "ocr": None,
                    "epub": None,
                    "error": str(exc),
                }
            )
            continue
        conversion = profile.conversion
        cleanup_model = profile.llm_cleanup.model if profile.llm_cleanup.enabled else None
        rows.append(
            {
                "name": name,
                "valid": True,
                "engine": conversion.engine or None,
                "lang": conversion.lang or None,
                "llm": conversion.llm or cleanup_model or None,
                "dpi": profile.dpi,
                "ocr": profile.ocr.engine or profile.ocr.primary or None,
                "epub": bool(profile.output.epub),
                "error": None,
            }
        )
    return rows


@cli.command("list-profiles")
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
def list_profiles_cmd(json_mode: bool) -> None:
    """Wyświetla dostępne profile/presety (wbudowane + użytkownika)."""
    from pdf2md.scan.profiles import list_profiles, load_profile

    if json_mode:
        emit_result({"profiles": _profile_rows()})
        return

    table = Table(title="Profile i presety")
    table.add_column("Profil")
    table.add_column("Convert")
    table.add_column("Lang")
    table.add_column("LLM")
    table.add_column("DPI")
    table.add_column("OCR")
    table.add_column("EPUB")
    for name in list_profiles():
        try:
            profile = load_profile(name)
            conversion = profile.conversion
            ocr = profile.ocr.engine or profile.ocr.primary or "—"
            llm = profile.llm_cleanup.model if profile.llm_cleanup.enabled else "—"
            table.add_row(
                Text(name),
                Text(conversion.engine or "—"),
                Text(conversion.lang or "—"),
                Text(conversion.llm or llm or ""),
                str(profile.dpi),
                Text(str(ocr)),
                "tak" if profile.output.epub else "nie",
            )
        except Exception as exc:
            # pokaż błędny profil w tabeli zamiast wywalać całą listę
            table.add_row(Text(name), "—", "—", "—", "—", "—", Text(f"błąd: {exc}"))
    console.print(table)


@cli.command("history")
@click.option("--engine", "engine_filter", help="Filtruj po nazwie silnika.")
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Ile wpisów pokazać (domyślnie 20). Bez --limit eksport --csv obejmuje CAŁOŚĆ.",
)
@click.option(
    "--csv",
    "csv_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Wyeksportuj historię do CSV.",
)
@click.option("--clear", "clear_history", is_flag=True, help="Wyczyść historię konwersji.")
def history_cmd(
    engine_filter: str | None,
    limit: int | None,
    csv_path: Path | None,
    clear_history: bool,
) -> None:
    """Wyświetla historię konwersji."""
    if clear_history:
        if not click.confirm("Wyczyścić całą historię konwersji?"):
            console.print("[yellow]Anulowano.[/]")
            return
        removed = conversion_history.clear()
        console.print(f"[green]Wyczyszczono historię:[/] {removed} wpis(ów).")
        return

    if csv_path is not None:
        # Eksport: bez jawnego --limit bierzemy CAŁOŚĆ (limit=None), a nie domyślne 20 z widoku.
        exported = conversion_history.export_csv(csv_path, limit=limit, engine=engine_filter)
        console.print(f"[green]Wyeksportowano historię:[/] {escape(str(exported))}")
        return

    # Widok tabeli: brak --limit → domyślne 20 (czytelny, krótki listing).
    entries = conversion_history.list_recent(
        limit=limit if limit is not None else 20, engine=engine_filter
    )
    table = Table(title="Historia konwersji")
    table.add_column("ID", justify="right")
    table.add_column("Czas")
    table.add_column("Status")
    table.add_column("Silnik")
    table.add_column("LLM")
    table.add_column("Tryb")
    table.add_column("s", justify="right")
    table.add_column("Wejście", overflow="fold")
    table.add_column("Wynik / błąd", overflow="fold")

    for entry in entries:
        status = "[green]ok[/]" if entry.status == "ok" else "[red]error[/]"
        table.add_row(
            str(entry.id),
            Text(entry.ts),
            status,
            Text(entry.engine),
            Text(entry.llm_provider),
            Text(entry.llm_mode),
            f"{entry.duration_s:.2f}",
            Text(entry.input_path),
            Text(entry.output_path if entry.status == "ok" else entry.error_msg),
        )
    console.print(table)


@cli.command()
@click.argument("pdf")
@click.option("--profile", "-p", default="balanced", show_default=True, help="Profil skanowania.")
@click.option(
    "--output", "-o", "output_dir", default="output", show_default=True, help="Katalog wyjściowy."
)
@click.option(
    "--llm",
    "llm_name",
    type=click.Choice(LLM_CHOICES),
    default=None,
    help="Dostawca korekty LLM (nadpisuje llm_cleanup profilu; none wyłącza korektę). "
    "Dostawca chmurowy działa tylko wskazany wprost — tu albo w profilu.",
)
@click.option("--llm-model", help="Model korekty LLM (nadpisuje llm_cleanup.model profilu).")
@click.option("--keep-work", is_flag=True, help="Zachowaj katalog roboczy work/ (debug).")
@click.option("--allow-empty", is_flag=True, help=ALLOW_EMPTY_HELP)
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
@click.option("--verbose", "-v", is_flag=True, help="Szczegółowy output.")
def scan(
    pdf: str,
    profile: str,
    output_dir: str,
    llm_name: str | None,
    llm_model: str | None,
    keep_work: bool,
    allow_empty: bool,
    json_mode: bool,
    verbose: bool,
) -> None:
    """Składa skan książki do Markdown/EPUB wg profilu (preprocessing→OCR→korekta→eksport).

    Kody wyjścia: 0 — sukces, 1 — konwersja nieudana (w tym pusty wynik: empty_output),
    2 — błąd użycia.
    """
    if verbose:
        setup_logging(verbose=True)

    from pdf2md.scan.profiles import ProfileError, load_profile

    try:
        prof = load_profile(profile)
    except ProfileError as exc:
        raise CliUsageError(str(exc), "invalid_profile") from exc
    profile_data = _validated_scan_profile(prof)

    pdf_path = Path(pdf)
    if not pdf_path.exists():
        raise CliUsageError(f"Plik nie istnieje: {pdf}", "file_not_found")

    found_engine = _find_engine("scan-pipeline")
    if found_engine is None:
        raise CliError("Silnik Scan Pipeline nie jest zarejestrowany.", "engine_unavailable")
    engine: ConversionEngine = found_engine
    # Dostępność liczona dla WYBRANEGO profilu: silnik OCR z profilu albo zapasowy (Marker).
    available_for = getattr(engine, "is_available_for", None)
    available = available_for(profile_data) if callable(available_for) else engine.is_available()
    if not available:
        raise CliError(
            f"Silnik Scan Pipeline nie jest dostępny — żaden silnik OCR z profilu '{prof.name}' "
            "ani zapasowy (Marker) nie jest dostępny (zob. `pdf2md doctor`, INSTALL.md).",
            "engine_unavailable",
        )
    # Tylko jawnie podane flagi trafiają do silnika — brak flagi nie nadpisuje profilu.
    llm_overrides: dict[str, object] = {}
    if llm_name is not None:
        llm_overrides["llm_provider"] = llm_name
    if llm_model:
        llm_overrides["llm_model"] = llm_model

    def _scan_data(entry: dict[str, Any], metadata: dict[str, object]) -> dict[str, Any]:
        chapters = metadata.get("chapters")
        return {
            "engine": engine.name,
            "profile": prof.name,
            "allow_empty": allow_empty,
            "file": entry,
            "chapters": chapters if isinstance(chapters, int) else None,
            "epub": str(metadata.get("epub_path") or "") or None,
            "report": str(metadata.get("report_path") or "") or None,
        }

    def _fail(
        message: str, code: str, entry: dict[str, Any], metadata: dict[str, object]
    ) -> NoReturn:
        """Kończy komendę błędem pliku: historia, JSON (przy `--json`) i kod wyjścia 1."""
        _record_history_safely(
            input_path=pdf_path,
            engine=engine.name,
            llm_provider=None,
            llm_mode=f"scan:{prof.name}",
            output_path=output_dir,
            status="error",
            duration_s=time.monotonic() - start,
            error_msg=message,
        )
        if json_mode:
            _report_file_error(True, str(pdf_path), message)
            emit_result(
                _scan_data(entry, metadata),
                exit_code=EXIT_FAILED,
                error=_conversion_failed(1, 1),
            )
        raise CliError(message, code)

    start = time.monotonic()
    try:
        result = engine.convert(
            str(pdf_path),
            output_dir=output_dir,
            profile=profile_data,
            keep_work=keep_work,
            **llm_overrides,
            # Bez allow_empty silnik nie eksportuje pustej książki, więc istniejące
            # book.md/EPUB/raport z poprzedniego przebiegu nie są nadpisywane.
            allow_empty=allow_empty,
        )
    except Exception as exc:
        if not isinstance(exc, (RuntimeError, OSError, ConversionError)):
            if not json_mode:
                raise  # tryb tekstowy: nieoczekiwany wyjątek zachowuje dotychczasowy ślad
            log_unexpected(
                exc, f"Nieobsłużony błąd Scan Pipeline dla {pdf_path}", current_secrets()
            )
        code = error_code_for(exc)
        scan_error = redact_message(str(exc))  # przed JSON, historią i stderr
        failed_entry = _file_entry(
            pdf_path,
            status="error",
            duration_s=time.monotonic() - start,
            error=error_dict(code, scan_error),
        )
        _fail(scan_error, code, failed_entry, {})

    elapsed = time.monotonic() - start
    book_md = result.metadata.get("book_md_path")
    warnings = list(result.warnings)
    if not result.markdown.strip():
        if not allow_empty:
            message = f"{empty_output_message(engine.name)} {ALLOW_EMPTY_HINT}"
            empty_entry = _file_entry(
                pdf_path,
                status="error",
                pages=result.pages,
                chars=0,
                duration_s=elapsed,
                warnings=warnings,
                error=error_dict(EMPTY_OUTPUT_CODE, message),
            )
            _fail(message, EMPTY_OUTPUT_CODE, empty_entry, result.metadata)
        if not any(w.startswith(f"{EMPTY_OUTPUT_CODE}:") for w in warnings):
            warnings.append(empty_output_warning(engine.name, allow_empty=True))
    _record_history_safely(
        input_path=pdf_path,
        engine=engine.name,
        llm_provider=None,
        llm_mode=f"scan:{prof.name}",
        output_path=str(book_md or output_dir),
        status="ok",
        duration_s=elapsed,
    )
    if json_mode:
        ok_entry = _file_entry(
            pdf_path,
            status="ok",
            output=str(book_md) if book_md else None,
            pages=result.pages,
            chars=len(result.markdown),
            duration_s=elapsed,
            warnings=warnings,
        )
        emit_result(_scan_data(ok_entry, result.metadata))
        return
    console.print(
        Panel(
            Text(
                f"Profil: {prof.name}\n"
                f"Strony: {result.pages} · Rozdziały: {result.metadata.get('chapters')}\n"
                f"Markdown: {result.metadata.get('book_md_path')}\n"
                f"EPUB: {result.metadata.get('epub_path') or '—'}\n"
                f"Raport: {result.metadata.get('report_path') or '—'}\n"
                f"Czas: {elapsed:.1f}s"
            ),
            title="Scan Pipeline",
        )
    )


@cli.command()
@click.option(
    "--plain",
    is_flag=True,
    help="Deterministyczne wyjście pod snapshoty: bez kolorów ANSI i ze stałą szerokością "
    "(można też ustawić zmienną środowiskową DOCTOR_PLAIN=1).",
)
@click.option(
    "--probe-remote",
    is_flag=True,
    help="Sprawdź też serwer local_llm_url spoza tego komputera (GET /v1/models). "
    "Domyślnie sondowany jest tylko adres lokalny (localhost/127.0.0.1/::1).",
)
@click.option("--json", "json_mode", is_flag=True, help=JSON_HELP)
@click.help_option(callback=show_command_help)
@click.pass_context
def doctor(ctx: click.Context, plain: bool, probe_remote: bool, json_mode: bool) -> None:
    """Diagnozuje środowisko uruchomieniowe."""
    settings: Settings = ctx.obj["settings"]
    deps = check_all()
    local_llm = _local_llm_report(probe_remote)

    if json_mode:
        emit_result(_doctor_data(deps, detect_hardware(), settings, local_llm))
        return

    plain = plain or _env_flag("DOCTOR_PLAIN")
    out = _plain_console() if plain else console

    out.print(Panel.fit("pdf2md doctor", style="bold cyan"))

    system_table = Table(title="System")
    system_table.add_column("Element")
    system_table.add_column("Status")
    system_table.add_row("OS", _detect_os_label())
    system_table.add_row("Python", sys.version.split()[0])
    system_table.add_row("Platforma", Text(str(deps.get("system", {}).get("platform", ""))))
    out.print(system_table)

    gpu = deps["gpu"]
    hw = detect_hardware()
    gpu_table = Table(title="GPU")
    gpu_table.add_column("Element")
    gpu_table.add_column("Status")
    gpu_table.add_row("PyTorch", "✅ działa" if gpu.get("torch_available") else "❌ brak")
    gpu_table.add_row("CUDA", "✅ dostępna" if gpu.get("cuda_available") else "❌ niedostępna")
    gpu_table.add_row(
        "CUDA smoke test",
        "✅ używalna" if gpu.get("cuda_usable") else "❌ nieużywalna",
    )
    # CUDA version / Urządzenie: gdy torch nie widzi karty, uzupełnij z nvidia-smi (hw) —
    # żeby tabela nie pokazywała „brak", gdy karta fizycznie jest (np. za stara / stary sterownik).
    cuda_version = str(gpu.get("cuda_version") or hw.driver_cuda or "brak")
    device_name = str(gpu.get("device_name") or hw.name or "")
    if device_name and hw.vram_gb is not None:
        device_label = f"{device_name}, {hw.vram_gb:.0f} GB"
    else:
        device_label = device_name or "brak"
    gpu_table.add_row("CUDA version", Text(cuda_version))
    gpu_table.add_row("Urządzenie", Text(device_label))
    gpu_table.add_row(
        "Ocena sprzętu", Text(_hardware_summary(hw, str(gpu.get("cuda_version") or "")))
    )
    out.print(gpu_table)

    tools_table = Table(title="Narzędzia")
    tools_table.add_column("Narzędzie")
    tools_table.add_column("Status")
    tesseract = deps["tesseract"]
    langs = set(tesseract.get("languages", []))
    tesseract_status = (
        "✅ " + str(tesseract.get("version", "")) if tesseract["available"] else "❌ brak"
    )
    tools_table.add_row("Tesseract", Text(tesseract_status))
    tools_table.add_row("Tesseract pol/eng", "✅ tak" if {"pol", "eng"} <= langs else "⚠️ niepełne")
    # E13 (`pdf2md ocr-pdf`): pakiet języka polskiego z tej samej sondy Tesseracta + OCRmyPDF.
    tools_table.add_row(
        "Tesseract — język polski (pol)",
        "✅ tak" if "pol" in langs else f"❌ brak ({POLISH_PACK_HINT})",
    )
    ocrmypdf_installed = ocrmypdf_version()
    tools_table.add_row(
        "OCRmyPDF (ocr-pdf)",
        Text(f"✅ {ocrmypdf_installed}")
        if ocrmypdf_installed
        else f"⚠️ brak (opcjonalny: {OCR_PDF_INSTALL_HINT})",
    )
    tools_table.add_row("Poppler", "✅ dostępny" if deps["poppler"] else "❌ brak")
    tools_table.add_row("Pandoc", "✅ dostępny" if deps["pandoc"] else "⚠️ brak")
    tools_table.add_row(
        "Calibre (ebook-convert)", "✅ dostępny" if deps["calibre"] else "⚠️ brak (opcjonalny)"
    )
    out.print(tools_table)

    ollama = deps["ollama"]
    models = ollama.get("models", [])
    # W trybie plain sortujemy listę modeli — kolejność z API Ollamy bywa niestabilna.
    if plain:
        models = sorted(models)
    ollama_models = ", ".join(models) or "brak"
    ollama_report = _ollama_model_report(ollama, settings)
    out.print(
        Panel(
            Text(
                f"Status: {'✅ działa' if ollama['available'] else '❌ niedostępna'}\n"
                f"Modele: {ollama_models}\n"
                f"Model z configu: {_model_presence_label(ollama_report)}"
            ),
            title="Ollama",
        )
    )
    out.print(Panel(Text(_local_llm_panel_text(local_llm)), title="Lokalny endpoint LLM (local)"))

    _print_engine_table(hw, out)

    keys_table = Table(title="Klucze API")
    keys_table.add_column("Provider")
    keys_table.add_column("Status")
    keys_table.add_row("Anthropic", Text(_mask_secret(settings.anthropic_api_key)))
    keys_table.add_row("OpenAI", Text(_mask_secret(settings.openai_api_key)))
    keys_table.add_row("Gemini", Text(_mask_secret(settings.gemini_api_key)))
    keys_table.add_row("Lokalny endpoint (local)", Text(_mask_secret(settings.local_llm_api_key)))
    out.print(keys_table)


@cli.group("config")
def config_group() -> None:
    """Zarządza ~/.config/pdf2md/config.toml."""


@config_group.command("show")
@click.pass_context
def config_show(ctx: click.Context) -> None:
    """Wyświetla aktualną konfigurację."""
    settings: Settings = ctx.obj["settings"]
    table = Table(title="Konfiguracja pdf2md")
    table.add_column("Klucz")
    table.add_column("Wartość")

    # Adres i token usługi: wartości faktycznie używane (zmienna środowiskowa przed config.toml).
    data = settings.model_dump() | {
        "pdf2md_api_url": settings.effective_api_url,
        "pdf2md_api_token": settings.effective_api_token,
    }
    for key in sorted(data):
        value = data[key]
        if key.endswith("_api_token"):
            # Token usługi: bez maski z fragmentami — tylko informacja, czy jest ustawiony.
            value = "(ustawiony — wartość ukryta)" if str(value).strip() else "brak"
        elif _is_secret_key(key):
            value = _mask_secret(str(value))
        table.add_row(key, Text(str(value)))
    console.print(table)


@config_group.command("set")
@click.argument("key")
@click.argument("value")
@click.pass_context
def config_set(ctx: click.Context, key: str, value: str) -> None:
    """Ustawia wartość w config.toml."""
    settings: Settings = ctx.obj["settings"]
    field_name = _normalize_config_key(key)
    if is_legacy_config_key(field_name):
        raise click.ClickException(
            f"Klucz {key} należał do usuniętego silnika {RETIRED_ENGINE_NAME} i jest ignorowany."
        )
    if field_name == "default_engine":
        notice = retired_engine_notice(value)
        if notice is not None:
            raise click.ClickException(
                f"{notice} Ustaw inny silnik, np. "
                f"`pdf2md config set default_engine {retired_engine_replacement(value)}`."
            )
    if field_name == MINERU_TIER_ALIAS:
        # Stara nazwa (alias do 2.0): zapisujemy pod nową, z przeniesieniem `pipeline` → `basic`.
        field_name = "mineru_tier"
        value = mineru_tier_from_backend(value)
        console.print(
            f"[yellow]Uwaga:[/] klucz {MINERU_TIER_ALIAS} ma nową nazwę mineru_tier "
            "(stara działa do wydania 2.0)."
        )
    public_fields = {name for name, field in Settings.model_fields.items() if not field.exclude}
    if field_name not in public_fields:
        valid = ", ".join(sorted(public_fields))
        raise click.ClickException(f"Nieznany klucz: {key}. Dostępne: {valid}")

    shown = _coerce_config_value(field_name, value, settings)
    # Zapis zmienia tylko to pole na bazie config.toml (bez wartości ze środowiska i `.env`).
    # Walidacja pydantic (field_validatory: theme, *_device, epub_backend…) — zamiast surowego
    # ValidationError podnosimy czytelny ClickException z pierwszym komunikatem; plik nietknięty.
    try:
        update_settings({field_name: shown})
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = first.get("loc")
        field = str(loc[0]) if loc else field_name
        raise click.ClickException(f"Nieprawidłowa wartość dla {field}: {first['msg']}") from exc
    if _is_secret_key(field_name):
        # Sekret nie trafia na ekran ani w całości, ani jako maska z fragmentami (historia
        # terminala, logi CI) — wystarczy potwierdzenie, że został zapisany albo wyczyszczony.
        shown = "(ustawiony — wartość ukryta)" if str(shown).strip() else "(wyczyszczony)"
    console.print(Text.assemble(("Zapisano:", "green"), f" {field_name} = ", str(shown)))
    env_var = settings.env_sources.get(field_name)
    if env_var is not None:
        # Nazwa zmiennej z chwili odczytu ustawień; bez wartości, bo zmienna może zawierać sekret.
        err_console.print(
            f"[yellow]Uwaga:[/] {field_name} zapisano w config.toml, ale przesłania go zmienna "
            f"środowiskowa {env_var} (albo .env w trybie dev). Dopóki jest ustawiona, "
            "pdf2md używa jej wartości."
        )


@config_group.command("edit")
def config_edit() -> None:
    """Otwiera config.toml w edytorze z EDITOR albo nano."""
    get_settings()
    editor = os.environ.get("EDITOR", "nano")
    command = [*_split_command(editor), str(config_module._CONFIG_FILE)]
    raise SystemExit(subprocess.run(command, check=False).returncode)


if __name__ == "__main__":
    cli()
