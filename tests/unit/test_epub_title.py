"""#176: tytuł dokumentu wejściowego i jego przekazanie do Pandoca/Calibre."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.epub_title_support import SPECIAL, assert_epub_title, convert_to_epub, pdf_bytes
from tests.unit.test_cli import cli_test_env  # noqa: F401 — fixture izolująca config CLI


def _title(path: Path) -> str:
    from pdf2md.core.input_types import document_title  # lokalnie: nie blokuje zbierania

    return document_title(path)


@pytest.mark.parametrize(
    ("pdf_title", "expected"),
    [
        (SPECIAL, SPECIAL),
        ("  Pan \n Tadeusz\t", "Pan Tadeusz"),
        ("  Raport  nr\N{NO-BREAK SPACE}12  ", "  Raport  nr\N{NO-BREAK SPACE}12  "),
        (" \t\n ", "Moja książka"),
        ("\N{NO-BREAK SPACE}\N{NO-BREAK SPACE}", "Moja książka"),
        (None, "Moja książka"),
    ],
)
def test_document_title_reads_pdf_title_or_falls_back_to_input_stem(
    tmp_path: Path, pdf_title: str | None, expected: str
) -> None:
    pdf = tmp_path / "Moja książka.pdf"
    pdf.write_bytes(pdf_bytes(pdf_title))

    assert _title(pdf) == expected


def test_document_title_of_unreadable_input_and_image_is_stem(tmp_path: Path) -> None:
    broken = tmp_path / "zepsuty.pdf"
    broken.write_bytes(b"%PDF-1.7\nto nie jest PDF")
    image = tmp_path / "skan strony.PNG"
    image.write_bytes(pdf_bytes("Tytuł z PDF"))  # obraz nie jest czytany jako PDF

    assert _title(broken) == "zepsuty"
    assert _title(tmp_path / "nie ma.pdf") == "nie ma"
    assert _title(image) == "skan strony"


@pytest.mark.usefixtures("cli_test_env")
@pytest.mark.parametrize(("backend", "flag"), [("pandoc", "--defaults"), ("calibre", "--title")])
def test_convert_passes_input_title_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, flag: str
) -> None:
    titles: list[str] = []
    defaults_files: list[Path] = []

    def run(command: list[str], **_kwargs: object) -> None:
        assert command[-2] == flag
        if backend == "calibre":
            titles.append(command[-1])
            return
        # Pandoc: tytuł odczytany z pliku --defaults w chwili wywołania.
        defaults = Path(command[-1])
        titles.append(json.loads(defaults.read_text(encoding="utf-8"))["metadata"]["title"])
        defaults_files.append(defaults)

    monkeypatch.setattr(
        f"pdf2md.exporters.{backend}_epub_exporter.subprocess", SimpleNamespace(run=run)
    )
    monkeypatch.setattr("pdf2md.exporters.pandoc_epub_exporter.check_pandoc", lambda: True)
    monkeypatch.setattr("pdf2md.exporters.check_calibre", lambda: True)
    monkeypatch.setattr("pdf2md.exporters.calibre_epub_exporter.calibre_path", lambda: "ebook")
    source = tmp_path / "wejście.pdf"

    for pdf_title in (SPECIAL, " \t", "True", "FALSE"):
        source.write_bytes(pdf_bytes(pdf_title))
        convert_to_epub(monkeypatch, source, tmp_path / "wynik.epub", backend)

    assert titles == [SPECIAL, "wejście", "True", "FALSE"]
    assert not [path for path in defaults_files if path.exists()]


@pytest.mark.skipif(os.name == "nt", reason="dowiązania w Windows wymagają uprawnień")
@pytest.mark.usefixtures("cli_test_env")
def test_convert_through_output_symlink_keeps_input_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zapis przez dowiązanie (#172) też dostaje tytuł wejścia, nie nazwę pliku tymczasowego."""
    pytest.importorskip("ebooklib")
    pdf = tmp_path / "wejście.pdf"
    pdf.write_bytes(pdf_bytes(SPECIAL))
    target = tmp_path / "publikacja.epub"
    target.write_bytes(b"STARA")
    link = tmp_path / "wynik.epub"
    link.symlink_to(target.name)

    convert_to_epub(monkeypatch, pdf, link, "native")

    assert link.is_symlink()
    assert_epub_title(target, SPECIAL, "h2")


def test_pandoc_export_removes_temp_files_when_pandoc_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.exporters.pandoc_epub_exporter import PandocEpubExporter

    temp_files: list[Path] = []

    def run(command: list[str], **_kwargs: object) -> None:
        temp_files.extend([Path(command[1]), Path(command[-1])])
        raise RuntimeError("pandoc padł")

    monkeypatch.setattr(
        "pdf2md.exporters.pandoc_epub_exporter.subprocess", SimpleNamespace(run=run)
    )
    monkeypatch.setattr("pdf2md.exporters.pandoc_epub_exporter.check_pandoc", lambda: True)

    with pytest.raises(RuntimeError, match="pandoc padł"):
        PandocEpubExporter().export("# A", tmp_path / "wynik.epub", title="True")

    assert len(temp_files) == 2
    assert not [path for path in temp_files if path.exists()]
