"""Testy miar jakości (E04): normalizacja, błąd znakowy, trafność polskich znaków.

Każdy oczekiwany wynik policzono ręcznie (rachunek w komentarzu przy przypadku).
"""

from __future__ import annotations

import sys

import pytest

pytest.importorskip("rapidfuzz")

from pdf2md.core import quality
from pdf2md.core.quality import (
    POLISH_CHARS,
    CharScore,
    MissingDependencyError,
    character_error_rate,
    normalize_text,
    polish_char_accuracy,
    require_rapidfuzz,
    score_text,
    total_score,
)

#: 17 znaków: „Zażółć" (6) + spacja + „gęślą" (5) + spacja + „jaźń" (4).
PANGRAM = "Zażółć gęślą jaźń"


# ── normalizacja ─────────────────────────────────────────────────────────────


def test_polish_chars_are_the_18_diacritics() -> None:
    assert set(POLISH_CHARS) == set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
    assert len(POLISH_CHARS) == 18


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Białe znaki: każdy ciąg (spacje, tabulatory, nowe wiersze) → jedna spacja, bez brzegów.
        ("  Ala\tma\n\n kota  ", "Ala ma kota"),
        # Unicode NFC: „e" + łączący ogonek (U+0328) → jedno „ę".
        ("gęś", "gęś"),
        # Typografia: cudzysłowy → ", półpauza/pauza/minus → -, wielokropek → ..., ligatura fi.
        ("„Cytat” \u2013 tak… ﬁlm — \u2212", '"Cytat" - tak... film - -'),
        ("«Ja» \u201aty\u2018 \u2019on\u2019", "\"Ja\" 'ty' 'on'"),
        # Twarda spacja i spacje typograficzne → zwykła spacja; miękki dywiz znika.
        ("a\u00a0b\u2009c\u202fd wy\u00adraz", "a b c d wyraz"),
        # Przeniesienie wyrazu na końcu wiersza (mała litera dalej) jest scalane…
        ("wyra-\nzu", "wyrazu"),
        ("zło-  \n  ty", "złoty"),
        # …ale nie myślnik między wyrazami ani dywiz przed wielką literą.
        ("Norstead - a ileż", "Norstead - a ileż"),
        ("High-\nHallack", "High- Hallack"),
        # Wielkość liter zostaje.
        ("ŻÓŁW żółw", "ŻÓŁW żółw"),
    ],
)
def test_normalize_text_plain(raw: str, expected: str) -> None:
    assert normalize_text(raw) == expected


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("# Tytuł\n\n**Zażółć** _gęślą_ jaźń", "Tytuł Zażółć gęślą jaźń"),
        ("## Rozdział\n\n> cytat\n\n***mocno*** i __też__ `kod`", "Rozdział cytat mocno i też kod"),
        ("[Odnośnik](https://example.invalid/x) i ![obraz](a.png) koniec", "Odnośnik i koniec"),
        ("akapit\n\n-----\n\n<!-- komentarz -->\ndalej", "akapit dalej"),
        # Dialog zaczynający się od myślnika nie jest znacznikiem do usunięcia.
        ("- Pytacie o tamtą?", "- Pytacie o tamtą?"),
        # Pojedyncze podkreślenie wewnątrz słowa zostaje.
        ("nazwa_pliku", "nazwa_pliku"),
    ],
)
def test_normalize_text_strips_markdown_markup(markdown: str, expected: str) -> None:
    assert normalize_text(markdown, markdown=True) == expected


@pytest.mark.parametrize(
    "broken",
    [
        "zło-\nżony",  # twardy dywiz, LF
        "zło-\r\nżony",  # twardy dywiz, CRLF (wzorzec .txt z Windows)
        "zło\N{SOFT HYPHEN}\nżony",  # miękki dywiz U+00AD na końcu wiersza, LF
    ],
    ids=["hard-lf", "hard-crlf", "soft-lf"],
)
def test_line_end_hyphenation_joined_for_any_line_ending_and_hyphen(broken: str) -> None:
    # Każdy wariant to ten sam wyraz przeniesiony do następnego wiersza → „złożony”.
    assert normalize_text(broken) == "złożony"
    assert normalize_text(broken, markdown=True) == "złożony"
    # Hipoteza i wzorzec w dowolnej z postaci: 0 edycji na 7 znaków.
    assert score_text(broken, "złożony").cer == 0.0
    assert score_text("złożony", broken).cer == 0.0


def test_normalize_text_plain_keeps_markdown_characters() -> None:
    # Wzorzec to zwykły tekst — bez markdown=True gwiazdki i krzyżyki są treścią.
    assert normalize_text("# 5 * 3") == "# 5 * 3"


# ── błąd znakowy (CER) ──────────────────────────────────────────────────────


def test_cer_identical_is_zero() -> None:
    assert character_error_rate(PANGRAM, PANGRAM) == 0.0


