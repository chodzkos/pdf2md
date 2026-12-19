"""Adapter silnika LiteParse — CLI `lit` z lokalnym OCR OCRia-nano (CPU, bez GPU).

Wywołanie: `lit parse <PDF> --format markdown --ocr-backend ocria-nano --image-mode off
--max-pages <liczba stron> -o <świeży plik .md>`.

* `--ocr-backend ocria-nano` — jawnie, bez cichego przejścia na inny OCR.
* `--max-pages` — liczba stron PDF; domyślny limit `lit parse` to 1000 stron, a pdf2md
  zawsze konwertuje cały dokument.
* `--image-mode off` — bez odnośników do obrazów, których pdf2md nie zachowuje.
* `-o` — plik w świeżym katalogu tymczasowym, usuwanym po odczycie; stary `.md` obok PDF-a
  albo w katalogu wyjściowym nigdy nie trafi do wyniku.

Granice stron (`ConversionResult.page_markdowns`, dla Scan Pipeline): `lit` łączy strony
ciągiem `PAGE_SEPARATOR`. PDF z jedną stroną to zawsze jedna strona. Gdy przy wielu stronach
liczba części się nie zgadza (taki sam ciąg w treści strony), każda strona jest parsowana
osobno (`--target-pages N`, numeracja od 1). Same puste strony dają pusty Markdown.

Dostępność: `lit` w PATH, `lit --version` kończy się kodem 0 i podaje wersję (nie LLVM `lit`),
a `lit models list` (kod 0) zawiera rekord zainstalowanego pakietu `ocria-nano@<wersja>`.
LLVM `lit` nie ma podkomendy `models`, więc tej próby nie przejdzie. Adapter nigdy nie pobiera
modeli (`lit models pull` uruchamia wyłącznie użytkownik).

Nie ma zależności Pythona: pakiet LiteParse instaluje się osobno (npm), a wagi OCRia-nano
pobiera samo `lit`.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from loguru import logger
from pypdf import PdfReader

from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.utils.subprocess_flags import NO_WINDOW_FLAGS

INSTALL_HINT = "npm install -g @llamaindex/liteparse"
MODEL_PACKAGE = "ocria-nano"
MODEL_PULL_HINT = f"lit models pull {MODEL_PACKAGE}"
#: Separator stron w `lit parse --format markdown` (dwie puste strony → dokładnie ten ciąg).
PAGE_SEPARATOR = "\n\n-----\n\n"
_PROBE_TIMEOUT_S = 60
#: Wiersz `lit --version`: `2.26.0`, `lit 2.26.0`, `liteparse v2.26.0` (cały wiersz).
_VERSION_RE = re.compile(
    r"^[ \t]*(?:(?:@llamaindex/)?(?:liteparse|lit)(?:\.exe|\.cmd)?,?[ \t]+)?"
    r"(?:version[ \t]*[:=]?[ \t]*)?v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
#: Rekord pakietu z `lit models list`: `ocria-nano@1.5.2  110.8 MB  /…/ocria-nano`.
_MODEL_RECORD_RE = re.compile(
    rf"^{re.escape(MODEL_PACKAGE)}@(\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?)[ \t]+\S",
    re.MULTILINE,
)


@dataclass(frozen=True)
class _LiteParseCli:
    executable: str
    version: str
    model_version: str


class LiteParseEngine(ConversionEngine):
    """Adapter CLI LiteParse (`lit parse`) z OCR OCRia-nano."""

    name = "LiteParse"
    description = "Lokalny parser LiteParse z OCR OCRia-nano (CPU)"
    supports_ocr = True
    supports_llm = False
    requires_gpu = False

    def is_available(self) -> bool:
        """`lit` z LiteParse w PATH i pobrany pakiet modeli `ocria-nano` (bez pobierania)."""
        try:
            self._detect_cli()
        except RuntimeError as exc:
            logger.debug("LiteParse niedostępny: {}", exc)
            return False
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        """Konwertuje cały PDF do Markdown przez `lit parse`.

        Opcje innych silników (`lang`, `output_dir`, `dpi`, …) są pomijane: wynik nigdy nie
        jest zapisywany poza katalogiem tymczasowym przebiegu.
        """
        cli = self._detect_cli()
        path = Path(pdf_path)
        pages = self._page_count(path)
        markdown = self._parse(cli, path, "--max-pages", str(max(pages, 1)))
        if pages <= 1:
            # Jedna strona źródła: cały wynik JEST tą stroną, nawet z linią `-----` w treści.
            page_markdowns = [markdown]
        else:
            page_markdowns = markdown.split(PAGE_SEPARATOR)
            if len(page_markdowns) != pages:
                # `-----` w treści strony: granice ustala osobny przebieg każdej strony.
                logger.info(
                    "LiteParse: {} części zamiast {} stron — parsuję strony osobno "
                    "(--target-pages).",
                    len(page_markdowns),
                    pages,
                )
                page_markdowns = [
                    self._parse(cli, path, "--max-pages", str(pages), "--target-pages", str(number))
                    for number in range(1, pages + 1)
                ]
                markdown = PAGE_SEPARATOR.join(page_markdowns)
        if not any(page.strip() for page in page_markdowns):
            # Same puste strony: lit zapisuje wtedy wyłącznie separatory, które nie są treścią.
            markdown = ""

        return ConversionResult(
            markdown=markdown,
            engine_used=self.name,
            pages=pages,
            page_markdowns=page_markdowns,
            metadata={
                "source": str(path),
                "liteparse_version": cli.version,
                "ocr_backend": MODEL_PACKAGE,
                "ocria_nano_version": cli.model_version,
            },
        )

    def _parse(self, cli: _LiteParseCli, path: Path, *page_args: str) -> str:
        """Jedno `lit parse` do świeżego pliku tymczasowego; kod ≠ 0 albo brak pliku → wyjątek."""
        run_dir = Path(tempfile.mkdtemp(prefix="pdf2md-liteparse-"))
        out_path = run_dir / f"{path.stem[:80] or 'wynik'}.md"
        argv = [
            cli.executable,
            "parse",
            str(path),
            "--format",
            "markdown",
            "--ocr-backend",
            MODEL_PACKAGE,
            "--image-mode",
            "off",
            *page_args,
            "-o",
            str(out_path),
        ]
        logger.info(
            "Konwertuję {} przez LiteParse {} (OCR {} {}): {}",
            path,
            cli.version,
            MODEL_PACKAGE,
            cli.model_version,
            " ".join(argv),
        )
        try:
            subprocess.run(
                argv,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=NO_WINDOW_FLAGS,
            )
            if not out_path.is_file():
                raise RuntimeError(f"LiteParse nie zapisał wyniku Markdown ({out_path.name}).")
            return out_path.read_text(encoding="utf-8")
        except subprocess.CalledProcessError as e:
            logger.error(
                "LiteParse zakończył się błędem (kod {}).\nstdout: {}\nstderr: {}",
                e.returncode,
                (e.stdout or "")[:2000],
                (e.stderr or "")[:2000],
            )
            tail = (e.stderr or "")[-500:]
            raise RuntimeError(f"LiteParse failed (code {e.returncode}): {tail}") from e
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    # --- wykrywanie ---------------------------------------------------------------------------

    def _detect_cli(self) -> _LiteParseCli:
        executable = shutil.which("lit")
        if executable is None:
            raise RuntimeError(
                "Silnik LiteParse (liteparse) nie jest zainstalowany lub lit nie jest w PATH. "
                f"Zainstaluj go poleceniem: {INSTALL_HINT}"
            )
        version_output = self._probe(executable, "--version")
        version = self._parse_version(version_output) if version_output is not None else ""
        if not version:
            raise RuntimeError(
                f"Polecenie lit ({executable}) nie jest CLI LiteParse albo nie podało wersji "
                f"(np. LLVM lit). Zainstaluj LiteParse: {INSTALL_HINT}"
            )
        listing = self._probe(executable, "models", "list")
        if listing is None:
            raise RuntimeError(
                f"`lit models list` zakończyło się błędem — to nie jest CLI LiteParse albo "
                f"instalacja jest uszkodzona. Zainstaluj LiteParse: {INSTALL_HINT}"
            )
        # lit wymienia również częściowo pobrane pakiety, z adnotacją na końcu wiersza.
        complete = (
            line
            for line in listing.splitlines()
            if not line.rstrip().endswith("(incomplete: pull again)")
        )
        match = _MODEL_RECORD_RE.search("\n".join(complete))
        if match is None:
            raise RuntimeError(
                f"LiteParse {version} nie ma pobranego pakietu modeli {MODEL_PACKAGE}. "
                f"Pobierz go sam poleceniem: {MODEL_PULL_HINT} (pdf2md niczego nie pobiera)."
            )
        return _LiteParseCli(executable, version, match.group(1))

    @staticmethod
    def _parse_version(output: str) -> str:
        if "llvm" in output.lower():
            return ""
        match = _VERSION_RE.search(output)
        return match.group(1) if match else ""

    @staticmethod
    def _probe(executable: str, *args: str) -> str | None:
        """Stdout + stderr polecenia albo None (błąd uruchomienia, limit czasu, kod ≠ 0)."""
        try:
            completed = subprocess.run(
                [executable, *args],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_PROBE_TIMEOUT_S,
                creationflags=NO_WINDOW_FLAGS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Sonda `lit {}` nie powiodła się: {}", " ".join(args), exc)
            return None
        if completed.returncode != 0:
            logger.debug("Sonda `lit {}`: kod {}", " ".join(args), completed.returncode)
            return None
        return f"{completed.stdout or ''}\n{completed.stderr or ''}"

    def _page_count(self, path: Path) -> int:
        with path.open("rb") as stream:
            return len(PdfReader(stream).pages)
