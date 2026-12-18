"""Zgodność fragmentów wyniku VLM-OCR z rzeczywistym renderem strony - bez sieci i modeli.

Dwa kroki:

1. `extract_boxed_fragments()` - na SUROWYM wyniku (przed czyszczeniem, które usuwa znaczniki)
   wiąże fragment tekstu z ramką ze znacznika ugruntowania. Obsługiwane postacie (etykieta musi
   brzmieć `text`, dokładnie jedna ramka z czterema liczbami):

   - `<|det|>text [x1, y1, x2, y2]<|/det|>` + tekst fragmentu,
   - `<|ref|>text<|/ref|><|det|>[[x1, y1, x2, y2]]<|/det|>` + tekst fragmentu.

   Współrzędne są interpretowane WYŁĄCZNIE według jawnej konwencji (`norm1000` = skala 0-1000
   względem strony). Skali nie zgadujemy z wartości liczb: przy `off` nie powstaje żadna ramka.
   Znacznik zniekształcony jest pomijany - tekst i tak zostaje w wyniku.

2. `count_unsupported()` - na obrazie strony (ten sam PNG, który poszedł do serwera) sprawdza
   DOKŁADNY obszar ramki (bez powiększania - sąsiedni druk nie może „potwierdzić” fragmentu)
   długich fragmentów. Obszar dzielimy na `CELLS` poziomych komórek i liczymy histogram
   jasności (Pillow) każdej z nich. Tło komórki to mediana JEJ jasności, a druk to piksele
   co najmniej `INK_CONTRAST` poziomów ciemniejsze od tego tła - jasnoszary druk na białym
   papierze nadal jest drukiem, a papier o jasności zmiennej wzdłuż obszaru nie udaje druku.
   Fragment jest „niepotwierdzony”, gdy druk występuje najwyżej w `MAX_NOISE_CELLS`
   komórkach (rzadki szum przy krawędzi) ORAZ nie ma szerokiego dowodu słabego druku:
   bardzo jasny druk (np. 240/255, poniżej `INK_CONTRAST`) potwierdza fragment tylko wtedy,
   gdy w co najmniej `WEAK_MIN_CELLS` komórkach na jasnym papierze histogram jest dwumodalny
   (piksele `WEAK_INK_CONTRAST` ciemniejsze wyraźnie przeważają nad drobnymi odchyleniami
   od tła) - szum skanu na pustym marginesie takiego rozkładu nie daje, więc nadal ostrzega.
   Kryterium nie zależy od pisma ani języka.

Zachowawczo: obszar niższy niż `MIN_REGION_HEIGHT` px lub węższy niż `MIN_REGION_WIDTH` px,
komórka o tle ciemniejszym niż `BACKGROUND_MIN` (szary/zdegradowany skan), nieczytelny lub
zbyt duży obraz → „nie sprawdzono”, bez ostrzeżenia.
Praca jest ograniczona: `MAX_REGION_PIXELS` na obszar i `MAX_PAGE_PIXELS` na stronę.
Wynik służy WYŁĄCZNIE do ostrzeżenia; treść strony nigdy nie jest odrzucana ani zmieniana.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

# ── konwencje współrzędnych ──────────────────────────────────────────────────

DET_BOXES_OFF = "off"
DET_BOXES_NORM1000 = "norm1000"
#: Dozwolone konwencje ramek (`vlm_endpoint_det_boxes`; kopia w `core.config`).
DET_BOX_MODES = (DET_BOXES_OFF, DET_BOXES_NORM1000)
_NORM1000_SCALE = 1000.0

# ── progi ────────────────────────────────────────────────────────────────────

#: Minimalna liczba znaków niebiałych fragmentu, by go sprawdzać („długi fragment”).
MIN_FRAGMENT_CHARS = 30
#: Najwięcej fragmentów z ramką branych z jednej strony.
MAX_FRAGMENTS = 400
#: Progi są WZGLĘDNE wobec tła komórki (mediana jej jasności, skala 0-255), nie stałe.
#: Tło komórki ciemniejsze niż `BACKGROUND_MIN` = szary / zdegradowany skan → nie oceniamy.
BACKGROUND_MIN = 200
#: Piksel druku: ciemniejszy od tła komórki o co najmniej tyle poziomów (np. druk 230/255
#: na bieli); mniejsze różnice to faktura papieru i szum skanu.
INK_CONTRAST = 20
#: Liczba poziomych komórek obszaru.
CELLS = 16
#: Komórka „z drukiem”: ponad tyle pikseli druku i ponad taki ułamek komórki.
CELL_INK_MIN_PIXELS = 2
CELL_INK_FRACTION = 0.01
#: Tyle komórek z drukiem uznajemy jeszcze za szum przy krawędzi.
MAX_NOISE_CELLS = 1
#: Słaby kontrast (np. druk 240/255) jest dowodem druku tylko łącznie: komórka ma jasne tło
#: (>= `WEAK_PAPER_MIN`), piksele >= `WEAK_INK_CONTRAST` ciemniejsze od tła ponad progiem
#: komórki i co najmniej `WEAK_INK_OVER_TEXTURE` razy liczniejsze niż „faktura” (odchylenie
#: od tła o `WEAK_TEXTURE_TOLERANCE`+1 .. `WEAK_INK_CONTRAST`-1 w obie strony) — druk na
#: gładkim papierze jest dwumodalny, szum skanu nie — oraz tak jest w >= `WEAK_MIN_CELLS`.
WEAK_PAPER_MIN = 230
WEAK_INK_CONTRAST = 8
WEAK_TEXTURE_TOLERANCE = 2
WEAK_INK_OVER_TEXTURE = 2
WEAK_MIN_CELLS = CELLS * 3 // 4
#: Najmniejszy sprawdzany obszar (cienka, szeroka ramka jest dozwolona).
MIN_REGION_HEIGHT = 3
MIN_REGION_WIDTH = 64
#: Ograniczenia pracy i obrazu.
MAX_REGION_PIXELS = 4_000_000
MAX_PAGE_PIXELS = 16_000_000
MAX_IMAGE_PIXELS = 80_000_000

_MARKUP_RE = re.compile(
    r"(?:<\|ref\|>(?P<ref>[^<]{0,200})<\|/ref\|>\s*)?<\|det\|>(?P<det>[^<]{0,4096})<\|/det\|>"
)
_ANY_TAG_RE = re.compile(r"<\|/?(?:ref|det)\|>")
_NUM = r"(\d{1,4}(?:\.\d{1,6})?)"
_BOX = rf"\[\s*{_NUM}\s*,\s*{_NUM}\s*,\s*{_NUM}\s*,\s*{_NUM}\s*\]"
_DET_LABEL_BOX_RE = re.compile(rf"\s*(?P<label>[A-Za-z_]{{1,40}})\s*{_BOX}\s*")
_DET_NESTED_BOX_RE = re.compile(rf"\s*\[\s*{_BOX}\s*\]\s*")
_LABEL_TEXT = "text"


@dataclass(frozen=True)
class BoxedFragment:
    """Fragment wyniku z ramką w ułamkach strony (0-1) i liczbą znaków niebiałych."""

    x0: float
    y0: float
    x1: float
    y1: float
    chars: int


def _box_from(values: tuple[str, ...], scale: float) -> tuple[float, float, float, float] | None:
    x0, y0, x1, y1 = (float(v) for v in values)
    if not all(0.0 <= v <= scale for v in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None
    return x0 / scale, y0 / scale, x1 / scale, y1 / scale


def _parse_markup(
    ref: str | None, det: str, scale: float
) -> tuple[float, float, float, float] | None:
    if ref is not None:
        if ref.strip().lower() != _LABEL_TEXT:
            return None
        m = _DET_NESTED_BOX_RE.fullmatch(det)
        return _box_from(m.groups(), scale) if m else None
    m = _DET_LABEL_BOX_RE.fullmatch(det)
    if m is None or m.group("label").lower() != _LABEL_TEXT:
        return None
    return _box_from(m.groups()[1:], scale)


def extract_boxed_fragments(raw: str, det_boxes: str) -> list[BoxedFragment]:
    """Fragmenty z ramką `text` w znanej konwencji; nieznana konwencja → pusta lista."""
    if det_boxes != DET_BOXES_NORM1000:
        return []
    fragments: list[BoxedFragment] = []
    for m in _MARKUP_RE.finditer(raw):
        if len(fragments) >= MAX_FRAGMENTS:
            break
        box = _parse_markup(m.group("ref"), m.group("det"), _NORM1000_SCALE)
        if box is None:
            continue
        nxt = _ANY_TAG_RE.search(raw, m.end())
        body = raw[m.end() : nxt.start() if nxt else len(raw)]
        chars = sum(1 for ch in body if not ch.isspace())
        if chars:
            x0, y0, x1, y1 = box
            fragments.append(BoxedFragment(x0, y0, x1, y1, chars))
    return fragments


# ── obraz strony ─────────────────────────────────────────────────────────────


def _region(frag: BoxedFragment, width: int, height: int) -> tuple[int, int, int, int] | None:
    """Dokładny obszar ramki w pikselach albo None (za mały lub za duży - nie oceniamy)."""
    x0, x1 = round(frag.x0 * width), round(frag.x1 * width)
    y0, y1 = round(frag.y0 * height), round(frag.y1 * height)
    w, h = x1 - x0, y1 - y0
    if h < MIN_REGION_HEIGHT or w < MIN_REGION_WIDTH or w * h > MAX_REGION_PIXELS:
        return None
    return x0, y0, x1, y1


def _median(hist: list[int]) -> int:
    """Mediana jasności z histogramu (tło komórki: papieru jest więcej niż druku)."""
    half = sum(hist) / 2
    seen = 0
    for level, n in enumerate(hist):
        seen += n
        if seen >= half:
            return level
    return 0


def _is_unsupported(gray: Image.Image, box: tuple[int, int, int, int]) -> bool:
    """True = jasny obszar z drukiem najwyżej w `MAX_NOISE_CELLS` komórkach; inaczej False."""
    x0, y0, x1, y1 = box
    ink_cells = weak_cells = 0
    for i in range(CELLS):
        cx0 = x0 + (x1 - x0) * i // CELLS
        cx1 = x0 + (x1 - x0) * (i + 1) // CELLS
        hist = gray.crop((cx0, y0, cx1, y1)).histogram()
        bg = _median(hist)
        if bg < BACKGROUND_MIN:
            return False  # szary / ciemny skan albo komórka pełna druku - nie oceniamy
        min_ink = max(CELL_INK_MIN_PIXELS, CELL_INK_FRACTION * (cx1 - cx0) * (y1 - y0))
        ink = sum(hist[: bg - INK_CONTRAST + 1])  # piksele >= INK_CONTRAST ciemniejsze od tła
        if ink > min_ink:
            ink_cells += 1
        weak = sum(hist[: bg - WEAK_INK_CONTRAST + 1])
        texture = sum(hist[bg - WEAK_INK_CONTRAST + 1 : bg - WEAK_TEXTURE_TOLERANCE]) + sum(
            hist[bg + WEAK_TEXTURE_TOLERANCE + 1 : bg + WEAK_INK_CONTRAST]
        )
        if bg >= WEAK_PAPER_MIN and weak > min_ink and weak >= WEAK_INK_OVER_TEXTURE * texture:
            weak_cells += 1
    return ink_cells <= MAX_NOISE_CELLS and weak_cells < WEAK_MIN_CELLS


def count_unsupported(image_path: str | Path, fragments: list[BoxedFragment]) -> int:
    """Liczba długich fragmentów bez pokrycia w obrazie; niejasny sygnał → 0 (bez ostrzeżenia)."""
    long_fragments = [f for f in fragments if f.chars >= MIN_FRAGMENT_CHARS]
    if not long_fragments:
        return 0
    try:
        with Image.open(image_path) as img:
            width, height = img.size
            if width * height > MAX_IMAGE_PIXELS:
                return 0
            gray = img.convert("L")
        budget = MAX_PAGE_PIXELS
        count = 0
        for frag in long_fragments:
            box = _region(frag, width, height)
            if box is None:
                continue
            area = (box[2] - box[0]) * (box[3] - box[1])
            if area > budget:
                break  # limit pracy na stronę - reszta niesprawdzona
            budget -= area
            count += _is_unsupported(gray, box)
        return count
    except Exception:
        return 0


def unconfirmed_warning(page_no: int, count: int) -> str:
    """Ostrzeżenie bez fragmentu tekstu - tylko numer strony i liczba fragmentów."""
    if count == 1:
        noun = "fragment"
    elif count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        noun = "fragmenty"
    else:
        noun = "fragmentów"
    return (
        f"Strona {page_no}: brak potwierdzenia fragmentu w obrazie ({count} {noun} z ramką "
        "na pustym, jasnym obszarze strony) — treść zachowana, sprawdź stronę"
    )
