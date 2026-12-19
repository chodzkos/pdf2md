"""Scan Pipeline a pusty wynik (E02): istniejące artefakty nie są nadpisywane pustką.

OCR jest atrapą zapisującą `md_pages`; bez LLM, GPU i modeli. EPUB wyłączony w profilu,
więc testy nie wymagają `ebooklib`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

NO_EPUB_PROFILE: dict[str, object] = {"output": {"epub": False, "quality_report": True}}


class _FakeOCREngine(ConversionEngine):
    """Udaje silnik VLM-OCR: zapisuje strony `md_pages` o zadanej treści."""

    name = "FakeOCR"
    description = "test"
    supports_ocr = True
    supports_llm = False
    requires_gpu = True

    def __init__(self, pages: list[str]) -> None:
        self._pages = pages

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
        md_pages.mkdir(parents=True, exist_ok=True)
        for index, text in enumerate(self._pages, 1):
            (md_pages / f"page_{index:04d}.md").write_text(text, encoding="utf-8")
        return ConversionResult(
            markdown="\n\n---\n\n".join(self._pages), engine_used=self.name, pages=len(self._pages)
        )


class _RecordingLLM:
    """Dostawca LLM-atrapa: liczy wywołania korekty (pusta strona nie może do niego trafić)."""

    name = "RecordingLLM"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def correct(self, text: str, *, system_prompt: str, temperature: float = 0.0) -> str:
        self.calls.append(text)
        return "WYMYŚLONY TEKST"


def _convert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pages: list[str],
    *,
    llm: object = None,
    **kwargs: object,
) -> ConversionResult:
    engine = ScanPipelineEngine()
    return engine.convert(
        str(tmp_path / "ksiazka.pdf"),
        output_dir=str(tmp_path / "out"),
        ocr_engine=_FakeOCREngine(pages),
        llm_provider=llm,
        profile=dict(NO_EPUB_PROFILE),
        **kwargs,
    )


def _seed_previous_artifacts(out: Path) -> dict[Path, bytes]:
    out.mkdir(parents=True, exist_ok=True)
    seeded = {
        out / "book.md": "# Poprzednia dobra książka\n".encode(),
        out / "book.epub": b"POPRZEDNI-EPUB",
        out / "report.html": b"<html>poprzedni raport</html>",
    }
    for path, content in seeded.items():
        path.write_bytes(content)
    return seeded


def test_empty_scan_does_not_overwrite_existing_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    seeded = _seed_previous_artifacts(out)

    result = _convert(tmp_path, monkeypatch, ["", "  \n"])

    assert result.is_empty
    assert result.pages == 2
    for path, content in seeded.items():
        assert path.read_bytes() == content  # dotychczasowe artefakty nietknięte
    assert result.metadata["book_md_path"] == ""
    assert result.metadata["epub_path"] == ""
    assert result.metadata["report_path"] == ""
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("empty_output:")
    assert list(out.glob("pdf2md_scanpipe_*")) == []  # katalog roboczy posprzątany


def test_empty_scan_creates_no_new_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _convert(tmp_path, monkeypatch, [""])

    assert result.is_empty
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == []


def test_empty_scan_keeps_work_dir_with_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _convert(tmp_path, monkeypatch, [""], keep_work=True)

    kept = list((tmp_path / "out").glob("pdf2md_scanpipe_*"))
    assert len(kept) == 1
    assert result.metadata["work_dir"] == str(kept[0])
    assert not (tmp_path / "out" / "book.md").exists()


def test_empty_scan_with_allow_empty_writes_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    _seed_previous_artifacts(out)

    result = _convert(tmp_path, monkeypatch, [""], allow_empty=True)

    assert result.is_empty
    assert result.metadata["book_md_path"] == str(out / "book.md")
    assert (out / "book.md").read_text(encoding="utf-8").strip() == ""
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("empty_output:")
    assert "nie został zapisany" not in result.warnings[0]  # komunikat zgodny z prawdą


def test_empty_pages_are_never_sent_to_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _RecordingLLM()
    out = tmp_path / "out"
    seeded = _seed_previous_artifacts(out)

    result = _convert(tmp_path, monkeypatch, ["", " \n"], llm=llm)

    assert llm.calls == []  # LLM nie dostaje pustki do „uzupełnienia"
    assert result.is_empty
    assert (out / "book.md").read_bytes() == seeded[out / "book.md"]


def test_non_empty_scan_still_writes_book(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    _seed_previous_artifacts(out)

    result = _convert(tmp_path, monkeypatch, ["## Rozdział I\n\nTreść strony pierwszej."])

    assert not result.is_empty
    assert result.warnings == []
    assert "Treść strony pierwszej." in (out / "book.md").read_text(encoding="utf-8")
    assert result.metadata["book_md_path"] == str(out / "book.md")
    assert result.metadata["report_path"] == str(out / "report.html")


class _ExplicitPagesOCREngine(_FakeOCREngine):
    """Silnik z jawną listą stron (jak LiteParse) — obok zostawia mylące md_pages."""

    def __init__(self, pages: list[str], decoy: list[str]) -> None:
        super().__init__(decoy)
        self._explicit = pages

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        result = super().convert(pdf_path, **kwargs)  # zapisuje md_pages z `decoy`
        result.markdown = "\n\n-----\n\n".join(self._explicit)
        result.page_markdowns = list(self._explicit)
        result.pages = len(self._explicit)
        return result


def test_explicit_page_list_wins_over_md_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = ["Strona pierwsza.", "", "Trzecia\n\n---\n\nnadal trzecia strona."]

    class _EchoLLM(_RecordingLLM):
        def correct(self, text: str, *, system_prompt: str, temperature: float = 0.0) -> str:
            self.calls.append(text)
            return text

    llm = _EchoLLM()
    result = ScanPipelineEngine().convert(
        str(tmp_path / "ksiazka.pdf"),
        output_dir=str(tmp_path / "out"),
        ocr_engine=_ExplicitPagesOCREngine(pages, decoy=["STARE MD_PAGES"]),
        llm_provider=llm,
        profile=dict(NO_EPUB_PROFILE),
    )

    assert result.pages == 3
    assert llm.calls == [pages[0], pages[2]]  # korekta stron z listy; pusta strona pominięta
    report = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
    rows = re.findall(r"<tr[^>]*><td>(\d+)</td><td>(\d+)</td>", report)
    assert rows == [("1", "16"), ("2", "0"), ("3", "35")]
    assert "STARE MD_PAGES" not in result.markdown


# --- Converter → PRAWDZIWY ScanPipelineEngine (atrapa OCR) -----------------------------


def _convert_via_converter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    allow_empty: bool,
    engine_options: dict[str, object] | None = None,
) -> ConversionResult:
    from pdf2md.core.converter import Converter

    pdf = tmp_path / "ksiazka.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
    engine = ScanPipelineEngine()
    monkeypatch.setattr(engine, "is_available", lambda: True)
    return Converter().convert(
        str(pdf),
        engine,
        engine_kwargs={
            "output_dir": str(tmp_path / "out"),
            "ocr_engine": _FakeOCREngine(["", "  \n"]),
            "profile": dict(NO_EPUB_PROFILE),
        },
        engine_options=engine_options,
        record_history=False,
        allow_empty=allow_empty,
    )


@pytest.mark.parametrize("allow_empty", [True, False])
def test_converter_allow_empty_wins_over_contradicting_engine_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_empty: bool
) -> None:
    """Sprzeczne `engine_options["allow_empty"]` nie może rozjechać dysku z decyzją Convertera."""
    from pdf2md.core.converter import empty_output_warning

    result = _convert_via_converter(
        tmp_path,
        monkeypatch,
        allow_empty=allow_empty,
        engine_options={"allow_empty": not allow_empty},
    )

    assert (tmp_path / "out" / "book.md").is_file() is allow_empty
    assert result.warnings == [
        empty_output_warning(ScanPipelineEngine.name, allow_empty=allow_empty)
    ]


def test_converter_passes_allow_empty_to_real_scan_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Converter(allow_empty=True)` musi dotrzeć do silnika: pusta książka JEST eksportowana,
    a ostrzeżenie mówi prawdę o tym, co zapisano."""
    from pdf2md.core.converter import empty_output_warning

    result = _convert_via_converter(tmp_path, monkeypatch, allow_empty=True)

    out = tmp_path / "out"
    assert result.is_empty
    assert (out / "book.md").is_file()  # faktycznie zapisano
    assert result.metadata["book_md_path"] == str(out / "book.md")
    assert result.warnings == [empty_output_warning(ScanPipelineEngine.name, allow_empty=True)]
    assert "nie został zapisany" not in result.warnings[0]


def test_converter_without_allow_empty_keeps_scan_pipeline_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.core.converter import empty_output_warning

    out = tmp_path / "out"
    seeded = _seed_previous_artifacts(out)

    result = _convert_via_converter(tmp_path, monkeypatch, allow_empty=False)

    assert result.is_empty
    for path, content in seeded.items():
        assert path.read_bytes() == content
    assert result.metadata["book_md_path"] == ""
    assert result.warnings == [empty_output_warning(ScanPipelineEngine.name, allow_empty=False)]
