"""report.html Scan Pipeline: kolumna „Strona" to numer strony PDF-a źródłowego.

Silnik OCR pomijający stronę (strażnik VLM: ``failed_pages``, brak pliku w ``md_pages``) nie
może przesuwać numeracji w raporcie. Testy idą przez prawdziwy ``ScanPipelineEngine.convert``
i czytają opublikowany ``report.html``; udawany jest wyłącznie OCR (bez sieci i modeli) —
liczy strony wygenerowanego PDF-a i zapisuje ``md_pages`` tak jak ``VLMEndpointEngine``.
"""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL_RE = re.compile(r"<td>(.*?)</td>", re.S)


def _page_text(number: int) -> str:
    """Tekst strony o długości zależnej od numeru — metryki wskazują, czyja to treść."""
    return f"Source page {number} " + "x" * (40 + 10 * number)


def _make_pdf(path: Path, pages: int) -> Path:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


class _SkippingOCREngine(ConversionEngine):
    """OCR każdej strony PDF-a; strony z ``skip`` odrzuca jak strażnik ``VLMEndpointEngine``."""

    name = "SkippingOCR"
    description = "test"
    supports_ocr = True
    supports_llm = False

    def __init__(self, skip: set[int]) -> None:
        self._skip = skip

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
        md_pages.mkdir(parents=True, exist_ok=True)
        texts: list[str] = []
        failed: list[int] = []
        total = len(PdfReader(pdf_path).pages)
        for number in range(1, total + 1):
            if number in self._skip:
                failed.append(number)
                continue
            text = _page_text(number)
            texts.append(text)
            (md_pages / f"page_{number:04d}.md").write_text(text, encoding="utf-8")
        return ConversionResult(
            markdown="\n\n---\n\n".join(texts),
            engine_used=self.name,
            pages=total,
            metadata={"failed_pages": failed},
        )


def _report_rows(report: Path) -> list[list[str]]:
    body = report.read_text(encoding="utf-8").split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    return [_CELL_RE.findall(row) for row in _ROW_RE.findall(body)]


def _expected_row(number: int) -> list[str]:
    return [str(number), str(len(_page_text(number))), "0", "0", "0", "nie"]


def _run(tmp_path: Path, *, pages: int, skip: set[int]) -> tuple[ConversionResult, Path]:
    pdf = _make_pdf(tmp_path / "ksiazka.pdf", pages)
    out = tmp_path / "out"
    result = ScanPipelineEngine().convert(
        str(pdf),
        output_dir=str(out),
        ocr_engine=_SkippingOCREngine(skip),
        profile={"output": {"epub": False, "quality_report": True}},
    )
    report = out / "report.html"
    assert result.metadata["report_path"] == str(report)
    return result, report


def test_report_keeps_source_number_when_first_page_skipped(tmp_path: Path) -> None:
    """PDF 2 strony, OCR pomija stronę 1 → jedyny wiersz raportu to strona 2."""
    result, report = _run(tmp_path, pages=2, skip={1})

    assert result.pages == 2
    assert result.metadata["failed_pages"] == [1]
    assert _report_rows(report) == [_expected_row(2)]


def test_report_keeps_source_numbers_when_middle_page_skipped(tmp_path: Path) -> None:
    """PDF 3 strony, OCR pomija stronę 2 → wiersze raportu to strony 1 i 3."""
    result, report = _run(tmp_path, pages=3, skip={2})

    assert result.pages == 3
    assert result.metadata["failed_pages"] == [2]
    assert _report_rows(report) == [_expected_row(1), _expected_row(3)]


def test_report_numbering_stays_continuous_without_skips(tmp_path: Path) -> None:
    """Bez pominiętych stron numeracja jest ciągła: 1, 2, 3."""
    _result, report = _run(tmp_path, pages=3, skip=set())

    assert _report_rows(report) == [_expected_row(1), _expected_row(2), _expected_row(3)]
