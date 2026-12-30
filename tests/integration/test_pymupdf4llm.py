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


#: Syntetyczny skan: sześć czytelnych wierszy ASCII; OCR musi oddać każdy z nich.
SYNTHETIC_LINES = (
    "Invoice number 48213 for the harbour office",
    "Delivery of twelve wooden crates on Monday",
    "Payment is expected within thirty days",
    "Contact the warehouse manager about storage",
    "Remaining balance will be settled in August",
    "Thank you for choosing our transport service",
)
#: Wiersz jest rozpoznany, gdy Markdown ma tyle wyrazów występujących tylko w nim — margines
#: na drobne literówki OCR (każdy wiersz ma co najmniej pięć takich wyrazów).
SYNTHETIC_ROW_WORDS = 3


def _synthetic_rows_found(markdown: str) -> int:
    """Ile wierszy ``SYNTHETIC_LINES`` jest w Markdownie (po wyrazach własnych wiersza)."""
    words = set(re.findall(r"\w+", markdown.lower()))
    rows = [set(line.lower().split()) for line in SYNTHETIC_LINES]
    found = 0
    for row in rows:
        own = row - set().union(*(other for other in rows if other is not row))
        if len(own & words) >= SYNTHETIC_ROW_WORDS:
            found += 1
    return found


def _synthetic_scan(footer: str) -> bytes:
    """Jednostronicowy PDF z obrazem strony (150 dpi) i opcjonalnym numerem strony w stopce."""
    import pymupdf

    with pymupdf.open() as source:
        page = source.new_page(width=595, height=842)
        for row, line in enumerate(SYNTHETIC_LINES):
            page.insert_text((60, 140 + 70 * row), line, fontsize=20)
        png = page.get_pixmap(dpi=150).tobytes("png")
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=png)
        if footer != "bez-stopki":
            mode = 3 if footer == "niewidoczna" else 0  # 3 = tekst niewidoczny
            page.insert_text((290, 820), "1", fontsize=9, render_mode=mode)
        content: bytes = doc.tobytes()
    return content


@pytest.mark.integration
@pytest.mark.parametrize("footer", ["bez-stopki", "widoczna", "niewidoczna"])
def test_auto_reads_scan_whatever_its_footer(tmp_path: Path, footer: str) -> None:
    """``POST /api/jobs?engine=auto`` → wykonawca → ``GET result`` z prawdziwym RapidOCR.

    Skan bez stopki, z widocznym i z niewidocznym numerem strony ma dać treść obrazu.
    Niewidoczny numer PyMuPDF 2.2 bierze za gotowy OCR strony (E16) — bez poprawki adaptera
    wynikiem byłaby sama stopka.
    """
    engine = _engine(ocr=True)
    pytest.importorskip("fastapi")
    from pdf2md.server.app import create_app
    from pdf2md.server.results import ResultRunner
    from pdf2md.service import ConversionRunner, JobState, JobStore, Worker
    from tests.unit.test_server_api import HOST, Client

    store = JobStore(tmp_path / "jobs.sqlite3")
    runner = ResultRunner(
        ConversionRunner(
            tmp_path / "results",
            engines=lambda: [engine],
            allowed_engines=["pymupdf4llm"],
            default_engine="pymupdf4llm",
            default_lang="pol+eng",
        ),
        tmp_path / "uploads",
    )
    client = Client(create_app(store, runner, allowed_hosts=[HOST], max_upload_bytes=2**23))

    response = client.post("/api/jobs?engine=auto", content=_synthetic_scan(footer))
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["engine"] == "pymupdf4llm"
    with Worker(store, runner, engine_of=runner.engine_key) as worker:
        finished = worker.run_once()
    assert finished is not None and finished.state is JobState.DONE

    result = client.get(f"/api/jobs/{job['id']}/result")
    assert result.status_code == 200
    found = _synthetic_rows_found(result.text)
    report = f"OCR skanu ({footer}): {found}/{len(SYNTHETIC_LINES)} wierszy"
    print(report)
    assert found == len(SYNTHETIC_LINES), report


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
