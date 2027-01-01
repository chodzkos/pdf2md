"""Adapter silnika PyMuPDF4LLM (PyMuPDF 2.2+, ``Document.to_markdown()``).

Od PyMuPDF 2.x kod ``4LLM`` jest częścią koła ``pymupdf``; pakiet ``pymupdf4llm`` 2.x to pusta
nakładka wymagająca ``pymupdf`` w tej samej wersji. Adapter woła więc
``pymupdf.open(...).to_markdown()`` i sprawdza wersję samego ``pymupdf``.

OCR zależy od obecności pakietów, nie od nazwy dodatku: ``supports_ocr`` jest prawdą, gdy
w środowisku są ``rapidocr`` i ``onnxruntime`` w wersjach z dodatku ``ocr-lite`` — także wtedy,
gdy przyszły jako zależności innego silnika (Docling wymaga ``rapidocr``, PyMuPDF 2.2
``onnxruntime``). Zachowanie PyMuPDF 2.2 sprawdzone w źródle
(``pymupdf4llm/helpers/document_layout.py``, ``pymupdf4llm/ocr/``):

- ``to_markdown()`` ma ``use_ocr=True`` domyślnie, więc bez OCR adapter wyłącza go jawnie
  (``use_ocr=False``). Inaczej PyMuPDF sam wybrałby Tesseracta, gdyby znalazł ``tessdata``.
- Samo ``use_ocr=True`` NIE wybiera RapidOCR: przy obecnym Tesseracie PyMuPDF bierze hybrydę
  RapidOCR + Tesseract. Dlatego adapter podaje wprost
  ``ocr_function=pymupdf4llm.ocr.rapidocr_api.exec_ocr`` i tryb ``OCRMode.SELECT_KEEP_OLD``
  (OCR tylko stron, które go potrzebują).
- Jawne ``use_ocr=False`` (dokładnie ``bool``) od wywołującego wyłącza OCR także przy obecnym
  RapidOCR — bez importu wykonawcy. Pominięcie ``use_ocr`` zostawia wybór automatyczny.
- Poza tym o OCR decyduje adapter: inne wartości ``use_ocr`` oraz ``force_ocr``/``ocr_function``
  od wywołującego są pomijane z ostrzeżeniem. ``lang`` (kody Tesseracta) nie wybiera modelu
  RapidOCR — działa z modelami domyślnymi, bez osobnego modelu dla polskiego.
- ``SELECT_KEEP_OLD`` bierze każdy niewidoczny tekst (tryb renderowania 3) za gotowy OCR:
  skan, którego jedynym tekstem jest niewidoczna stopka albo numer strony, zostałby bez OCR
  (``make_ocr_decision`` zwraca ``False``, tak samo w ``SELECT_DROP_OLD``), a tryby ``FORCE_*``
  zniszczyłyby pełne warstwy innych stron. Dlatego przed ``to_markdown()`` adapter sam woła
  wykonawcę OCR — w pamięci, jak biblioteka (po ``remove_rotation()``, ``keep_ocr_text=False``)
  — tylko na wybranych stronach-skanach, których cały tekst leży w stopce albo jest samym
  numerem strony u góry (``detection.pdf_type.is_scan_page_with_only_footer_or_page_number``,
  geometria wspólna z detektorem) i jest w całości niewidoczny (``is_ocr_span`` biblioteki).
  Krótki niewidoczny tekst poza stopką, np. tytuł w środku strony, zostaje: próg 100 znaków
  detektora wybiera silnik, a nie pozwala usuwać warstwy. PyMuPDF dostaje wykonawcę, który
  pomija tylko strony rozpoznane już przez adapter; pozostałe rozpoznaje jak dotąd.
- Wersje porównuje ``packaging.version.Version`` (PEP 440): wydanie próbne (``2.2rc1``) jest
  starsze od minimum, a brak pakietu albo nieczytelne metadane wyłączają silnik/OCR.

Komunikaty ``print`` z PyMuPDF/RapidOCR adapter zostawia: w trybie ``--json`` CLI kieruje stdout
całego procesu na stderr (``cli/json_output.py``), a lokalne ``redirect_stdout`` podmieniałoby
``sys.stdout`` globalnie, także innym wątkom (GUI, ``compare``).
"""

from __future__ import annotations

import importlib
import importlib.metadata
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger
from packaging.version import InvalidVersion, Version

from pdf2md.core.page_numbers import format_page_numbers
from pdf2md.detection.pdf_type import is_scan_page_with_only_footer_or_page_number
from pdf2md.engines.base import ConversionEngine, ConversionResult

