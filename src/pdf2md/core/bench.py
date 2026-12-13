"""Pomiar jakości silników na korpusie „dokument + wzorzec .txt” (E04, `pdf2md bench`).

Korpus to katalog (przeszukiwany rekurencyjnie), w którym każdy obsługiwany dokument
(PDF/JPG/PNG/TIFF) ma obok wzorzec o tej samej nazwie i rozszerzeniu ``.txt`` (UTF-8).
Dokument bez wzorca albo z pustym/nieczytelnym wzorcem jest pomijany z podaniem przyczyny.

Warstwa niezależna od CLI: wynik silnika trafia wyłącznie do katalogu tymczasowego — w
katalogu korpusu nic nie jest zapisywane. Błąd jednego dokumentu nie przerywa pomiaru.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from pdf2md.core.converter import (
    EMPTY_OUTPUT_CODE,
    Converter,
    empty_output_message,
    error_code_for,
)
from pdf2md.core.input_types import is_image_input, is_supported_input
from pdf2md.core.quality import (
    POLISH_CHARS,
    CharScore,
    normalize_text,
    score_text,
    total_score,
)
from pdf2md.core.redaction import redact_exception, redact_text
from pdf2md.engines.base import ConversionEngine
from pdf2md.engines.marker_engine import MarkerEngine
from pdf2md.engines.vlm_base import VLMEngine

#: Przyczyny pominięcia dokumentu przy budowie korpusu.
MISSING_REFERENCE = "missing_reference"
EMPTY_REFERENCE = "empty_reference"
UNREADABLE_REFERENCE = "unreadable_reference"
#: Przyczyna pominięcia dokumentu dla silnika: obraz, a silnik bez OCR.
OCR_REQUIRED = "ocr_required"


@dataclass(frozen=True)
class CorpusItem:
    """Dokument korpusu z treścią wzorca."""

    document: Path
    relative: str
    reference: str

    @property
    def input_type(self) -> str:
        return "image" if is_image_input(self.document) else "pdf"


@dataclass(frozen=True)
class CorpusSkip:
    """Dokument pominięty przy budowie korpusu."""

    relative: str
    reason: str


@dataclass
class Corpus:
    root: Path
    items: list[CorpusItem] = field(default_factory=list)
    skipped: list[CorpusSkip] = field(default_factory=list)


def discover_corpus(root: Path) -> Corpus:
    """Zbiera pary dokument + wzorzec z ``root`` (rekurencyjnie, w stałej kolejności)."""
    corpus = Corpus(root=root)
    documents = sorted(
        (
            path
            for path in root.rglob("*")
            if path.is_file()
            and not any(part.startswith(".") for part in path.relative_to(root).parts)
            and path.suffix.lower() != ".txt"
            and is_supported_input(path)
        ),
        key=lambda path: path.relative_to(root).as_posix(),
    )
    for document in documents:
        relative = document.relative_to(root).as_posix()
        reference_path = document.with_suffix(".txt")
        if not reference_path.is_file():
            corpus.skipped.append(CorpusSkip(relative, MISSING_REFERENCE))
            continue
        try:
            reference = reference_path.read_text(encoding="utf-8-sig")
        except (UnicodeDecodeError, OSError):
            corpus.skipped.append(CorpusSkip(relative, UNREADABLE_REFERENCE))
            continue
        if not normalize_text(reference):
            corpus.skipped.append(CorpusSkip(relative, EMPTY_REFERENCE))
            continue
        corpus.items.append(CorpusItem(document, relative, reference))
    return corpus


@dataclass
class ItemResult:
    """Wynik jednego dokumentu dla jednego silnika."""

    item: CorpusItem
    status: str  # "ok" | "error" | "skipped"
    duration_s: float = 0.0
    pages: int | None = None
    score: CharScore | None = None
    reason: str | None = None
    error_code: str | None = None
    error: str | None = None


@dataclass
class EngineBench:
    """Wynik silnika na całym korpusie."""

    engine: str
    available: bool = True
    results: list[ItemResult] = field(default_factory=list)

    def _with(self, status: str) -> list[ItemResult]:
        return [result for result in self.results if result.status == status]

    @property
    def measured(self) -> list[ItemResult]:
        return self._with("ok")

    @property
    def errors(self) -> list[ItemResult]:
        return self._with("error")

    @property
    def skipped(self) -> list[ItemResult]:
        return self._with("skipped")

    @property
    def status(self) -> str:
        if not self.available:
            return "unavailable"
        return "failed" if self.errors else "ok"

    @property
    def score(self) -> CharScore:
        """Suma liczników udanych pomiarów (miary ważone długością wzorca)."""
        return total_score(result.score for result in self.measured if result.score)

    @property
    def pages(self) -> int:
        return sum(result.pages or 0 for result in self.measured)

    @property
    def duration_s(self) -> float:
        return sum(result.duration_s for result in self.results)

    @property
    def seconds_per_page(self) -> float | None:
        pages = self.pages
        if not pages:
            return None
        return sum(result.duration_s for result in self.measured) / pages


#: Wywołanie zwrotne po każdym dokumencie (pasek postępu CLI).
ProgressCallback = Callable[[ItemResult], None]


def bench_engine(
    engine: ConversionEngine,
    corpus: Corpus,
    *,
    lang: str = "pol+eng",
    converter: Converter | None = None,
    on_result: ProgressCallback | None = None,
) -> EngineBench:
    """Mierzy ``engine`` na każdym dokumencie korpusu (wołający sprawdził dostępność)."""
    converter = converter or Converter()
    bench = EngineBench(engine=engine.name)
    with tempfile.TemporaryDirectory(prefix="pdf2md-bench-") as workdir:
        for index, item in enumerate(corpus.items):
            result = _bench_item(engine, item, Path(workdir) / f"{index:05d}.md", lang, converter)
            bench.results.append(result)
            if on_result is not None:
                on_result(result)
    return bench


def _bench_item(
    engine: ConversionEngine,
    item: CorpusItem,
    out_path: Path,
    lang: str,
    converter: Converter,
) -> ItemResult:
    if item.input_type == "image" and not engine.supports_ocr:
        return ItemResult(item, "skipped", reason=OCR_REQUIRED)
    engine_kwargs: dict[str, object] = {"lang": lang} if engine.supports_ocr else {}
    if isinstance(engine, MarkerEngine):
        # Pomiar zawsze na całym dokumencie: trwały limit stron z configu (marker_max_pages)
        # jest nadpisany tylko w tym wywołaniu (0 = bez limitu), config zostaje bez zmian.
        engine_kwargs["marker_max_pages"] = 0
    # Scan Pipeline domyślnie zapisuje book.md w bieżącym katalogu.
    if isinstance(engine, VLMEngine) or getattr(engine, "accepts_scan_profile", False):
        engine_kwargs["output_dir"] = str(out_path.with_suffix(""))
    start = time.monotonic()
    try:
        converted = converter.convert(
            str(item.document),
            engine,
            output_path=str(out_path),
            llm_mode="none",
            engine_kwargs=engine_kwargs,
            record_history=False,
        )
        duration = time.monotonic() - start
        # Część adapterów zwraca liczbę plików Markdown zamiast stron PDF.
        if item.input_type == "pdf":
            from pypdf import PdfReader

            with item.document.open("rb") as stream:
                pages = len(PdfReader(stream).pages)
        else:
            pages = converted.pages
    except Exception as exc:  # jeden dokument nie może przerwać pomiaru
        message = redact_text(str(redact_exception(exc)))
        logger.warning(f"Silnik {engine.name} padł na {item.relative}: {message}")
        return ItemResult(
            item,
            "error",
            duration_s=time.monotonic() - start,
            error_code=error_code_for(exc),
            error=message,
        )
    if converted.is_empty:
        return ItemResult(
            item,
            "error",
            duration_s=duration,
            pages=pages,
            error_code=EMPTY_OUTPUT_CODE,
            error=empty_output_message(engine.name),
        )
    return ItemResult(
        item,
        "ok",
        duration_s=duration,
        pages=pages,
        score=score_text(converted.markdown, item.reference),
    )


def reference_score(item: CorpusItem) -> tuple[int, int]:
    """(długość wzorca po normalizacji, liczba polskich znaków wzorca)."""
    text = normalize_text(item.reference)
    return len(text), sum(1 for char in text if char in POLISH_CHARS)
