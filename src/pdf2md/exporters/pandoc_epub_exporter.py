"""Eksporter EPUB oparty o Pandoc."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from chodzkos_detection import check_pandoc

from pdf2md.utils.subprocess_flags import NO_WINDOW_FLAGS


class PandocEpubExporter:
    """Konwertuje Markdown do EPUB przez zewnętrzny Pandoc."""

    def export(
        self,
        markdown: str,
        output_path: str | Path,
        *,
        source_dir: Path | None = None,
        title: str | None = None,
    ) -> Path:
        """Buduje EPUB; niepusty ``title`` trafia do metadanych zamiast nazwy pliku tymczasowego."""
        if not check_pandoc():
            raise RuntimeError("Pandoc nie jest dostępny w PATH")

        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Względne referencje ![](obraz.png) Pandoc rozwiązuje względem pliku wejściowego —
        # dlatego temp .md musi leżeć obok obrazów (source_dir), a nie w gołym /tmp.
        resource_dir = source_dir if source_dir is not None else path.parent
        tmp_paths: list[Path] = []
        try:
            # Pliki zamykamy przed uruchomieniem Pandoca (Windows nie otworzy ich drugi raz).
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", suffix=".md", dir=resource_dir, delete=False
            ) as tmp:
                tmp_paths.append(Path(tmp.name))
                tmp.write(markdown)
            # --resource-path jako druga linia obrony, gdyby temp trafił jednak indziej.
            command = ["pandoc", tmp.name, "-o", str(path), f"--resource-path={resource_dir}"]
            if title:
                # Plik --defaults w JSON-ie: Pandoc czyta tytuł jako dosłowny tekst.
                # --metadata zamienia „True”/„FALSE” na wartość logiczną, a --metadata-file
                # interpretuje Markdown.
                with tempfile.NamedTemporaryFile(
                    "w", encoding="utf-8", suffix=".yaml", delete=False
                ) as defaults:
                    tmp_paths.append(Path(defaults.name))
                    json.dump({"metadata": {"title": title}}, defaults, ensure_ascii=False)
                command += ["--defaults", defaults.name]
            subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
                creationflags=NO_WINDOW_FLAGS,
            )
        finally:
            for tmp_path in tmp_paths:
                tmp_path.unlink(missing_ok=True)
        return path
