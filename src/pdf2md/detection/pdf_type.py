"""Prosta detekcja typu PDF: dry-run CLI i dobór silnika w usłudze (``engine=auto``)."""

from __future__ import annotations

import importlib
import re
from collections.abc import Collection, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

#: Najwyżej tyle znaków (bez odstępów) to znikoma ilość tekstu, gdziekolwiek leży na stronie.
_MARGINAL_TEXT_CHARS = 100
#: Dolna część strony uznawana za stopkę: tekst w całości w niej jest znikomy mimo długości.
_FOOTER_SHARE = 0.1
#: Od takiej części powierzchni strony widoczne obrazy są uznawane za skan strony.
_SCAN_IMAGE_SHARE = 0.5
#: Numer strony u góry (heurystyka): ``7``, ``- 7 -``, ``7/120``, ``Strona 7``, ``Page 7 of 120``.
#: Rok (``2024``) i liczba z jednym myślnikiem (``-12``) nie pasują.
_PAGE_NUMBER = re.compile(
    r"\d{1,3}|-\s*\d{1,3}\s*-|\d{1,3}\s*/\s*\d{1,3}"
    r"|(?:strona|page)\s*\d{1,4}(?:\s*(?:/|z|of)\s*\d{1,4})?",
    re.IGNORECASE,
)

_Rect = tuple[float, float, float, float]


def _displayed_spans(blocks: list[Any], page: Any) -> Iterator[tuple[float, float]]:
    """Górna i dolna krawędź kolejnych bloków na stronie wyświetlanej, czyli po jej obrocie.

    Ramki bloków są w nieobróconych współrzędnych treści, a stopka to dół strony
    wyświetlanej (``page.rect``), więc przy obrocie ramki przechodzą przez macierz obrotu.
    Generator: wywołujący może przerwać na pierwszym bloku poza marginesem.
    """
    if not page.rotation:
        for block in blocks:
            yield block[1], block[3]
        return
    pymupdf = importlib.import_module("pymupdf")
    matrix = page.rotation_matrix
    for block in blocks:
        rect = pymupdf.Rect(block[:4]) * matrix
        yield rect.y0, rect.y1


def _is_footer_only(blocks: list[Any], page: Any) -> bool:
    """Czy wszystkie bloki leżą w stopce: dolnych 10% strony wyświetlanej."""
    footer_top = (1 - _FOOTER_SHARE) * page.rect.height
    return all(top >= footer_top for top, _ in _displayed_spans(blocks, page))


def _is_top_page_number(blocks: list[Any], page: Any) -> bool:
    """Czy jedynym tekstem jest krótki numer strony w górnych 10% strony wyświetlanej."""
    if len(blocks) != 1 or not _PAGE_NUMBER.fullmatch(blocks[0][4].strip()):
        return False
    ((_, bottom),) = _displayed_spans(blocks, page)
    return bool(bottom <= _FOOTER_SHARE * page.rect.height)


def _is_marginal_text(blocks: list[Any], page: Any) -> bool:
    """Czy niepuste bloki tekstu to najwyżej kilka słów albo sama stopka wyświetlanej strony."""
    chars = 0
    for block in blocks:  # koniec zaraz po przekroczeniu progu
        chars += sum(not char.isspace() for char in block[4])
        if chars > _MARGINAL_TEXT_CHARS:
            break
    else:
        return True
    return _is_footer_only(blocks, page)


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


def _images_cover_scan_share(page: Any) -> bool:
    """Czy widoczne obrazy zakrywają łącznie co najmniej pół strony.

    Ramki obrazów (``get_image_info()``, bez pikseli i skrótów) są w nieobróconych
    współrzędnych treści. Liczy się pole sumy ramek przyciętych do strony.
    """
    width, height = page.rect.width, page.rect.height
    if page.rotation % 180:  # page.rect uwzględnia obrót, współrzędne treści — nie
        width, height = height, width
    threshold = _SCAN_IMAGE_SHARE * width * height
    if threshold <= 0:
        return False
    rects: set[_Rect] = set()  # ten sam obraz narysowany wielokrotnie liczy się raz
    for image in page.get_image_info():
        x0, y0, x1, y1 = image["bbox"]
        x0, y0, x1, y1 = max(x0, 0.0), max(y0, 0.0), min(x1, width), min(y1, height)
        if x0 < x1 and y0 < y1:
            rects.add((x0, y0, x1, y1))
    return _union_area_reaches(rects, threshold)


def _is_scan_page(page: Any) -> bool:
    """Czy strona to skan: bez tekstu albo z obrazami na pół strony i znikomym tekstem.

    Pełna warstwa tekstowa (także na tle skanu) kończy sprawdzenie bez czytania obrazów.
    Stopka to dolne 10% strony wyświetlanej, czyli po obrocie.
    """
    blocks = _text_blocks(page)
    return not blocks or (_is_marginal_text(blocks, page) and _images_cover_scan_share(page))


def is_scan_page_with_only_footer_or_page_number(page: Any) -> bool:
    """Czy strona to skan, którego cały tekst to stopka albo sam numer strony u góry.

    Węższe niż reguła skanu w ``detect_pdf_type``: próg 100 znaków służy tam do wyboru
    silnika i nie oznacza, że tekst można zastąpić. Tu cały tekst musi leżeć w stopce
    (dolne 10% strony wyświetlanej, dowolna treść) albo być jednym krótkim numerem strony
    w górnych 10% (heurystyka, ``_PAGE_NUMBER``). Inny krótki tekst — np. tytuł lub rok
    u góry albo cyfry w środku strony — daje ``False``, tak samo strona bez tekstu.
    Geometria stopki i pokrycie obrazami są wspólne z detektorem, a każda taka strona jest
    dla niego skanem.
    Sprawdzaj przed zdjęciem obrotu strony — stopka to dół strony wyświetlanej.
    """
    blocks = _text_blocks(page)
    return (
        bool(blocks)
        and (_is_footer_only(blocks, page) or _is_top_page_number(blocks, page))
        and _images_cover_scan_share(page)
    )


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
