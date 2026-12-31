"""Strażnik strony VLM-OCR i czyszczenie wyniku — czyste funkcje, bez sieci i modeli.

WSZYSTKIE przykłady w tym pliku są SYNTETYCZNE: zbudowane w kodzie testu z publicznych,
wymyślonych zdań. To NIE są nagrane odpowiedzi modeli z dodatku C (`docs/ROADMAP_V2.md`) —
te nagrania są prywatne, nie trafiły do repozytorium i nie były tu używane. Testy na nagraniach
dopisze właściciel (zob. `docs/ENGINES.md`, sekcja „VLM-endpoint: straznik strony”).
"""

from __future__ import annotations

from typing import Any

import pytest

from pdf2md.engines.page_guard import (
    REASON_FILTERED,
    REASON_INCOMPLETE,
    REASON_MALFORMED,
    REASON_REPETITION,
    REASON_TOKEN_LIMIT,
    PageRejected,
    check_page_text,
    completion_text,
    find_repeated_span,
)
from pdf2md.engines.vlm_cleanup import (
    clean_page,
    html_to_markdown,
    strip_empty_think,
    strip_grounding,
)

# ── syntetyczne odpowiedzi (NIE nagrania z dodatku C) ────────────────────────

SYNTH_SENTENCE = "Synteza: rozdział pierwszy opisuje drogę z Krakowa do Gdańska nocą. "
#: Syntetyczna pętla: to samo długie zdanie powtórzone wiele razy z rzędu.
SYNTH_LOOP = "# Rozdział 1\n\nWstęp do testu.\n\n" + SYNTH_SENTENCE * 25
#: Syntetyczna pętla krótkiej frazy (każda kopia krótka, razem długi fragment).
SYNTH_SHORT_LOOP = "Początek strony. " + "i tak dalej, " * 80
#: Syntetyczna pętla bez spacji (np. ciąg tego samego znaku/sylaby).
SYNTH_CHAR_LOOP = "Tekst strony.\n\n" + "ąę" * 400
#: Syntetyczny „zmyślony” akapit: płynny, bez powtórzeń — strażnik go NIE wykrywa (limit).
SYNTH_INVENTED = (
    "Według kroniki miejskiej most nad rzeką otwarto w roku tysiąc osiemset dwunastym, "
    "a uroczystość prowadził burmistrz w towarzystwie orkiestry strażackiej. "
    "Kronikarz dodaje, że tego dnia padał śnieg i sprzedano wszystkie obwarzanki."
)


def _completion(
    content: Any,
    finish_reason: str | None = "stop",
    completion_tokens: int | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ]
    }
    if completion_tokens is not None:
        data["usage"] = {"completion_tokens": completion_tokens}
    return data


# ── odpowiedź HTTP: niepełna, odfiltrowana, zniekształcona ──────────────────


def test_completion_text_returns_content() -> None:
    assert completion_text(_completion("# Strona\n\ntekst")) == "# Strona\n\ntekst"


def test_completion_text_joins_text_parts() -> None:
    parts = [
        {"type": "text", "text": "Ala "},
        {"type": "image_url"},
        {"type": "text", "text": "ma"},
    ]
    assert completion_text(_completion(parts)) == "Ala ma"


def test_finish_reason_length_is_token_limit_and_retryable() -> None:
    with pytest.raises(PageRejected) as info:
        completion_text(_completion("ucięty tekst", finish_reason="length"))
    assert info.value.reason == REASON_TOKEN_LIMIT
    assert info.value.retryable is True


def test_reaching_max_tokens_in_usage_is_token_limit() -> None:
    """Serwer bez finish_reason=length, ale zużył cały limit → strona ucięta."""
    with pytest.raises(PageRejected) as info:
        completion_text(_completion("tekst", completion_tokens=512), max_tokens=512)
    assert info.value.reason == REASON_TOKEN_LIMIT


def test_usage_below_max_tokens_is_accepted() -> None:
    assert completion_text(_completion("tekst", completion_tokens=511), max_tokens=512) == "tekst"


def test_content_filter_is_rejected_without_retry() -> None:
    with pytest.raises(PageRejected) as info:
        completion_text(_completion("", finish_reason="content_filter"))
    assert info.value.reason == REASON_FILTERED
    assert info.value.retryable is False


def test_unknown_finish_reason_is_incomplete() -> None:
    with pytest.raises(PageRejected) as info:
        completion_text(_completion("tekst", finish_reason="abort"))
    assert info.value.reason == REASON_INCOMPLETE
    assert info.value.retryable is True


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"choices": []},
        {"choices": "x"},
        {"choices": [None]},
        {"choices": [{"message": None}]},
        _completion(None),
        _completion(42),
        _completion([{"type": "text", "text": None}]),
        _completion(["gołe-słowo"]),
        [],
    ],
    ids=[
        "brak-choices",
        "puste-choices",
        "choices-napis",
        "choice-none",
        "message-none",
        "content-none",
        "content-liczba",
        "czesc-bez-tekstu",
        "czesc-nie-obiekt",
        "lista-zamiast-obiektu",
    ],
)
def test_malformed_response_is_rejected(data: Any) -> None:
    with pytest.raises(PageRejected) as info:
        completion_text(data)
    assert info.value.reason == REASON_MALFORMED
    assert info.value.retryable is False


