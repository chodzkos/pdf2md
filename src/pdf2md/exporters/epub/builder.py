"""Portable EPUB builder.

This module is intentionally isolated: it depends only on stdlib, ebooklib and
Markdown parsing. It accepts structured chapter HTML and writes an EPUB file.
"""

from __future__ import annotations

import mimetypes
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from html import escape
from pathlib import Path
from typing import cast
from uuid import uuid4

from ebooklib import epub
from markdown_it import MarkdownIt

from pdf2md.core.entities import decode_entities

_DEFAULT_CSS = (
    "body { font-family: serif; line-height: 1.5; margin: 1em; }\nimg { max-width: 100%; }"
)
_IMAGE_REF_RE = re.compile(r'(<img\s+[^>]*src=["\'])([^"\']+)(["\'][^>]*>)', re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")
# Znaki niedozwolone w XML, także z encji (`&#12;`): z nimi EPUB w ogóle nie powstanie.
_XML_FORBIDDEN_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
# Kod wierszowy w tytule: taki sam ciąg grawisów po obu stronach.
_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")


@dataclass(frozen=True)
class EpubMetadata:
    """Metadata required by the portable EPUB builder."""

    title: str = "Książka"
    authors: tuple[str, ...] = ()
    language: str = "pl"
    date: str | None = None
    identifier: str | None = None


@dataclass(frozen=True)
class EpubChapter:
    """Single EPUB chapter with an HTML/XHTML body fragment."""

    title: str
    html_body: str


@dataclass(frozen=True)
class EpubInput:
    """Structured input for native EPUB generation."""

    metadata: EpubMetadata = field(default_factory=EpubMetadata)
    chapters: tuple[EpubChapter, ...] = ()
    images: Mapping[str, bytes] = field(default_factory=dict)
    css: str | None = None
    cover: bytes | None = None


def build_epub(data: EpubInput, output_path: str | Path) -> None:
    """Build an EPUB from structured chapter HTML.

    Raises:
        OSError: ebooklib failed to write, or the result is empty / not a valid EPUB ZIP.
    """

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    metadata = data.metadata
    book = epub.EpubBook()
    book.set_identifier(metadata.identifier or f"urn:uuid:{uuid4()}")
    book.set_title(metadata.title)
    book.set_language(metadata.language)
    for author in metadata.authors:
        book.add_author(author)
    if metadata.date:
        book.add_metadata("DC", "date", metadata.date)

    css_item = epub.EpubItem(
        uid="style",
        file_name="style/book.css",
        media_type="text/css",
        content=(data.css or _DEFAULT_CSS).encode("utf-8"),
    )
    book.add_item(css_item)

    for name, payload in data.images.items():
        book.add_item(
            epub.EpubItem(
                uid=_safe_uid(name),
                file_name=name,
                media_type=_media_type(name),
                content=payload,
            )
        )

    if data.cover is not None:
        book.set_cover("cover.jpg", data.cover)

    epub_chapters: list[epub.EpubHtml] = []
    chapters = data.chapters or (EpubChapter(metadata.title, ""),)
    for index, chapter in enumerate(chapters, 1):
        item = epub.EpubHtml(
            title=chapter.title,
            file_name=f"chap_{index:03d}.xhtml",
            lang=metadata.language,
        )
        item.content = f"<h1>{escape(chapter.title)}</h1>\n{chapter.html_body}"
        item.add_item(css_item)
        book.add_item(item)
        epub_chapters.append(item)

    book.toc = tuple(epub_chapters)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", *epub_chapters]
    # Zapis bezpośrednio pod ``path`` — wołający, który podmienia istniejący plik, pisze
    # do pliku tymczasowego (``atomic_write_file`` / katalog ``StagedOutput``).
    _write_checked(path, book)


def _write_checked(path: Path, book: epub.EpubBook) -> None:
    """Zapis ebooklib z wymuszonym zgłaszaniem błędów i sprawdzeniem kontenera.

    ``ebooklib.write_epub`` bez ``raise_exceptions`` połyka ``OSError`` i zwraca ``False``;
    tu każdy taki przypadek, pusty plik albo uszkodzony ZIP kończy się ``OSError``.
    """
    if epub.write_epub(str(path), book, {"raise_exceptions": True}) is False:
        raise OSError(f"ebooklib nie zapisał EPUB: {path}")
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            valid = (
                bool(names)
                and names[0] == "mimetype"
                and archive.read("mimetype") == b"application/epub+zip"
                and archive.testzip() is None
            )
    except (zipfile.BadZipFile, KeyError) as exc:
        raise OSError(f"Uszkodzony kontener EPUB: {path}: {exc}") from exc
    if not valid:
        raise OSError(f"Uszkodzony kontener EPUB: {path}")


def from_markdown(
    md_text: str,
    metadata: EpubMetadata | Mapping[str, object] | None = None,
    images: Mapping[str, bytes] | None = None,
    css: str | None = None,
    cover: bytes | None = None,
) -> EpubInput:
    """Parse Markdown into chapter HTML and return portable EPUB input."""

    normalized_metadata = _metadata_from_mapping(metadata)
    html_chapters = [
        EpubChapter(
            title=title, html_body=_rewrite_image_refs(_markdown_to_html(body), images or {})
        )
        for title, body in _split_markdown_chapters(md_text, normalized_metadata.title)
    ]
    return EpubInput(
        metadata=normalized_metadata,
        chapters=tuple(html_chapters),
        images=dict(images or {}),
        css=css,
        cover=cover,
    )


def _split_markdown_chapters(md_text: str, fallback_title: str) -> list[tuple[str, str]]:
    chapters: list[tuple[str, list[str]]] = []
    current_title = fallback_title
    current_lines: list[str] = []
    # `#` w bloku kodu to treść (np. komentarz powłoki): podział rozciąłby blok, a jego reszta
    # stałaby się zwykłym tekstem z działającymi znacznikami HTML.
    lines = re.split(r"\r\n|\r|\n", md_text)  # te same wiersze, które liczy MarkdownIt
    code_lines: set[int] = set()
    for token in MarkdownIt("commonmark", {"html": True}).disable("inline").parse(md_text):
        if token.type not in ("fence", "code_block") or not token.map:
            continue
        # Domknięte ogrodzenie zajmuje dwa wiersze więcej niż jego treść (o domknięciu decyduje
        # MarkdownIt). Niedomknięte sięga końca dokumentu, więc połknęłoby dalsze rozdziały.
        content = token.content
        rows = content.count("\n") + bool(content and not content.endswith("\n"))
        if token.type == "code_block" or token.map[1] - token.map[0] == rows + 2:
            code_lines.update(range(*token.map))
    for number, line in enumerate(lines):
        match = None if number in code_lines else _HEADING_RE.match(line)
        if match:
            if current_lines or chapters:
                chapters.append((current_title, current_lines))
            current_title = _strip_inline_markup(match.group(2))
            current_lines = []
        else:
            current_lines.append(line)
    chapters.append((current_title, current_lines))
    return [(title, _trim_blank_lines(lines)) for title, lines in chapters if title or lines]


def _trim_blank_lines(lines: list[str]) -> str:
    """Złącz wiersze bez pustych na brzegach; wcięcia niepustych zostają (kod wcięty)."""
    start, end = 0, len(lines)
    while start < end and not lines[start].strip(" \t"):
        start += 1
    while end > start and not lines[end - 1].strip(" \t"):
        end -= 1
    return "\n".join(lines[start:end])


def _markdown_to_html(md_text: str) -> str:
    if not md_text.strip():
        return ""
    return cast(str, MarkdownIt("commonmark", {"html": True}).render(md_text))


def _rewrite_image_refs(html: str, images: Mapping[str, bytes]) -> str:
    if not images:
        return html

    def replace(match: re.Match[str]) -> str:
        src = match.group(2)
        image_name = Path(src).name
        if src.startswith("images/") or image_name not in images:
            return match.group(0)
        return f"{match.group(1)}images/{image_name}{match.group(3)}"

    return _IMAGE_REF_RE.sub(replace, html)


def _metadata_from_mapping(metadata: EpubMetadata | Mapping[str, object] | None) -> EpubMetadata:
    if isinstance(metadata, EpubMetadata):
        return metadata
    if metadata is None:
        return EpubMetadata(date=date.today().isoformat())
    authors_value = metadata.get("authors", metadata.get("author", ()))
    if isinstance(authors_value, str):
        authors = tuple(a.strip() for a in authors_value.split(",") if a.strip())
    elif isinstance(authors_value, (list, tuple, set)):
        authors = tuple(str(a).strip() for a in authors_value if str(a).strip())
    else:
        authors = (str(authors_value).strip(),) if str(authors_value).strip() else ()
    return EpubMetadata(
        title=str(metadata.get("title") or "Książka"),
        authors=authors,
        language=str(metadata.get("language") or metadata.get("lang") or "pl"),
        date=str(metadata["date"]) if metadata.get("date") else None,
        identifier=str(metadata["identifier"]) if metadata.get("identifier") else None,
    )


def _strip_inline_markup(text: str) -> str:
    # Encje dopiero po usunięciu składni: `&#96;` to znak grawisu z tytułu, a nie znacznik kodu.
    # W kodzie encja jest treścią (`&lt;` opisuje właśnie ten zapis), więc zostaje.
    parts = _CODE_SPAN_RE.split(text)  # tekst, grawisy, kod, tekst, …
    for index in range(0, len(parts), 3):
        parts[index] = decode_entities(re.sub(r"[*_`]+", "", parts[index]))
    for index in range(2, len(parts), 3):
        code = parts[index]
        padded = code[0] == code[-1] == " " and code.strip()
        parts[index] = code[1:-1] if padded else code
    del parts[1::3]
    title = _XML_FORBIDDEN_RE.sub(" ", "".join(parts)).strip()
    return title or _XML_FORBIDDEN_RE.sub(" ", text).strip()  # np. sam `&nbsp;`


def _safe_uid(name: str) -> str:
    return _SLUG_RE.sub("_", name).strip("_") or "item"


def _media_type(name: str) -> str:
    guessed, _ = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"
