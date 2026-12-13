"""Generator stron testowych do `pdf2md bench` (E04).

Z PDF-a z warstwą tekstu robi dla każdej wybranej strony trzy dokumenty korpusu, każdy
z własnym wzorcem ``.txt`` (warstwa tekstu strony):

* ``<plik>-sNNN-tekst.pdf`` — sama strona z warstwą tekstu (dla silników bez OCR);
* ``<plik>-sNNN-czysta.png`` — strona wyrenderowana w skali szarości (domyślnie 150 DPI);
* ``<plik>-sNNN-zepsuta.jpg`` — ta sama strona zepsuta jak słaby skan: niższa rozdzielczość
  (domyślnie 110 DPI), przekrzywienie, rozmycie, szum i mocna kompresja JPEG.

Wynik jest deterministyczny: te same argumenty (i te same wersje pymupdf/Pillow) dają
identyczne bajty — szum pochodzi z generatora pseudolosowego z ustalonym ziarnem.

Renderowanie na CPU przez pymupdf (dodatek ``images`` albo ``pymupdf``); bez modeli i sieci.
Prywatny korpus generuj poza repozytorium — ścieżki podajesz w argumentach.

Użycie:
    python scripts/przygotuj_bench.py ŹRÓDŁO.pdf KATALOG [--pages 1,3-4] [--dpi 150]
        [--broken-dpi 110] [--seed 1112]
"""

from __future__ import annotations

import argparse
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageFilter

DEFAULT_DPI = 150
DEFAULT_BROKEN_DPI = 110
DEFAULT_SEED = 1112
SKEW_DEGREES = 1.2
BLUR_RADIUS = 0.8
NOISE_AMPLITUDE = 48
JPEG_QUALITY = 35


class GeneratorError(Exception):
    """Błąd danych wejściowych generatora (zły zakres stron, brak warstwy tekstu…)."""


def _pymupdf() -> Any:
    try:
        import pymupdf
    except ImportError as exc:
        raise GeneratorError(
            "Generator wymaga pymupdf: uv sync --extra images (albo --extra pymupdf)."
        ) from exc
    return pymupdf


def reference_text(text: str) -> str:
    """Wzorzec z warstwy tekstu: bez spacji na końcach wierszy i bez pustych wierszy z rzędu."""
    lines: list[str] = []
    for line in text.splitlines():
        line = line.rstrip()
        if line or (lines and lines[-1]):
            lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n"


def render_page(page: Any, dpi: int) -> Image.Image:
    """Strona jako obraz w skali szarości (8 bit, bez kanału alfa)."""
    pymupdf = _pymupdf()
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    return Image.frombytes("L", (pix.width, pix.height), pix.samples)


def degrade(image: Image.Image, seed: int) -> Image.Image:
    """Psuje obraz deterministycznie: przekrzywienie, rozmycie i szum z ziarna ``seed``."""
    skewed = image.rotate(
        SKEW_DEGREES, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=255
    )
    blurred = skewed.filter(ImageFilter.GaussianBlur(BLUR_RADIUS))
    rng = random.Random(seed)
    size = blurred.size
    count = size[0] * size[1]

    def noise() -> Image.Image:
        layer = Image.frombytes("L", size, rng.randbytes(count))
        return layer.point(lambda value: value * NOISE_AMPLITUDE // 255)

    return ImageChops.subtract(ImageChops.add(blurred, noise()), noise())


def _write_reference(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def prepare(
    source: Path,
    out_dir: Path,
    *,
    pages: Sequence[int] | None = None,
    dpi: int = DEFAULT_DPI,
    broken_dpi: int = DEFAULT_BROKEN_DPI,
    seed: int = DEFAULT_SEED,
) -> list[Path]:
    """Tworzy korpus z wybranych stron ``source`` (numeracja od 1) i zwraca zapisane pliki.

    Raises:
        GeneratorError: Strona poza zakresem albo bez warstwy tekstu — wtedy nic nie jest
            zapisywane.
    """
    pymupdf = _pymupdf()
    doc = pymupdf.open(str(source))
    try:
        count = len(doc)
        selected = list(pages) if pages else list(range(1, count + 1))
        for number in selected:
            if not 1 <= number <= count:
                raise GeneratorError(f"Strona {number} poza zakresem 1-{count}: {source}")
        references: dict[int, str] = {}
        for number in selected:
            text = reference_text(doc[number - 1].get_text())
            if not text.strip():
                raise GeneratorError(
                    f"Strona {number} nie ma warstwy tekstu — brak wzorca: {source}"
                )
            references[number] = text

        out_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for number in selected:
            stem = f"{source.stem}-s{number:03d}"
            reference = references[number]
            page = doc[number - 1]

            page_pdf = out_dir / f"{stem}-tekst.pdf"
            single = pymupdf.open()
            try:
                single.insert_pdf(doc, from_page=number - 1, to_page=number - 1)
                single.set_metadata({})
                single.save(str(page_pdf), garbage=4, deflate=True, no_new_id=True)
            finally:
                single.close()

            clean = out_dir / f"{stem}-czysta.png"
            render_page(page, dpi).save(clean, format="PNG")

            broken = out_dir / f"{stem}-zepsuta.jpg"
            degrade(render_page(page, broken_dpi), seed * 1000 + number).save(
                broken, format="JPEG", quality=JPEG_QUALITY
            )

            for document in (page_pdf, clean, broken):
                text_path = document.with_suffix(".txt")
                _write_reference(text_path, reference)
                written.extend((document, text_path))
        return written
    finally:
        doc.close()


def _parse_pages(value: str) -> list[int]:
    pages: list[int] = []
    try:
        for part in value.split(","):
            first, _, last = part.strip().partition("-")
            start = int(first)
            end = int(last) if last else start
            if start < 1 or end < start or ("-" in part and not last):
                raise ValueError(value)
            pages.extend(range(start, end + 1))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Zły zakres stron: {value}") from exc
    return pages


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("source", type=Path, help="PDF z warstwą tekstu")
    parser.add_argument("out_dir", type=Path, help="katalog korpusu (tworzony w razie potrzeby)")
    parser.add_argument(
        "--pages", type=_parse_pages, help="strony, np. 1,3-4 (domyślnie wszystkie)"
    )
    parser.add_argument("--dpi", type=int, default=DEFAULT_DPI, help="DPI wariantu czystego")
    parser.add_argument(
        "--broken-dpi", type=int, default=DEFAULT_BROKEN_DPI, help="DPI wariantu zepsutego"
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="ziarno szumu")
    args = parser.parse_args(argv)
    try:
        written = prepare(
            args.source,
            args.out_dir,
            pages=args.pages,
            dpi=args.dpi,
            broken_dpi=args.broken_dpi,
            seed=args.seed,
        )
    except (GeneratorError, OSError) as exc:
        print(f"Błąd: {exc}", file=sys.stderr)
        return 2
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