def test_empty_content_is_a_blank_page_not_an_error() -> None:
    """Pusta strona skanu jest dopuszczalna; pusty CAŁY wynik łapie E02 (empty_output)."""
    assert completion_text(_completion("")) == ""


# ── powtarzające się długie fragmenty ───────────────────────────────────────


def test_synthetic_long_sentence_loop_is_detected() -> None:
    span = find_repeated_span(SYNTH_LOOP)
    assert span is not None
    assert "Krakowa" in span
    with pytest.raises(PageRejected) as info:
        check_page_text(SYNTH_LOOP)
    assert info.value.reason == REASON_REPETITION
    assert info.value.retryable is True


def test_synthetic_short_phrase_loop_is_detected() -> None:
    assert find_repeated_span(SYNTH_SHORT_LOOP) is not None


def test_synthetic_loop_without_spaces_is_detected() -> None:
    assert find_repeated_span(SYNTH_CHAR_LOOP) is not None


@pytest.mark.parametrize(
    "text",
    [
        "Ala ma kota. Ala ma kota. Ala ma kota.",  # krótkie powtórzenie — dopuszczalne
        "Spis treści\n\nRozdział 1 " + "." * 80 + " 7\n\nRozdział 2 " + "." * 80 + " 19",
        "| A | B | C |\n| --- | --- | --- |\n" + "|  |  |  |\n" * 12,  # pusty formularz
        "bardzo, bardzo, bardzo dawno temu " * 2,
        "Imię: ____________\nNazwisko: ____________\nAdres: ____________",
        SYNTH_SENTENCE * 2,  # dwa razy to samo długie zdanie — jeszcze nie pętla
    ],
    ids=["krotkie-zdanie-x3", "kropki-spisu", "pusta-tabela", "bardzo-x6", "formularz", "x2"],
)
def test_legitimate_repetition_is_not_flagged(text: str) -> None:
    assert find_repeated_span(text) is None
    check_page_text(text)  # nie rzuca


def test_fluent_invented_text_is_not_detected_documented_limit() -> None:
    """LIMIT (udokumentowany): płynny zmyślony tekst bez powtórzeń przechodzi przez strażnika.

    Strażnik nie zna obrazu strony, więc nie odróżni zmyślenia od prawdziwego tekstu.
    Test pilnuje, żeby dokumentacja nie obiecywała więcej, niż kod robi.
    """
    assert find_repeated_span(SYNTH_INVENTED) is None
    check_page_text(SYNTH_INVENTED)


def test_repetition_check_is_fast_on_long_page() -> None:
    """Długa strona bez pętli (ok. 4000 różnych słów) — sprawdzenie bez długiego liczenia."""
    import time

    text = " ".join(f"słowo{i}" for i in range(4000))
    start = time.monotonic()
    assert find_repeated_span(text) is None
    assert time.monotonic() - start < 5.0


# ── czyszczenie: <|det|>, pusty <think>, HTML Chandry ─────────────────────────


def test_strip_grounding_removes_det_and_its_ref_label() -> None:
    raw = (
        "<|ref|>title<|/ref|><|det|>[[12, 30, 400, 60]]<|/det|>\n# Tytuł\n\n"
        "<|ref|>text<|/ref|><|det|>[[12, 80, 590, 300]]<|/det|>\nTreść akapitu.\n"
        "Zwykły <|det|>[[1,2,3,4]]<|/det|>tekst."
    )
    cleaned = strip_grounding(raw)
    assert "<|det|>" not in cleaned and "<|/det|>" not in cleaned
    assert "<|ref|>" not in cleaned
    assert "title" not in cleaned
    assert "# Tytuł" in cleaned
    assert "Treść akapitu." in cleaned
    assert "Zwykły tekst." in cleaned


def test_strip_grounding_keeps_ref_text_without_det() -> None:
    """<|ref|> bez <|det|> to nie etykieta bloku — tekst zostaje (bez znaczników)."""
    assert strip_grounding("Patrz <|ref|>rycina 3<|/ref|>.") == "Patrz rycina 3."


def test_strip_empty_think_only() -> None:
    assert strip_empty_think("<think>\n\n</think>\n\nTekst strony.") == "Tekst strony."
    assert strip_empty_think("<think></think>Tekst") == "Tekst"
    kept = "<think>rozumowanie</think>Tekst"
    assert strip_empty_think(kept) == kept


