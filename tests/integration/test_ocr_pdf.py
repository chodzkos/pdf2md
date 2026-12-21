"""Test akceptacyjny E13: prawdziwy OCRmyPDF i Tesseract na ``tests/fixtures/test_scan.pdf``.

Bez atrap. Lokalnie test jest pomijany, gdy brakuje dodatku ``ocr-pdf``, programu Tesseract
albo danych języka ``pol``/``eng``. Zadanie CI „OCR-PDF” ustawia ``PDF2MD_EXPECT_OCR_PDF=1`` —
wtedy każdy taki brak jest błędem, nie pominięciem.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import unicodedata
from pathlib import Path

import pypdf
import pytest
from chodzkos_detection import check_tesseract
from click.testing import CliRunner

from pdf2md.cli.main import cli

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SCAN = FIXTURES / "test_scan.pdf"
TEXT = FIXTURES / "test_text_1page.pdf"

#: Fraza ze wzorca — zdanie z ``test_scan.pdf`` (zdjęcie strony polskiej książki).
SCAN_PHRASE = "trzy różne systemy gospodarcze"
#: Zdanie z warstwy tekstowej ``test_text_1page.pdf`` (wzorzec: ``bench/*-s001-tekst.txt``).
NATIVE_PHRASE = "Jak można odróżnić nadchodzące dobre dni od złych?"

pytestmark = pytest.mark.integration


def _require_environment() -> None:
    reasons = []
    if importlib.util.find_spec("ocrmypdf") is None:
        reasons.append("brak dodatku ocr-pdf (uv sync --extra ocr-pdf)")
    tesseract = check_tesseract()
    if not tesseract["available"]:
        reasons.append("brak programu tesseract w PATH")
    else:
        missing = sorted({"pol", "eng"} - set(tesseract["languages"]))
        if missing:
            reasons.append(f"brak danych języka Tesseracta: {', '.join(missing)}")
    if not reasons:
        return
    reason = "; ".join(reasons)
    if os.environ.get("PDF2MD_EXPECT_OCR_PDF") == "1":
        pytest.fail(f"PDF2MD_EXPECT_OCR_PDF=1: {reason}")
    pytest.skip(reason)


def _letters(text: str) -> str:
    """Same litery i cyfry, bez polskich znaków i odstępów.

    Test sprawdza, że warstwa tekstu powstała i zawiera frazę; trafność polskich znaków
    i podział na wyrazy mierzy ``pdf2md bench``.
    """
    decomposed = unicodedata.normalize("NFKD", text.lower().replace("ł", "l"))
    return "".join(char for char in decomposed if char.isalnum())


def _text(path: Path) -> str:
    return "\n".join(page.extract_text() or "" for page in pypdf.PdfReader(path).pages)


def _page_count(path: Path) -> int:
    return len(pypdf.PdfReader(path).pages)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ocr_pdf(source: Path, target: Path) -> None:
    result = CliRunner().invoke(
        cli, ["ocr-pdf", str(source), "-o", str(target), "--lang", "pol+eng"]
    )
    assert result.exit_code == 0, result.output


def test_scan_gets_text_layer_with_phrase_and_same_page_count(tmp_path: Path) -> None:
    """Kryterium ukończenia E13: strony bez zmian, w tekście wyniku fraza ze wzorca."""
    _require_environment()
    phrase = _letters(SCAN_PHRASE)
    input_hash = _sha256(SCAN)
    assert phrase not in _letters(_text(SCAN)), "fixture ma już tę frazę w warstwie tekstowej"
    output = tmp_path / "test_scan-ocr.pdf"

    _ocr_pdf(SCAN, output)

    text = _letters(_text(output))
    # Do dziennika CI trafiają tylko liczby — nie treść rozpoznanej strony.
    print(
        f"ocr-pdf test_scan.pdf: {_page_count(output)} str., {len(text)} znaków w warstwie tekstu"
    )
    assert _page_count(output) == _page_count(SCAN) == 1
    assert phrase in text
    assert _sha256(SCAN) == input_hash, "plik wejściowy został zmieniony"
    assert [p.name for p in tmp_path.iterdir()] == [output.name]


def test_pages_with_text_keep_text_and_are_not_rasterized(tmp_path: Path) -> None:
    """Strona z poprawnym tekstem przechodzi bez OCR: ten sam tekst, żadnego nowego obrazu."""
    _require_environment()
    input_hash = _sha256(TEXT)
    images_before = [len(page.images) for page in pypdf.PdfReader(TEXT).pages]
    output = tmp_path / "test_text-ocr.pdf"

    _ocr_pdf(TEXT, output)

    assert _page_count(output) == _page_count(TEXT) == 1
    assert _letters(NATIVE_PHRASE) in _letters(_text(output))
    assert _letters(_text(output)) == _letters(_text(TEXT))
    assert [len(page.images) for page in pypdf.PdfReader(output).pages] == images_before
    assert _sha256(TEXT) == input_hash, "plik wejściowy został zmieniony"


def test_second_run_on_own_output_keeps_text_and_previous_file_on_refusal(tmp_path: Path) -> None:
    """Wynik `ocr-pdf` ma już tekst: drugi przebieg go nie dubluje, a zapis „na siebie” odmawia."""
    _require_environment()
    first = tmp_path / "pierwszy.pdf"
    second = tmp_path / "drugi.pdf"
    _ocr_pdf(SCAN, first)
    first_bytes = first.read_bytes()

    _ocr_pdf(first, second)
    refused = CliRunner().invoke(cli, ["ocr-pdf", str(first), "-o", str(first)])

    assert _page_count(second) == 1
    assert _letters(_text(second)) == _letters(_text(first))
    assert refused.exit_code == 2
    assert first.read_bytes() == first_bytes
