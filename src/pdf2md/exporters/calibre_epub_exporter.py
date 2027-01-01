"""Eksporter EPUB oparty o Calibre (`ebook-convert`)."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from pdf2md.detection.dependencies import calibre_path
from pdf2md.utils.subprocess_flags import NO_WINDOW_FLAGS


class CalibreEpubExporter:
    """Konwertuje Markdown do EPUB przez zewnętrzny `ebook-convert` z Calibre."""

    def export(
        self,
        markdown: str,
        output_path: str | Path,
        *,
        source_dir: Path | None = None,
        title: str | None = None,
    ) -> Path:
        """Buduje EPUB; niepusty ``title`` idzie do ``ebook-convert --title``."""
        ebook_convert = calibre_path()
        if ebook_convert is None:
            raise RuntimeError(
                "Calibre (ebook-convert) nie jest dostępny (PATH / rejestr / znane katalogi)"
            )

        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Calibre rozwiązuje względne referencje ![](obraz.png) względem pliku wejściowego —
        # temp .md musi leżeć obok obrazów (source_dir), nie w gołym /tmp. Rozszerzenie .md
        # jednocześnie włącza wtyczkę Markdown (rozpoznanie formatu po suffixie).
        resource_dir = source_dir if source_dir is not None else path.parent
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".md", dir=resource_dir, delete=False
        ) as tmp:
            tmp.write(markdown)
            tmp_path = Path(tmp.name)
        command = [ebook_convert, str(tmp_path), str(path)]
        if title:
            command += ["--title", title]
        try:
            subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
                creationflags=NO_WINDOW_FLAGS,
            )
        finally:
            tmp_path.unlink(missing_ok=True)
        return path