def test_html_to_markdown_blocks_preserve_text() -> None:
    html = (
        '<div data-bbox="0 0 10 10" data-label="Section-Header"><h1>Rozdział I</h1></div>'
        '<div data-label="Text"><p>Pierwszy <b>akapit</b> z <i>wyróżnieniem</i>.</p></div>'
        "<p>Drugi akapit,<br>nowa linia.</p>"
        "<ul><li>jeden</li><li>dwa</li></ul>"
        "<ol><li>pierwszy</li><li>drugi</li></ol>"
        "<h3>Podrozdział</h3>"
        "<p>Zażółć gęślą jaźń &amp; &quot;cytat&quot; — a &lt; b.</p>"
    )
    md = html_to_markdown(html)
    assert "# Rozdział I" in md
    assert "Pierwszy akapit z wyróżnieniem." in md
    assert "Drugi akapit,\nnowa linia." in md
    assert "- jeden\n- dwa" in md
    assert "1. pierwszy\n2. drugi" in md
    assert "### Podrozdział" in md
    assert 'Zażółć gęślą jaźń & "cytat" — a < b.' in md
    assert "<" not in md.replace("a < b", "")
    assert "data-bbox" not in md


def test_html_table_becomes_markdown_table() -> None:
    html = (
        "<table><tr><th>Rok</th><th>Wartość</th></tr>"
        "<tr><td>2024</td><td>1 | 2</td></tr><tr><td>2025</td><td>3</td></tr></table>"
    )
    md = html_to_markdown(html)
    assert "| Rok | Wartość |" in md
    assert "| --- | --- |" in md
    assert "| 2024 | 1 \\| 2 |" in md
    assert "| 2025 | 3 |" in md


def test_html_conversion_never_emits_active_markup() -> None:
    """Skrypty, atrybuty i adresy z HTML modelu nie trafiają do Markdown w wykonywalnej postaci."""
    html = (
        "<p>Przed</p><script>alert('x')</script><style>p{}</style>"
        '<img src="x" onerror="alert(1)" alt="opis">'
        '<p><a href="javascript:alert(1)">link</a> po</p>'
        "<p>&lt;script&gt;alert(2)&lt;/script&gt;</p>"
    )
    md = html_to_markdown(html)
    assert "Przed" in md
    assert "link po" in md
    assert "alert('x')" not in md
    assert "onerror" not in md
    assert "javascript:" not in md
    assert "<script" not in md
    assert "&lt;script>alert(2)&lt;/script>" in md  # tekst zachowany, ale nieaktywny


def test_clean_page_modes() -> None:
    raw = "<think> </think><|det|>[[1,1,2,2]]<|/det|><p>Tekst</p>"
    assert clean_page(raw, "none") == raw
    assert clean_page(raw, "text") == "<p>Tekst</p>"
    assert clean_page(raw, "html") == "Tekst"
    with pytest.raises(ValueError):
        clean_page(raw, "nieznany")


def test_clean_page_keeps_inline_arguments() -> None:
    code = "`kopia <zrodlo> <cel>`"
    assert clean_page(code, "html") == code


def test_clean_page_keeps_code_inside_html() -> None:
    code = "``kopia `a`  <cel> &amp;``"
    raw = f"<p>Uruchom <b>{code}</b>.</p><script>pomiń</script>"
    assert clean_page(raw, "html") == f"Uruchom {code}."


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_clean_page_keeps_markdown_block(fence: str) -> None:
    code = f"{fence}html\n<p>  <cel></p>\n\n    druga linia\n{fence}"
    raw = f"<p>Przed</p>\n{code}\n<|det|>[[1,2,3,4]]<|/det|><p>Po</p>"
    assert clean_page(raw, "html") == f"Przed\n\n{code}\n\nPo"


def test_tilde_run_inside_html_paragraph_does_not_open_markdown_block() -> None:
    """`~~~` jako tekst akapitu HTML nie otwiera ogrodzenia; prawdziwy blok za nim zostaje."""
    raw = "<p>~~~</p>\n~~~\n<b>przykład</b>\n~~~\n<p>Po</p>"
    assert clean_page(raw, "html") == "&#126;~~\n\n~~~\n<b>przykład</b>\n~~~\n\nPo"


def test_clean_page_pre_preserves_indentation() -> None:
    raw = "<pre><code>if ready:\n    send()\n</code></pre>"
    assert clean_page(raw, "html") == "```\nif ready:\n    send()\n```"


def test_pre_keeps_blank_lines_and_cannot_close_its_own_fence() -> None:
    raw = "<pre>  a &lt; b<br>\n```\n\tend<script>pomiń</script></pre><p>Po</p>"
    assert html_to_markdown(raw) == "````\n  a < b\n\n```\n\tend\n````\n\nPo"