def test_cer_all_diacritics_lost() -> None:
    # 9 podstawień (ż ó ł ć ę ś ą ź ń → z o l c e s a z n) / 17 znaków wzorca.
    assert character_error_rate("Zazolc gesla jazn", PANGRAM) == pytest.approx(9 / 17)


def test_cer_single_substitution() -> None:
    # ą → a: 1 / 17.
    assert character_error_rate("Zażółć gęśla jaźń", PANGRAM) == pytest.approx(1 / 17)


def test_cer_insertion_and_deletion() -> None:
    assert character_error_rate("kota", "kot") == pytest.approx(1 / 3)  # 1 wstawienie / 3
    assert character_error_rate("kot", "kota") == pytest.approx(1 / 4)  # 1 usunięcie / 4


def test_cer_can_exceed_one_for_hallucinated_text() -> None:
    # 4 wstawienia („cdef") / 2 znaki wzorca = 200%.
    assert character_error_rate("abcdef", "ab") == pytest.approx(2.0)


def test_cer_empty_hypothesis_is_one() -> None:
    assert character_error_rate("", "łąka") == 1.0  # 4 usunięcia / 4


def test_cer_empty_reference_is_rejected() -> None:
    with pytest.raises(ValueError, match="wzorzec"):
        character_error_rate("cokolwiek", "")


# ── trafność polskich znaków ────────────────────────────────────────────────


def test_polish_accuracy_all_lost() -> None:
    # 9 polskich znaków we wzorcu, żaden nie przetrwał.
    assert polish_char_accuracy("Zazolc gesla jazn", PANGRAM) == 0.0


def test_polish_accuracy_one_lost() -> None:
    # ą → a: 8 z 9 polskich znaków na swoim miejscu.
    assert polish_char_accuracy("Zażółć gęśla jaźń", PANGRAM) == pytest.approx(8 / 9)


def test_polish_accuracy_ignores_errors_outside_polish_chars() -> None:
    # „Z" → „S" to błąd znakowy, ale nie dotyka polskich znaków: 9/9.
    assert polish_char_accuracy("Sażółć gęślą jaźń", PANGRAM) == 1.0
    assert character_error_rate("Sażółć gęślą jaźń", PANGRAM) == pytest.approx(1 / 17)


def test_polish_accuracy_survives_shift_from_insertion() -> None:
    # Wstawienie na początku przesuwa tekst; wyrównanie nadal widzi 9/9 polskich znaków.
    assert polish_char_accuracy("xxZażółć gęślą jaźń", PANGRAM) == 1.0


def test_polish_accuracy_empty_hypothesis() -> None:
    assert polish_char_accuracy("", "łąka") == 0.0  # 0 z 2 (ł, ą)


def test_polish_accuracy_not_applicable_without_polish_chars() -> None:
    assert polish_char_accuracy("abc", "abd") is None


# ── wynik łączny ────────────────────────────────────────────────────────────


def test_score_text_normalizes_markdown_hypothesis_and_plain_reference() -> None:
    score = score_text("# Zażółć\n\n**gęślą** jaźń\n", f"  {PANGRAM}\n\n")

    assert score == CharScore(ref_chars=17, edit_distance=0, polish_total=9, polish_correct=9)
    assert score.cer == 0.0
    assert score.polish_accuracy == 1.0


def test_score_text_counts() -> None:
    score = score_text("Zażółć gęśla jaźń", PANGRAM)

    assert score == CharScore(ref_chars=17, edit_distance=1, polish_total=9, polish_correct=8)
    assert score.cer == pytest.approx(1 / 17)
    assert score.polish_accuracy == pytest.approx(8 / 9)


def test_total_score_is_micro_average() -> None:
    first = score_text("Zażółć gęśla jaźń", PANGRAM)  # 1/17, 8/9
    second = score_text("kot", "kota")  # 1/4, brak polskich znaków

    total = total_score([first, second])

    # (1 + 1) / (17 + 4) i 8 / 9 — średnia ważona długością, nie średnia procentów.
    assert total == CharScore(ref_chars=21, edit_distance=2, polish_total=9, polish_correct=8)
    assert total.cer == pytest.approx(2 / 21)
    assert total.polish_accuracy == pytest.approx(8 / 9)


def test_total_score_of_nothing_has_no_rates() -> None:
    total = total_score([])

    assert total == CharScore(ref_chars=0, edit_distance=0, polish_total=0, polish_correct=0)
    assert total.cer is None
    assert total.polish_accuracy is None


# ── zależność opcjonalna ────────────────────────────────────────────────────


def test_missing_rapidfuzz_gives_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "rapidfuzz", None)
    monkeypatch.setitem(sys.modules, "rapidfuzz.distance", None)
    monkeypatch.setattr(quality, "_levenshtein", None)

    with pytest.raises(MissingDependencyError, match=r"--extra bench"):
        require_rapidfuzz()
    with pytest.raises(MissingDependencyError):
        character_error_rate("a", "a")
