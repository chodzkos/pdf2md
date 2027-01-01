"""Strona nie może zniknąć z wyniku bez ostrzeżenia (#169) — przez CLI, JSON i stderr.

Bez sieci i modeli: PDF-y buduje PyMuPDF, OCR i dostawca korekty to atrapy w rejestrach
(pomocnicy z ``test_scan_profiles_local``). Logowanie jest prawdziwe — ostrzeżenia na stderr.
"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from pdf2md.core.registry import llm_registry
from pdf2md.engines.base import ConversionResult
from pdf2md.engines.pymupdf4llm_engine import PyMuPDF4LLMEngine
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine
from pdf2md.utils.logging import setup_logging as real_setup_logging
from tests.unit.test_scan_profiles_local import (
    PAGES,
    SCAN_PDF,
    CountingProvider,
    FakeOCR,
    _install_engines,
    _profile,
    _run,
    _write_user_profile,
    isolated,  # noqa: F401 — fixture autouse: config w tmp, sieć zablokowana
)

IMAGE_PAGES = "image_pages_without_text"
EMPTY_CORRECTION = "llm_empty_correction"


@pytest.fixture(autouse=True)
def real_logging(
    isolated: None,  # noqa: F811 — najpierw izolacja, potem prawdziwe logowanie
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prawdziwe ``setup_logging`` (stderr + ``logs/`` w katalogu tymczasowym)."""
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", real_setup_logging)
    monkeypatch.chdir(tmp_path)


# ── 1. PyMuPDF4LLM bez OCR: strona z obrazem bez tekstu ──────────────────────


def _pdf(path: Path, kinds: str) -> Path:
    """Strony wg liter: ``t`` — tekst, ``i`` — sam obraz na całą stronę, ``b`` — pusta.

    Obraz na całą stronę z dopisanym tekstem: ``f`` — numer strony w stopce, ``n`` — numer
    strony u góry, ``h`` — tytuł u góry, ``x`` — zwykły tekst na ilustracji.
    """
    pymupdf: Any = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    for number, kind in enumerate(kinds, 1):
        page = doc.new_page(width=595, height=842)
        if kind == "t":
            page.insert_text((72, 100), f"Tekst strony numer {number}.", fontsize=12)
        elif kind != "b":
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 170), False)
            pixmap.clear_with(180)
            page.insert_image(page.rect, pixmap=pixmap)
            if kind == "f":
                page.insert_text((290, 820), str(number), fontsize=9)
            elif kind == "n":
                page.insert_text((290, 40), str(number), fontsize=9)
            elif kind == "h":
                page.insert_text((72, 40), "Rozdzial drugi", fontsize=14)
            elif kind == "x":
                page.insert_text((72, 300), "Podpis pod ilustracją: widok z okna.", fontsize=12)
    doc.save(str(path))
    doc.close()
    return path


def _convert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kinds: str) -> tuple[list[str], str]:
    monkeypatch.setattr(PyMuPDF4LLMEngine, "supports_ocr", property(lambda self: False))
    pdf, out = _pdf(tmp_path / "dokument.pdf", kinds), tmp_path / "m.md"

    result = _run("convert", str(pdf), "-e", "pymupdf4llm", "-o", str(out), "--json")

    assert result.exit_code == 0, result.output
    entry = json.loads(result.stdout)["data"]["files"][0]
    assert (entry["status"], entry["pages"]) == ("ok", 3)
    markdown = out.read_text(encoding="utf-8")
    assert "Tekst strony numer 1." in markdown and "Tekst strony numer 3." in markdown
    assert IMAGE_PAGES not in markdown and entry["chars"] == len(markdown)
    return entry["warnings"], result.stderr


def test_cli_convert_warns_about_image_page_without_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings, stderr = _convert(tmp_path, monkeypatch, "tit")
    assert len(warnings) == 1
    assert warnings[0].startswith(f"{IMAGE_PAGES}:") and "strony: 2)" in warnings[0]
    assert warnings[0] in stderr


def test_cli_convert_does_not_warn_about_blank_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings, stderr = _convert(tmp_path, monkeypatch, "tbt")
    assert warnings == []
    assert IMAGE_PAGES not in stderr


@pytest.mark.parametrize("kind", ["f", "n"], ids=["stopka", "numer-u-gory"])
def test_cli_convert_warns_about_scan_page_with_only_page_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """#183: sam numer strony na skanie to nie treść — strona nadal jest nieodczytana."""
    warnings, stderr = _convert(tmp_path, monkeypatch, f"t{kind}t")
    assert len(warnings) == 1
    assert warnings[0].startswith(f"{IMAGE_PAGES}:") and "strony: 2)" in warnings[0]
    assert warnings[0] in stderr


