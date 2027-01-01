"""Ostrzeżenia konwersji w postaci bezpiecznej dla klienta usługi (API HTTP, MCP; #183).

``Job.warnings`` to surowy tekst silnika: może zawierać ścieżki serwera albo treść wyjątku.
Klient dostaje ostrzeżenie bez zmian tylko wtedy, gdy **w całości** pasuje do jednego ze
znanych szablonów poniżej — stały tekst, numery stron (pojedyncze, zakresy z półpauzą, końcówka
``… i jeszcze 312 stron``; także dawny zapis każdej strony osobno, dowolnie długi) i nazwa
silnika z katalogu. Sam prefiks kodu (``image_pages_without_text:`` itd.) nie wystarcza.
Każde inne ostrzeżenie zastępuje stały opis :data:`GENERIC_WARNING`; szczegóły zostają w bazie.

Szablony odpowiadają komunikatom z ``engines/pymupdf4llm_engine.py``, ``core/converter.py``
(``empty_output_warning``), ``scan/correction.py``, ``engines/vlm_endpoint_engine.py``
i ``server/results.py`` (``IMAGE_EXTRACTION_WARNING``, stały tekst bez treści wyjątku). Po
zmianie komunikatu w silniku klient zobaczy opis ogólny, dopóki szablon nie zostanie poprawiony.

Moduł korzysta wyłącznie z biblioteki standardowej, katalogu silników i ``core/page_numbers.py``.
"""

from __future__ import annotations

import re

from pdf2md.core.engine_catalog import ENGINE_CATALOG
from pdf2md.core.page_numbers import RANGE_DASH

__all__ = ["GENERIC_WARNING", "safe_warnings"]

#: Zastępuje każde ostrzeżenie spoza znanych szablonów.
GENERIC_WARNING = "Konwersja zgłosiła ostrzeżenie. Szczegóły zna operator usługi."

_NUMBER = r"[0-9]{1,7}"
_RANGE = rf"{_NUMBER}(?:{RANGE_DASH}{_NUMBER})?"
# Zapis z ``core/page_numbers.py``: numery i zakresy, po limicie znaków liczba pominiętych stron.
# Obejmuje też starszy zapis z bazy zadań — same numery po przecinku, dowolnie długi.
_PAGES = rf"{_RANGE}(?:, {_RANGE})*(?: … i jeszcze {_NUMBER} (?:strona|strony|stron))?"
_ENGINE = "|".join(re.escape(str(item["name"])) for item in ENGINE_CATALOG)
_SAFE = tuple(
    re.compile(pattern)
    for pattern in (
        rf"image_pages_without_text: bez OCR nie odczytano tekstu z obrazów \(strony: {_PAGES}\)\. "
        r"Użyj silnika z OCR albo zainstaluj dodatek ocr-lite\.",
        rf"empty_output: silnik '(?:{_ENGINE})' zwrócił pusty Markdown "
        r"\(dopuszczony przez allow-empty\)\.",
        rf"llm_empty_correction: strona (?:{_NUMBER}|o nieznanym numerze): "
        r"dostawca LLM zwrócił pustą korektę — zachowano tekst OCR\.",
        rf"(?:{_ENGINE}): {_NUMBER} z {_NUMBER} stron nieudanych \(strony: {_PAGES}\) — "
        r"brak ich treści w wyniku",
        r"image_extraction_failed: Nie udało się dołączyć obrazów z PDF\.",
    )
)


def safe_warnings(warnings: object) -> list[str]:
    """Ostrzeżenia do pokazania klientowi: znane szablony bez zmian, reszta jako stały opis.

    Kolejność zostaje, powtórzenia znikają (kilka nieznanych ostrzeżeń daje jeden opis
    ogólny). Wartość niebędąca listą ani krotką daje pustą listę.
    """
    if not isinstance(warnings, (list, tuple)):
        return []
    shown: dict[str, None] = {}
    for text in warnings:
        known = isinstance(text, str) and any(pattern.fullmatch(text) for pattern in _SAFE)
        safe = text if known else GENERIC_WARNING
        shown[safe] = None
    return list(shown)
