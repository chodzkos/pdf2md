"""Zwarta lista numerów stron do komunikatów ostrzeżeń (#186).

Kolejne numery łączą się w zakresy, a lista dłuższa niż
:data:`PAGE_LIST_LIMIT` znaków kończy się liczbą pominiętych stron
(``… i jeszcze 312 stron``). Dzięki temu ostrzeżenie o tysiącach stron mieści się
w odpowiedzi API, w bazie zadań i na ekranie.

Ten sam zapis rozpoznaje ``service/safe_warnings.py`` — zmiana formatu wymaga zmiany szablonu.
Moduł korzysta wyłącznie z biblioteki standardowej.
"""

from __future__ import annotations

from collections.abc import Iterable

__all__ = ["PAGE_LIST_LIMIT", "RANGE_DASH", "format_page_numbers", "pages_word"]

#: Najwięcej znaków listy stron w ostrzeżeniu, razem z końcówką o pominiętych stronach.
PAGE_LIST_LIMIT = 200
#: Znak między początkiem a końcem zakresu: półpauza (U+2013), nie łącznik.
RANGE_DASH = "–"  # noqa: RUF001


def pages_word(count: int) -> str:
    """Odmiana słowa „strona” po liczebniku: 1 strona, 2 strony, 5 stron, 12 stron, 22 strony."""
    if count == 1:
        return "strona"
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return "strony"
    return "stron"


def format_page_numbers(pages: Iterable[int]) -> str:
    """Numery stron rosnąco, bez powtórzeń, z zakresami; najwyżej :data:`PAGE_LIST_LIMIT` znaków.

    Lista mieszcząca się w limicie wraca w całości. Dłuższa zawiera tyle pełnych zakresów od
    początku, ile mieści się razem z końcówką ``… i jeszcze N stron``, gdzie N to liczba
    pominiętych stron (nie zakresów). Pierwszy zakres jest pokazywany zawsze.
    """
    numbers = sorted(set(pages))
    head = shortened = ""
    index = 0
    while index < len(numbers):
        first = last = numbers[index]
        index += 1
        while index < len(numbers) and numbers[index] == last + 1:
            last = numbers[index]
            index += 1
        part = str(first) if first == last else f"{first}{RANGE_DASH}{last}"
        head = f"{head}, {part}" if head else part
        if len(head) > PAGE_LIST_LIMIT:
            return shortened

        # Zapamiętuj wersję z licznikiem, ale nie skracaj, dopóki całość może się zmieścić.
        omitted = len(numbers) - index
        candidate = f"{head} … i jeszcze {omitted} {pages_word(omitted)}"
        if len(candidate) <= PAGE_LIST_LIMIT:
            shortened = candidate
    return head
