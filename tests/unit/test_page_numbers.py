"""#186: zwarta lista numerów stron w ostrzeżeniach i jej szablon w ``safe_warnings``."""

# ruff: noqa: RUF001, RUF003 — zakresy zapisuje półpauza, testy porównują dokładny tekst

from __future__ import annotations

import pytest

from pdf2md.core.page_numbers import PAGE_LIST_LIMIT, format_page_numbers, pages_word
from pdf2md.service.safe_warnings import GENERIC_WARNING, safe_warnings

IMAGE = (
    "image_pages_without_text: bez OCR nie odczytano tekstu z obrazów (strony: {}). "
    "Użyj silnika z OCR albo zainstaluj dodatek ocr-lite."
)
FAILED = "VLM Endpoint: 2 z 9 stron nieudanych (strony: {}) — brak ich treści w wyniku"
MORE = " … i jeszcze "
#: Zakresy po 2 strony co 3 numery (1–2, 4–5, …): 2000 stron w 1000 zakresów.
PAIRS = [n for start in range(1, 3000, 3) for n in (start, start + 1)]


@pytest.mark.parametrize(
    ("pages", "expected"),
    [
        ([7], "7"),
        ([2, 3, 4, 5], "2–5"),
        ([*range(2, 42), 58, 60, 61], "2–41, 58, 60–61"),
        ([61, 3, 60, 3, 1], "1, 3, 60–61"),  # rosnąco, bez powtórzeń
        ([], ""),
    ],
)
def test_lista_stron_laczy_kolejne_numery_w_zakresy(pages: list[int], expected: str) -> None:
    assert format_page_numbers(pages) == expected


def test_lista_w_limicie_nie_jest_skracana() -> None:
    assert format_page_numbers(range(1, 145_001)) == "1–145000"
    odd = list(range(1, 80, 2))  # 40 osobnych stron
    assert format_page_numbers(odd) == ", ".join(map(str, odd))
    exact = [*range(10, 100, 2), 300, 400, 1000, 2000]  # dokładnie tyle znaków, ile wynosi limit
    assert format_page_numbers(exact) == ", ".join(map(str, exact))
    assert len(format_page_numbers(exact)) == PAGE_LIST_LIMIT
    over = format_page_numbers([*exact, 3000])  # o jeden numer za dużo: dopiero teraz skrót
    assert MORE in over and len(over) <= PAGE_LIST_LIMIT


def test_lista_ponad_limit_konczy_sie_liczba_pominietych_stron() -> None:
    text = format_page_numbers(PAIRS)

    head, mark, tail = text.partition(MORE)
    assert mark and len(text) <= PAGE_LIST_LIMIT
    assert head.startswith("1–2, 4–5, 7–8") and ", " not in tail
    ranges = [part.split("–") for part in head.split(", ")]
    shown = sum(int(last) - int(first) + 1 for first, last in ranges)
    # Pominięte liczone w stronach, nie w zakresach; pokazane zakresy są pełne.
    assert tail == f"{len(PAIRS) - shown} stron" and shown == 2 * len(ranges) >= 40
    following = int(ranges[-1][0]) + 3
    longer = f"{head}, {following}–{following + 1}{mark}{len(PAIRS) - shown - 2} stron"
    assert len(longer) > PAGE_LIST_LIMIT  # kolejny pełny zakres już by się nie zmieścił


@pytest.mark.parametrize(
    ("count", "word"),
    [
        *[(1, "strona"), (2, "strony"), (4, "strony"), (5, "stron"), (12, "stron"), (14, "stron")],
        *[(21, "stron"), (22, "strony"), (112, "stron"), (312, "stron"), (1004, "strony")],
    ],
)
def test_koncowka_odmienia_strone_po_polsku(count: int, word: str) -> None:
    assert pages_word(count) == word
    # 60 osobnych stron nie mieści się w limicie; ostatni zakres ma ``count`` stron.
    text = format_page_numbers([*range(1001, 1121, 2), *range(5000, 5000 + count)])
    omitted = int(text.partition(MORE)[2].split()[0])
    assert omitted >= count and text.endswith(f"{MORE}{omitted} {pages_word(omitted)}")


def test_safe_warnings_przepuszcza_nowy_i_stary_format() -> None:
    long_old = ", ".join(map(str, range(1, 145_001)))  # stary zapis w bazie, ponad 1 MB
    known = [
        IMAGE.format("7"),
        IMAGE.format("2–41, 58, 60–61"),
        IMAGE.format(format_page_numbers(PAIRS)),
        IMAGE.format("2, 14"),
        IMAGE.format(long_old),
        FAILED.format("4, 7"),
        FAILED.format("4–5 … i jeszcze 1 strona"),
        FAILED.format("4 … i jeszcze 3 strony"),
        FAILED.format("4 … i jeszcze 312 stron"),
    ]
    assert len(known[4]) > 1024 * 1024 and MORE in known[2]
    assert safe_warnings(known) == known


@pytest.mark.parametrize(
    "pages",
    [
        "2, /srv/obce/klucz",
        "2–41 … i jeszcze 312 stron /srv/obce",
        "2 … i jeszcze wiele stron",
        "2 … i jeszcze 3 plików",
        "2–",
        "2-41",
        "2–41,58",
        "… i jeszcze 3 strony",
        "2 … i jeszcze 3 strony, 9",
        "",
    ],
)
def test_safe_warnings_odrzuca_obcy_tekst_w_liscie_stron(pages: str) -> None:
    assert safe_warnings([IMAGE.format(pages), FAILED.format(pages)]) == [GENERIC_WARNING]