#: Najniższa wersja PyMuPDF z ``Document.to_markdown()`` i ścieżką OCR przez RapidOCR.
MIN_PYMUPDF = (2, 2)
#: Pakiety OCR i ich najniższe wersje — te same co w dodatku ``ocr-lite`` (pyproject.toml).
OCR_LITE_MIN = {"rapidocr": (3, 9), "onnxruntime": (1, 20)}
#: Opcje ``to_markdown()`` włączające OCR albo wybierające jego wykonawcę — ustawia je adapter.
_OCR_SWITCHES = ("use_ocr", "force_ocr", "ocr_function")
#: Domyślne ``ocr_dpi`` i ``ocr_language`` z ``to_markdown()`` — dla OCR wołanego przez adapter.
_OCR_DPI = 150
_OCR_LANGUAGE = "eng"

_INSTALL_HINT = "uv sync --extra pymupdf (skany: --extra ocr-lite)"
#: Kod ostrzeżenia (prefiks komunikatu): strony z obrazem bez tekstu przy wyłączonym OCR.
IMAGE_PAGES_WITHOUT_TEXT_CODE = "image_pages_without_text"


def _installed_version(package: str) -> str | None:
    """Wersja zainstalowanego pakietu albo None — bez importowania go."""
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def _at_least(version: str | None, minimum: tuple[int, ...]) -> bool:
    """Czy wersja z metadanych spełnia minimum (PEP 440, ``packaging.version.Version``).

    Zachowawczo: brak pakietu i nieczytelne metadane to ``False``; wydanie próbne poprzedza
    wydanie końcowe (``2.2rc1 < 2.2``).
    """
    if version is None:
        return False
    try:
        return Version(version) >= Version(".".join(map(str, minimum)))
    except InvalidVersion:
        return False


def _selected_pages(pages: Any, count: int) -> range | list[int]:
    """Numery stron, które przetworzy ``to_markdown(pages=...)``; błędny wybór zgłosi PyMuPDF.

    Numer ujemny — sam albo w sekwencji — liczy się od końca dokumentu, jak w PyMuPDF.
    """
    if pages is None:
        return range(count)
    if isinstance(pages, int):
        pages = [pages]
    try:
        chosen = {
            page % count if page < 0 and count > 0 else page
            for page in pages
            if isinstance(page, int)
        }
    except TypeError:
        return []
    return sorted(page for page in chosen if 0 <= page < count)


def _image_pages_without_text(doc: Any, options: dict[str, object]) -> list[int]:
    """Numery (od 1) wybranych stron PDF-u, których treść jest tylko w obrazie.

    To strona z obrazem bez żadnego tekstu albo skan, którego cały tekst to stopka lub sam
    numer strony u góry (``is_scan_page_with_only_footer_or_page_number``). Bez OCR taka
    strona nie daje treści. Strona bez tekstu i bez obrazu jest po prostu pusta, a strona
    z innym tekstem (np. tytułem albo podpisem na ilustracji) ma treść — obie tu nie trafiają.
    Czyta tylko ramki obrazów i tekst — dokumentu nie zmienia.
    """
    if not getattr(doc, "is_pdf", False):
        return []
    found: list[int] = []
    for number in _selected_pages(options.get("pages"), int(doc.page_count)):
        page = doc.load_page(number)
        if not page.get_text("text").strip():
            unread = bool(page.get_image_info())
        else:
            unread = is_scan_page_with_only_footer_or_page_number(page)
        if unread:
            found.append(number + 1)
    return found


def _reocr_hidden_marginal_scans(
    doc: Any, options: dict[str, object], exec_ocr: Callable[..., object]
) -> set[int]:
    """Rozpoznaje obraz stron-skanów z samą niewidoczną stopką albo numerem strony u góry.

    OCR zastępuje ukrytą warstwę, więc dotyczy tylko stron z całym tekstem w stopce albo
    z samym numerem strony u góry. Zmienia tylko dokument w pamięci. Zwraca numery stron po
    OCR. Strony bez tekstu, z tekstem widocznym, z pełną warstwą albo z krótkim tekstem poza
    stopką (np. tytułem) zostają dla PyMuPDF bez zmian.
    """
    if not getattr(doc, "is_pdf", False):
        return set()
    analyze: Any = importlib.import_module("pymupdf4llm.ocr.analyze_page")
    done: set[int] = set()
    for number in _selected_pages(options.get("pages"), int(doc.page_count)):
        page = doc.load_page(number)
        if not is_scan_page_with_only_footer_or_page_number(page):  # przed zdjęciem obrotu
            continue
        spans = [
            span
            # flags=0: bez TEXT_PRESERVE_IMAGES, więc obrazy skanu nie trafiają do pamięci.
            for block in page.get_text("dict", flags=0)["blocks"]
            if block["type"] == 0
            for line in block["lines"]
            for span in line["spans"]
            if span["text"].strip()
        ]
        if not spans or not all(analyze.is_ocr_span(span) for span in spans):
            continue
        page.remove_rotation()
        exec_ocr(
            page,
            dpi=options.get("ocr_dpi", _OCR_DPI),
            language=options.get("ocr_language", _OCR_LANGUAGE),
            keep_ocr_text=False,
        )
        done.add(number)
    return done


