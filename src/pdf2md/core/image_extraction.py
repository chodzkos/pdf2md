"""Ekstrakcja obrazów osadzonych w PDF i dopinanie referencji Markdown."""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

_IMAGES_EXTRA_HINT = "Ekstrakcja obrazów wymaga: pip install 'pdf2md[images]'"


@dataclass(frozen=True)
class ExtractedImage:
    """Obraz wyciągnięty z PDF."""

    path: Path
    page: int
    index: int
    width: int
    height: int


#: Znaki ścieżki, które w celu odnośnika ``![](<…>)`` znaczyłyby coś innego niż w nazwie
#: pliku: ``%`` (sekwencja ``%XX``), ``&`` (encja), ``\\`` (escape), ``<``/``>``, końce linii
#: oraz ograniczniki URL — ``#`` (fragment), ``?`` (zapytanie) i ``:`` (schemat).
_MARKDOWN_URL_ESCAPES = str.maketrans({char: f"%{ord(char):02X}" for char in "%&\\<>\n\r#?:"})


def markdown_url_path(relative_path: str) -> str:
    """Względna ścieżka pliku (``/`` jako separator) → cel odnośnika Markdown ``<…>``.

    Koduje procentowo tylko znaki z ``_MARKDOWN_URL_ESCAPES``; spacje i litery spoza ASCII
    zostają czytelne (cel jest w nawiasach ostrych). Jedno dekodowanie URL (``unquote``)
    daje dokładnie wejście, więc ``Raport%20roczny_images`` (dosłowne ``%20``) i ``Raport
    roczny_images`` to różne cele: ``Raport%2520roczny_images`` i ``Raport roczny_images``,
    a ``Raport #1_images`` (``Raport %231_images``) pozostaje ścieżką, nie fragmentem URL.
    """
    return relative_path.translate(_MARKDOWN_URL_ESCAPES)


def markdown_link_target(file_path: str | Path, document_dir: str | Path) -> str:
    """Cel odnośnika Markdown ``<…>`` do pliku, widziany z katalogu dokumentu.

    Ścieżka względna zakodowana przez ``markdown_url_path``. Gdy względnej nie ma (plik na
    innym dysku Windows niż dokument): bezwzględna ścieżka URL tego pliku — URI ``file:``
    bez schematu, np. ``/D:/ksi%C4%85%C5%BCka/images/x.png`` (udział sieciowy:
    ``//serwer/udzial/x.png``). Względem dokumentu otwartego z dysku wskazuje ten plik,
    a renderery oparte na markdown-it (podgląd, natywny EPUB) odrzucają sam schemat ``file:``.
    """
    try:
        relative = os.path.relpath(file_path, start=document_dir)
    except ValueError:
        uri = Path(os.path.abspath(file_path)).as_uri().removeprefix("file:")
        return uri[2:] if uri.startswith("///") else uri
    return markdown_url_path(relative.replace(os.sep, "/"))


def image_output_dir(output_path: str | Path) -> Path:
    """Zwraca katalog `<output>_images` dla pliku wyjściowego Markdown/EPUB."""
    path = Path(output_path)
    return path.parent / f"{path.stem}_images"


