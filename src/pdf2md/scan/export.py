"""Eksport złożonej książki: Markdown, EPUB (ebooklib → fallback Pandoc) i raport jakości.

Ciężki ``ebooklib`` importowany jest leniwie wewnątrz funkcji EPUB — import modułu działa
bez niego (wtedy EPUB idzie przez Pandoc).
"""

from __future__ import annotations

import hashlib
import re
import shutil
from collections.abc import Iterable, Mapping
from html import escape
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from loguru import logger

from pdf2md.scan.assembly import Chapter, build_toc

if TYPE_CHECKING:
    from pdf2md.core.staging import StagedOutput

#: Obraz Markdown ``![alt](cel)`` albo ``![alt](<cel>)``, opcjonalnie z tytułem w cudzysłowie.
_MD_IMAGE_RE = re.compile(
    r'!\[(?P<alt>[^\]\n]*)\]\((?:<(?P<angle>[^>\n]+)>|(?P<src>[^)\s]+))(?:\s+"[^"\n]*")?\)'
)
#: Ilustracje kopiowane obok book.md i pakowane do EPUB — tylko obrazy rastrowe.
_LOCAL_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})


def _image_target(match: re.Match[str]) -> str:
    return match.group("angle") or match.group("src") or ""


def _safe_relative_ref(ref: str) -> PurePosixPath | None:
    """Względny cel obrazu bez schematu, ``..``, ``\\`` i ścieżki bezwzględnej; inaczej None."""
    if not ref or ":" in ref or "\\" in ref or ref.startswith(("/", "#", "?")):
        return None
    relative = PurePosixPath(ref)
    if relative.is_absolute() or any(part == ".." for part in relative.parts):
        return None
    if relative.suffix.lower() not in _LOCAL_IMAGE_SUFFIXES:
        return None
    return relative


def collect_local_images(markdown: str, base_dir: str | Path) -> dict[str, Path]:
    """Ilustracje, do których odnosi się Markdown, leżące w ``base_dir`` (katalog roboczy).

    Klucz to cel odnośnika dokładnie jak w Markdownie (np. ``images/x.png``), wartość — plik.
    Pomijane: adresy zdalne i ``data:``, ścieżki bezwzględne, ``..``, cele poza ``base_dir``
    po rozwiązaniu dowiązań, pliki nieistniejące i nie-obrazy.
    """
    root = Path(base_dir).resolve()
    found: dict[str, Path] = {}
    for match in _MD_IMAGE_RE.finditer(markdown):
        ref = _image_target(match)
        relative = _safe_relative_ref(ref)
        if relative is None or ref in found:
            continue
        candidate = (root / relative).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            found[ref] = candidate
        else:
            logger.debug(f"ScanPipeline: pomijam obraz spoza katalogu roboczego: {ref!r}")
    return found


def document_images_dir(document_path: str | Path) -> str:
    """Katalog ilustracji dokumentu ``convert``: ``<nazwa bez rozszerzenia>_images``.

    Jak ``image_output_dir`` (``--extract-images``), ale znaki kłopotliwe w nazwie katalogu
    i odnośniku (``:``, ``\\``, ``<``, ``>``, ``#``, ``?``) zastępuje ``_``. Spacje i ``%``
    zostają — w odnośniku koduje je ``markdown_url_path`` (zob. ``relocate_images``).
    """
    return re.sub(r"[:\\<>#?\n\r]", "_", f"{Path(document_path).stem}_images")


def relocate_images(
    markdown: str, images: Mapping[str, Path], directory: str
) -> tuple[str, dict[str, Path]]:
    """Przenosi odnośniki ilustracji do ``directory`` pod niezmienne nazwy z treści.

    Każdy cel z ``images`` staje się plikiem ``<directory>/<sha256>.<ext>``, a w treści —
    jego URL z ``markdown_url_path`` w nawiasach ostrych (spacje zostają, dosłowne ``%``
    to ``%25``); alt i tytuł zostają. Ta sama nazwa oznacza zawsze te same bajty: dwa
    dokumenty w jednym katalogu (także ``x.md`` i ``x.epub``) nie nadpisują sobie ilustracji
    innymi treściami. Zwraca nowy Markdown i mapę ścieżka względna pliku → plik źródłowy.
    """
    from pdf2md.core.image_extraction import markdown_url_path

    new_refs: dict[str, str] = {}
    relocated: dict[str, Path] = {}
    for ref, source in images.items():
        digest = hashlib.sha256(source.read_bytes()).hexdigest()[:32]
        new_path = f"{directory}/{digest}{PurePosixPath(ref).suffix.lower()}"
        new_refs[ref] = markdown_url_path(new_path)
        relocated[new_path] = source
    return _rewrite_image_refs(markdown, new_refs), relocated