def _skipping_pages(exec_ocr: Callable[..., object], done: set[int]) -> Callable[..., object]:
    """Wykonawca OCR dla ``to_markdown()``, który nie rozpoznaje drugi raz stron z ``done``."""

    def ocr_function(page: Any, *args: object, **kwargs: object) -> object:
        return None if page.number in done else exec_ocr(page, *args, **kwargs)

    return ocr_function


class PyMuPDF4LLMEngine(ConversionEngine):
    """Adapter szybkiego ekstraktora tekstu; z RapidOCR (dodatek ``ocr-lite``) także skany."""

    name = "PyMuPDF4LLM"
    description = (
        "Szybki ekstraktor tekstu z natywnych PDF-ów. Skany tylko z dodatkiem ocr-lite (RapidOCR)."
    )
    supports_llm = False

    @property
    def supports_ocr(self) -> bool:
        """PyMuPDF 2.2+ oraz ``rapidocr``/``onnxruntime`` w wymaganych wersjach (metadane).

        Liczone przy każdym odczycie: silnik powstaje raz, przy imporcie rejestru.
        """
        return self.is_available() and all(
            _at_least(_installed_version(package), minimum)
            for package, minimum in OCR_LITE_MIN.items()
        )

    @supports_ocr.setter
    def supports_ocr(self, value: bool) -> None:
        raise AttributeError("PyMuPDF4LLMEngine.supports_ocr wynika z zainstalowanych pakietów.")

    def is_available(self) -> bool:
        """Sprawdza PyMuPDF 2.2+ po metadanych pakietu, bez importowania silnika."""
        return _at_least(_installed_version("pymupdf"), MIN_PYMUPDF)

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        """Konwertuje PDF do Markdown przez ``Document.to_markdown()``.

        Pozostałe opcje (np. ``pages``) trafiają do ``to_markdown()`` bez zmian.
        """
        version = _installed_version("pymupdf")
        if not _at_least(version, MIN_PYMUPDF):
            found = f"jest {version}" if version else "brak pakietu"
            raise RuntimeError(
                f"Silnik PyMuPDF4LLM wymaga PyMuPDF >= 2.2 ({found}). "
                f"Zainstaluj go poleceniem: {_INSTALL_HINT}"
            )

        options = dict(kwargs)
        options.pop("lang", None)
        # Jawne use_ocr=False (dokładnie bool) wyłącza OCR; pominięcie = wybór automatyczny.
        ocr_disabled = options.get("use_ocr") is False
        if ocr_disabled:
            options.pop("use_ocr")
        ignored = [key for key in _OCR_SWITCHES if options.pop(key, None) is not None]
        if ignored:
            logger.warning(f"PyMuPDF4LLM: pomijam {', '.join(ignored)} — OCR ustawia adapter")
        ocr = not ocr_disabled and self.supports_ocr
        exec_ocr: Callable[..., object] | None = None
        if ocr:
            ocr_modes: Any = importlib.import_module("pymupdf4llm.ocr")
            rapidocr_api: Any = importlib.import_module("pymupdf4llm.ocr.rapidocr_api")
            exec_ocr = rapidocr_api.exec_ocr
            options["use_ocr"] = ocr_modes.OCRMode.SELECT_KEEP_OLD
            options["ocr_function"] = exec_ocr
        else:
            options["use_ocr"] = False

        path = Path(pdf_path)
        pymupdf: Any = importlib.import_module("pymupdf")
        ocr_state = "RapidOCR" if ocr else "wyłączony"
        logger.info(f"Konwertuję {path} przez PyMuPDF4LLM (PyMuPDF {version}, OCR: {ocr_state})")
        doc = pymupdf.open(str(path))
        warnings: list[str] = []
        try:
            if exec_ocr is None:
                image_pages = _image_pages_without_text(doc, options)
                if image_pages:
                    message = (
                        f"{IMAGE_PAGES_WITHOUT_TEXT_CODE}: bez OCR nie odczytano tekstu "
                        f"z obrazów (strony: {format_page_numbers(image_pages)}). "
                        "Użyj silnika z OCR albo zainstaluj dodatek ocr-lite."
                    )
                    logger.warning(f"PyMuPDF4LLM: {message}")
                    warnings.append(message)
            else:
                done = _reocr_hidden_marginal_scans(doc, options, exec_ocr)
                if done:
                    logger.info(
                        "PyMuPDF4LLM: OCR skanów z samą niewidoczną stopką albo numerem u góry, "
                        f"stron: {len(done)}"
                    )
                    options["ocr_function"] = _skipping_pages(exec_ocr, done)
            markdown = doc.to_markdown(**options)
            pages = int(doc.page_count)
        except Exception:
            logger.exception(f"PyMuPDF4LLM nie zdołał przekonwertować pliku: {path}")
            raise
        finally:
            doc.close()

        return ConversionResult(
            markdown=markdown, engine_used=self.name, pages=pages, warnings=warnings
        )
