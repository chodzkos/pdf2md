"""Tests for portable native EPUB builder."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

pytest.importorskip("ebooklib")
pytest.importorskip("markdown_it")

from pdf2md.exporters.epub import EpubChapter, EpubInput, EpubMetadata, build_epub, from_markdown


def test_build_epub_writes_metadata_toc_images_css_and_cover(tmp_path: Path) -> None:
    output = tmp_path / "book.epub"
    data = EpubInput(
        metadata=EpubMetadata(
            title="Native Book",
            authors=("Ada", "Bob"),
            language="pl",
            date="2026-07-16",
            identifier="book-id",
        ),
        chapters=(
            EpubChapter("Start", '<p>Hello</p><img src="images/pic.png" />'),
            EpubChapter("End", "<p>Bye</p>"),
        ),
        images={"images/pic.png": b"not-really-png"},
        css="body { color: black; }",
        cover=b"not-really-jpg",
    )

    build_epub(data, output)

    assert zipfile.is_zipfile(output)
    with zipfile.ZipFile(output) as zf:
        names = zf.namelist()
        opf_name = next(name for name in names if name.endswith(".opf"))
        opf = zf.read(opf_name).decode("utf-8")
        assert "Native Book" in opf
        assert "Ada" in opf
        assert "Bob" in opf
        assert "book-id" in opf
        assert any(name.endswith("nav.xhtml") for name in names)
        assert any(name.endswith("chap_001.xhtml") for name in names)
        assert any(name.endswith("chap_002.xhtml") for name in names)
        assert "EPUB/images/pic.png" in names
        assert any(name.endswith("cover.jpg") for name in names)
        assert zf.read("EPUB/style/book.css").decode("utf-8") == "body { color: black; }"


def test_from_markdown_splits_headings_and_rewrites_embedded_image_refs() -> None:
    data = from_markdown(
        "# One\n\nText ![](pic.png)\n\n## Two\n\nMore",
        {"title": "Fallback", "author": "Ada", "language": "en"},
        images={"pic.png": b"png"},
    )

    assert [chapter.title for chapter in data.chapters] == ["One", "Two"]
    assert 'src="images/pic.png"' in data.chapters[0].html_body
    assert data.images["pic.png"] == b"png"
    assert data.metadata.authors == ("Ada",)
    assert data.metadata.language == "en"


# ── NativeEpubExporter: obrazy z wyrenderowanego HTML, zapis atomowy ─────────


def _chapter_srcs(epub_path: Path) -> list[str]:
    import re

    with zipfile.ZipFile(epub_path) as zf:
        return [
            src
            for name in sorted(zf.namelist())
            if name.endswith(".xhtml") and "chap_" in name
            for src in re.findall(r'<img[^>]*\ssrc="([^"]+)"', zf.read(name).decode("utf-8"))
        ]


def test_native_exporter_packs_only_rendered_img_sources(tmp_path: Path) -> None:
    from pdf2md.exporters.native_epub_exporter import NativeEpubExporter

    base = tmp_path / "out"
    (base / "ryc dir").mkdir(parents=True)
    (base / "ryc dir" / "fig.png").write_bytes(b"FIGURE")
    (base / "secret.png").write_bytes(b"SECRET-IN-CODE")
    (tmp_path / "outside.png").write_bytes(b"OUTSIDE")
    (base / "link.png").symlink_to(tmp_path / "outside.png")
    markdown = (
        "# Rozdział\n\n"
        "![Ryc][fig]\n\n"
        "[fig]: <ryc dir/fig.png>\n\n"
        "```markdown\n![przykład](secret.png)\n```\n\n"
        "Kod `![inline](secret.png)` też nie.\n\n"
        "![poza](../outside.png) ![link](link.png)\n"
    )
    output = base / "wynik.epub"

    NativeEpubExporter().export(markdown, output)

    with zipfile.ZipFile(output) as zf:
        payloads = {zf.read(name) for name in zf.namelist() if name.startswith("EPUB/images/")}
    assert payloads == {b"FIGURE"}
    srcs = _chapter_srcs(output)
    assert srcs[0].startswith("images/") and srcs[0].endswith(".png")
    assert "../outside.png" in srcs and "link.png" in srcs  # nietknięte, niespakowane


@pytest.mark.parametrize("failure", ["truncate_and_raise", "silent_false"])
def test_native_exporter_keeps_previous_epub_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from pdf2md.exporters.epub import builder
    from pdf2md.exporters.native_epub_exporter import NativeEpubExporter

    output = tmp_path / "wynik.epub"
    output.write_bytes(b"POPRZEDNI-EPUB")

    def broken_write(name: str, book: object, options: object = None) -> bool:
        Path(name).write_bytes(b"PK")
        if failure == "truncate_and_raise":
            raise OSError(28, "No space left on device (atrapa)")
        return False

    monkeypatch.setattr(builder.epub, "write_epub", broken_write)

    with pytest.raises(OSError):
        NativeEpubExporter().export("# Tytuł\n\nTekst.\n", output)

    assert output.read_bytes() == b"POPRZEDNI-EPUB"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["wynik.epub"]


def test_build_epub_rejects_invalid_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.exporters.epub import builder

    def garbage_write(name: str, book: object, options: object = None) -> bool:
        Path(name).write_bytes(b"not a zip")
        return True

    monkeypatch.setattr(builder.epub, "write_epub", garbage_write)

    with pytest.raises(OSError, match="EPUB"):
        build_epub(EpubInput(chapters=(EpubChapter("A", "<p>a</p>"),)), tmp_path / "x.epub")


@pytest.mark.parametrize(
    "block",
    [
        "```bash\n# krok\nrm <plik>\n<script>alert(1)</script>\n```",
        "~~~\n## krok\nrm <plik>\n<script>alert(1)</script>\n~~~",
        "    # krok\n    rm <plik>\n    <script>alert(1)</script>",
    ],
    ids=["ogrodzenie", "tyldy", "wciecie"],
)
def test_hash_line_in_code_block_does_not_split_chapter(tmp_path: Path, block: str) -> None:
    source = from_markdown(
        f"# Pierwszy\n\nOpis\n\n{block}\n\n# Drugi\n\nKoniec", EpubMetadata(title="Próba")
    )
    out = tmp_path / "kod.epub"
    build_epub(source, out)
    with zipfile.ZipFile(out) as archive:
        chapters = [
            archive.read(name).decode() for name in sorted(archive.namelist()) if "chap" in name
        ]
    assert len(chapters) == 2
    assert "rm &lt;plik&gt;" in chapters[0]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in chapters[0]
    assert "<script" not in "".join(chapters)
    assert "Koniec" in chapters[1]


def test_indented_code_right_after_title_stays_one_code_element(tmp_path: Path) -> None:
    import re
    from html import unescape

    source = from_markdown("# Tytuł\n\n    # krok\n    rm <plik>\n", EpubMetadata(title="Próba"))
    out = tmp_path / "kod.epub"
    build_epub(source, out)
    with zipfile.ZipFile(out) as archive:
        chapters = [
            archive.read(name).decode() for name in sorted(archive.namelist()) if "chap" in name
        ]
    assert len(chapters) == 1
    codes = re.findall(r"<code[^>]*>(.*?)</code>", chapters[0], re.S)
    assert [unescape(code).strip() for code in codes] == ["# krok\nrm <plik>"]


def _built_files(tmp_path: Path, markdown: str, *parts: str) -> list[str]:
    """Pliki jednego zbudowanego EPUB, których nazwa zawiera którąś z `parts`, wg nazwy."""
    out = tmp_path / "wynik.epub"
    build_epub(from_markdown(markdown, EpubMetadata(title="Próba")), out)
    with zipfile.ZipFile(out) as archive:
        return [
            archive.read(name).decode()
            for name in sorted(archive.namelist())
            if any(part in name for part in parts)
        ]


def test_unclosed_fence_does_not_swallow_next_chapter(tmp_path: Path) -> None:
    chapters = _built_files(tmp_path, "# A\n```\n# B", "chap_")
    assert len(chapters) == 2
    assert "<h1>A</h1>" in chapters[0]
    assert "<h1>B</h1>" in chapters[1]


def test_heading_entities_are_decoded_once_in_h1_and_nav(tmp_path: Path) -> None:
    markdown = "# Znak &#96; grawisu i &lt;b&gt;\n\nTekst"
    [chapter, nav] = _built_files(tmp_path, markdown, "chap_", "nav.xhtml")
    # Dokładny tekst: `<b>` to tekst, nie znacznik, i bez podwójnego kodowania (`&amp;lt;`).
    shown = "Znak ` grawisu i &lt;b&gt;"
    assert f"<h1>{shown}</h1>" in chapter
    assert f">{shown}</a>" in nav


@pytest.mark.parametrize(
    ("heading", "title"),
    [
        ("Encja `&lt;` w kodzie", "Encja &lt; w kodzie"),
        ("Znak &#96; i &amp;", "Znak ` i &"),
        ("Zmienna &copyCount; i `a_b`", "Zmienna &copyCount; i a_b"),
        ("**Ważny** *tytuł*", "Ważny tytuł"),
    ],
)
def test_chapter_title_decodes_entities_only_outside_code(heading: str, title: str) -> None:
    source = from_markdown(f"# {heading}\n\ntekst", EpubMetadata(title="Próba"))
    assert [chapter.title for chapter in source.chapters] == [title]


@pytest.mark.parametrize("heading", ["A &#12; B", "A \x0c B", "A `\x01` B", "&nbsp;"])
def test_chapter_title_with_control_character_builds_epub(tmp_path: Path, heading: str) -> None:
    source = from_markdown(f"# {heading}\n\ntekst", EpubMetadata(title="Próba"))
    assert source.chapters[0].title
    build_epub(source, tmp_path / "znak.epub")
    assert zipfile.is_zipfile(tmp_path / "znak.epub")