def extract_pdf_images(
    pdf_path: str | Path,
    output_dir: str | Path,
    *,
    min_size: int = 100,
    skip_page_scans: bool = False,
    preserve_appearance: bool = False,
) -> list[ExtractedImage]:
    """Wyciąga obrazy z PDF do PNG, pomijając elementy mniejsze niż `min_size` x `min_size`.

    Z ``skip_page_scans`` zapisywane są tylko obrazy rzeczywiście umieszczone na stronie
    jako ilustracja mniejsza niż cała strona. Pomijane są skany całych stron oraz zasoby
    nieużyte na danej stronie (np. ze wspólnej listy zasobów kilku stron).

    Z ``preserve_appearance`` zapisywany obraz wygląda jak w PDF-ie: obraz z osobną maską PDF
    dostaje ją jako kanał alfa (także półprzezroczystość), a obraz CMYK jest przeliczany na
    RGB przez PyMuPDF, co zachowuje kontrast między czernią K a pełnym nadrukiem. Błąd
    odczytu maski albo brak jej danych przerywa ekstrakcję.

    Importy PyMuPDF i Pillow są leniwe, żeby moduł CLI/core nadal importował się bez ciężkich
    zależności zainstalowanych w środowisku.
    """
    if min_size < 1:
        raise ValueError("min_size musi być większe od zera")

    try:
        pymupdf: Any = importlib.import_module("pymupdf")
    except ModuleNotFoundError as exc:
        raise RuntimeError(_IMAGES_EXTRA_HINT) from exc

    try:
        pil_image: Any = importlib.import_module("PIL.Image")
    except ModuleNotFoundError as exc:
        raise RuntimeError(_IMAGES_EXTRA_HINT) from exc

    destination = Path(output_dir)
    extracted_images: list[ExtractedImage] = []
    doc = pymupdf.open(str(pdf_path))
    try:
        for page_number, page in enumerate(doc, start=1):
            saved_on_page = 0
            for image in page.get_images(full=True):
                xref = int(image[0])
                if skip_page_scans and not _placed_as_illustration(page, xref):
                    continue
                info = doc.extract_image(xref)
                width = int(info.get("width") or image[2])
                height = int(info.get("height") or image[3])
                if width < min_size or height < min_size:
                    continue

                image_bytes = info.get("image")
                if not isinstance(image_bytes, bytes):
                    continue
                if preserve_appearance and info.get("colorspace") == 4:  # CMYK
                    image_bytes = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.Pixmap(doc, xref)).tobytes(
                        "png"
                    )

                mask_bytes: bytes | None = None
                mask_xref = int(image[1]) if preserve_appearance else 0
                if mask_xref > 0:
                    mask_info = doc.extract_image(mask_xref)
                    mask_bytes = mask_info.get("image") if isinstance(mask_info, dict) else None
                    if not isinstance(mask_bytes, bytes):
                        raise ValueError("Brak danych maski obrazu PDF.")

                saved_on_page += 1
                destination.mkdir(parents=True, exist_ok=True)
                image_path = destination / f"page{page_number}_img{saved_on_page}.png"
                _save_png(pil_image, image_bytes, image_path, mask_bytes)
                extracted_images.append(
                    ExtractedImage(
                        path=image_path,
                        page=page_number,
                        index=saved_on_page,
                        width=width,
                        height=height,
                    )
                )
    finally:
        doc.close()

    return extracted_images


def append_image_references(
    markdown: str,
    images: list[ExtractedImage],
    output_path: str | Path,
) -> str:
    """Dopisuje na końcu Markdown referencje do wyciągniętych obrazów."""
    if not images:
        return markdown

    document_dir = Path(output_path).parent
    refs = [
        f"![](<{markdown_link_target(image.path, document_dir)}>)"
        for image in sorted(images, key=lambda item: (item.page, item.index))
    ]
    body = markdown.rstrip()
    image_section = "## Obrazy z PDF\n\n" + "\n\n".join(refs)
    if body:
        return f"{body}\n\n{image_section}\n"
    return f"{image_section}\n"


#: Jaką część strony musi zakrywać obraz, żeby uznać go za skan całej strony.
_PAGE_SCAN_COVERAGE = 0.9


def _placed_as_illustration(page: Any, xref: int) -> bool:
    """Czy obraz ma na stronie umieszczenie widoczne, ale mniejsze niż skan całej strony.

    Zasób bez umieszczenia na stronie (np. ze wspólnej listy zasobów) nie jest ilustracją.
    PyMuPDF podaje położenia obrazów we współrzędnych strony przed obrotem.
    """
    frame = page.rect * page.derotation_matrix
    threshold = _PAGE_SCAN_COVERAGE * frame.get_area()
    return any(0 < (rect & frame).get_area() < threshold for rect in page.get_image_rects(xref))


def _save_png(
    pil_image: Any, image_bytes: bytes, image_path: Path, mask_bytes: bytes | None = None
) -> None:
    with pil_image.open(BytesIO(image_bytes)) as image:
        mode = "RGBA" if image.mode in {"RGBA", "LA"} or "transparency" in image.info else "RGB"
        converted = image.convert(mode)
        try:
            if mask_bytes is not None:
                with pil_image.open(BytesIO(mask_bytes)) as mask:
                    converted.putalpha(mask.convert("L"))
            converted.save(image_path, format="PNG")
        finally:
            converted.close()
