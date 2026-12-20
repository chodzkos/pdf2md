"""Testy ekstrakcji obrazów z PDF do Markdown."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

import pytest

from pdf2md.core.image_extraction import (
    append_image_references,
    extract_pdf_images,
    image_output_dir,
)


def file_for_image_url(url: str, document_dir: Path) -> Path:
    """Plik, który czytnik Markdownu otworzy dla ``<img src>`` — URL dzielony jak w przeglądarce.

    Zapytanie (``?``) i fragment (``#``) nie należą do ścieżki, więc ich obecność oznacza, że
    odnośnik nie wskazuje pliku o takiej nazwie; ścieżka jest dekodowana dokładnie raz.
    """
    parts = urlsplit(url)
    assert not parts.query and not parts.fragment, url
    assert not parts.scheme and not parts.netloc, url
    if parts.path.startswith("/"):
        # Ścieżka bezwzględna URL (na Windows z literą dysku: ``/D:/…``) — jak w ``file:``.
        return Path(url2pathname(parts.path))
    return document_dir / unquote(parts.path)


def rendered_image_files(markdown: str, document_dir: Path) -> list[Path]:
    """Pliki wskazane przez ``<img src>`` po wyrenderowaniu Markdownu (markdown-it, CommonMark)."""
    markdown_it: Any = pytest.importorskip("markdown_it")
    tokens = markdown_it.MarkdownIt("commonmark").parse(markdown)
    sources = [
        str(child.attrGet("src"))
        for token in tokens
        for child in token.children or []
        if child.type == "image"
    ]
    return [file_for_image_url(source, document_dir) for source in sources]


_WINDOWS_ILLEGAL = pytest.mark.skipif(
    sys.platform == "win32", reason="znak niedozwolony w nazwie pliku na Windows"
)
#: Nazwy dokumentów, których katalog ``<nazwa>_images`` zawiera znaki o znaczeniu w URL.
TRICKY_STEMS = [
    "Raport #1",
    "Raport%20roczny",
    "Raport roczny",
    "R&D +1 (kopia) [v2]",
    "zażółć gęślą",
    pytest.param("Raport?1", marks=_WINDOWS_ILLEGAL),
    pytest.param("a:b", marks=_WINDOWS_ILLEGAL),
    pytest.param("Raport #1?x=1&y <2>", marks=_WINDOWS_ILLEGAL),
]


def _pdf_with_large_and_small_image(tmp_path: Path) -> Path:
    pymupdf: Any = pytest.importorskip("pymupdf")
    pil_image: Any = pytest.importorskip("PIL.Image")

    large = tmp_path / "large.png"
    small = tmp_path / "small.png"
    pil_image.new("RGB", (140, 120), color=(220, 30, 30)).save(large)
    pil_image.new("RGB", (20, 20), color=(30, 30, 220)).save(small)

    pdf = tmp_path / "images.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=320, height=320)
    page.insert_image(pymupdf.Rect(20, 20, 160, 140), filename=str(large))
    page.insert_image(pymupdf.Rect(180, 20, 200, 40), filename=str(small))
    doc.save(str(pdf))
    doc.close()
    return pdf


def test_extract_pdf_images_creates_png_refs_and_filters_small_images(tmp_path: Path) -> None:
    pdf = _pdf_with_large_and_small_image(tmp_path)
    output_path = tmp_path / "book.md"

    images = extract_pdf_images(pdf, image_output_dir(output_path), min_size=100)
    markdown = append_image_references("# Tytuł\n", images, output_path)

    assert len(images) == 1
    assert images[0].path == tmp_path / "book_images" / "page1_img1.png"
    assert images[0].path.is_file()
    assert images[0].width == 140
    assert images[0].height == 120
    assert "![](<book_images/page1_img1.png>)" in markdown
    assert "page1_img2" not in markdown


@pytest.mark.parametrize("stem", TRICKY_STEMS)
def test_rendered_image_src_opens_extracted_file(tmp_path: Path, stem: str) -> None:
    """``Raport #1.md`` / ``Raport?1.md``: ``<img src>`` po renderowaniu to wyciągnięty PNG."""
    pil_image: Any = pytest.importorskip("PIL.Image")
    pdf = _pdf_with_large_and_small_image(tmp_path)
    out = tmp_path / "wynik"
    output_path = out / f"{stem}.md"

    images = extract_pdf_images(pdf, image_output_dir(output_path), min_size=100)
    output_path.write_text(append_image_references("# Tytuł\n", images, output_path), "utf-8")

    (extracted,) = images
    (linked,) = rendered_image_files(output_path.read_text("utf-8"), out)
    assert linked == extracted.path == out / f"{stem}_images" / "page1_img1.png"
    assert linked.read_bytes() == extracted.path.read_bytes()
    with pil_image.open(linked) as image:
        assert image.format == "PNG" and image.size == (140, 120)
        assert image.convert("RGB").getpixel((0, 0)) == (220, 30, 30)


@pytest.mark.parametrize(
    ("stem", "expected_url"),
    [
        ("Raport roczny", "Raport roczny_images/page1_img1.png"),
        ("Raport%20roczny", "Raport%2520roczny_images/page1_img1.png"),
        ("Raport #1", "Raport %231_images/page1_img1.png"),
        ("Raport?1", "Raport%3F1_images/page1_img1.png"),
        # „a:b” jest ścieżką względem dysku A: na Windows, nawet bez zapisu pliku.
        ("raport:1", "raport%3A1_images/page1_img1.png"),
        ("Raport%231", "Raport%25231_images/page1_img1.png"),
    ],
)
def test_image_reference_url_decodes_once_to_own_file(
    tmp_path: Path, stem: str, expected_url: str
) -> None:
    """Spacja zostaje czytelna, dosłowne ``%`` to ``%25`` — jedno ``unquote`` daje plik.

    Bez dotykania dysku (działa też tam, gdzie ``?``/``:`` w nazwie pliku są niedozwolone):
    ``#``, ``?`` i ``:`` są kodowane, więc URL nie ma fragmentu, zapytania ani schematu.
    """
    from pdf2md.core.image_extraction import ExtractedImage

    output_path = tmp_path / f"{stem}.epub"
    image = ExtractedImage(image_output_dir(output_path) / "page1_img1.png", 1, 1, 10, 10)

    markdown = append_image_references("", [image], output_path)

    assert f"![](<{expected_url}>)" in markdown
    assert file_for_image_url(expected_url, tmp_path) == image.path
    assert rendered_image_files(markdown, tmp_path) == [image.path]


def test_image_reference_on_other_volume_is_absolute_url_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Brak ścieżki względnej (inny dysk Windows): odnośnik to bezwzględna ścieżka URL pliku."""
    from pdf2md.core import image_extraction
    from pdf2md.core.image_extraction import ExtractedImage

    def no_relative_path(path: object, start: object = None) -> str:
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(image_extraction.os.path, "relpath", no_relative_path)
    image = ExtractedImage(tmp_path / "inny dysk" / "Raport #1_images" / "p 1.png", 1, 1, 10, 10)

    markdown = append_image_references("", [image], tmp_path / "dokumenty" / "Raport #1.md")

    assert "![](</" in markdown and "inny%20dysk/Raport%20%231_images/p%201.png>)" in markdown
    assert rendered_image_files(markdown, tmp_path / "dokumenty") == [image.path]


def test_extract_pdf_images_reports_images_extra_when_pymupdf_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_import_module(name: str) -> Any:
        if name == "pymupdf":
            raise ModuleNotFoundError(name)
        raise AssertionError(f"unexpected import: {name}")

    monkeypatch.setattr("pdf2md.core.image_extraction.importlib.import_module", fake_import_module)

    with pytest.raises(RuntimeError, match=r"pip install 'pdf2md\[images\]'"):
        extract_pdf_images(tmp_path / "source.pdf", tmp_path / "images")
