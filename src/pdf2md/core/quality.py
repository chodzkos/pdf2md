"""Miary jakości rozpoznanego tekstu na polskim (E04).

Trzy elementy, na których opiera się ``pdf2md bench``:

* :func:`normalize_text` — wspólna postać tekstu przed porównaniem (NFC, ujednolicona
  typografia, scalone przeniesienia wyrazów, jedna spacja zamiast każdego ciągu białych
  znaków; dla wyniku silnika dodatkowo zdjęte znaczniki Markdown);
* :func:`character_error_rate` — błąd znakowy (CER): odległość Levenshteina między
  hipotezą a wzorcem podzielona przez długość wzorca. Może przekroczyć 100% — np. gdy model
  dopisuje zmyślony tekst;
* :func:`polish_char_accuracy` — trafność polskich znaków: jaka część znaków
  ``ąćęłńóśźż`` (i wielkich) wzorca ma w wyrównaniu Levenshteina identyczny odpowiednik
  w hipotezie.

Odległość i wyrównanie liczy ``rapidfuzz`` z dodatku ``bench`` — importowany leniwie, więc
sama normalizacja działa bez niego.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

#: Polskie litery diakrytyczne (małe i wielkie) — podstawa trafności polskich znaków.
POLISH_CHARS = "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ"
_POLISH = frozenset(POLISH_CHARS)

INSTALL_HINT = (
    "Pomiar jakości wymaga dodatku bench (rapidfuzz): uv sync --extra bench "
    "albo pip install 'pdf2md[bench]'."
)

#: Ujednolicenie typografii: różne cudzysłowy, kreski, spacje i ligatury → jedna postać.
_TYPOGRAPHY = str.maketrans(
    {
        "„": '"',  # „
        "”": '"',  # ”
        "“": '"',  # “
        "«": '"',  # «
        "»": '"',  # »
        "\u201a": "'",
        "\u2018": "'",
        "\u2019": "'",
        "\u2010": "-",  # dywiz
        "\u2011": "-",  # dywiz nierozdzielający
        "\u2012": "-",  # kreska cyfrowa
        "\u2013": "-",  # półpauza
        "—": "-",  # pauza
        "\u2212": "-",  # minus
        "…": "...",  # wielokropek
        "\u00ad": "",  # miękki dywiz
        "\u00a0": " ",  # twarda spacja
        "\u2007": " ",
        "\u2009": " ",
        "\u200a": " ",
        "\u202f": " ",
        "\u200b": "",  # spacja zerowej szerokości
        "\ufeff": "",  # BOM
        "ﬀ": "ff",
        "ﬁ": "fi",
        "ﬂ": "fl",
        "ﬃ": "ffi",
        "ﬄ": "ffl",
        "ﬅ": "st",
        "ﬆ": "st",
    }
)

#: Końce wierszy Windows (CRLF) i stare Mac (CR) → LF, zanim zadziała reguła przeniesień.
_LINE_END_RE = re.compile(r"\r\n?")
#: Miękki dywiz na końcu wiersza to zawsze przeniesienie — scalany, zanim typografia go usunie.
_SOFT_HYPHENATION_RE = re.compile("\N{SOFT HYPHEN}" + r"[ \t]*\n\s*")
#: Przeniesienie wyrazu: litera, dywiz na końcu wiersza, dalszy ciąg od małej litery.
_HYPHENATION_RE = re.compile(r"(\w)-[ \t]*\n\s*(?=[a-ząćęłńóśźż])")
_WHITESPACE_RE = re.compile(r"\s+")

# Znaczniki Markdown zdejmowane z wyniku silnika (wzorzec .txt jest zwykłym tekstem).
_MD_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_RULE_RE = re.compile(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$", re.MULTILINE)
_MD_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)
_MD_QUOTE_RE = re.compile(r"^[ \t]{0,3}>[ \t]?", re.MULTILINE)
_MD_EMPHASIS_RE = re.compile(r"(?<![\w*])(\*{1,3}|_{1,3})(?=\S)(.+?)(?<=\S)\1(?![\w*])", re.DOTALL)
_MD_CODE_RE = re.compile(r"`+")


class MissingDependencyError(RuntimeError):
    """Brak opcjonalnej zależności pomiaru (``rapidfuzz`` z dodatku ``bench``)."""


_levenshtein: Any = None


def require_rapidfuzz() -> Any:
    """Zwraca ``rapidfuzz.distance.Levenshtein``; bez dodatku ``bench`` — czytelny błąd."""
    global _levenshtein
    if _levenshtein is None:
        try:
            from rapidfuzz.distance import Levenshtein
        except ImportError as exc:
            raise MissingDependencyError(INSTALL_HINT) from exc
        _levenshtein = Levenshtein
    return _levenshtein


def _strip_markdown(text: str) -> str:
    text = _MD_COMMENT_RE.sub(" ", text)
    text = _MD_IMAGE_RE.sub(" ", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _MD_RULE_RE.sub(" ", text)
    text = _MD_HEADING_RE.sub("", text)
    text = _MD_QUOTE_RE.sub("", text)
    previous = None
    while previous != text:  # zagnieżdżenia: ***x***, **_x_**
        previous = text
        text = _MD_EMPHASIS_RE.sub(r"\2", text)
    return _MD_CODE_RE.sub("", text)


def normalize_text(text: str, *, markdown: bool = False) -> str:
    """Sprowadza tekst do postaci porównywalnej znak po znaku.

    Kolejno: końce wierszy CRLF/CR → LF; scalenie przeniesienia z miękkim dywizem na końcu
    wiersza (``wyra\\u00ad\\nzu`` → ``wyrazu``); Unicode NFC; ujednolicenie typografii
    (cudzysłowy → ``"``/``'``, kreski i minus
    → ``-``, wielokropek → ``...``, ligatury → litery, twarde i wąskie spacje → spacja,
    miękki dywiz i znaki zerowej szerokości usunięte); przy ``markdown=True`` zdjęcie
    znaczników Markdown (nagłówki ``#``, cytaty ``>``, wyróżnienia ``*``/``_``, kod ``` ` ```,
    odnośniki → ich tekst, obrazy, linie poziome, komentarze HTML); scalenie przeniesień
    wyrazów (``wyra-\\nzu`` → ``wyrazu``, tylko gdy dalej jest mała litera); każdy ciąg
    białych znaków → jedna spacja, bez spacji na brzegach. Wielkość liter i interpunkcja
    zostają bez zmian.
    """
    text = _SOFT_HYPHENATION_RE.sub("", _LINE_END_RE.sub("\n", text))
    text = unicodedata.normalize("NFC", text).translate(_TYPOGRAPHY)
    if markdown:
        text = _strip_markdown(text)
    text = _HYPHENATION_RE.sub(r"\1", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def _check_reference(reference: str) -> None:
    if not reference:
        raise ValueError("Pusty wzorzec — błędu znakowego nie da się policzyć.")


def _distance(hypothesis: str, reference: str) -> int:
    return int(require_rapidfuzz().distance(reference, hypothesis))


def _polish_counts(hypothesis: str, reference: str) -> tuple[int, int]:
    """(liczba polskich znaków wzorca, liczba zachowanych w wyrównaniu)."""
    total = sum(1 for char in reference if char in _POLISH)
    if not total:
        return 0, 0
    correct = 0
    for opcode in require_rapidfuzz().opcodes(reference, hypothesis):
        if opcode.tag == "equal":
            segment = reference[opcode.src_start : opcode.src_end]
            correct += sum(1 for char in segment if char in _POLISH)
    return total, correct


def character_error_rate(hypothesis: str, reference: str) -> float:
    """Błąd znakowy: odległość Levenshteina / długość wzorca (teksty już znormalizowane).

    Raises:
        ValueError: Pusty wzorzec.
        MissingDependencyError: Brak ``rapidfuzz`` (dodatek ``bench``).
    """
    require_rapidfuzz()
    _check_reference(reference)
    return _distance(hypothesis, reference) / len(reference)


def polish_char_accuracy(hypothesis: str, reference: str) -> float | None:
    """Odsetek polskich znaków wzorca zachowanych w hipotezie; ``None`` — wzorzec ich nie ma."""
    total, correct = _polish_counts(hypothesis, reference)
    return correct / total if total else None


@dataclass(frozen=True)
class CharScore:
    """Liczniki pomiaru jednego dokumentu (albo sumy dokumentów)."""

    ref_chars: int
    edit_distance: int
    polish_total: int
    polish_correct: int

    @property
    def cer(self) -> float | None:
        """Błąd znakowy; ``None``, gdy nic nie zmierzono."""
        return self.edit_distance / self.ref_chars if self.ref_chars else None

    @property
    def polish_accuracy(self) -> float | None:
        """Trafność polskich znaków; ``None``, gdy wzorzec ich nie zawiera."""
        return self.polish_correct / self.polish_total if self.polish_total else None


def score_text(markdown: str, reference: str) -> CharScore:
    """Mierzy wynik silnika (Markdown) względem wzorca (zwykły tekst) po normalizacji.

    Raises:
        ValueError: Wzorzec po normalizacji jest pusty.
        MissingDependencyError: Brak ``rapidfuzz`` (dodatek ``bench``).
    """
    require_rapidfuzz()
    hypothesis = normalize_text(markdown, markdown=True)
    expected = normalize_text(reference)
    _check_reference(expected)
    polish_total, polish_correct = _polish_counts(hypothesis, expected)
    return CharScore(
        ref_chars=len(expected),
        edit_distance=_distance(hypothesis, expected),
        polish_total=polish_total,
        polish_correct=polish_correct,
    )


def total_score(scores: Iterable[CharScore]) -> CharScore:
    """Suma liczników — miary łączne ważone długością wzorca (nie średnia procentów)."""
    ref_chars = edit_distance = polish_total = polish_correct = 0
    for score in scores:
        ref_chars += score.ref_chars
        edit_distance += score.edit_distance
        polish_total += score.polish_total
        polish_correct += score.polish_correct
    return CharScore(ref_chars, edit_distance, polish_total, polish_correct)
