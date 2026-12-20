"""Eksport złożonej książki: Markdown, EPUB (ebooklib → fallback Pandoc) i raport jakości.

Ciężki ``ebooklib`` importowany jest leniwie wewnątrz funkcji EPUB — import modułu działa
bez niego (wtedy EPUB idzie przez Pandoc).
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping
from html import escape
from pathlib import Path, PurePosixPath

from loguru import logger

from pdf2md.scan.assembly import Chapter, build_toc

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


def publish_images(images: Mapping[str, Path], output_dir: str | Path) -> list[str]:
    """Kopiuje ilustracje pod tym samym względnym celem obok book.md (``output_dir``).

    Zapis atomowy (plik tymczasowy + ``os.replace``): dowiązanie pod docelową nazwą jest
    zastępowane, a nie śledzone, więc kopia nigdy nie trafia poza ``output_dir``. Inne pliki
    katalogu wyniku zostają nietknięte. Zwraca zapisane ścieżki.
    """
    root = Path(output_dir).resolve()
    written: list[str] = []
    for ref, source in images.items():
        relative = _safe_relative_ref(ref)
        if relative is None:
            continue
        target = root / relative
        if not target.parent.resolve().is_relative_to(root):
            logger.warning(f"ScanPipeline: pomijam ilustrację poza katalogiem wyniku: {ref!r}")
            continue
        if target.is_dir() and not target.is_symlink():
            logger.warning(
                f"ScanPipeline: pomijam ilustrację — w miejscu pliku jest katalog: {ref}"
            )
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".pdf2md_img_", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(source.read_bytes())
            os.replace(tmp_name, target)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        written.append(str(target))
    if written:
        logger.info(f"Zapisano ilustracje książki: {len(written)} plik(ów) w {root}")
    return written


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