def test_pre_keeps_whitespace_inside_code_edges() -> None:
    raw = "<pre><code>\n    a  \n\n</code></pre>"
    assert clean_page(raw, "html") == "```\n\n    a  \n\n```"


def test_only_code_in_visible_html_text_survives() -> None:
    raw = '<p title="`atrybut`">`<cel>`</p><!-- `komentarz` --><script>`skrypt`</script>'
    assert clean_page(raw, "html") == "`<cel>`"


@pytest.mark.parametrize("mode", ["text", "html"])
def test_clean_page_removes_position_markers_only_outside_code(mode: str) -> None:
    marker = "<|det|>[[1,2,3,4]]<|/det|>"
    code = f"`{marker}`"
    assert clean_page(marker + code, mode) == code


@pytest.mark.parametrize("prefix", ["", " \n\t\n", "<think></think>\n\n"])
def test_clean_page_preserves_first_indent(prefix: str) -> None:
    code = "    if ready:\n        send()"
    assert clean_page(prefix + code + "\n", "text") == code


@pytest.mark.parametrize(
    "hidden",
    ["<!-- tajne ` -->", '<span title="tajne `"></span>', "<script>tajne `</script>"],
    ids=["komentarz", "atrybut", "script"],
)
def test_backtick_hidden_in_html_does_not_close_visible_one(hidden: str) -> None:
    """Backtick w komentarzu, atrybucie i `<script>` nie tworzy kodu z widocznym backtickiem."""
    assert clean_page(f"<p>Przed `{hidden} Po</p>", "html") == "Przed &#96; Po"


def test_clean_page_keeps_markers_inside_pre() -> None:
    markers = "<|ref|>text<|/ref|><|det|>[[1,2,3,4]]<|/det|><think></think>"
    raw = f"{markers}<pre>A{markers}B</pre>"
    assert clean_page(raw, "html") == f"```\nA{markers}B\n```"


def test_markdown_block_in_table_cell_becomes_inline_code() -> None:
    raw = (
        "<table><tr><th>Polecenie</th></tr>"
        '<tr><td>\n```sh\nkopia <zrodlo> <cel>\necho "a  b"\n```\n</td></tr></table>'
    )
    # Wiersze łączy jedna spacja, a spacje wewnątrz wiersza zostają.
    expected = '| Polecenie |\n| --- |\n| ``` kopia <zrodlo> <cel> echo "a  b" ``` |'
    assert clean_page(raw, "html") == expected


def test_markdown_block_closed_right_before_hidden_html_stays_intact() -> None:
    """Ogrodzenie zamykające tuż przed komentarzem: blok bez `<`, komentarz nie wycieka."""
    code = "```sh\nkopia <cel>\n```"
    assert clean_page(f"{code}<!-- tajne --><p>Po</p>", "html") == f"{code}\n\nPo"


def test_comment_between_visible_backticks_does_not_leak() -> None:
    """Komentarz bez backticka między dwoma widocznymi backtickami nie staje się kodem."""
    raw = "<p>Przed `a<!-- tajne -->b` Po</p>"
    assert clean_page(raw, "html") == "Przed &#96;ab&#96; Po"


def test_clean_page_keeps_inline_code_with_comparison() -> None:
    assert clean_page("<p>`i<n` tekst</p>", "html") == "`i<n` tekst"
    assert clean_page("`i<n`", "html") == "`i<n`"


def test_clean_page_keeps_markdown_block_with_comparison() -> None:
    code = "```py\nif a<b:\n    return a\n```"
    assert clean_page(f"{code}\n<p>Po</p>", "html") == f"{code}\n\nPo"
    assert clean_page(code, "html") == code


def test_clean_page_keeps_markdown_block_with_script_literal() -> None:
    """`<script>` w literale kodu nie ukrywa zamykającego ogrodzenia ani tekstu za blokiem."""
    code = '```js\nconst tag = "<script>";\nconsole.log(tag);\n```'
    assert clean_page(f"{code}\n<p>Po</p>", "html") == f"{code}\n\nPo"


def test_markdown_block_closed_before_multiline_tag_does_not_join_next_block() -> None:
    """Wielowierszowy pomijany tag tuż za ogrodzeniem zamyka blok i nie trafia do wyniku."""
    first = '```js\nconst tag = "<script>";\n```'
    second = "```sh\nfoo\n```"
    raw = f"{first}<script\n type=module>tajne</script><p>Po</p>\n{second}"
    assert clean_page(raw, "html") == f"{first}\n\nPo\n\n{second}"


def test_clean_page_removes_ref_label_across_empty_think() -> None:
    raw = "<|ref|>text<|/ref|><think></think><|det|>[[1,2,3,4]]<|/det|>Zwykły tekst."
    assert clean_page(raw, "html") == "Zwykły tekst."
