"""Eksporter Markdown do pliku."""

from __future__ import annotations

from pathlib import Path

from pdf2md.core.staging import atomic_write_text


class MarkdownExporter:
    """Zapisuje wynik konwersji jako plik Markdown."""

    def export(self, markdown: str, output_path: str | Path) -> Path:
        # Atomowa podmiana: błąd w trakcie zapisu nie niszczy poprzedniego wyniku.
        return atomic_write_text(Path(output_path), markdown)
