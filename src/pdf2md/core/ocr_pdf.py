"""Wynik „PDF z warstwą tekstu” (`pdf2md ocr-pdf`, E13) — cienka warstwa nad OCRmyPDF.

Gwarancje (zamrożone testami ``tests/unit/test_ocr_pdf.py``):

* **Wejście nigdy nie jest nadpisywane.** Wyjście wskazujące ten sam plik co wejście — ta sama
  ścieżka, inny zapis ścieżki, dowiązanie symboliczne albo twarde — jest odrzucane, zanim
  cokolwiek zostanie uruchomione.
* **Wynik powstaje obok celu i podmienia go jednym ``os.replace``** (``atomic_write_file``),
  dopiero gdy OCRmyPDF skończył bez błędu, plik jest niepusty i ma tyle stron co wejście.
  Każdy błąd i przerwanie zostawia poprzedni plik wyniku bajt w bajt.
* **Strony z tekstem nie są rasteryzowane ponownie**: OCRmyPDF dostaje ``skip_text`` (takie
  strony przechodzą bez OCR i bez zmiany obrazu) oraz ``output_type="pdf"`` (bez konwersji
  całego pliku do PDF/A); nie włączamy ``force_ocr``, ``redo_ocr`` ani czyszczenia obrazu.

OCRmyPDF (dodatek ``ocr-pdf``) jest importowany dopiero przy uruchomieniu. Tesseracta i jego
języki sprawdza ta sama sonda co ``pdf2md doctor`` (``chodzkos_detection.check_tesseract``).
"""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chodzkos_detection import check_tesseract

from pdf2md.core.staging import atomic_write_file

#: Domyślne języki OCR (format Tesseracta).
DEFAULT_LANG = "pol+eng"
#: Polecenie instalacji dodatku — w komunikatach i w ``doctor``.
INSTALL_HINT = "uv sync --extra ocr-pdf"
#: Pakiet danych języka polskiego w Debianie/Ubuntu — w komunikatach i w ``doctor``.
POLISH_PACK_HINT = "sudo apt install tesseract-ocr-pol"

# Nazwa danych języka Tesseracta: `pol`, `chi_sim`, `script/Latin`, `Fraktur_GT`.
_LANG_NAME = re.compile(r"[A-Za-z0-9_]+(/[A-Za-z0-9_]+)?")

_SAME_FILE = (
    "Wyjście wskazuje ten sam plik co wejście ({path}) — także przez inny zapis ścieżki albo "
    "dowiązanie. Podaj inną ścieżkę w -o; wejście nie zostało zmienione."
)


