"""Abstrakcja silnika konwersji PDF → Markdown."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pdf2md.core.staging import StagedOutput


class ConversionCancelled(Exception):  # noqa: N818 — sygnał control-flow (anulowanie), nie błąd
    """Konwersja przerwana kooperatywnie (np. „Anuluj" w GUI) na granicy strony/pliku."""


@dataclass
class ConversionResult:
    """Wynik konwersji pojedynczego pliku PDF."""

    markdown: str
    engine_used: str
    pages: int
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, object] = field(default_factory=dict)
    conversion_time: float = 0.0
    #: Pliki silnika (np. obrazy Docling) czekające w katalogu tymczasowym na zatwierdzenie
    #: razem z ostatecznym dokumentem (``pdf2md.core.staging.commit_output``) — robi to
    #: ``Converter`` albo, przy ``defer_commit=True``, wołający (CLI).
    staged_output: StagedOutput | None = field(default=None, repr=False, compare=False)
    #: Markdown kolejnych stron źródła (puste strony zachowują swoją pozycję), gdy silnik
    #: zna granice stron tego przebiegu; ``None`` — granice nieznane. Scan Pipeline
    #: używa tej listy zamiast ``md_pages``/separatora w Markdown.
    page_markdowns: list[str] | None = field(default=None, repr=False, compare=False)

    @property
    def is_empty(self) -> bool:
        """True, gdy Markdown jest pusty albo składa się z samych białych znaków."""
        return not self.markdown.strip()


class ConversionEngine(ABC):
    """Abstrakcja silnika konwersji — każdy adapter musi ją implementować."""

    name: str
    description: str
    supports_ocr: bool
    supports_llm: bool
    requires_gpu: bool = False
    #: Silnik sam zapisuje pliki pod ``output_path`` i umie odroczyć ich zatwierdzenie
    #: (``defer_commit=True`` → ``ConversionResult.staged_output``).
    supports_deferred_output: bool = False
    #: Silnik sam eksportuje wynik i przyjmuje opcję ``allow_empty`` (pusty wynik).
    accepts_allow_empty: bool = False
    #: Silnik przyjmuje opcję ``should_cancel`` (``Callable[[], bool]``) i przerywa pracę
    #: wyjątkiem ``ConversionCancelled`` na granicy strony. Warstwa usługowa (E14) podaje ją
    #: tylko takim silnikom — inne przekazałyby nieznaną opcję dalej do biblioteki.
    accepts_should_cancel: bool = False

    @abstractmethod
    def is_available(self) -> bool:
        """Zwraca True jeśli silnik jest zainstalowany i gotowy do użycia."""

    @abstractmethod
    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        """Konwertuje plik PDF do Markdown.

        Args:
            pdf_path: Ścieżka do pliku PDF.
            **kwargs: Opcje specyficzne dla silnika.

        Returns:
            Wynik konwersji.
        """

    def is_installed(self) -> bool:
        """Alias dla is_available() — dla czytelności kodu."""
        return self.is_available()
