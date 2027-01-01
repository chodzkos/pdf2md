"""Ekstrakcja obrazów osadzonych w PDF i dopinanie referencji Markdown."""

from __future__ import annotations

import importlib
import math
import os
from collections.abc import Iterator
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
    jako ilustracja mniejsza niż cała strona, także obrazy inline (bez XObject) — jeden PNG
    na każde takie umieszczenie. Pomijane są skany całych stron oraz zasoby nieużyte na danej
    stronie (np. ze wspólnej listy zasobów kilku stron). Brak danych kwalifikującego się
    obrazu przerywa ekstrakcję.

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
            images = (
                _placed_illustrations(pymupdf, page, min_size, preserve_appearance)
                if skip_page_scans
                else _resource_images(pymupdf, doc, page, min_size, preserve_appearance)
            )
            for index, (image_bytes, mask_bytes, width, height) in enumerate(images, start=1):
                destination.mkdir(parents=True, exist_ok=True)
                image_path = destination / f"page{page_number}_img{index}.png"
                _save_png(pil_image, image_bytes, image_path, mask_bytes)
                extracted_images.append(
                    ExtractedImage(
                        path=image_path, page=page_number, index=index, width=width, height=height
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

#: Najwięcej bajtów obrazów czytanych naraz z jednej strony. Mały PDF może narysować ten sam
#: obraz tysiące razy, a PyMuPDF podaje dane każdego narysowania osobno.
_MAX_PAGE_IMAGE_BYTES = 256 * 1024 * 1024

#: Najwięcej różnych kierunków obróconych ramek przycinających sprawdzanych na jednej stronie.
#: Każdy kierunek to jedno dodatkowe przejście PyMuPDF po stronie (bez czytania pikseli).
_MAX_FRAME_DIRECTIONS = 16


#: Dane jednego obrazu do zapisu: ``(bajty obrazu, bajty maski albo None, szerokość, wysokość)``.
_ImageData = tuple[bytes, bytes | None, int, int]


def _resource_images(
    pymupdf: Any, doc: Any, page: Any, min_size: int, preserve_appearance: bool
) -> Iterator[_ImageData]:
    """Obrazy XObject z listy zasobów strony (domyślna ścieżka CLI/GUI)."""
    for image in page.get_images(full=True):
        xref, mask_xref = int(image[0]), int(image[1])
        info = doc.extract_image(xref)
        width = int(info.get("width") or image[2])
        height = int(info.get("height") or image[3])
        image_bytes = info.get("image")
        if width < min_size or height < min_size or not isinstance(image_bytes, bytes):
            continue
        mask_bytes = None
        if preserve_appearance:
            if info.get("colorspace") == 4:  # CMYK
                pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.Pixmap(doc, xref))
                image_bytes = pixmap.tobytes("png")
            if mask_xref > 0:
                mask_bytes = (doc.extract_image(mask_xref) or {}).get("image")
                if not isinstance(mask_bytes, bytes):
                    raise ValueError("Brak danych maski obrazu PDF.")
        yield image_bytes, mask_bytes, width, height


def _placed_illustrations(
    pymupdf: Any, page: Any, min_size: int, preserve_appearance: bool
) -> Iterator[_ImageData]:
    """Obrazy narysowane na stronie jako ilustracja: widoczne, ale mniejsze niż skan strony.

    Każde umieszczenie (XObject albo obraz inline) jest oceniane i zwracane osobno, w kolejności
    rysowania, z danymi własnego bloku obrazu — dwa obrazy o tych samych pikselach i różnych
    maskach to dwie ilustracje. Zasób bez umieszczenia na stronie (np. ze wspólnej listy
    zasobów) nie jest ilustracją. PyMuPDF podaje położenia we współrzędnych strony przed obrotem.
    Liczy się pole widoczne: w granicach strony i prostokątnej ramki przycinającej PDF
    (``re W n``), także obróconej o dowolny kąt. Dla obrazu ukośnego to pole jego
    równoległoboku w tych granicach, nie pole prostokąta otaczającego. Zwracane piksele to
    zawsze pełny raster źródłowy, nie wycinek.
    """
    # TEXT_CLIP: PyMuPDF podaje wtedy ``bbox`` obrazu przycięty ramką przycinającą PDF, więc
    # widoczny obszar znamy bez własnego parsera strumienia; ``transform`` i piksele zostają.
    flags = pymupdf.TEXT_PRESERVE_IMAGES | pymupdf.TEXT_CLIP
    textpage = page.get_textpage(flags=flags, clip=pymupdf.INFINITE_RECT())
    frame = page.rect * page.derotation_matrix
    threshold = _PAGE_SCAN_COVERAGE * frame.get_area()
    blocks: dict[int, Any] | None = None
    # Obrócone ramki: czytane raz na stronę i tylko gdy ma ona obraz kwalifikowanego rozmiaru.
    turned: list[tuple[float, float, list[Any]]] | None = None
    infos = textpage.extractIMGINFO()
    page_bytes = sum(int(info["size"]) for info in infos)
    for position, item in enumerate(infos):
        width, height = int(item["width"]), int(item["height"])
        if width < min_size or height < min_size:
            continue
        if turned is None:
            turned = _turned_frame_bboxes(pymupdf, page, flags, infos)
        visible = pymupdf.Rect(item["bbox"]) & frame  # bbox przycięty ramką PDF i stroną
        if visible.is_empty:
            continue
        a, b, c, d = item["transform"][:4]
        if not turned and (b == c == 0 or a == d == 0):  # osiowy: wystarczy prostokąt otaczający
            area = visible.get_area()
        else:
            # ``bbox`` to prostokąt otaczający ramki, nie jej kształt: obrócona ramka odsłania
            # mniej, więc obraz przycinamy też do ``bbox`` z odczytu w osiach każdej ramki.
            boxes = [(ux, uy, bboxes[position]) for ux, uy, bboxes in turned]
            area = _area_within(item["transform"], visible, boxes)
        # Obrót ramki wnosi błąd zaokrągleń, więc pole równe progowi w granicach ``isclose``
        # też liczy się wtedy jako skan.
        if area <= 0 or area >= threshold or (turned and math.isclose(area, threshold)):
            continue
        if blocks is None:  # bajty obrazów czytane raz, dopiero gdy strona ma ilustrację
            if page_bytes > _MAX_PAGE_IMAGE_BYTES:
                raise ValueError("Obrazy na stronie PDF są łącznie za duże.")
            blocks = {
                int(block["number"]): block
                for block in textpage.extractDICT()["blocks"]
                if block.get("type") == 1
            }
        block = blocks.get(int(item["number"])) or {}
        image_bytes = block.get("image")
        if not isinstance(image_bytes, bytes | bytearray):
            raise ValueError("Brak danych obrazu PDF.")
        mask_bytes = None
        if preserve_appearance:
            mask_bytes = block.get("mask")
            if item.get("has-mask") and not isinstance(mask_bytes, bytes | bytearray):
                raise ValueError("Brak danych maski obrazu PDF.")
            if block.get("colorspace") == 4:  # CMYK
                pixmap = pymupdf.Pixmap(image_bytes)
                if pixmap.n - pixmap.alpha == 4:  # PNG z bloku bywa już RGB
                    image_bytes = pymupdf.Pixmap(pymupdf.csRGB, pixmap).tobytes("png")
        yield bytes(image_bytes), mask_bytes, width, height


def _turned_frame_bboxes(
    pymupdf: Any, page: Any, flags: int, infos: list[Any]
) -> list[tuple[float, float, list[Any]]]:
    """Dla każdego kierunku obróconej ramki: ``(ux, uy, bbox obrazów strony w jej osiach)``.

    Kierunek to kąt pierwszego boku ramki modulo 90° (PyMuPDF podaje obrócone ``re`` jako 3 lub
    4 odcinki ``l`` albo czworokąt ``qu``); ramki osiowe obsługuje zwykły ``bbox``. Strona jest
    czytana ponownie z macierzą, która ustawia ten bok wzdłuż osi X. ``bbox`` z TEXT_CLIP jest
    wtedy dokładny dla prostokątnych ramek o tym kierunku, a dla każdej innej ścieżki pozostaje
    ograniczeniem pola z góry, więc kształtu ramki nie trzeba sprawdzać. Obrazy wiążemy
    z pierwszym odczytem po kolejności rysowania.
    """
    axes: dict[int, tuple[float, float]] = {}
    for path in page.get_cdrawings(extended=True):
        items: Any = path["items"] if path["type"] == "clip" else ()
        if len(items) == 1 and items[0][0] == "qu":
            (x0, y0), (x1, y1) = items[0][1][:2]
        elif len(items) in (3, 4) and all(item[0] == "l" for item in items):
            (x0, y0), (x1, y1) = items[0][1:3]
        else:
            continue
        angle = math.atan2(y1 - y0, x1 - x0) % (math.pi / 2)
        if 1e-6 < angle < math.pi / 2 - 1e-6:
            axes[round(angle * 1e6)] = (math.cos(angle), math.sin(angle))
    if len(axes) > _MAX_FRAME_DIRECTIONS:
        raise ValueError("Strona PDF ma za dużo kierunków obróconych ramek.")
    if not axes:
        return []
    identity = [(info["width"], info["height"], info["size"]) for info in infos]
    result = []
    for ux, uy in axes.values():
        matrix = pymupdf.Matrix(ux, -uy, uy, ux, 0, 0)  # (ux, uy) -> (1, 0)
        textpage = page.get_textpage(clip=pymupdf.INFINITE_RECT(), flags=flags, matrix=matrix)
        rotated = textpage.extractIMGINFO()
        if [(info["width"], info["height"], info["size"]) for info in rotated] != identity:
            raise ValueError("Niespójna lista obrazów strony PDF.")
        result.append((ux, uy, [info["bbox"] for info in rotated]))
    return result


def _area_within(transform: Any, frame: Any, turned: list[tuple[float, float, Any]]) -> float:
    """Pole części obrazu o macierzy ``transform`` (a, b, c, d, e, f) leżącej w ``frame``.

    Równoległobok obrazu (obraz kwadratu jednostkowego) jest przycinany kolejno do czterech
    krawędzi prostokąta (Sutherland-Hodgman), a potem do każdego prostokąta z ``turned``
    (``ux, uy, bbox`` w układzie o osi X wzdłuż ``(ux, uy)``); odwrócony (pusty) ``bbox``
    daje pole 0. Pole wyniku liczy wzór sznurowadłowy.
    """
    a, b, c, d, e, f = (float(value) for value in transform)
    polygon = [(e, f), (a + e, b + f), (a + c + e, b + d + f), (c + e, d + f)]
    edges = [  # półpłaszczyzny ``nx * x + ny * y >= bound``
        edge
        for ux, uy, (x0, y0, x1, y1) in ((1.0, 0.0, frame), *turned)
        for edge in ((ux, uy, x0), (-ux, -uy, -x1), (-uy, ux, y0), (uy, -ux, -y1))
    ]
    for nx, ny, bound in edges:
        clipped: list[tuple[float, float]] = []
        for start, end in zip(polygon[-1:] + polygon[:-1], polygon, strict=True):
            before = nx * start[0] + ny * start[1] - bound  # >= 0: po wewnętrznej stronie krawędzi
            after = nx * end[0] + ny * end[1] - bound
            if (before >= 0) != (after >= 0):
                t = before / (before - after)
                clipped.append(
                    (start[0] + t * (end[0] - start[0]), start[1] + t * (end[1] - start[1]))
                )
            if after >= 0:
                clipped.append(end)
        polygon = clipped
    pairs = zip(polygon[-1:] + polygon[:-1], polygon, strict=True)
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in pairs)) / 2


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