def rebase_images(
    markdown: str, refs: Iterable[str], base_dir: str | Path, document_dir: str | Path
) -> str:
    """Markdown zestawu książki (``base_dir``) dla dokumentu leżącego w ``document_dir``.

    Tylko cele z ``refs`` (ilustracje tego przebiegu, względne wobec ``base_dir``) dostają
    nowy cel z ``markdown_link_target`` — ścieżkę względną z katalogu dokumentu, a na innym
    dysku bezwzględną; alt i tytuł zostają, pozostałe odnośniki są nietknięte. Ten sam
    katalog (GUI: dokument obok ``book.md``) zwraca Markdown bez zmian.
    """
    from pdf2md.core.image_extraction import markdown_link_target

    base = Path(base_dir)
    if base.resolve() == Path(document_dir).resolve():
        return markdown
    return _rewrite_image_refs(
        markdown, {ref: markdown_link_target(base / ref, document_dir) for ref in refs}
    )


def _rewrite_image_refs(markdown: str, new_refs: Mapping[str, str]) -> str:
    """Podmienia cele obrazów z ``new_refs`` na ``<nowy cel>``; reszta treści bez zmian."""

    def rewrite(match: re.Match[str]) -> str:
        new_ref = new_refs.get(_image_target(match))
        if new_ref is None:
            return match.group(0)
        group = "angle" if match.group("angle") else "src"
        start, end = match.span(group)
        if group == "angle":
            start, end = start - 1, end + 1
        offset = match.start()
        text = match.group(0)
        return f"{text[: start - offset]}<{new_ref}>{text[end - offset :]}"

    return _MD_IMAGE_RE.sub(rewrite, markdown)


def stage_images(images: Mapping[str, Path], staged: StagedOutput) -> list[str]:
    """Kopiuje ilustracje do zestawu ``staged`` pod tym samym względnym celem.

    Do katalogu wyniku trafiają dopiero razem z resztą zestawu (``StagedOutput.publish`` /
    ``commit_output``): plik albo dowiązanie zamiast katalogu ``images`` lub katalog pod
    nazwą ilustracji przerywa publikację i wycofuje cały zestaw, więc poprzedni wynik zostaje
    bajt w bajt. Zwraca względne cele skopiowanych plików.
    """
    staged_refs: list[str] = []
    for ref, source in images.items():
        relative = _safe_relative_ref(ref)
        if relative is None:
            continue
        target = staged.path_for(relative.as_posix())
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        staged_refs.append(relative.as_posix())
    if staged_refs:
        logger.info(f"Przygotowano ilustracje książki: {len(staged_refs)} plik(ów)")
    return staged_refs


def _chapters_to_markdown(chapters: list[Chapter], *, with_toc: bool = True) -> str:
    """Skleja rozdziały w jeden Markdown (opcjonalnie z TOC na początku)."""
    parts: list[str] = []
    if with_toc and chapters:
        parts.append(build_toc(chapters))
    for ch in chapters:
        heading = "#" * max(1, ch.level)
        parts.append(f"{heading} {ch.title}".rstrip())
        if ch.body.strip():
            parts.append(ch.body.strip())
    text = "\n\n".join(parts).strip()
    # Pusta książka (`--allow-empty`) to naprawdę pusty plik, a nie sam znak nowej linii.
    return text + "\n" if text else ""


def render_markdown(chapters: list[Chapter]) -> str:
    """Zwraca Markdown książki bez zapisu — do sprawdzenia, czy wynik nie jest pusty."""
    return _chapters_to_markdown(chapters)


def export_markdown(chapters: list[Chapter], output_path: str | Path) -> str:
    """Zapisuje książkę jako pojedynczy plik Markdown (book.md). Zwraca ścieżkę."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_chapters_to_markdown(chapters), encoding="utf-8")
    logger.info(f"Zapisano Markdown książki: {path} ({len(chapters)} rozdz.)")
    return str(path)


def _body_to_html(body: str, images: Mapping[str, bytes] | None = None) -> str:
    """Prosty Markdown→HTML: akapity rozdzielone pustą linią → <p>…</p> (z escapowaniem).

    Odnośnik ``![alt](cel)`` staje się ``<img>`` tylko wtedy, gdy ``cel`` jest w ``images``
    (plik pakowany do EPUB pod tą samą ścieżką); każdy inny zostaje zwykłym tekstem.
    """
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    return "\n".join(f"<p>{_inline_to_html(p, images or {})}</p>" for p in paragraphs)


def _inline_to_html(text: str, images: Mapping[str, bytes]) -> str:
    parts: list[str] = []
    position = 0
    for match in _MD_IMAGE_RE.finditer(text):
        target = _image_target(match)
        if target not in images:
            continue
        parts.append(escape(text[position : match.start()]))
        parts.append(f'<img src="{escape(target)}" alt="{escape(match.group("alt"))}"/>')
        position = match.end()
    parts.append(escape(text[position:]))
    return "".join(parts)


def export_epub(
    chapters: list[Chapter],
    metadata: dict[str, str],
    output_path: str | Path,
    images: Mapping[str, bytes] | None = None,
) -> str:
    """Buduje EPUB przez natywny, przenośny builder ebooklib.

    ``images``: cel odnośnika z Markdownu (np. ``images/x.png``) → bajty pliku; pakowane pod
    tą samą ścieżką względną, więc ``<img src>`` w XHTML rozdziału wskazuje spakowany plik.
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return _export_epub_native(chapters, metadata, path, images or {})


