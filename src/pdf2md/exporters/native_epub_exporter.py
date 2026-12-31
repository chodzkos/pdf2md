"""Natywny eksporter EPUB (ebooklib), bez zewnętrznych zależności systemowych."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from html import escape, unescape
from pathlib import Path
from urllib.parse import unquote

from pdf2md.core.staging import atomic_write_file
from pdf2md.exporters.epub import EpubInput, EpubMetadata, build_epub, from_markdown

#: ``src`` znacznika ``<img>`` w wyrenderowanym XHTML rozdziału (markdown-it).
_IMG_SRC_RE = re.compile(
    r"(?P<head><img\b[^>]*?\ssrc=)(?P<q>[\"'])(?P<src>.*?)(?P=q)", re.IGNORECASE | re.DOTALL
)


def _pack_local_images(data: EpubInput, base: Path) -> EpubInput:
    """Pakuje obrazy wskazane przez ``<img src>`` wyrenderowanych rozdziałów.

    Liczy się wyłącznie HTML po renderowaniu Markdownu — przykład w bloku kodu nie jest
    ``<img>``, więc nie pakuje żadnego pliku; obrazy w stylu odnośnikowym (``![a][ref]``)
    działają, bo markdown-it rozwiązuje je do ``<img>``. ``src`` jest dekodowany dokładnie
    raz (encje HTML, potem ``%XX``) — bez prób innego wariantu ścieżki; producent odnośnika
    koduje dosłowne ``%`` jako ``%25`` (``markdown_url_path``). Wynik musi być ścieżką
    względną bez ``..`` wewnątrz ``base`` także po rozwiązaniu
    dowiązań; inne zostają nietknięte. Spakowany plik dostaje nazwę z treści
    (``images/<sha256>.<ext>``), a ``src`` jest przepisywany na nią.
    """
    from pdf2md.scan.export import _safe_relative_ref

    root = base.resolve()
    images: dict[str, bytes] = dict(data.images)

    def pack(match: re.Match[str]) -> str:
        ref = unquote(unescape(match.group("src")))
        relative = _safe_relative_ref(ref)
        if relative is None:
            return match.group(0)
        candidate = (root / relative).resolve()
        if not (candidate.is_relative_to(root) and candidate.is_file()):
            return match.group(0)
        payload = candidate.read_bytes()
        name = f"images/{hashlib.sha256(payload).hexdigest()[:32]}{relative.suffix.lower()}"
        images[name] = payload
        return f"{match.group('head')}{match.group('q')}{escape(name)}{match.group('q')}"

    chapters = tuple(
        replace(chapter, html_body=_IMG_SRC_RE.sub(pack, chapter.html_body))
        for chapter in data.chapters
    )
    return replace(data, chapters=chapters, images=images)


class NativeEpubExporter:
    """Buduje EPUB przez natywny, przenośny builder ebooklib."""

    def export(
        self,
        markdown: str,
        output_path: str | Path,
        *,
        source_dir: Path | None = None,
        title: str | None = None,
    ) -> Path:
        """Buduje EPUB; ilustracje z ``source_dir`` (domyślnie katalog wyniku) są pakowane.

        Niepusty ``title`` zastępuje domyślny tytuł metadanych.

        Patrz ``_pack_local_images``. Kontener powstaje w pliku tymczasowym obok celu
        i podmienia go dopiero, gdy zapis się powiódł i daje poprawny EPUB — przy błędzie
        poprzedni plik zostaje bajt w bajt.

        Raises:
            OSError: Zapis albo walidacja kontenera nie powiodły się.
        """
        path = Path(output_path)
        base = source_dir if source_dir is not None else path.parent
        metadata = EpubMetadata(title=title) if title else EpubMetadata()
        data = _pack_local_images(from_markdown(markdown, metadata), base)
        atomic_write_file(path, lambda tmp: build_epub(data, tmp))
        return path
