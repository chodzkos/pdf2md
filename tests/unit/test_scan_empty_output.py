"""Scan Pipeline a pusty wynik (E02): istniejące artefakty nie są nadpisywane pustką.

OCR jest atrapą zapisującą `md_pages`; bez LLM, GPU i modeli. EPUB wyłączony w profilu,
więc testy nie wymagają `ebooklib`.
"""

from __future__ import annotations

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
    monkeypatch.setattr(engine, "_resolve_llm_provider", lambda provider: provider)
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
