"""Eksportery wynikowego Markdown i EPUB."""

from __future__ import annotations

import importlib
import logging
from pathlib import Path
from typing import Protocol

from chodzkos_detection import check_pandoc

from pdf2md.detection.dependencies import check_calibre
from pdf2md.exporters.calibre_epub_exporter import CalibreEpubExporter
from pdf2md.exporters.markdown_exporter import MarkdownExporter
from pdf2md.exporters.pandoc_epub_exporter import PandocEpubExporter

logger = logging.getLogger(__name__)


class EpubExporter(Protocol):
    def export(
        self,
        markdown: str,
        output_path: str | Path,
        *,
        source_dir: Path | None = None,
        title: str | None = None,
    ) -> Path: ...


#: Wspierane backendy EPUB; kolejność jest też kolejnością zastępstwa w GUI.
EPUB_BACKENDS = ("pandoc", "native", "calibre")


def native_epub_available() -> bool:
    """True, gdy backend ``native`` da się załadować (ebooklib i markdown-it-py).

    Sonda importuje dokładnie ten moduł, którego używa ``build_epub_exporter("native")``,
    więc odpowiada rzeczywistym wymaganiom buildera — także przy uszkodzonej instalacji
    ebooklib. Zależności są opcjonalne (dodatki ``scan`` i ``engines-core``; sam ``gui``
    ich nie instaluje). Udany import zostaje w ``sys.modules``, więc kolejne wywołania
    są tanie; sonda nie uruchamia procesów ani połączeń sieciowych.
    """
    try:
        importlib.import_module("pdf2md.exporters.native_epub_exporter")
    except Exception:
        # Uszkodzony pakiet może zgłosić np. AttributeError już podczas importu.
        logger.debug("Natywny eksporter EPUB niedostępny", exc_info=True)
        return False
    return True


def available_epub_backends() -> tuple[str, ...]:
    """Backendy EPUB dostępne w tym środowisku, w kolejności ``EPUB_BACKENDS``.

    Jedyne źródło dostępności i kolejności dla GUI: lista w „Edytuj profil” i wybór
    backendu przy eksporcie po konwersji.
    """
    probes = {
        "pandoc": check_pandoc,
        "native": native_epub_available,
        "calibre": check_calibre,
    }
    return tuple(backend for backend in EPUB_BACKENDS if probes[backend]())


def build_epub_exporter(backend: str = "pandoc") -> EpubExporter:
    """Zwraca eksporter EPUB dla wybranego backendu, z fallbackiem na Pandoc.

    Gdy ``backend == "calibre"``, ale `ebook-convert` jest niedostępny, wraca do
    Pandoca (z ostrzeżeniem). Nieznana wartość również skutkuje Pandokiem.
    """
    if backend == "native":
        from pdf2md.exporters.native_epub_exporter import NativeEpubExporter

        return NativeEpubExporter()
    if backend == "calibre":
        if check_calibre():
            return CalibreEpubExporter()
        logger.warning("Calibre (ebook-convert) niedostępne — eksportuję EPUB przez Pandoc")
    return PandocEpubExporter()


__all__ = [
    "EPUB_BACKENDS",
    "CalibreEpubExporter",
    "EpubExporter",
    "MarkdownExporter",
    "PandocEpubExporter",
    "available_epub_backends",
    "build_epub_exporter",
    "native_epub_available",
]
