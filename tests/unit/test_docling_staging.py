"""Docling a zapis wyniku (E02): `save_as_markdown` nie może dotknąć docelowego pliku.

Prawdziwy adapter `DoclingEngine` z atrapą dokumentu (bez pakietu docling, modeli i GPU).
Atrapa zachowuje się jak Docling: zapisuje Markdown i obrazy TAM, gdzie jej kazano — więc
gdy adapter poda ścieżkę docelową, poprzedni wynik ginie jeszcze przed walidacją.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pdf2md.core.converter import Converter
from pdf2md.engines.docling_engine import DoclingEngine
from pdf2md.exporters.markdown_exporter import MarkdownExporter
from pdf2md.llm.base import LLMProvider, LLMResult
from tests.unit.test_docling_engine import _FakeDocumentConverter, _install_fake_docling

PREVIOUS_MD = b"# Poprzedni dobry wynik\n\n![](doc_artifacts/stary.png)\n"
FOREIGN_ARTIFACT = b"CUDZY-OBRAZ"


def _document(markdown: str, *, fail_after_write: bool = False) -> SimpleNamespace:
    """Atrapa dokumentu Docling: pisze Markdown + obraz pod wskazaną ścieżkę."""

    def save_as_markdown(
        filename: str | Path,
        *,
        artifacts_dir: Path | None = None,
        image_mode: object | None = None,
    ) -> None:
        assert artifacts_dir is not None
        artifact_dir = Path(filename).parent / artifacts_dir
        artifact_dir.mkdir(parents=True, exist_ok=True)
        image = artifact_dir / "image_0.png"
        image.write_bytes(b"NOWY-OBRAZ")
        body = f"{markdown}\n![]({image.resolve().as_posix()})\n" if markdown else ""
        Path(filename).write_text(body, encoding="utf-8")
        if fail_after_write:
            raise RuntimeError("Docling padł w trakcie zapisu")

    return SimpleNamespace(
        pages=[object()],
        export_to_markdown=lambda: pytest.fail("export_to_markdown nie powinno być wołane"),
        save_as_markdown=save_as_markdown,
    )


def _setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, document: SimpleNamespace
) -> tuple[Path, Path, dict[str, bytes]]:
    """Zwraca (pdf, plik wyniku, migawkę katalogu wyniku z poprzednim przebiegiem)."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    _FakeDocumentConverter.document = document
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
    out_dir = tmp_path / "out"
    artifacts = out_dir / "doc_artifacts"
    artifacts.mkdir(parents=True)
    (out_dir / "doc.md").write_bytes(PREVIOUS_MD)
    (artifacts / "stary.png").write_bytes(FOREIGN_ARTIFACT)
    return pdf, out_dir / "doc.md", _snapshot(out_dir)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _llm(output: str | Exception) -> LLMProvider:
    llm = MagicMock(spec=LLMProvider)
    llm.name = "mock_llm"
    if isinstance(output, Exception):
        llm.postprocess.side_effect = output
    else:
        llm.postprocess.return_value = LLMResult(text=output, provider_used="mock_llm")
    return llm


def _assert_untouched(out: Path, before: dict[str, bytes]) -> None:
    assert out.read_bytes() == PREVIOUS_MD  # bajt w bajt
    assert _snapshot(out.parent) == before  # żadnych nowych obrazów ani plików tymczasowych
    assert sorted(p.name for p in out.parent.iterdir()) == ["doc.md", "doc_artifacts"]


