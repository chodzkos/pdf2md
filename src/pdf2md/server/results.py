"""Wykonanie zadania API w kolejce: wynik w wybranym formacie (E15).

``ResultRunner`` opakowuje :class:`pdf2md.service.ConversionRunner` i dokłada opcję zadania
``format``:

- ``md`` — Markdown z silnika (plus pliki towarzyszące, np. obrazy);
- ``zip`` — archiwum z Markdown i plikami towarzyszącymi z katalogu zadania; gdy silnik nie
  zostawił żadnego obrazu do spakowania, a wejściem jest PDF, do archiwum trafiają ilustracje
  wyciągnięte z PDF-a (bez skanów całych stron) i kopia Markdown z odnośnikami do nich;
- ``epub`` — EPUB zbudowany natywnym builderem wyłącznie z tekstu Markdown: żaden plik ani
  adres wskazany w treści dokumentu nie jest otwierany (ilustracje nie są pakowane);
- ``pdf`` — PDF z warstwą tekstu przez OCRmyPDF (E13), bez silnika konwersji.

Pierwsza ścieżka wyniku to plik w zamówionym formacie. Plik przesłany przez klienta API
(``Job.is_upload``) jest usuwany po wykonaniu zadania; plików wejściowych zadań dodanych
do kolejki inaczej moduł nie rusza. Moduł nie importuje FastAPI.
"""

from __future__ import annotations

import contextlib
import re
import zipfile
from dataclasses import replace
from pathlib import Path

from pdf2md.core.image_extraction import (
    append_image_references,
    extract_pdf_images,
    image_output_dir,
)
from pdf2md.core.input_types import is_pdf_input
from pdf2md.core.ocr_pdf import DEFAULT_LANG, ocrmypdf_version, run_ocr_pdf
from pdf2md.core.staging import atomic_write_file
from pdf2md.service.jobs import Job
from pdf2md.service.runner import ConversionRunner
from pdf2md.service.worker import JobContext

__all__ = [
    "FORMATS",
    "IMAGE_EXTRACTION_WARNING",
    "ResultRunner",
    "available_formats",
    "job_format",
]

#: Formaty wyniku; rozszerzenie pliku jest takie samo jak nazwa formatu.
FORMATS: tuple[str, ...] = ("md", "epub", "pdf", "zip")

#: Nazwa „silnika” zadań ``pdf`` dla bramki zasobów: spoza katalogu, więc traktowany jak ciężki.
OCR_PDF_ENGINE = "ocrmypdf"
# Do archiwum ZIP trafiają tylko obrazy rastrowe o prostych nazwach (bez kropki na początku).
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"})
_SAFE_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]*")
#: Stałe ostrzeżenie zadania ``zip``; w całości znane ``service/safe_warnings.py``.
IMAGE_EXTRACTION_WARNING = "image_extraction_failed: Nie udało się dołączyć obrazów z PDF."


def job_format(job: Job) -> str:
    """Format wyniku zadania; zadania dodane poza API (bez opcji) dają Markdown."""
    return str(job.options.get("format", "md"))


def available_formats() -> dict[str, bool]:
    """Które formaty wyniku da się utworzyć w tej instalacji."""
    from pdf2md.exporters import native_epub_available

    return {
        "md": True,
        "epub": native_epub_available(),
        "pdf": ocrmypdf_version() is not None,
        "zip": True,
    }


