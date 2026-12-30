"""Prosta detekcja typu PDF: dry-run CLI i dobór silnika w usłudze (``engine=auto``)."""

from __future__ import annotations

import importlib
from collections.abc import Collection
from itertools import pairwise
from pathlib import Path
from typing import Any

#: Najwyżej tyle znaków (bez odstępów) to znikoma ilość tekstu, gdziekolwiek leży na stronie.
_MARGINAL_TEXT_CHARS = 100
#: Dolna część strony uznawana za stopkę: tekst w całości w niej jest znikomy mimo długości.
_FOOTER_SHARE = 0.1
#: Od takiej części powierzchni strony widoczne obrazy są uznawane za skan strony.
_SCAN_IMAGE_SHARE = 0.5

_Rect = tuple[float, float, float, float]


def _is_marginal_text(blocks: list[Any], page: Any) -> bool:
    """Czy niepuste bloki tekstu to najwyżej kilka słów albo sama stopka wyświetlanej strony."""
    chars = 0
    for block in blocks:  # koniec zaraz po przekroczeniu progu
        chars += sum(not char.isspace() for char in block[4])
        if chars > _MARGINAL_TEXT_CHARS:
            break
    else:
        return True
    # Ramki bloków są w nieobróconych współrzędnych treści, a stopka to dół strony
    # wyświetlanej (page.rect), więc przy obrocie ramki przechodzą przez macierz obrotu.
    footer_top = (1 - _FOOTER_SHARE) * page.rect.height
    if not page.rotation:
        return all(block[1] >= footer_top for block in blocks)
    pymupdf = importlib.import_module("pymupdf")
    matrix = page.rotation_matrix
    return all((pymupdf.Rect(block[:4]) * matrix).y0 >= footer_top for block in blocks)


def _union_area_reaches(rects: Collection[_Rect], threshold: float) -> bool:
    """Czy pole sumy prostokątów sięga progu; części wspólne liczą się raz, luki wcale."""
    areas = [(x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in rects]
    if not areas or sum(areas) < threshold:  # suma pól ogranicza pole sumy z góry
        return False
    if max(areas) >= threshold:  # typowy skan: jeden obraz na całą stronę
        return True
    # Zamiatanie po krawędziach pionowych: w każdym pasie scalane są przedziały na osi y.
    area = 0.0
    for left, right in pairwise(sorted({x for x0, _, x1, _ in rects for x in (x0, x1)})):
        covered, reach = 0.0, float("-inf")
        for y0, y1 in sorted((y0, y1) for x0, y0, x1, y1 in rects if x0 <= left and x1 >= right):
            if y1 > reach:
                covered += y1 - max(y0, reach)
                reach = y1
        area += (right - left) * covered
        if area >= threshold:
            return True
    return False


def _text_blocks(page: Any) -> list[Any]:
    """Niepuste bloki tekstu strony."""
    return [block for block in page.get_text("blocks") if block[6] == 0 and block[4].strip()]


def _is_scan_with_marginal_text(page: Any, blocks: list[Any]) -> bool:
    """Czy niepuste bloki tekstu są znikome, a obrazy zakrywają co najmniej pół strony.

    Pełna warstwa tekstowa (także na tle skanu) kończy sprawdzenie bez czytania obrazów.
    Bloki tekstu i ramki obrazów (``get_image_info()``, bez pikseli i skrótów) są w
    nieobróconych współrzędnych treści. Liczy się pole sumy ramek przyciętych do strony.
    Stopka to dolne 10% strony wyświetlanej, czyli po obrocie.
    """
    width, height = page.rect.width, page.rect.height
    if page.rotation % 180:  # page.rect uwzględnia obrót, współrzędne treści — nie
        width, height = height, width
    threshold = _SCAN_IMAGE_SHARE * width * height
    if threshold <= 0 or not _is_marginal_text(blocks, page):
        return False
    rects: set[_Rect] = set()  # ten sam obraz narysowany wielokrotnie liczy się raz
    for image in page.get_image_info():
        x0, y0, x1, y1 = image["bbox"]
        x0, y0, x1, y1 = max(x0, 0.0), max(y0, 0.0), min(x1, width), min(y1, height)
        if x0 < x1 and y0 < y1:
            rects.add((x0, y0, x1, y1))
    return _union_area_reaches(rects, threshold)


def _is_scan_page(page: Any) -> bool:
    """Czy strona to skan: bez tekstu albo z obrazami na pół strony i znikomym tekstem."""
    blocks = _text_blocks(page)
    return not blocks or _is_scan_with_marginal_text(page, blocks)


def is_scan_page_with_marginal_text(page: Any) -> bool:
    """Czy strona liczy się jak skan, choć ma tekst (np. samą stopkę albo numer strony).

    Ta sama reguła i te same progi co w ``detect_pdf_type``; strona bez tekstu daje ``False``.
    Sprawdzaj przed zdjęciem obrotu strony — stopka to dół strony wyświetlanej.
    """
    blocks = _text_blocks(page)
    return bool(blocks) and _is_scan_with_marginal_text(page, blocks)


def detect_pdf_type(pdf_path: str) -> dict[str, Any]:
    """Rozpoznaje, czy PDF ma warstwę tekstową, czy wygląda jak skan.

    Strona z jakimkolwiek tekstem jest tekstowa, chyba że widoczne obrazy zakrywają
    łącznie co najmniej połowę jej powierzchni, a tekst jest znikomy: najwyżej 100
    znaków (bez białych znaków) albo w całości w stopce (dolne 10% strony) — wtedy
    liczy się jak skan.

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
                result["scan_pages" if _is_scan_page(page) else "text_pages"] += 1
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