class OcrPdfError(Exception):
    """Błąd `ocr-pdf` z kodem maszynowym i komunikatem po polsku.

    Attributes:
        code: Stały kod błędu (np. ``same_file``, ``language_missing``).
        message: Komunikat dla człowieka.
        usage: ``True`` — błąd argumentów (kod wyjścia 2); ``False`` — środowiska/wykonania (1).
    """

    def __init__(self, code: str, message: str, *, usage: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.usage = usage


@dataclass(frozen=True)
class OcrPdfResult:
    """Zapisany PDF z warstwą tekstu."""

    output: Path
    pages: int


def ocrmypdf_version() -> str | None:
    """Wersja zainstalowanego OCRmyPDF albo ``None`` (bez importu pakietu)."""
    try:
        return importlib.metadata.version("ocrmypdf")
    except importlib.metadata.PackageNotFoundError:
        return None


def parse_languages(lang: str) -> list[str]:
    """`pol+eng` → ``["pol", "eng"]`` (kolejność zachowana, bez powtórzeń)."""
    parts = lang.split("+")
    if not all(_LANG_NAME.fullmatch(part) for part in parts):
        raise OcrPdfError(
            "invalid_language",
            f"Nieprawidłowy język OCR: {lang!r}. Podaj nazwy danych Tesseracta połączone "
            "znakiem +, np. --lang pol+eng.",
            usage=True,
        )
    return list(dict.fromkeys(parts))


def _same_file(source: Path, target: Path) -> bool:
    """Czy ``target`` to ten sam plik co ``source`` (ścieżka, dowiązanie symboliczne, twarde)."""
    try:
        if os.path.samefile(source, target):
            return True
    except OSError:
        pass  # cel jeszcze nie istnieje — zostaje porównanie ścieżek
    resolved_source, resolved_target = source.resolve(), target.resolve()
    return os.path.normcase(resolved_source) == os.path.normcase(resolved_target)


def _check_paths(source: Path, target: Path) -> None:
    if not source.is_file():
        message = (
            f"Wejście jest katalogiem, nie plikiem PDF: {source}"
            if source.is_dir()
            else f"Plik nie istnieje: {source}"
        )
        raise OcrPdfError("file_not_found", message, usage=True)
    if _same_file(source, target):
        raise OcrPdfError("same_file", _SAME_FILE.format(path=source), usage=True)
    if target.is_dir():
        raise OcrPdfError(
            "output_is_directory",
            f"Wyjście jest katalogiem: {target}. Podaj w -o ścieżkę pliku PDF.",
            usage=True,
        )


def _page_count(path: Path) -> int:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        raise OcrPdfError(
            "encrypted_pdf",
            f"PDF jest zaszyfrowany: {path}. ocr-pdf nie przyjmuje hasła — zdejmij szyfrowanie "
            "i uruchom ponownie.",
        )
    return len(reader.pages)


def _input_page_count(source: Path) -> int:
    try:
        return _page_count(source)
    except OcrPdfError:
        raise
    except Exception as exc:  # pypdf rzuca różne wyjątki na uszkodzonym pliku
        raise OcrPdfError(
            "invalid_input",
            f"Nie udało się odczytać PDF: {source} ({type(exc).__name__}). "
            "ocr-pdf przyjmuje tylko poprawne pliki PDF.",
            usage=True,
        ) from exc


def _load_ocrmypdf() -> Any:
    try:
        return importlib.import_module("ocrmypdf")
    except ImportError as exc:
        raise OcrPdfError(
            "ocr_pdf_not_installed",
            f"Komenda ocr-pdf wymaga dodatku ocr-pdf (OCRmyPDF). Zainstaluj: {INSTALL_HINT}",
        ) from exc


def _check_tesseract(languages: list[str]) -> None:
    tesseract = check_tesseract()
    if not tesseract.get("available"):
        raise OcrPdfError(
            "tesseract_missing",
            "Nie znaleziono programu Tesseract w PATH. Zainstaluj go razem z danymi języka "
            "polskiego (Debian/Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-pol) "
            "i sprawdź: pdf2md doctor.",
        )
    installed = sorted(str(name) for name in tesseract.get("languages", []))
    missing = [name for name in languages if name not in installed]
    if missing:
        hint = f" Język polski: {POLISH_PACK_HINT}." if "pol" in missing else ""
        raise OcrPdfError(
            "language_missing",
            f"Brak danych języka Tesseracta: {', '.join(missing)}.{hint} "
            f"Zainstalowane: {', '.join(installed) or 'brak'}. Sprawdź: tesseract --list-langs.",
        )


def _translate(exc: Exception, source: Path) -> OcrPdfError:
    """Wyjątek OCRmyPDF → komunikat po polsku.

    Klasy z ``ocrmypdf.exceptions`` rozpoznajemy po nazwie (w całym MRO), więc nie trzeba
    importować pakietu, żeby opisać błąd.
    """
    names = {cls.__name__ for cls in type(exc).__mro__}
    detail = " ".join(str(exc).split())
    if "MissingDependencyError" in names:
        return OcrPdfError(
            "missing_program",
            "Brakuje programu albo danych wymaganych przez OCRmyPDF (Tesseract z językiem, "
            f"Ghostscript): {detail}. Zainstaluj brakujący program i uruchom ponownie.",
        )
    if "EncryptedPdfError" in names:
        return OcrPdfError(
            "encrypted_pdf",
            f"PDF jest zaszyfrowany: {source}. ocr-pdf nie przyjmuje hasła — zdejmij "
            "szyfrowanie i uruchom ponownie.",
        )
    if "DigitalSignatureError" in names:
        return OcrPdfError(
            "signed_pdf",
            f"PDF ma podpis cyfrowy: {source}. Dodanie warstwy tekstu unieważniłoby podpis, "
            "więc plik nie został przetworzony.",
        )
    return OcrPdfError(
        "ocr_failed",
        f"OCRmyPDF nie utworzył wyniku ({type(exc).__name__}): {detail or 'brak opisu'}. "
        "Plik wyjściowy nie został zmieniony.",
    )


def run_ocr_pdf(
    input_path: str | Path, output_path: str | Path, *, lang: str = DEFAULT_LANG
) -> OcrPdfResult:
    """Zapisuje kopię ``input_path`` z warstwą tekstu OCR pod ``output_path``.

    Args:
        input_path: Wejściowy PDF (nigdy nie jest zmieniany).
        output_path: Plik wyniku; istniejący jest podmieniany dopiero po udanym przebiegu.
        lang: Języki Tesseracta połączone ``+`` (domyślnie ``pol+eng``).

    Returns:
        Ścieżka wyniku i liczba stron (taka sama jak w wejściu).

    Raises:
        OcrPdfError: Błąd argumentów, środowiska albo przebiegu — wynik nie został zmieniony.
    """
    source, target = Path(input_path), Path(output_path)
    languages = parse_languages(lang)
    _check_paths(source, target)
    pages = _input_page_count(source)
    ocrmypdf = _load_ocrmypdf()
    _check_tesseract(languages)

    def write(staged: Path) -> None:
        try:
            exit_code = ocrmypdf.ocr(
                source,
                staged,
                language=languages,
                skip_text=True,
                output_type="pdf",
                progress_bar=False,
            )
        except Exception as exc:
            raise _translate(exc, source) from exc
        if exit_code is not None and int(exit_code) != 0:
            raise OcrPdfError(
                "ocr_failed",
                f"OCRmyPDF nie utworzył wyniku: zakończył się kodem {int(exit_code)}. "
                "Plik wyjściowy nie został zmieniony.",
            )
        if not staged.is_file() or staged.stat().st_size == 0:
            return  # brak/pusty plik zgłasza atomic_write_file (OSError)
        try:
            written = _page_count(staged)
        except Exception as exc:
            raise OcrPdfError(
                "ocr_failed",
                f"OCRmyPDF zapisał plik, którego nie da się odczytać ({type(exc).__name__}). "
                "Plik wyjściowy nie został zmieniony.",
            ) from exc
        if written != pages:
            raise OcrPdfError(
                "page_count_mismatch",
                f"Wynik OCR ma inną liczbę stron niż wejście ({written} zamiast {pages}). "
                "Plik wyjściowy nie został zmieniony.",
            )
        # Ostatnie sprawdzenie tuż przed podmianą: cel mógł w trakcie OCR stać się wejściem.
        if _same_file(source, target):
            raise OcrPdfError("same_file", _SAME_FILE.format(path=source), usage=True)

    try:
        atomic_write_file(target, write)
    except OSError as exc:
        raise OcrPdfError(
            "output_write_failed",
            f"Nie udało się zapisać wyniku: {target} ({exc}). Poprzedni plik wyjściowy, jeśli "
            "istniał, nie został zmieniony.",
        ) from exc
    return OcrPdfResult(output=target, pages=pages)
