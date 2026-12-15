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
- Wersje porównuje ``packaging.version.Version`` (PEP 440): wydanie próbne (``2.2rc1``) jest
  starsze od minimum, a brak pakietu albo nieczytelne metadane wyłączają silnik/OCR.

Komunikaty ``print`` z PyMuPDF/RapidOCR adapter zostawia: w trybie ``--json`` CLI kieruje stdout
całego procesu na stderr (``cli/json_output.py``), a lokalne ``redirect_stdout`` podmieniałoby
``sys.stdout`` globalnie, także innym wątkom (GUI, ``compare``).
"""

from __future__ import annotations

import importlib
import importlib.metadata
from pathlib import Path
from typing import Any

from loguru import logger
from packaging.version import InvalidVersion, Version

from pdf2md.engines.base import ConversionEngine, ConversionResult

#: Najniższa wersja PyMuPDF z ``Document.to_markdown()`` i ścieżką OCR przez RapidOCR.
MIN_PYMUPDF = (2, 2)
#: Pakiety OCR i ich najniższe wersje — te same co w dodatku ``ocr-lite`` (pyproject.toml).
OCR_LITE_MIN = {"rapidocr": (3, 9), "onnxruntime": (1, 20)}
#: Opcje ``to_markdown()`` włączające OCR albo wybierające jego wykonawcę — ustawia je adapter.
_OCR_SWITCHES = ("use_ocr", "force_ocr", "ocr_function")

_INSTALL_HINT = "uv sync --extra pymupdf (skany: --extra ocr-lite)"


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
        if ocr:
            ocr_modes: Any = importlib.import_module("pymupdf4llm.ocr")
            rapidocr_api: Any = importlib.import_module("pymupdf4llm.ocr.rapidocr_api")
            options["use_ocr"] = ocr_modes.OCRMode.SELECT_KEEP_OLD
            options["ocr_function"] = rapidocr_api.exec_ocr
        else:
            options["use_ocr"] = False

        path = Path(pdf_path)
        pymupdf: Any = importlib.import_module("pymupdf")
        ocr_state = "RapidOCR" if ocr else "wyłączony"
        logger.info(f"Konwertuję {path} przez PyMuPDF4LLM (PyMuPDF {version}, OCR: {ocr_state})")
        doc = pymupdf.open(str(path))
        try:
            markdown = doc.to_markdown(**options)
            pages = int(doc.page_count)
        except Exception:
            logger.exception(f"PyMuPDF4LLM nie zdołał przekonwertować pliku: {path}")
            raise
        finally:
            doc.close()

        return ConversionResult(markdown=markdown, engine_used=self.name, pages=pages)
