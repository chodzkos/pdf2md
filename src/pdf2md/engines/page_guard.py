"""Strażnik strony VLM-OCR — czyste funkcje, bez sieci, modeli i stanu.

Dwie warstwy kontroli pojedynczej strony zwróconej przez endpoint zgodny z OpenAI
(`/v1/chat/completions`):

1. `completion_text()` — czy odpowiedź HTTP jest kompletna i poprawna składniowo
   (ucięcie limitem tokenów, filtr treści, nieznany `finish_reason`, zniekształcony JSON).
2. `check_page_text()` / `find_repeated_span()` — czy tekst strony nie wpadł w pętlę
   (ten sam długi fragment powtórzony wiele razy z rzędu).

LIMIT: ten moduł nie zna obrazu strony. Płynny, zmyślony tekst bez powtórzeń przechodzi —
tego nie da się wykryć z samego tekstu. Zachowawczą kontrolę długich fragmentów z ramką
`<|det|>` względem renderu strony (tylko ostrzeżenie) robi `page_image_check`.

Koszt wykrywania pętli jest ograniczony: O(n · MAX_UNIT_TOKENS) porównań liczb całkowitych
na poziomie słów i O(m · MAX_UNIT_CHARS) na poziomie znaków (tylko w długich ciągach bez
spacji), przy czym analizowany tekst jest przycinany do `MAX_SCAN_CHARS`. Pamięć: O(n).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

# ── powody odrzucenia (stałe, trafiają do logów/raportu) ─────────────────────

REASON_TOKEN_LIMIT = "token_limit"
REASON_FILTERED = "content_filter"
REASON_INCOMPLETE = "incomplete"
REASON_MALFORMED = "malformed_response"
REASON_REPETITION = "repetition"

#: Powody, przy których ponowienie żądania ma sens (inny los próbkowania / większy limit).
_RETRYABLE = frozenset({REASON_TOKEN_LIMIT, REASON_INCOMPLETE, REASON_REPETITION})

#: `finish_reason` oznaczające normalne zakończenie. `None` — część serwerów pola nie wysyła;
#: ucięcie wtedy wykrywa porównanie `usage.completion_tokens` z `max_tokens`.
_OK_FINISH = frozenset({"stop", None})

# ── progi wykrywania pętli ───────────────────────────────────────────────────

#: Minimalna łączna długość (znaki) powtarzającego się obszaru, by uznać go za pętlę.
MIN_REPEAT_CHARS = 300
#: Minimalna liczba kolejnych kopii jednostki (2 kopie bywają legalne, np. powtórzony nagłówek).
MIN_COPIES = 3
#: Najdłuższa sprawdzana jednostka powtórzenia w słowach (ogranicza koszt CPU).
MAX_UNIT_TOKENS = 64
#: Najdłuższa sprawdzana jednostka powtórzenia w znakach wewnątrz ciągu bez spacji.
MAX_UNIT_CHARS = 64
#: Górny limit analizowanego tekstu; dłuższy tekst jest sprawdzany od końca, bo pętla
#: degeneracji trwa zwykle aż do końca generowania.
MAX_SCAN_CHARS = 200_000
#: Najdłuższy zwracany (do logów) fragment jednostki.
_MAX_REPORTED_CHARS = 500

_TOKEN_RE = re.compile(r"\S+")


class PageRejected(Exception):  # noqa: N818 — wynik kontroli strony, nie błąd programu
    """Strona odrzucona przez strażnika.

    `reason` to jedna ze stałych `REASON_*`; `retryable` mówi, czy ponowne żądanie ma sens.
    """

    def __init__(self, reason: str, detail: str = "", *, retryable: bool | None = None) -> None:
        self.reason = reason
        self.detail = detail
        self.retryable = reason in _RETRYABLE if retryable is None else retryable
        super().__init__(f"{reason}: {detail}" if detail else reason)


# ── odpowiedź HTTP ───────────────────────────────────────────────────────────


def _malformed(detail: str) -> PageRejected:
    return PageRejected(REASON_MALFORMED, detail)


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                raise _malformed("część treści nie jest obiektem")
            if part.get("type") != "text":
                continue  # np. image_url — nie jest tekstem strony
            text = part.get("text")
            if not isinstance(text, str):
                raise _malformed("część tekstowa bez pola text")
            pieces.append(text)
        return "".join(pieces)
    raise _malformed(f"nieobsługiwany typ content: {type(content).__name__}")


def completion_text(data: Any, max_tokens: int | None = None) -> str:
    """Zwróć tekst strony z odpowiedzi chat/completions albo rzuć `PageRejected`.

    Pusty tekst jest dopuszczalny (pusta strona skanu) — pusty cały wynik łapie osobna kontrola.
    """
    if not isinstance(data, dict):
        raise _malformed("odpowiedź nie jest obiektem JSON")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise _malformed("brak choices")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise _malformed("choices[0] nie jest obiektem")

    finish = choice.get("finish_reason")
    if finish == "length":
        raise PageRejected(REASON_TOKEN_LIMIT, "finish_reason=length")
    if finish == "content_filter":
        raise PageRejected(REASON_FILTERED, "finish_reason=content_filter")
    if finish not in _OK_FINISH:
        raise PageRejected(REASON_INCOMPLETE, f"finish_reason={str(finish)[:40]!r}")

    usage = data.get("usage")
    if max_tokens is not None and isinstance(usage, dict):
        used = usage.get("completion_tokens")
        if isinstance(used, int) and not isinstance(used, bool) and used >= max_tokens:
            raise PageRejected(REASON_TOKEN_LIMIT, f"completion_tokens={used} >= {max_tokens}")

    message = choice.get("message")
    if not isinstance(message, dict):
        raise _malformed("brak message")
    return _content_to_text(message.get("content"))


# ── pętle powtórzeń ──────────────────────────────────────────────────────────


def _has_word_char(text: str) -> bool:
    """Jednostka z samych kropek, kresek, pionowych kresek itp. to szablon, nie pętla."""
    return any(ch.isalnum() for ch in text)


def _find_periodic(
    items: Sequence[object],
    max_period: int,
    span_chars: Callable[[int, int], int],
    unit_text: Callable[[int, int], str],
) -> str | None:
    """Najmniejszy okres `p`, dla którego `items` ma tandemowe powtórzenie spełniające progi.

    `span_chars(i, j)` — długość w znakach obszaru elementów i..j (włącznie);
    `unit_text(i, p)` — tekst jednej kopii jednostki zaczynającej się od elementu i.
    """
    n = len(items)
    for p in range(1, min(max_period, n // MIN_COPIES) + 1):
        run = 0
        # run = liczba kolejnych pozycji i, dla których items[i] == items[i + p]
        for i in range(n - p + 1):
            if i < n - p and items[i] == items[i + p]:
                run += 1
                continue
            if run:
                first = i - run
                if (run + p) // p >= MIN_COPIES:
                    last = i + p - 1
                    if span_chars(first, last) >= MIN_REPEAT_CHARS:
                        unit = unit_text(first, p)
                        if _has_word_char(unit):
                            return unit[:_MAX_REPORTED_CHARS]
                run = 0
    return None


def find_repeated_span(text: str) -> str | None:
    """Zwróć jedną kopię długo powtarzanego fragmentu albo None.

    Pętla = co najmniej `MIN_COPIES` kolejnych kopii tej samej jednostki (do `MAX_UNIT_TOKENS`
    słów, a w ciągach bez spacji do `MAX_UNIT_CHARS` znaków), łącznie ≥ `MIN_REPEAT_CHARS`
    znaków, przy czym jednostka zawiera litery/cyfry (kropki spisu treści, puste tabele
    i linie formularza nie są pętlą).
    """
    if len(text) > MAX_SCAN_CHARS:
        text = text[-MAX_SCAN_CHARS:]

    matches = list(_TOKEN_RE.finditer(text))
    starts = [m.start() for m in matches]
    ends = [m.end() for m in matches]
    interned: dict[str, int] = {}
    ids = [interned.setdefault(m.group(), len(interned)) for m in matches]
    del matches, interned

    found = _find_periodic(
        ids,
        MAX_UNIT_TOKENS,
        lambda i, j: ends[j] - starts[i],
        lambda i, p: text[starts[i] : ends[i + p - 1]],
    )
    if found is not None:
        return found

    # Pętle bez spacji (ciąg tej samej sylaby/znaku) — tylko długie tokeny.
    for start, end in zip(starts, ends, strict=True):
        if end - start < MIN_REPEAT_CHARS:
            continue
        token = text[start:end]
        found = _find_periodic(
            token,
            MAX_UNIT_CHARS,
            lambda i, j: j - i + 1,
            lambda i, p: token[i : i + p],  # noqa: B023 — wywołanie synchroniczne
        )
        if found is not None:
            return found
    return None


def check_page_text(text: str) -> None:
    """Rzuć `PageRejected(REASON_REPETITION)`, gdy tekst strony zawiera pętlę powtórzeń."""
    span = find_repeated_span(text)
    if span is not None:
        # Bez cytatu: szczegół trafia do ostrzeżeń, `--json`, dziennika i `ocr_json/`, a treść
        # strony może być prywatna. Podajemy tylko długość powtarzanej jednostki.
        raise PageRejected(
            REASON_REPETITION,
            f"jednostka {len(span)} znaków powtórzona co najmniej {MIN_COPIES} razy",
        )