def test_empty_docling_result_keeps_previous_output_byte_for_byte(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pdf, out, before = _setup(monkeypatch, tmp_path, _document(""))

    result = Converter().convert(
        str(pdf), DoclingEngine(), output_path=str(out), record_history=False
    )

    assert result.is_empty
    assert any(w.startswith("empty_output:") for w in result.warnings)
    _assert_untouched(out, before)


def test_empty_docling_result_on_cli_path_keeps_previous_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CLI podaje ścieżkę tylko silnikowi (`engine_options`), a plik zapisuje samo."""
    pdf, out, before = _setup(monkeypatch, tmp_path, _document(""))

    result = Converter().convert(
        str(pdf),
        DoclingEngine(),
        engine_options={"output_path": str(out)},
        record_history=False,
    )

    assert result.is_empty
    _assert_untouched(out, before)


def test_llm_emptying_docling_result_keeps_previous_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Wynik odrzucony dopiero PO LLM też nie może zostawić śladu na dysku."""
    pdf, out, before = _setup(monkeypatch, tmp_path, _document("# Nowy"))

    result = Converter().convert(
        str(pdf),
        DoclingEngine(),
        llm=_llm("  \n"),
        llm_mode="correct",
        output_path=str(out),
        record_history=False,
    )

    assert result.is_empty
    _assert_untouched(out, before)


def test_llm_failure_after_docling_keeps_previous_output_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pdf, out, before = _setup(monkeypatch, tmp_path, _document("# Nowy"))

    with pytest.raises(RuntimeError, match="LLM padł"):
        Converter().convert(
            str(pdf),
            DoclingEngine(),
            llm=_llm(RuntimeError("LLM padł")),
            llm_mode="correct",
            output_path=str(out),
            record_history=False,
        )

    _assert_untouched(out, before)


def test_docling_failure_during_save_keeps_previous_output_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pdf, out, before = _setup(monkeypatch, tmp_path, _document("# Nowy", fail_after_write=True))

    with pytest.raises(RuntimeError, match="Docling padł"):
        Converter().convert(str(pdf), DoclingEngine(), output_path=str(out), record_history=False)

    _assert_untouched(out, before)


def test_accepted_docling_result_is_committed_with_stable_image_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pdf, out, _before = _setup(monkeypatch, tmp_path, _document("# Nowy"))

    result = Converter().convert(
        str(pdf),
        DoclingEngine(),
        llm=_llm("# Poprawiony\n![](doc_artifacts/image_0.png)\n"),
        llm_mode="correct",
        output_path=str(out),
        record_history=False,
    )

    assert result.markdown == "# Poprawiony\n![](doc_artifacts/image_0.png)\n"
    assert out.read_text(encoding="utf-8") == result.markdown
    assert _snapshot(out.parent) == {
        "doc.md": result.markdown.replace("\n", os.linesep).encode("utf-8"),
        "doc_artifacts/image_0.png": b"NOWY-OBRAZ",
        "doc_artifacts/stary.png": FOREIGN_ARTIFACT,  # cudzy artefakt nietknięty
    }
    assert sorted(p.name for p in out.parent.iterdir()) == ["doc.md", "doc_artifacts"]


def test_docling_markdown_references_final_artifact_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ścieżki obrazów w Markdown nie zdradzają katalogu tymczasowego."""
    pdf, out, _before = _setup(monkeypatch, tmp_path, _document("# Nowy"))

    result = Converter().convert(
        str(pdf), DoclingEngine(), engine_options={"output_path": str(out)}, record_history=False
    )

    assert result.markdown == "# Nowy\n![](doc_artifacts/image_0.png)\n"
    assert (out.parent / "doc_artifacts" / "image_0.png").read_bytes() == b"NOWY-OBRAZ"
    assert out.read_bytes() == PREVIOUS_MD  # na ścieżce CLI plik zapisuje CLI, nie silnik
    assert sorted(p.name for p in out.parent.iterdir()) == ["doc.md", "doc_artifacts"]


def test_direct_engine_call_writes_non_empty_result_and_skips_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Bezpośrednie `DoclingEngine.convert(output_path=…)`: niepusty wynik = Markdown + obrazy,
    pusty = poprzedni plik bajt w bajt i brak śladów."""
    _pdf_path, out, before = _setup(monkeypatch, tmp_path, _document(""))

    empty = DoclingEngine().convert("doc.pdf", output_path=str(out))

    assert empty.is_empty
    assert empty.staged_output is None
    _assert_untouched(out, before)

    _FakeDocumentConverter.document = _document("# Nowy")
    result = DoclingEngine().convert("doc.pdf", output_path=str(out))

    assert result.staged_output is None
    assert result.markdown == "# Nowy\n![](doc_artifacts/image_0.png)\n"
    assert _snapshot(out.parent) == {
        "doc.md": result.markdown.replace("\n", os.linesep).encode("utf-8"),
        "doc_artifacts/image_0.png": b"NOWY-OBRAZ",
        "doc_artifacts/stary.png": FOREIGN_ARTIFACT,
    }
    assert sorted(p.name for p in out.parent.iterdir()) == ["doc.md", "doc_artifacts"]


@pytest.mark.parametrize("via_engine_options_only", [False, True])
def test_converter_forces_deferred_commit_over_engine_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, via_engine_options_only: bool
) -> None:
    """`engine_options={"defer_commit": False}` nie wyłącza odroczenia: o zapisie decyduje
    Converter, także gdy ścieżkę wyniku zna tylko silnik (ścieżka CLI)."""
    pdf, out, before = _setup(monkeypatch, tmp_path, _document("# Nowy"))
    options: dict[str, object] = {"defer_commit": False}
    if via_engine_options_only:
        options["output_path"] = str(out)

    result = Converter().convert(
        str(pdf),
        DoclingEngine(),
        llm=_llm(" \n"),  # LLM opróżnia wynik → odrzucony dopiero po silniku
        llm_mode="correct",
        output_path=None if via_engine_options_only else str(out),
        engine_options=options,
        record_history=False,
    )

    assert result.is_empty
    _assert_untouched(out, before)