def _export_epub_native(
    chapters: list[Chapter],
    metadata: dict[str, str],
    path: Path,
    images: Mapping[str, bytes] | None = None,
) -> str:
    from pdf2md.exporters.epub import EpubChapter, EpubInput, EpubMetadata, build_epub

    packaged = {
        ref: payload
        for ref, payload in (images or {}).items()
        if _safe_relative_ref(ref) is not None
    }
    author = metadata.get("author", "")
    data = EpubInput(
        metadata=EpubMetadata(
            title=metadata.get("title") or "Książka",
            authors=(author,) if author else (),
            language=metadata.get("language", "pl"),
            identifier=metadata.get("identifier"),
        ),
        chapters=tuple(
            EpubChapter(title=ch.title, html_body=_body_to_html(ch.body, packaged))
            for ch in chapters
        ),
        images=packaged,
    )
    build_epub(data, path)
    logger.info(f"Zapisano EPUB (ebooklib/native): {path}")
    return str(path)


def _export_epub_pandoc(
    chapters: list[Chapter],
    metadata: dict[str, str],
    path: Path,
) -> str:
    from pdf2md.exporters.pandoc_epub_exporter import PandocEpubExporter

    title = metadata.get("title", "Książka")
    author = metadata.get("author", "")
    lang = metadata.get("language", "pl")
    yaml = f"---\ntitle: {title}\nauthor: {author}\nlang: {lang}\n---\n\n"
    markdown = yaml + _chapters_to_markdown(chapters)
    result = PandocEpubExporter().export(markdown, path)
    logger.info(f"Zapisano EPUB (pandoc): {result}")
    return str(result)


def export_quality_report(
    validation_results: list[dict[str, object]],
    output_path: str | Path,
) -> str:
    """Zapisuje raport jakości (report.html): tabela stron z metrykami i oznaczeniem rerun.

    Każdy wpis to dict z kluczami: ``page`` oraz metryki z page_quality_score
    (char_count, replacement_char_count, unreadable_markers, suspicious_patterns)
    i opcjonalnie ``rerun`` (bool).
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    rerun_count = sum(1 for r in validation_results if r.get("rerun"))
    rows: list[str] = []
    for r in validation_results:
        flagged = bool(r.get("rerun"))
        cls = ' class="rerun"' if flagged else ""
        rows.append(
            f"<tr{cls}><td>{escape(str(r.get('page', '')))}</td>"
            f"<td>{escape(str(r.get('char_count', '')))}</td>"
            f"<td>{escape(str(r.get('replacement_char_count', '')))}</td>"
            f"<td>{escape(str(r.get('unreadable_markers', '')))}</td>"
            f"<td>{escape(str(r.get('suspicious_patterns', '')))}</td>"
            f"<td>{'⚠️ tak' if flagged else 'nie'}</td></tr>"
        )

    html = f"""<!DOCTYPE html>
<html lang="pl">
<head>
<meta charset="utf-8">
<title>Raport jakości OCR</title>
<style>
body {{ font-family: sans-serif; margin: 2em; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border: 1px solid #ccc; padding: 6px 10px; text-align: right; }}
th {{ background: #f0f0f0; }}
tr.rerun {{ background: #ffecec; }}
.summary {{ margin-bottom: 1em; }}
</style>
</head>
<body>
<h1>Raport jakości OCR</h1>
<p class="summary">Stron: {len(validation_results)} · do ponownego przebiegu: {rerun_count}</p>
<table>
<thead><tr><th>Strona</th><th>Znaki</th><th>Znaki �</th><th>[nieczytelne]</th>
<th>Podejrzane wzorce</th><th>Rerun</th></tr></thead>
<tbody>
{chr(10).join(rows)}
</tbody>
</table>
</body>
</html>
"""
    path.write_text(html, encoding="utf-8")
    logger.info(f"Zapisano raport jakości: {path}")
    return str(path)
