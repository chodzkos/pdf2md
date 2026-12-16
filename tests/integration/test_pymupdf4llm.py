"""Testy integracyjne adaptera PyMuPDF4LLM z prawdziwym PyMuPDF (CPU).

Uruchamiane w CI (zadanie ``pymupdf-before-after``). Lokalnie test niepasujący do środowiska
jest pomijany. CI ustawia ``PDF2MD_EXPECT_OCR_LITE`` (``0``/``1``): wtedy brak PyMuPDF albo
stan OCR inny niż oczekiwany to błąd, nie pominięcie.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from pdf2md.engines.pymupdf4llm_engine import PyMuPDF4LLMEngine

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SCAN = FIXTURES / "test_scan.pdf"
#: Zdanie z warstwy tekstowej ``test_text_1page.pdf`` (wzorzec: ``bench/*-s001-tekst.txt``).
NATIVE_PHRASE = "Jak można odróżnić nadchodzące dobre dni od złych?"

#: Wyrazy z ``test_scan.pdf`` (zdjęcie strony polskiej książki) zapisane samym ASCII, żeby
#: test sprawdzał rozpoznanie tekstu, a nie trafność polskich znaków (tę mierzy ``bench``).
SCAN_WORDS = ("Polska", "1918", "Galicji", "Wielkopolski", "portu", "Niemcy")
#: Ile z nich musi się znaleźć — margines na pojedyncze błędy OCR.
SCAN_WORDS_REQUIRED = 4


def _engine(*, ocr: bool) -> PyMuPDF4LLMEngine:
    """Silnik w stanie ``ocr``; inny stan → pominięcie, a przy ``PDF2MD_EXPECT_OCR_LITE`` błąd."""
    expected = os.environ.get("PDF2MD_EXPECT_OCR_LITE")
    engine = PyMuPDF4LLMEngine()
    if not engine.is_available():
        reason = "PyMuPDF >= 2.2 nie jest zainstalowany (uv sync --extra pymupdf)"
    elif engine.supports_ocr is not ocr:
        reason = f"supports_ocr={engine.supports_ocr}, test wymaga {ocr} (dodatek ocr-lite)"
    else:
        return engine
    if expected is not None:
        pytest.fail(f"PDF2MD_EXPECT_OCR_LITE={expected}: {reason}")
    pytest.skip(reason)


def _found(text: str) -> set[str]:
    words = set(re.findall(r"\w+", text.lower()))
    return {word for word in SCAN_WORDS if word.lower() in words}


def _native_text(path: Path) -> str:
    """Warstwa tekstowa PDF-u (bez OCR) — punkt odniesienia dla wyniku bez RapidOCR."""
    import pymupdf

    doc: Any = pymupdf.open(str(path))
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


@pytest.mark.integration
@pytest.mark.parametrize("ocr", [False, True], ids=["bez-ocr", "ocr-lite"])
def test_text_pdf_keeps_native_text(ocr: bool) -> None:
    """Natywny PDF: liczba stron i zdanie z warstwy tekstowej, z RapidOCR i bez niego."""
    engine = _engine(ocr=ocr)

    result = engine.convert(str(FIXTURES / "test_text_1page.pdf"))

    assert result.pages == 1
    assert NATIVE_PHRASE in " ".join(re.sub(r"[*_#`>|]", " ", result.markdown).split())


@pytest.mark.integration
def test_ocr_lite_reads_scan() -> None:
    """Z ``ocr-lite`` skan daje tekst, którego nie ma w warstwie tekstowej (E06)."""
    engine = _engine(ocr=True)
    native = _found(_native_text(SCAN))

    result = engine.convert(str(SCAN), lang="pol+eng")

    found = _found(result.markdown)
    # Do dziennika CI trafiają tylko liczby — nie treść rozpoznanej strony.
    print(
        f"OCR test_scan.pdf: {len(result.markdown.strip())} znaków, "
        f"{len(found)}/{len(SCAN_WORDS)} wyrazów (w warstwie tekstowej {len(native)})"
    )
    assert result.pages == 1
    assert found - native, "OCR nie dodał żadnego wyrazu spoza warstwy tekstowej"
    assert len(found) >= SCAN_WORDS_REQUIRED, f"rozpoznano {len(found)}/{len(SCAN_WORDS)} wyrazów"


@pytest.mark.integration
def test_scan_without_ocr_lite_adds_no_ocr_text() -> None:
    """Bez RapidOCR wynik skanu ma najwyżej warstwę tekstową PDF-u i znaczniki obrazów.

    OCR nie włącza się sam (np. przez Tesseracta z systemu). Markdown może zawierać znaczniki
    obrazu albo tekst natywny, więc test nie żąda pustego wyniku — tylko braku wyrazów,
    których w warstwie tekstowej nie ma.
    """
    engine = _engine(ocr=False)
    native = _found(_native_text(SCAN))

    result = engine.convert(str(SCAN), lang="pol+eng")

    found = _found(result.markdown)
    print(f"bez OCR test_scan.pdf: {len(result.markdown.strip())} znaków, wyrazy {len(found)}")
    assert result.pages == 1
    assert found <= native, f"wyrazy spoza warstwy tekstowej: {len(found - native)}"
