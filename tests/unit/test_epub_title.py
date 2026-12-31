"""#176: tytuł dokumentu wejściowego i jego przekazanie do Pandoca/Calibre."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.epub_title_support import SPECIAL, convert_to_epub, pdf_bytes
from tests.unit.test_cli import cli_test_env  # noqa: F401 — fixture izolująca config CLI


def _title(path: Path) -> str:
    from pdf2md.core.input_types import document_title  # lokalnie: nie blokuje zbierania

    return document_title(path)


@pytest.mark.parametrize(
    ("pdf_title", "expected"),
    [
        (SPECIAL, SPECIAL),
        ("  Pan \n Tadeusz\t", "Pan Tadeusz"),
        (" \t\n ", "Moja książka"),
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
@pytest.mark.parametrize(
    ("backend", "tail"),
    [("pandoc", ["--metadata", "title={}"]), ("calibre", ["--title", "{}"])],
)
def test_convert_passes_input_title_as_separate_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, tail: list[str]
) -> None:
    calls: list[list[str]] = []
    fake = SimpleNamespace(run=lambda command, **_kwargs: calls.append(command))
    monkeypatch.setattr(f"pdf2md.exporters.{backend}_epub_exporter.subprocess", fake)
    monkeypatch.setattr("pdf2md.exporters.pandoc_epub_exporter.check_pandoc", lambda: True)
    monkeypatch.setattr("pdf2md.exporters.check_calibre", lambda: True)
    monkeypatch.setattr("pdf2md.exporters.calibre_epub_exporter.calibre_path", lambda: "ebook")
    source = tmp_path / "wejście.pdf"

    for pdf_title in (SPECIAL, " \t"):
        source.write_bytes(pdf_bytes(pdf_title))
        convert_to_epub(monkeypatch, source, tmp_path / "wynik.epub", backend)

    expected = [[part.format(title) for part in tail] for title in (SPECIAL, "wejście")]
    assert [command[-2:] for command in calls] == expected
