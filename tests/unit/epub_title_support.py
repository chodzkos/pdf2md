"""Pomocnicze funkcje testów tytułu EPUB (#176)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

SPECIAL = 'Dzieje: "tom" & <reszta>'
_DC = "{http://purl.org/dc/elements/1.1/}"
_X = "{http://www.w3.org/1999/xhtml}"


def pdf_bytes(title: str | None = None) -> bytes:
    """Jednostronicowy PDF; ``title`` trafia do ``/Title`` (``None`` = brak metadanych)."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    if title is not None:
        writer.add_metadata({"/Title": title})
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def assert_epub_title(epub: Path | bytes, expected: str, heading: str) -> None:
    """``dc:title``, ``<title>`` spisu treści i jego nagłówek (``h1`` Pandoc, ``h2`` Native)."""
    with zipfile.ZipFile(io.BytesIO(epub) if isinstance(epub, bytes) else epub) as archive:
        opf = ET.fromstring(archive.read("EPUB/content.opf"))
        nav = ET.fromstring(archive.read("EPUB/nav.xhtml"))
    assert [node.text for node in opf.iter(f"{_DC}title")] == [expected]
    for path in (f"{_X}head/{_X}title", f".//{_X}nav/{_X}{heading}"):
        node = nav.find(path)
        assert node is not None, path
        assert "".join(node.itertext()).strip() == expected, path


def convert_to_epub(
    monkeypatch: pytest.MonkeyPatch, source: Path, output: Path, backend: str
) -> None:
    """``pdf2md convert`` z atrapą silnika i prawdziwym eksportem; wymaga ``cli_test_env``."""
    from click.testing import CliRunner

    from pdf2md.cli.main import cli
    from pdf2md.engines.base import ConversionResult

    engine = SimpleNamespace(name="FakeEngine", supports_ocr=True, is_available=lambda: True)

    class FakeConverter:
        def convert(self, *_args: object, **_kwargs: object) -> ConversionResult:
            markdown = "Wstęp.\n\n# Rozdział 1\n\nTekst.\n"
            return ConversionResult(markdown=markdown, engine_used="FakeEngine", pages=1)

    monkeypatch.setattr("pdf2md.cli.main._select_engine", lambda name: engine)
    monkeypatch.setattr("pdf2md.cli.main.Converter", FakeConverter)
    args = ["convert", str(source), "--engine", "fake", "-o", str(output)]
    result = CliRunner().invoke(cli, [*args, "--epub-backend", backend])
    assert result.exit_code == 0, result.output