def test_markdown_text_resembling_relative_prefix_is_not_rewritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Względna ścieżka wyniku (`out/doc.md`) nie może wycinać `out/` ani `./` z treści."""
    text = "# Nowy\n\nZobacz ./out/raport i katalog out/ oraz ./plik."
    _setup(monkeypatch, tmp_path, _document(text))
    monkeypatch.chdir(tmp_path)

    result = DoclingEngine().convert("doc.pdf", output_path="out/doc.md", defer_commit=True)

    try:
        assert result.markdown == f"{text}\n![](doc_artifacts/image_0.png)\n"
    finally:
        assert result.staged_output is not None
        result.staged_output.discard()


def test_commit_never_deletes_existing_files_in_artifacts_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Zatwierdzenie obrazów dokłada pliki; nie czyści katalogu ani podkatalogów użytkownika."""
    pdf, out, _before = _setup(monkeypatch, tmp_path, _document("# Nowy"))
    artifacts = out.parent / "doc_artifacts"
    (artifacts / "notatki.txt").write_text("moje notatki", encoding="utf-8")
    (artifacts / "podkatalog").mkdir()
    (artifacts / "podkatalog" / "skan.png").write_bytes(b"SKAN-UZYTKOWNIKA")
    (out.parent / "inny.md").write_bytes(b"# inny dokument\n")

    Converter().convert(str(pdf), DoclingEngine(), output_path=str(out), record_history=False)

    assert _snapshot(out.parent) == {
        "doc.md": "# Nowy\n![](doc_artifacts/image_0.png)\n".replace("\n", os.linesep).encode(),
        "doc_artifacts/image_0.png": b"NOWY-OBRAZ",
        "doc_artifacts/notatki.txt": b"moje notatki",
        "doc_artifacts/podkatalog/skan.png": b"SKAN-UZYTKOWNIKA",
        "doc_artifacts/stary.png": FOREIGN_ARTIFACT,
        "inny.md": b"# inny dokument\n",
    }


def test_commit_does_not_rewrite_identical_artifact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Obraz o tej samej nazwie i treści (ponowna konwersja) zostaje tym samym plikiem."""
    pdf, out, _before = _setup(monkeypatch, tmp_path, _document("# Nowy"))
    existing = out.parent / "doc_artifacts" / "image_0.png"
    existing.write_bytes(b"NOWY-OBRAZ")
    inode_before = existing.stat().st_ino

    Converter().convert(str(pdf), DoclingEngine(), output_path=str(out), record_history=False)

    assert existing.read_bytes() == b"NOWY-OBRAZ"
    assert existing.stat().st_ino == inode_before  # nie podmieniony
    assert sorted(p.name for p in out.parent.iterdir()) == ["doc.md", "doc_artifacts"]


def test_rejected_result_does_not_touch_same_named_artifact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Odrzucony (pusty) wynik nie nadpisuje obrazu o nazwie, której użyłby Docling."""
    pdf, out, _before = _setup(monkeypatch, tmp_path, _document(""))
    existing = out.parent / "doc_artifacts" / "image_0.png"
    existing.write_bytes(b"OBRAZ-POPRZEDNIEGO-WYNIKU")

    Converter().convert(str(pdf), DoclingEngine(), output_path=str(out), record_history=False)

    assert existing.read_bytes() == b"OBRAZ-POPRZEDNIEGO-WYNIKU"
    assert out.read_bytes() == PREVIOUS_MD


def test_converter_write_is_atomic_and_leaves_no_temp_file_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pdf, out, before = _setup(monkeypatch, tmp_path, _document("# Nowy"))
    real_replace = os.replace

    def failing_replace(src: object, dst: object) -> None:
        if Path(str(dst)) == out:
            raise OSError("dysk pełny")
        real_replace(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "replace", failing_replace)

    with pytest.raises(OSError, match="dysk pełny"):
        Converter().convert(str(pdf), DoclingEngine(), output_path=str(out), record_history=False)

    assert out.read_bytes() == PREVIOUS_MD
    assert sorted(p.name for p in out.parent.iterdir()) == ["doc.md", "doc_artifacts"]
    assert before["doc_artifacts/stary.png"] == FOREIGN_ARTIFACT


def test_markdown_exporter_replaces_file_atomically(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Zapis CLI (`MarkdownExporter`): błąd w trakcie nie zostawia połowy pliku ani śmieci."""
    out = tmp_path / "wynik.md"
    out.write_bytes(PREVIOUS_MD)

    def failing_replace(src: object, dst: object) -> None:
        raise OSError("dysk pełny")

    monkeypatch.setattr(os, "replace", failing_replace)

    with pytest.raises(OSError, match="dysk pełny"):
        MarkdownExporter().export("# Nowy\n", out)

    assert out.read_bytes() == PREVIOUS_MD
    assert [p.name for p in tmp_path.iterdir()] == ["wynik.md"]
