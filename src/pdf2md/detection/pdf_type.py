"""Prosta detekcja typu PDF: dry-run CLI i dobór silnika w usłudze (``engine=auto``)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

#: Najwyżej tyle znaków (bez odstępów) to znikoma ilość tekstu (np. stopka albo numer strony).
_MARGINAL_TEXT_CHARS = 100
#: Od takiej części powierzchni strony widoczny obraz jest uznawany za skan strony.
_SCAN_IMAGE_SHARE = 0.5


def _is_scan_with_marginal_text(page: Any, text: str) -> bool:
    """Czy stronę zajmuje obraz skanu, a tekstu jest znikoma ilość (np. stopka albo numer strony).

    Dłuższy tekst (także pełna warstwa tekstowa na tle skanu) kończy sprawdzenie bez
    czytania obrazów. Liczy się widoczna część jednego obrazu: jego ramka przycięta do
    strony, w nieobróconych współrzędnych — tak podaje je ``get_image_info()`` (bez
    pikseli i skrótów). Małe logo niczego nie zmienia.
    """
    chars = 0
    for char in text:  # bez kopii całej warstwy; koniec zaraz po przekroczeniu progu
        if not char.isspace():
            chars += 1
            if chars > _MARGINAL_TEXT_CHARS:
                return False
    width, height = page.rect.width, page.rect.height
    if page.rotation % 180:  # page.rect uwzględnia obrót, ramki obrazów — nie
        width, height = height, width
    threshold = _SCAN_IMAGE_SHARE * width * height
    if threshold <= 0:
        return False
    for image in page.get_image_info():
        x0, y0, x1, y1 = image["bbox"]
        visible_width = max(0.0, min(x1, width) - max(x0, 0.0))
        visible_height = max(0.0, min(y1, height) - max(y0, 0.0))
        if visible_width * visible_height >= threshold:
            return True
    return False


def detect_pdf_type(pdf_path: str) -> dict[str, Any]:
    """Rozpoznaje, czy PDF ma warstwę tekstową, czy wygląda jak skan.

    Strona z jakimkolwiek tekstem jest tekstowa, chyba że co najmniej połowę jej
    powierzchni zajmuje obraz, a tekstu jest znikoma ilość (np. stopka albo numer
    strony) — wtedy liczy się jak skan.

    Funkcja jest celowo defensywna: gdy PyMuPDF nie jest dostępny albo plik jest
    uszkodzony, zwraca typ ``unknown`` zamiast przerywać dry-run.
    """
    path = Path(pdf_path)
    result: dict[str, Any] = {
        "type": "unknown",
        "pages": 0,
        "text_pages": 0,
        "scan_pages": 0,
        "reason": "",
    }
    if not path.exists():
        result["reason"] = "plik nie istnieje"
        return result

    try:
        pymupdf = importlib.import_module("pymupdf")
        doc = pymupdf.open(str(path))
        try:
            result["pages"] = len(doc)
            for page in doc:
                text = page.get_text("text").strip()
                if text and not _is_scan_with_marginal_text(page, text):
                    result["text_pages"] += 1
                else:
                    result["scan_pages"] += 1
        finally:
            doc.close()
    except Exception as exc:
        result["reason"] = str(exc)
        return result

    pages = int(result["pages"])
    text_pages = int(result["text_pages"])
    scan_pages = int(result["scan_pages"])
    if pages == 0:
        result["type"] = "unknown"
    elif text_pages == pages:
        result["type"] = "native"
    elif scan_pages == pages:
        result["type"] = "scanned"
    else:
        result["type"] = "mixed"
    return result
