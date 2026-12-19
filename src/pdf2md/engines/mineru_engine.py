"""Adapter silnika MinerU (CLI instalowane jako izolowane narzędzie uv).

Obsługiwane składnie:

* **MinerU 4.x** — `mineru-kit parse <PDF> -o <katalog> --tier <poziom> --pages all`.
  Zakres podajemy jawnie: `kit` czyta całość, a `mineru parse` domyślnie tylko 10 stron. Składnia 4.x
  nie ma opcji języka, więc adapter go nie przekazuje.
* **MinerU 3.x** (stara składnia) — `mineru -p <PDF> -o <katalog> -b <backend>`; poziom `basic`
  to backend `pipeline`, nazwy backendów 3.x (`vlm…`, `hybrid…`) są przekazywane dosłownie.

Wersję rozpoznaje `--version` (tylko przy kodzie 0 i tylko z wiersza z etykietą MinerU); skrypt
`mineru-kit` istnieje tylko w 4.x, więc przy nieczytelnej wersji jego obecność rozstrzyga o
składni 4.x.

MinerU zawsze pisze do świeżego katalogu przebiegu (wewnątrz `output_dir` wywołującego albo
tymczasowego), a Markdown jest szukany tylko tam — stary lub obcy plik `.md` w katalogu
wielokrotnego użytku nigdy nie trafi do wyniku.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger
from pypdf import PdfReader

from pdf2md.core.config import get_settings
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.utils.subprocess_flags import NO_WINDOW_FLAGS

INSTALL_HINT = "uv tool install mineru"
#: Poziom domyślny MinerU 4.x — działa na CPU; w 3.x odpowiada backendowi `pipeline`.
BASIC_TIER = "basic"
_LEGACY_PIPELINE_BACKEND = "pipeline"
#: Przedrostki nazw backendów MinerU 2.x/3.x (np. `vlm`, `vlm-transformers`, `hybrid-auto-engine`).
_LEGACY_BACKEND_PREFIXES = ("vlm", "hybrid")
_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
#: Wiersz `--version` z etykietą MinerU: `mineru, version 3.1.0` (click), `MinerU version: 4.4.6`,
#: `mineru-kit 4.4.6`. Etykieta musi być całym słowem — `mineru-vl-utils 0.1`, `mineru_vl_utils`
#: ani `Python 3.12.16` nie są wersją MinerU.
_LABELLED_VERSION_RE = re.compile(
    r"^[ \t]*mineru(?:-kit)?(?:\.exe)?(?:,?[ \t]+)(?:version[ \t]*[:=]?[ \t]*)?v?"
    r"(\d+\.\d+(?:\.\d+)?)(?![\d.])",
    re.IGNORECASE | re.MULTILINE,
)
_VERSION_TIMEOUT_S = 120
#: Znacznik miejsca katalogu przebiegu w poleceniu (katalog powstaje dopiero po walidacji).
_RUN_DIR: Any = object()


def _is_legacy_backend(tier: str) -> bool:
    return tier == _LEGACY_PIPELINE_BACKEND or tier.startswith(_LEGACY_BACKEND_PREFIXES)


@dataclass(frozen=True)
class _MinerUCli:
    """Wybrana składnia wywołania: `kit` (4.x) albo `legacy` (3.x)."""

    syntax: str
    executable: str
    version: str

    @property
    def program(self) -> str:
        return "mineru-kit" if self.syntax == "kit" else "mineru"


def _major(version: str) -> int | None:
    match = _VERSION_RE.search(version)
    return int(match.group(1)) if match else None


class MinerUEngine(ConversionEngine):
    """Adapter CLI MinerU 4.x (`mineru-kit`) i 3.x (`mineru`)."""

    name = "MinerU"
    description = "Najlepszy dla dokumentów naukowych, wielokolumnowych i CJK"
    supports_ocr = True
    supports_llm = False
    requires_gpu = False

    def is_available(self) -> bool:
        """Sprawdza obecność CLI przez shutil.which, bez uruchamiania i importowania MinerU."""
        return shutil.which("mineru-kit") is not None or shutil.which("mineru") is not None

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        """Konwertuje cały PDF do Markdown przez CLI MinerU."""
        tier = get_settings().mineru_tier
        cli = self._detect_cli()
        path = Path(pdf_path)
        command, env = self._command(cli, tier, path)

        output_dir = kwargs.pop("output_dir", None)
        keep_output = output_dir is not None
        if keep_output:
            parent = Path(str(output_dir))
            parent.mkdir(parents=True, exist_ok=True)
            run_dir = Path(tempfile.mkdtemp(prefix=f"mineru-{path.stem[:40]}-", dir=parent))
        else:
            run_dir = Path(tempfile.mkdtemp(prefix="pdf2md-mineru-"))
        command = [run_dir if part is _RUN_DIR else part for part in command]
        argv = [str(part) for part in command]

        logger.info(
            "Konwertuję {} przez MinerU {} ({}, poziom {}): {}",
            path,
            cli.version or "(wersja nieznana)",
            cli.program,
            tier,
            " ".join(argv),
        )
        try:
            subprocess.run(
                argv,
                check=True,
                capture_output=True,
                text=True,
                env=env,
                creationflags=NO_WINDOW_FLAGS,
            )
            markdown_path = self._find_markdown(run_dir, path)
            markdown = markdown_path.read_text(encoding="utf-8")
            pages = self._page_count(path)
        except subprocess.CalledProcessError as e:
            logger.error(
                "MinerU zakończył się błędem (kod {}).\nstdout: {}\nstderr: {}",
                e.returncode,
                (e.stdout or "")[:2000],
                (e.stderr or "")[:2000],
            )
            tail = (e.stderr or "")[-500:]
            raise RuntimeError(f"MinerU failed (code {e.returncode}): {tail}") from e
        except Exception:
            logger.exception(f"MinerU nie zdołał przekonwertować pliku: {path}")
            raise
        finally:
            if not keep_output:
                shutil.rmtree(run_dir, ignore_errors=True)

        return ConversionResult(
            markdown=markdown,
            engine_used=self.name,
            pages=pages,
            metadata={
                "source": str(path),
                "mineru_output_dir": str(run_dir) if keep_output else "",
                "mineru_version": cli.version,
                "mineru_cli": cli.program,
                "mineru_tier": tier,
            },
        )

    # --- wykrywanie wersji i składni ------------------------------------------------------

    def _detect_cli(self) -> _MinerUCli:
        kit = shutil.which("mineru-kit")
        legacy = shutil.which("mineru")
        if kit is None and legacy is None:
            raise RuntimeError(
                "Silnik MinerU nie jest zainstalowany lub mineru nie jest w PATH. "
                f"Zainstaluj go poleceniem: {INSTALL_HINT}"
            )
        version = self._probe_version(legacy or kit or "")
        if version == "" and kit is not None and legacy is not None:
            version = self._probe_version(kit)
        major = _major(version)

        if major is not None and major >= 4:
            if kit is None:
                raise RuntimeError(
                    f"MinerU {version} nie udostępnia polecenia mineru-kit (wymagane w 4.x do "
                    "przetworzenia całego dokumentu). Zainstaluj MinerU ponownie: "
                    f"{INSTALL_HINT}"
                )
            return _MinerUCli("kit", kit, version)
        if major is not None:
            if legacy is None:
                raise RuntimeError(
                    f"MinerU {version} wymaga polecenia mineru (stara składnia), którego nie ma "
                    f"w PATH. Zainstaluj MinerU ponownie: {INSTALL_HINT}"
                )
            return _MinerUCli("legacy", legacy, version)
        # Wersja nieczytelna: `mineru-kit` jest tylko w 4.x — jego obecność rozstrzyga.
        if kit is not None:
            logger.warning("Nie rozpoznano wersji MinerU — używam składni 4.x (mineru-kit).")
            return _MinerUCli("kit", kit, "")
        logger.warning("Nie rozpoznano wersji MinerU — używam starej składni (mineru -p …).")
        return _MinerUCli("legacy", legacy or "", "")

    def _probe_version(self, executable: str) -> str:
        """Wersja z `<cli> --version` (np. `mineru, version 4.4.6` → `4.4.6`) albo ``""``.

        Niezerowy kod wyjścia unieważnia sondę, nawet jeśli wypisała wersję MinerU. Przy kodzie 0
        liczy się tylko wiersz z etykietą MinerU — nie wersja Pythona ani zależności.
        Sonda dostaje kopię środowiska z `MINERU_LANG=en`, bo etykieta jest angielska; środowisko
        rodzica i konwersji pozostaje nietknięte.
        """
        try:
            completed = subprocess.run(
                [executable, "--version"],
                check=False,
                capture_output=True,
                text=True,
                env={**os.environ, "MINERU_LANG": "en"},
                timeout=_VERSION_TIMEOUT_S,
                creationflags=NO_WINDOW_FLAGS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Sonda wersji MinerU nie powiodła się: {}", exc)
            return ""
        if completed.returncode != 0:
            logger.debug(
                "Sonda wersji {} zakończyła się kodem {} — pomijam jej wynik.",
                executable,
                completed.returncode,
            )
            return ""
        match = _LABELLED_VERSION_RE.search(f"{completed.stdout or ''}\n{completed.stderr or ''}")
        return match.group(1) if match else ""

    def _command(
        self, cli: _MinerUCli, tier: str, path: Path
    ) -> tuple[list[object], dict[str, str] | None]:
        """Argumenty wywołania (z miejscem na katalog przebiegu) i środowisko procesu."""
        version = cli.version or "(wersja nieznana)"
        if cli.syntax == "kit":
            if _is_legacy_backend(tier):
                raise RuntimeError(
                    f"mineru_tier = {tier!r} to nazwa backendu MinerU 3.x, a zainstalowane jest "
                    f"MinerU {version}. Ustaw poziom 4.x, np. `pdf2md config set mineru_tier "
                    f"{BASIC_TIER}` (poziomy: mineru-kit parse --help)."
                )
            command: list[object] = [cli.executable, "parse", str(path), "-o", _RUN_DIR]
            command += ["--tier", tier, "--pages", "all"]
            return command, None

        if tier == BASIC_TIER:
            backend = _LEGACY_PIPELINE_BACKEND
        elif _is_legacy_backend(tier):
            backend = tier
        else:
            raise RuntimeError(
                f"mineru_tier = {tier!r} wymaga MinerU 4.x, a zainstalowane jest MinerU {version} "
                f"(stara składnia). Ustaw `{BASIC_TIER}` albo backend 3.x (np. vlm), albo "
                f"zaktualizuj MinerU: {INSTALL_HINT}"
            )
        env = (
            {**os.environ, "VLLM_USE_FLASHINFER_SAMPLER": "0"}
            if backend != _LEGACY_PIPELINE_BACKEND
            else None
        )
        return [cli.executable, "-p", str(path), "-o", _RUN_DIR, "-b", backend], env

    # --- wynik ------------------------------------------------------------------------------

    def _find_markdown(self, run_dir: Path, source: Path) -> Path:
        """Markdown z katalogu przebiegu: najpierw `<nazwa PDF>.md`, inaczej jedyny `.md`."""
        markdown_files = sorted(run_dir.rglob("*.md"))
        if not markdown_files:
            raise RuntimeError(f"MinerU nie wygenerował pliku Markdown w {run_dir}")
        named = [item for item in markdown_files if item.stem == source.stem]
        candidates = named or markdown_files
        if len(candidates) > 1:
            listed = ", ".join(str(item.relative_to(run_dir)) for item in candidates)
            raise RuntimeError(
                f"MinerU wygenerował kilka plików Markdown w {run_dir} ({listed}); "
                "nie wiadomo, który jest wynikiem."
            )
        return candidates[0]

    def _page_count(self, path: Path) -> int:
        with path.open("rb") as stream:
            return len(PdfReader(stream).pages)