class ResultRunner:
    """Funkcja ``runner(job, ctx)`` dla ``Worker`` — opis w dokumentacji modułu.

    Args:
        conversion: Wykonanie konwersji do Markdown (lista silników, katalog wyników).
        uploads_root: Katalog plików przesłanych przez API; każde zadanie ma w nim własny
            podkatalog. Po wykonaniu zadania usuwany jest przesłany plik i pusty podkatalog.
    """

    def __init__(self, conversion: ConversionRunner, uploads_root: str | Path) -> None:
        self.conversion = conversion
        self.uploads_root = Path(uploads_root).absolute()

    def job_dir(self, job_id: str) -> Path:
        """Katalog wyników zadania."""
        return self.conversion.job_dir(job_id)

    def engine_key(self, job: Job) -> str | None:
        """Silnik zadania dla ``Worker(engine_of=...)``; OCRmyPDF pyta bramkę jak ciężki."""
        if job_format(job) == "pdf":
            return OCR_PDF_ENGINE
        return self.conversion.engine_key(job)

    def remove_upload(self, path: Path) -> None:
        """Usuwa plik przesyłki ``path`` i jej podkatalog, jeśli został pusty.

        Działa tylko dla pliku w bezpośrednim, prawdziwym podkatalogu ``uploads_root``:
        podkatalog podmieniony na dowiązanie jest pomijany. Inne pliki w podkatalogu
        zostają. Błędy sprzątania są pomijane — nie mogą zmienić stanu zadania.
        """
        directory = path.parent
        with contextlib.suppress(OSError, RuntimeError):
            real = self.uploads_root.resolve() / directory.name
            if directory.parent != self.uploads_root or directory.resolve() != real:
                return
            path.unlink(missing_ok=True)
            directory.rmdir()  # niepusty katalog zostaje (OSError)

    def discard_upload(self, job: Job) -> None:
        """Usuwa plik wejściowy zadania — tylko przyjęty przez API (``Job.is_upload``)."""
        if job.is_upload:
            self.remove_upload(job.input_path)

    def __call__(self, job: Job, ctx: JobContext) -> list[Path]:
        try:
            fmt = job_format(job)
            if fmt not in FORMATS:
                raise ValueError(f"Nieobsługiwany format wyniku. Dozwolone: {', '.join(FORMATS)}.")
            if fmt == "pdf":
                return [self._ocr_pdf(job, ctx)]
            options = {key: value for key, value in job.options.items() if key != "format"}
            outputs = self.conversion(replace(job, options=options), ctx)
            if fmt == "epub":
                return [self._epub(outputs[0], job.input_path), *outputs]
            if fmt == "zip":
                return [self._zip(outputs, job.input_path, ctx), *outputs]
            return outputs
        finally:
            self.discard_upload(job)

    def _ocr_pdf(self, job: Job, ctx: JobContext) -> Path:
        unexpected = sorted(set(job.options) - {"format", "lang"})
        if unexpected:
            raise ValueError(f"Format pdf nie przyjmuje opcji: {', '.join(unexpected)}.")
        ctx.raise_if_cancelled()
        target = self.job_dir(job.id) / f"{job.input_path.stem.strip('. ') or 'document'}.pdf"
        ctx.report_progress(0.05)
        run_ocr_pdf(job.input_path, target, lang=str(job.options.get("lang") or DEFAULT_LANG))
        return target

    @staticmethod
    def _epub(markdown_path: Path, input_path: Path) -> Path:
        # Builder dostaje sam tekst: bez NativeEpubExporter, który pakuje pliki z odnośników.
        from pdf2md.core.input_types import document_title
        from pdf2md.exporters.epub import EpubMetadata, build_epub, from_markdown

        metadata = EpubMetadata(title=document_title(input_path))
        data = from_markdown(markdown_path.read_text(encoding="utf-8"), metadata)
        return atomic_write_file(
            markdown_path.with_suffix(".epub"), lambda staged: build_epub(data, staged)
        )

    @staticmethod
    def _zip(outputs: list[Path], input_path: Path, ctx: JobContext) -> Path:
        """Archiwum: Markdown i obrazy — zwykłe pliki katalogu zadania o bezpiecznych nazwach.

        Bez obrazów silnika do spakowania ilustracje PDF-a powstają w prywatnym katalogu
        tymczasowym i trafiają tylko do archiwum, razem z kopią Markdown z odnośnikami;
        plik Markdown zadania zostaje bez zmian. Nieudana ekstrakcja daje archiwum z samym
        Markdown i ostrzeżenie ``IMAGE_EXTRACTION_WARNING``.
        """
        document = outputs[0]

        def member(path: Path, root: Path) -> str | None:
            if path != document and path.suffix.lower() not in _IMAGE_SUFFIXES:
                return None
            if not path.is_relative_to(root):
                return None
            relative = path.relative_to(root)
            safe = all(_SAFE_PART.fullmatch(part) for part in relative.parts)
            # Dowiązanie (pliku albo katalogu po drodze) rozwiązuje się poza oczekiwaną ścieżkę.
            regular = path.resolve() == root.resolve() / relative and path.is_file()
            return relative.as_posix() if safe and regular else None

        members = [
            (path, name) for path in outputs if (name := member(path, document.parent)) is not None
        ]
        # Jest Markdown (zwykły plik, nie dowiązanie) i nie ma żadnego obrazu silnika.
        fallback = len(members) == 1 and members[0][0] == document and is_pdf_input(input_path)

        def extracted(stage: Path) -> list[tuple[Path, str]]:
            """Markdown z odnośnikami i ilustracje PDF-a zapisane w ``stage``."""
            copy = stage / document.name
            images = extract_pdf_images(
                input_path, image_output_dir(copy), skip_page_scans=True, preserve_appearance=True
            )
            if not images:
                return members
            packed = [(copy, copy.name)]
            for image in images:
                name = member(image.path, stage)
                if name is None:
                    raise OSError("Ekstrakcja zwróciła nieoczekiwany plik obrazu.")
                packed.append((image.path, name))
            text = document.read_text(encoding="utf-8")
            copy.write_bytes(append_image_references(text, images, copy).encode("utf-8"))
            return packed

        def write(staged: Path) -> None:
            entries = members
            if fallback:
                try:
                    # atomic_write_file tworzy prywatny katalog i sprząta też częściowe pliki.
                    entries = extracted(staged.parent)
                except Exception:
                    # Treść wyjątku (ścieżki, brak zależności) nie trafia do ostrzeżeń.
                    ctx.add_warnings([IMAGE_EXTRACTION_WARNING])
            with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as archive:
                for path, name in entries:
                    archive.write(path, name)

        return atomic_write_file(document.with_suffix(".zip"), write)