@pytest.mark.parametrize("kind", ["h", "x"], ids=["tytul", "tekst-na-ilustracji"])
def test_cli_convert_does_not_warn_about_image_page_with_other_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Tytuł albo zwykły tekst na ilustracji to treść strony — bez ostrzeżenia, jak dotąd."""
    warnings, stderr = _convert(tmp_path, monkeypatch, f"t{kind}t")
    assert warnings == []
    assert IMAGE_PAGES not in stderr


@pytest.mark.parametrize(
    ("pages", "expected"),
    [
        (None, "strony: 2–3)"),  # noqa: RUF001 — zakres zapisuje półpauza (#186)
        ([2, 0], "strony: 3)"),
        (-4, "strony: 2)"),
        ([0, 3, 4], None),
    ],
)
def test_image_page_warning_respects_page_selection(
    tmp_path: Path, pages: object, expected: str | None
) -> None:
    """``convert`` w CLI nie wybiera stron — opcję ``pages`` sprawdza wywołanie silnika."""
    pdf = _pdf(tmp_path / "dokument.pdf", "tiibt")  # obraz: 2 i 3, pusta: 4
    options: dict[str, object] = {} if pages is None else {"pages": pages}

    result = PyMuPDF4LLMEngine().convert(str(pdf), use_ocr=False, **options)

    found = [w for w in result.warnings if w.startswith(f"{IMAGE_PAGES}:")]
    if expected is None:
        assert found == []
    else:
        assert len(found) == 1 and expected in found[0]


# ── 2. Scan Pipeline: pusta korekta LLM mimo niepustego OCR ──────────────────


class _PagedOCR(FakeOCR):
    """OCR stron ``PAGES``: z plikami ``md_pages`` albo bez; ``skipped`` odrzuca stronę 1."""

    def __init__(self, *, files: bool, skipped: bool) -> None:
        super().__init__("PaddleOCR-VL")
        self._files, self._first = files, 2 if skipped else 1

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        if self._files:
            md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
            md_pages.mkdir(parents=True, exist_ok=True)
            for number, text in enumerate(PAGES, self._first):
                (md_pages / f"page_{number:04d}.md").write_text(text, encoding="utf-8")
        return ConversionResult(
            markdown="\n\n---\n\n".join(PAGES),
            engine_used=self.name,
            pages=len(PAGES) + self._first - 1,
            metadata={"failed_pages": list(range(1, self._first))},
        )


class _BlankSecondPage(CountingProvider):
    """Dostawca korekty, który dla drugiej strony OCR oddaje ``blank``."""

    blank = ""

    def correct(self, text: str, *, system_prompt: str, temperature: float = 0.0) -> str:
        corrected = super().correct(text, system_prompt=system_prompt, temperature=temperature)
        return self.blank if text == PAGES[1] else corrected


@pytest.mark.parametrize("files", [True, False], ids=["pliki", "pamiec"])
@pytest.mark.parametrize(
    ("skipped", "blank"), [(False, ""), (True, " \n\t ")], ids=["pusty", "pominieta-biale-znaki"]
)
def test_cli_scan_keeps_ocr_text_when_llm_returns_blank_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: bool, skipped: bool, blank: str
) -> None:
    """Pusta korekta 2. strony OCR: tekst OCR zostaje, ostrzeżenie podaje numer źródłowy."""
    pdf = tmp_path / "skan.pdf"
    pdf.write_bytes(SCAN_PDF.read_bytes())
    ocr = _PagedOCR(files=files, skipped=skipped)
    _install_engines(monkeypatch, ocr, FakeOCR("Marker", available=False), ScanPipelineEngine())
    llm = _BlankSecondPage("Ollama (lokalny)", cloud=False)
    llm.blank = blank
    monkeypatch.setattr(llm_registry, "_providers", [llm])
    epub = importlib.util.find_spec("ebooklib") is not None  # opcjonalna zależność
    _write_user_profile(tmp_path, "korekta", output={**_profile()["output"], "epub": epub})
    out = tmp_path / "out"

    result = _run("scan", str(pdf), "--profile", "korekta", "-o", str(out), "--json")

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    entry = data["file"]
    assert (entry["status"], entry["output"]) == ("ok", str(out / "book.md"))
    assert llm.corrections == len(PAGES)  # korekta włączona profilem, obie strony w LLM
    documents = [(out / "book.md").read_text(encoding="utf-8")]
    if epub:
        assert data["epub"] == str(out / "book.epub")
        with zipfile.ZipFile(out / "book.epub") as archive:
            names = [name for name in archive.namelist() if name.endswith((".xhtml", ".html"))]
            documents.append("\n".join(archive.read(name).decode("utf-8") for name in names))
    for document in documents:
        assert PAGES[1] in document  # tekst OCR zachowany…
        assert f"{PAGES[1]} [skorygowano]" not in document  # …bez zmyślonej korekty
        assert document.count("[skorygowano]") == 1  # pierwsza strona nadal skorygowana

    source = 3 if skipped else 2
    found = [w for w in entry["warnings"] if w.startswith(f"{EMPTY_CORRECTION}:")]
    assert len(found) == 1 and f"strona {source}:" in found[0], entry["warnings"]
    assert found[0] in result.stderr
