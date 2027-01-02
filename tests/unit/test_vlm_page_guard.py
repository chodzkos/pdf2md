"""Strażnik strony VLM-OCR i czyszczenie wyniku — czyste funkcje, bez sieci i modeli.

WSZYSTKIE przykłady w tym pliku są SYNTETYCZNE: zbudowane w kodzie testu z publicznych,
wymyślonych zdań. To NIE są nagrane odpowiedzi modeli z dodatku C (`docs/ROADMAP_V2.md`) —
te nagrania są prywatne, nie trafiły do repozytorium i nie były tu używane. Testy na nagraniach
dopisze właściciel (zob. `docs/ENGINES.md`, sekcja „VLM-endpoint: straznik strony”).
"""

from __future__ import annotations

import random
import re
from html import escape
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


# ── kod zostaje dosłownie (#171) ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("`kopia <zrodlo> <cel>`", "`kopia <zrodlo> <cel>`"),
        ("<p>Uruchom <b>`kopia <cel> &amp;`</b>.</p>", "Uruchom `kopia <cel> &`."),
        ("<ul><li>`<div>` i `</div>`</li></ul>", "- `<div>` i `</div>`"),
        ("<table><tr><td>`a | <b>`</td></tr></table>", "| `a \\| <b>` |\n| --- |"),
        ("<p>`i<n` tekst</p>", "`i<n` tekst"),
    ],
    ids=["sam-kod", "akapit", "lista", "tabela", "porownanie"],
)
def test_clean_page_keeps_inline_code(raw: str, expected: str) -> None:
    assert clean_page(raw, "html") == expected


def test_clean_page_pre_becomes_code_block_with_indentation() -> None:
    raw = "<p>Przed</p><pre><code>if ready:\n    send()\n</code></pre><p>Po</p>"
    assert clean_page(raw, "html") == "Przed\n\n```\nif ready:\n    send()\n```\n\nPo"


def test_clean_page_pre_cannot_close_its_own_fence() -> None:
    raw = "<pre>\n  a &lt; b<br>\n```\n</pre>"
    assert clean_page(raw, "html") == "````\n  a < b\n\n```\n````"


def test_clean_page_pre_keeps_block_elements_on_separate_lines() -> None:
    raw = (
        "<pre><div>kopia a b</div><div>    kopia c d</div>\n<div>koniec</div>"
        "<ul><li>jeden</li><li>dwa</li></ul>"
        "<table><tr><th>Rok</th><th>Ile</th></tr><tr><td>2024</td><td>3</td></tr></table></pre>"
    )
    rows = ["kopia a b", "    kopia c d", "koniec", "jeden", "dwa", "Rok Ile", "2024 3"]
    assert clean_page(raw, "html") == "```\n" + "\n".join(rows) + "\n```"


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("<pre><div>a</div>\n<div>b</div></pre>", "a\nb"),
        ("<pre><div>a</div>\n  <div>b</div></pre>", "a\n  b"),
        ("<pre><div>a</div>\r\n\t<div>b</div></pre>", "a\n\tb"),
        ("<pre><div>a</div>\n  <span> </span><div>b</div></pre>", "a\n   b"),
        ("<pre>a<span> </span><div>b</div></pre>", "a \nb"),
        ("<pre><div>a</div>  \n<div>b</div></pre>", "a  \nb"),
    ],
    ids=[
        "bez-wciecia",
        "wciecie",
        "crlf-tabulator",
        "wciecie-dzielone",
        "spacja-w-wierszu",
        "spacje-przed-koncem-wiersza",
    ],
)
def test_clean_page_pre_block_edge_keeps_line_indent(raw: str, code: str) -> None:
    assert clean_page(raw, "html") == f"```\n{code}\n```"


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_clean_page_keeps_markdown_block(fence: str) -> None:
    code = 'const tag = "<script>";\n\n    <p>  <cel></p>'
    raw = f"<p>Przed</p>\n{fence}js\n{code}\n{fence}\n<p>Po</p>"
    assert clean_page(raw, "html") == f"Przed\n\n```js\n{code}\n```\n\nPo"


@pytest.mark.parametrize("pre", ["<pre>", '<PRE class="x">'])
def test_markdown_fence_inside_html_pre_stays_literal(pre: str) -> None:
    raw = f"{pre}Przykład:\n```python\n    a = 1\n```\nKoniec</pre><p>Dalej.</p>"
    expected = "````\nPrzykład:\n```python\n    a = 1\n```\nKoniec\n````\n\nDalej."
    assert clean_page(raw, "html") == expected


def test_html_pre_inside_markdown_fence_stays_literal() -> None:
    raw = "<p>Przed</p>\n```html\n<pre>abc</pre>\n```\n<p>Po</p>"
    assert clean_page(raw, "html") == "Przed\n\n```html\n<pre>abc</pre>\n```\n\nPo"


def test_inline_code_keeps_lone_closing_tag() -> None:
    assert clean_page("<p>Wpisz `echo '</div>'`.</p>", "html") == "Wpisz `echo '</div>'`."


@pytest.mark.parametrize("prefix", ["", " \n\t\n", "<think></think>\n\n"])
def test_clean_page_keeps_first_line_indent(prefix: str) -> None:
    code = "    if ready:\n        send()"
    assert clean_page(prefix + code + "\n", "text") == code


def test_inline_code_keeps_whole_comment_between_backticks() -> None:
    raw = "<p>Wpisz `echo '<!-- uwaga -->'`.</p>"
    markdown = clean_page(raw, "html")
    assert "<!--" not in markdown  # w innym czytniku komentarz mógłby ukryć dalszy tekst
    assert _shown(markdown) == "Wpisz echo '<!-- uwaga -->'."


def test_loose_backticks_do_not_join_paragraphs_or_reveal_comment() -> None:
    assert clean_page("<p>a ` b</p><p>c ` d</p>", "html") == "a &#96; b\n\nc &#96; d"
    assert clean_page("<p>x ` y<!-- tajne ` --> z</p>", "html") == "x &#96; y z"
    assert clean_page("<p>x</p><!-- `tajne` --><script>`tajne`</script>", "html") == "x"


def test_unclosed_markdown_block_stays_plain_text() -> None:
    raw = "<p>Przed</p>\n```\n<p>treść</p>"
    assert clean_page(raw, "html") == "Przed\n\n&#96;&#96;&#96;\n\ntreść"


def test_indented_fence_moves_to_column_one_and_dedents_code() -> None:
    raw = "  ```sh\n  kopia <cel>\n      --tryb <x>\n zostaje\n   ```\n\nAkapit po bloku."
    expected = "```sh\nkopia <cel>\n    --tryb <x>\nzostaje\n```\n\nAkapit po bloku."
    assert clean_page(raw, "html") == expected
    tilde = "   ~~~\n    kopia <cel>\n~~~\n\nAkapit po bloku."
    assert clean_page(tilde, "html") == "```\n kopia <cel>\n```\n\nAkapit po bloku."


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  ```\n  kopia\n    ```", "x\n\n&#96;&#96;&#96; kopia &#96;&#96;&#96;"),
        ("    ```\n  kopia\n```", "x\n\n&#96;&#96;&#96; kopia &#96;&#96;&#96;"),
        ("  ```\n  kopia", "x\n\n&#96;&#96;&#96; kopia"),
    ],
)
def test_four_space_fence_or_unclosed_indented_block_is_not_a_block(
    raw: str, expected: str
) -> None:
    assert clean_page("<p>x</p>\n" + raw, "html") == expected


def test_backslash_before_inline_code_cannot_activate_html() -> None:
    from markdown_it import MarkdownIt

    for slashes in ("\\", "\\\\"):
        cleaned = clean_page(f"<p>X{slashes}`<b>test</b>`</p>", "html")
        rendered = MarkdownIt().render(cleaned)
        assert f"X{slashes}<code>&lt;b&gt;test&lt;/b&gt;</code>" in rendered
        assert " " not in cleaned


@pytest.mark.parametrize(
    "link",
    [
        "[opis](adres)",
        "[opis](a(b)c)",
        "[opis](a\\)b)",
        '[opis](adres "tytuł")',
        "[opis](<1>)",
        "[opis]( adres )",
    ],
    ids=["zwykly", "zagniezdzony", "po-ukosniku", "tytul", "katowy", "spacje"],
)
def test_closed_link_before_inline_code_still_works(link: str) -> None:
    from markdown_it import MarkdownIt

    cleaned = clean_page(f"<p>{link} `x)<b>tekst</b>`</p>", "html")
    assert cleaned == f"{link} `x)<b>tekst</b>`"
    rendered = MarkdownIt("commonmark", {"html": True}).render(cleaned)
    assert "<a href=" in rendered
    assert ">opis</a> <code>x)&lt;b&gt;tekst&lt;/b&gt;</code>" in rendered
    assert "<b>" not in rendered


def test_unclosed_link_without_inline_code_is_unchanged() -> None:
    assert clean_page("<p>[opis](adres</p>", "html") == "[opis](adres"
    assert clean_page("<p>[opis](adres) i (nawias</p>", "html") == "[opis](adres) i (nawias"


def test_private_use_characters_stay_text_and_never_repeat_code() -> None:
    held = f"{chr(0xE000)}0{chr(0xE001)}"  # dawny znacznik miejsca kodu
    assert clean_page("<p>&#xE000;0&#xE001;</p>", "html") == held
    raw = f"<p>`a  <b>` &#xE000;0&#xE001; {held}</p>"
    assert clean_page(raw, "html") == f"`a  <b>` {held} {held}"
    raw = "<ul><li>`x  y`<br>&#xE000;0&#xE001;</li></ul>"
    assert clean_page(raw, "html") == f"- `x  y` {held}"
    raw = "<table><tr><td> a  `k`  b &#xE000;0&#xE001;</td></tr></table>"
    assert clean_page(raw, "html") == f"| a `k` b {held} |\n| --- |"


@pytest.mark.parametrize(
    ("before", "kept"),
    [
        ("<!-- <pre> -->", ""),
        ("<!--\n<pre>\n-->", ""),
        ("<p>Użyj `<pre>`.</p>", "Użyj `<pre>`.\n\n"),
    ],
    ids=["komentarz", "komentarz-wielowierszowy", "kod-wierszowy"],
)
def test_pre_in_comment_or_inline_code_does_not_disable_fence(before: str, kept: str) -> None:
    raw = f"{before}\n```sh\nkopia <cel>\n```"
    assert clean_page(raw, "html") == f"{kept}```sh\nkopia <cel>\n```"


def test_pre_in_comment_does_not_hide_inline_code() -> None:
    raw = "<!-- przykład <pre> -->\n<p>Wpisz `kopia <cel>`.</p>\n<pre>  wynik</pre>"
    assert clean_page(raw, "html") == "Wpisz `kopia <cel>`.\n\n```\n  wynik\n```"


# ── kod z obcej strony nie staje się aktywnym HTML ───────────────────────────

_ACTIVE = "<img src=x onerror=alert(1)>"
_HELD = _ACTIVE.replace("<", "&lt;")


def _active_html(markdown: str) -> list[str]:
    """Surowy HTML, który czytnik Markdown przepuściłby do strony."""
    parser: Any = pytest.importorskip("markdown_it").MarkdownIt("commonmark", {"html": True})
    found: list[str] = []
    todo = list(parser.enable("table").parse(markdown))
    while todo:
        token = todo.pop()
        if token.type in ("html_inline", "html_block"):
            found.append(token.content)
        todo.extend(token.children or [])
    return found


@pytest.mark.parametrize(
    "raw",
    [
        f"<p>x&#96;`{_ACTIVE}`</p>",
        f"<p>&#96;&#96;&#96;</p><pre>{_HELD}</pre>",
        f"<p>~~~</p><pre>{_HELD}</pre>",
        f"<ul><li><pre>a&#13;&#13;{_HELD}</pre></li></ul>",
        f"<table><tr><td>`a\\|{_ACTIVE}`</td></tr></table>",
    ],
    ids=["grawis-przed-kodem", "ogrodzenie-w-tekscie", "tyldy", "sam-cr", "ukosnik-w-tabeli"],
)
def test_code_from_page_never_becomes_active_html(raw: str) -> None:
    markdown = clean_page(raw, "html")
    assert "onerror" in markdown  # treść zostaje, ale wyłącznie jako tekst albo kod
    assert _active_html(markdown) == []


def test_random_pages_never_give_active_html() -> None:
    pieces = [
        "`",
        "``",
        "```",
        "~~~",
        "&#96;",
        "\\",
        "|",
        "\\|",
        "&#10;",
        "&#13;",
        "<p>",
        "</p>",
        "<br>",
        "<pre>",
        "</pre>",
        "<li>",
        "</li>",
        "<ul>",
        "</ul>",
        "<ol>",
        "<table>",
        "<tr>",
        "<td>",
        "</td>",
        "</table>",
        "<h2>",
        "</h2>",
        "<!--",
        "-->",
        "<b>",
        "</b>",
        "a",
        "<script>",
        "</script>",
        "<div>",
    ]
    pieces += ["\n", "\n\n", "\r", " ", "    ", "[opis](", _ACTIVE, _HELD]
    pieces += ["<_", "@", ">", "](", "[a]: ", '"', f"`@b.c>{_ACTIVE}`", f"`){_ACTIVE}`"]
    rng = random.Random(171)
    for _ in range(1500):
        raw = "".join(rng.choices(pieces, k=rng.randint(3, 14)))
        assert _active_html(clean_page(raw, "html")) == [], raw


def test_unclosed_script_inside_list_does_not_hang() -> None:
    assert clean_page("<ul><li>a</li><script>b", "html") == "- a"


def test_adjacent_inline_codes_read_back_as_one_inactive_code() -> None:
    from markdown_it import MarkdownIt

    cleaned = clean_page("<p><span>`a`</span><span>``x`<b>test</b>``</span></p>", "html")
    rendered = MarkdownIt("commonmark", {"html": True}).render(cleaned)
    assert rendered.count("<code>") == 1
    assert "<code>ax`&lt;b&gt;test&lt;/b&gt;</code>" in rendered
    assert "<b>" not in rendered


def test_table_cell_code_keeps_whole_command_after_reading() -> None:
    from markdown_it import MarkdownIt

    raw = (
        "<table><tr><th>Komenda</th><th>Opis</th></tr>"
        "<tr><td>`grep  a\\|b *foo*`</td><td>szuka wzorca</td></tr></table>"
    )
    parser = MarkdownIt("commonmark", {"html": True}).enable("table")
    rendered = parser.render(clean_page(raw, "html"))
    assert "<th>Komenda</th>\n<th>Opis</th>" in rendered
    row = "<tr>\n<td><code>grep  a\\|b *foo*</code></td>\n<td>szuka wzorca</td>\n</tr>"
    assert row in rendered
    assert rendered.count("<td>") == 2


def test_pipe_table_in_paragraph_keeps_code_with_pipe_in_one_cell() -> None:
    from markdown_it import MarkdownIt

    command = "`cat plik | grep <mark>test</mark>`"
    code = "<code>cat plik | grep &lt;mark&gt;test&lt;/mark&gt;</code>"
    parser = MarkdownIt("commonmark", {"html": True}).enable("table")

    raw = f"<p>| Komenda | Opis |<br>| --- | --- |<br>| {command} | ok |</p>"
    markdown = clean_page(raw, "html")
    assert _active_html(markdown) == []
    rendered = parser.render(markdown)
    assert "<th>Komenda</th>\n<th>Opis</th>" in rendered
    assert rendered.count("<th>") == 2
    assert f"<tr>\n<td>{code}</td>\n<td>ok</td>\n</tr>" in rendered
    assert rendered.count("<td>") == 2
    assert rendered.count("<code>") == 1
    assert "<mark>" not in rendered

    # poza tabelą kreska w kodzie zostaje bez zmian — ukośnik byłby tu widoczny w poleceniu
    plain = clean_page(f"<p>Wpisz:<br>{command} | ok</p>", "html")
    assert "\\" not in plain
    assert command in plain
    rendered = parser.render(plain)
    assert "<table>" not in rendered
    assert f"{code} | ok</p>" in rendered
    assert "<mark>" not in rendered


def test_header_separator_only_inside_code_is_not_a_table() -> None:
    from markdown_it import MarkdownIt

    raw = "<p>`a|<mark>b</mark>`<br>---|---<br># Wpisz `x | y`</p>"
    markdown = clean_page(raw, "html")
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)
    assert "<table>" not in rendered
    assert rendered.count("<code>") == 2
    assert "<code>a|&lt;mark&gt;b&lt;/mark&gt;</code>" in rendered  # bez dopisanych ukośników
    assert "<code>x | y</code>" in rendered
    assert "<mark>" not in rendered


def test_text_markdown_next_to_harmless_code_is_kept() -> None:
    raw = "<p>**Uwaga:** użyj `kopia <cel>` albo [opisu](adres), gdy a < b.</p>"
    assert (
        clean_page(raw, "html") == "**Uwaga:** użyj `kopia <cel>` albo [opisu](adres), gdy a < b."
    )
    assert clean_page("<p>**Port:**`8080`</p>", "html") == "**Port:**`8080`"


@pytest.mark.parametrize("wrap", ["<p>{}</p>", "<h2>{}</h2>", "<ul><li>{}</li></ul>"])
@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("a &amp;&amp; b", "a && b"),
        ("kopia &lt;cel&gt; &#62; x", "kopia <cel> > x"),
        ("curl x?a=1&copy=2", "curl x?a=1&copy=2"),  # bez średnika to nie encja
        ("&amp;lt;", "&lt;"),
    ],
)
def test_entities_in_inline_code_are_decoded_once(raw: str, code: str, wrap: str) -> None:
    assert f"`{code}`" in clean_page(wrap.format(f"`{raw}`"), "html")


def test_comment_marks_as_code_do_not_remove_rest_of_page() -> None:
    page = clean_page("<p>`<!--` i `-->`</p><p>Dalej</p>", "html")
    assert _shown(page) == "<!-- i -->\nDalej"
    page = clean_page("<p>`<!--` otwiera</p><p>Dalej</p>", "html")
    assert _shown(page) == "<!-- otwiera\nDalej"


def test_loose_backticks_in_separate_elements_keep_structure() -> None:
    row = "<tr><td>`</td><td>{}</td></tr>"
    table = clean_page(f"<table>{row.format('x')}{row.format('y')}</table>", "html")
    assert table == "| &#96; | x |\n| --- | --- |\n| &#96; | y |"
    items = clean_page("<ul><li>klawisz `</li><li>klawisz `</li></ul>", "html")
    assert items == "- klawisz &#96;\n- klawisz &#96;"


@pytest.mark.parametrize(
    "text",
    [
        "|Opis|Warunek|\n|---|---|\n|[opis](https://example.org)|`x < y`|",
        "| Opcja | Opis |\n|---|---|\n|Port:`<port>`|numer|",
        "**Warunek:**`x < y`, zobacz [opis](instrukcja.md).",
        "Adres [www](https://www.a.pl/?q=1), e-mail a@b.pl i `<cel>`.",
    ],
    ids=["tabela-z-odnosnikiem", "tabela-z-dwukropkiem", "pogrubienie", "adresy"],
)
def test_markdown_around_code_with_angle_is_unchanged(text: str) -> None:
    assert clean_page("<p>" + text.replace("\n", "<br>") + "</p>", "html") == text


def test_ordinary_markdown_near_code_is_never_made_literal() -> None:
    from markdown_it import MarkdownIt

    parser = MarkdownIt("commonmark", {"html": True}).enable("table")
    pieces = [
        "**Uwaga:**",
        "[opis](https://a.pl/x)",
        "*ważne*",
        "zwykły tekst",
        "a < b",
        "(np.",
        ")",
    ]
    codes = ["x < y", "<cel>", "a | b", "if (a) {", "&copy", "-o plik", " "]
    rng = random.Random(187)
    for _ in range(400):
        first, before, after = rng.choices(pieces, k=3)
        code = rng.choice(codes)
        text = f"{first} {before}{rng.choice(['', ' ', ':'])}`{code}` {after}"
        markdown = clean_page(f"<p>{text.replace('<', '&lt;')}</p>", "html")
        rendered = parser.render(markdown)
        assert rendered.count("<strong>") == text.count("**Uwaga:**"), text
        assert rendered.count("<a href") == text.count("[opis]"), text
        assert f"<code>{escape(code, quote=False)}</code>" in rendered, text


def test_code_made_of_spaces_is_kept() -> None:
    assert clean_page("<p>Separator: ` ` lub `,`.</p>", "html") == "Separator: ` ` lub `,`."
    assert clean_page("<ul><li>znak ` `</li></ul>", "html") == "- znak ` `"
    cell = clean_page("<table><tr><td>` `</td><td>spacja</td></tr></table>", "html")
    assert cell == "| ` ` | spacja |\n| --- | --- |"


def test_text_after_pre_in_list_and_cell_is_separated() -> None:
    assert (
        clean_page("<ul><li>Wpisz<pre>echo</pre>Potem</li></ul>", "html") == "- Wpisz `echo` Potem"
    )
    cell = clean_page("<table><tr><td>Wpisz<pre>a</pre>dalej</td></tr></table>", "html")
    assert cell == "| Wpisz `a` dalej |\n| --- |"


@pytest.mark.parametrize(
    "raw", ["<h2>Wpisz <pre>echo</pre> teraz</h2>", "<h2>Wpisz<pre>echo</pre>teraz</h2>"]
)
def test_pre_in_heading_becomes_inline_code(raw: str) -> None:
    assert clean_page(raw, "html") == "## Wpisz `echo` teraz"


@pytest.mark.parametrize("fence", ["```html", "```HTML ", "~~~html"])
def test_page_wrapped_in_single_fence_is_cleaned(fence: str) -> None:
    close = fence[:3]
    raw = f"{fence}\n<h1>Faktura</h1>\n<p><b>100</b></p>\n{close}\n"
    assert clean_page(raw, "html") == "# Faktura\n\n100"


@pytest.mark.parametrize(
    ("first", "kept"),
    [
        ('<img src="logo.png" alt="logo">', ""),
        ("<!-- strona 3 -->", ""),
        ('<figure><img src="r.png"><figcaption>Rycina 1</figcaption></figure>', "Rycina 1\n\n"),
        ("<b>Uwaga</b>", "Uwaga\n\n"),
    ],
    ids=["obraz", "komentarz", "figure", "pogrubienie"],
)
def test_wrapped_page_may_start_with_other_html_after_whitespace(first: str, kept: str) -> None:
    raw = f"```html\n \n\t{first}\n<h1>Faktura</h1>\n<p>100</p>\n```"
    assert clean_page(raw, "html") == f"{kept}# Faktura\n\n100"


@pytest.mark.parametrize(
    "raw",
    [
        "```xml\n<p>x</p>\n```",
        "```\n<host> <cel>\n```",
        "```\n<p>tekst</p>\n```",
        "```html\n<p>a</p>\n```\n\nopis\n\n```html\n<p>b</p>\n```",
    ],
    ids=["inny-jezyk", "nie-strona", "bez-jezyka", "dwa-przyklady"],
)
def test_fenced_examples_stay_code(raw: str) -> None:
    assert clean_page(raw, "html") == raw


_UNSAFE_TAG = re.compile(
    r"<(?:!--|!\[|\?|(?:javascript|data):|/?[a-z][\w-]*\s(?:[^<>`]*\s)?[a-z_:][\w.:-]*\s*="
    r"|[a-z][^<>`]*[\s/](?:on[a-z]+|src|href|style)\s*=|/?(?:script|style|iframe|svg)[\s/>])",
    re.I,
)
_WRAPS = ["<p>{}</p>", "<h2>{}</h2>", "<ul><li>{}</li></ul>", "<table><tr><td>{}</td></tr></table>"]


def _shown(markdown: str) -> str:
    """Tekst, który zobaczy czytelnik."""
    from html import unescape

    from markdown_it import MarkdownIt

    parser = MarkdownIt("commonmark", {"html": True}).enable("table")
    return unescape(re.sub(r"<[^>]*>", "", parser.render(markdown))).strip()


@pytest.mark.parametrize("wrap", _WRAPS, ids=["akapit", "naglowek", "lista", "tabela"])
@pytest.mark.parametrize(
    "before",
    [
        "",
        "&#96;",
        "\\",
        "[opis](adres",
        '[opis](a\\<br>"b)',
        "&lt;",
        "&lt;_",
        "https://a.pl/",
        "www.a.pl/",
        "https://a.pl/`x y` ",
        "](https://a.pl/)",
        "\\[opis](https://a.pl/)",
        "[[x](y)](https://a.pl/)",
    ],
)
@pytest.mark.parametrize("start", ["", ")", '")', "b@c.pl>", "a\\|", "|"])
def test_unsafe_inline_code_is_plain_text_in_any_reader(start: str, before: str, wrap: str) -> None:
    """Sam wynik nie ma groźnego znacznika, więc nie liczy się, gdzie czytnik widzi koniec kodu."""
    markdown = clean_page(wrap.format(f"{before}`{start}{_ACTIVE}` dalej"), "html")
    assert not _UNSAFE_TAG.search(markdown), markdown
    assert _active_html(markdown) == []
    assert f"{start}{_ACTIVE} dalej" in _shown(markdown)


@pytest.mark.parametrize(
    "code",
    [
        "<script>alert(1)</script>",
        "</style>",
        "<a href='x'>",
        "<svg/onload=x>",
        "<!-- uwaga",
        "<?php echo 1;",
        "<javascript:alert(1)>",
        "&lt;img src=x&gt;",
    ],
)
def test_unsafe_html_in_inline_code_loses_only_formatting(code: str) -> None:
    from html import unescape

    markdown = clean_page(f"<p>Wpisz `{code}`.</p>", "html")
    assert "`" not in markdown and not _UNSAFE_TAG.search(markdown)
    assert _shown(markdown) == f"Wpisz {unescape(code)}."


@pytest.mark.parametrize(
    "code",
    [
        "kopia <zrodlo> <cel>",
        "<plik wejściowy>",
        "ssh <host:port>",
        "<b>x</b>",
        "if (a < b && c = d)",
    ],
)
def test_harmless_arguments_stay_code(code: str) -> None:
    assert clean_page(f"<p>Wpisz `{code}`.</p>", "html") == f"Wpisz `{code}`."


def test_random_pages_never_have_unsafe_tag_outside_code_block() -> None:
    pieces = [
        "`",
        "```",
        "\\",
        "|",
        "<",
        "&lt;",
        ">",
        "](",
        "[o](",
        "\\[o](https://a.pl/)",
        "www.a.pl/",
    ]
    pieces += [
        "<br>",
        "<p>",
        "</p>",
        "<li>",
        "<ul>",
        "</ul>",
        "<td>",
        "<table>",
        "</table>",
        "<h2>",
    ]
    pieces += [
        "<pre>",
        "</pre>",
        "<!--",
        "-->",
        "`x y`",
        "`<cel>`",
        "`<img `",
        "src=x onerror=y>",
        " ",
    ]
    pieces += [
        "\n",
        f"`{_ACTIVE}`",
        f"`){_ACTIVE}`",
        f"`a\\|{_ACTIVE}`",
        "`<!--`",
        "&#96;",
        "a",
        _HELD,
    ]
    rng = random.Random(188)
    for _ in range(1500):
        raw = "".join(rng.choices(pieces, k=rng.randint(3, 14)))
        markdown = clean_page(raw, "html")
        outside = re.sub(r"(?ms)^(`{3,})[^\n`]*\n.*?^\1$", "", markdown)
        assert not _UNSAFE_TAG.search(outside), raw


@pytest.mark.parametrize(
    "code",
    [
        "for (int i=0; i<n; i+=2)",
        "a<b && c==d",
        "sort <input.txt >output.txt",
        "ffmpeg -i <input> <output>",
        "x <= y",
        "&copyCount; &notFound;",
        "std::vector<int> v = {}",
    ],
)
def test_ordinary_code_with_angle_keeps_formatting(code: str) -> None:
    assert clean_page(f"<p>Wpisz `{code}`.</p>", "html") == f"Wpisz `{code}`."


def test_comment_start_in_code_is_not_closed_by_later_comment() -> None:
    raw = "<p>Uruchom `grep -n '<!--' x.html`.</p>\n<h2>Wynik</h2>\n<!-- stopka -->\n<p>Koniec</p>"
    page = clean_page(raw, "html")
    assert page == "Uruchom grep -n '&lt;!--' x.html.\n\n## Wynik\n\nKoniec"
    page = clean_page("<p>`echo '<!--' x` i `echo '-->' y`</p><p>Dalej</p>", "html")
    assert _shown(page) == "echo '<!--' x i echo '-->' y\nDalej"


def test_loose_backticks_ignore_neighbouring_tags() -> None:
    raw = "<p>znak ` <b>a</b><i>b</i></p><p>znak `</p>"
    assert clean_page(raw, "html") == "znak &#96; ab\n\nznak &#96;"


def test_empty_block_in_pre_is_empty_line() -> None:
    raw = "<pre><div>a</div><div><br></div><div>b<br></div><div>c</div></pre>"
    assert clean_page(raw, "html") == "```\na\n\nb\nc\n```"


def test_windows_line_ends_give_the_same_page() -> None:
    raw = '```html\n<img alt="x">\n<h1>A</h1>\n<pre>a\n  b</pre>\n```'
    page = clean_page(raw, "html")
    assert page == "# A\n\n```\na\n  b\n```"
    assert clean_page(raw.replace("\n", "\r\n"), "html") == page


@pytest.mark.parametrize("code", ["</span><span>", "</li><li>", "</td> <td>", "a</b><i>b"])
def test_closing_and_opening_tag_example_stays_code(code: str) -> None:
    raw = f"<ul><li>x</li></ul><p>Zamień `{code}` na spację.</p>"
    assert clean_page(raw, "html") == f"- x\n\nZamień `{code}` na spację."


def test_loose_backticks_in_elements_with_attributes_keep_structure() -> None:
    raw = '<ul><LI class="a">znak `</LI><LI class="a">znak `</LI></ul>'
    assert clean_page(raw, "html") == "- znak &#96;\n- znak &#96;"


# ── #200: tekst w wierszu otwierającym ogrodzenie i luźne grawisy ────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("``` $ pip install pdf2md\n```", "```\n$ pip install pdf2md\n```"),
        ("```bash $ make install\nmake test\n```", "```\nbash $ make install\nmake test\n```"),
        ("~~~ Motto ~~~\n<p>Tekst</p>\n~~~", "```\nMotto ~~~\n<p>Tekst</p>\n```"),
        ("<p>Przed</p>\n```sh -x\n  kopia <cel>\n```", "Przed\n\n```\nsh -x\n  kopia <cel>\n```"),
    ],
    ids=["samo-polecenie", "jezyk-i-polecenie", "tyldy", "wciecie-tresci"],
)
def test_text_on_fence_opening_line_goes_into_the_block(raw: str, expected: str) -> None:
    assert clean_page(raw, "html") == expected


def test_language_alone_on_fence_opening_line_stays_language() -> None:
    assert clean_page("``` sh \nkopia <cel>\n```", "html") == "```sh\nkopia <cel>\n```"
    assert clean_page("~~~c++\nint a;\n~~~", "html") == "```c++\nint a;\n```"


def test_text_on_fence_opening_line_is_never_active_html() -> None:
    markdown = clean_page(f"~~~ {_ACTIVE} ~~~\n~~~\n<p>Po</p>", "html")
    assert markdown == f"```\n{_ACTIVE} ~~~\n```\n\nPo"
    assert _active_html(markdown) == []


def test_quote_backticks_do_not_turn_element_into_text() -> None:
    raw = "<p>Type `make' (see <a href=\"u\">manual</a>) and `make install'.</p>"
    page = clean_page(raw, "html")
    assert page == "Type &#96;make' (see manual) and &#96;make install'."
    assert _shown(page) == "Type `make' (see manual) and `make install'."


def test_double_quote_backticks_stay_in_text() -> None:
    page = clean_page("<p>``cytat'' i ``drugi''</p>", "html")
    assert page == "&#96;&#96;cytat'' i &#96;&#96;drugi''"
    assert _shown(page) == "``cytat'' i ``drugi''"


def test_spaced_loose_backticks_do_not_turn_element_into_text() -> None:
    page = clean_page('<p>Klawisz ` (patrz <a href="u">opis</a>) i `.</p>', "html")
    assert page == "Klawisz &#96; (patrz opis) i &#96;."
    assert _shown(page) == "Klawisz ` (patrz opis) i `."


def test_spaced_html_example_alone_in_backticks_stays_code() -> None:
    page = clean_page("<p>Przykład: ` <b>tekst</b> `.</p>", "html")
    assert page == "Przykład: ` <b>tekst</b> `."
    assert _shown(page) == "Przykład: <b>tekst</b>."


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<p>`cat <cel> `.</p>", "`cat <cel> `."),
        ("<p>Wpisz `cat <cel> `</p><p>Dalej</p>", "Wpisz `cat <cel> `\n\nDalej"),
        ("<p>(`cat <cel> `) i `cd `<b>plik</b></p>", "(`cat <cel> `) i `cd `plik"),
        ("<p>`` `a <cel>` `` i ` `.</p>", "`` `a <cel>` `` i ` `."),
        ("<p>` cat <cel> `</p>", "` cat <cel> `"),
    ],
    ids=["kropka", "koniec-akapitu", "nawias-i-tag", "dluzsze-ogrodzenie", "odstepy"],
)
def test_code_with_trailing_space_before_punctuation_or_tag_stays_code(
    raw: str, expected: str
) -> None:
    assert clean_page(raw, "html") == expected


@pytest.mark.parametrize(
    "raw",
    [
        "<p>a `b <!-- tajne ` cd\nkoniec --> dalej</p>",
        "<p>a `b <!-- tajne` cd\nkoniec --> dalej</p>",
        "<p>a `b <!-- tajne ` cd `\nkoniec --> dalej</p>",
        "<p>a `b <!--` cd\nkoniec --> dalej</p>",
        "<p>a `b <!-- tajne ` cd ` koniec --> dalej</p>",
    ],
    ids=["po-odstepie", "po-slowie", "trzeci-grawis", "tuz-za-otwarciem", "jeden-wiersz"],
)
def test_backtick_in_comment_closed_later_does_not_reveal_it(raw: str) -> None:
    assert clean_page(raw, "html") == "a &#96;b dalej"


def test_backticks_in_comment_do_not_pair_with_code_after_it() -> None:
    raw = "<p>a `b <!-- tajne ` cd\n` koniec --> dalej `ls`</p>"
    assert clean_page(raw, "html") == "a &#96;b dalej `ls`"


@pytest.mark.parametrize(
    "secret", ["<!-- tajne ` cd", "<!--` cd"], ids=["w-tresci", "za-otwarciem"]
)
def test_fence_in_comment_opened_inside_backticks_is_ignored(secret: str) -> None:
    raw = f"<p>a `b {secret}\n```\nkoniec --> dalej</p>\n```sh\nls\n```"
    assert clean_page(raw, "html") == "a &#96;b dalej\n\n```sh\nls\n```"


def test_comment_mark_examples_next_to_fence_stay_code() -> None:
    page = clean_page("<p>`<!--` i `-->`</p>\n```sh\nls <cel>\n```", "html")
    assert _shown(page) == "<!-- i -->\nls <cel>"
    assert page.endswith("\n\n```sh\nls <cel>\n```")
    raw = "<p>Uruchom `grep -n '<!--' x.html`.</p>\n```sh\nls\n```\n<!-- stopka -->\n<p>Koniec</p>"
    page = clean_page(raw, "html")
    assert _shown(page) == "Uruchom grep -n '<!--' x.html.\nls\n\nKoniec"
    assert "\n\n```sh\nls\n```\n\n" in page


def test_real_code_next_to_quote_backticks_stays_code() -> None:
    raw = "<p>Pisz `x' albo `-y', potem `<b>tekst</b>` i `cd ` ze spacją.</p>"
    expected = "Pisz &#96;x' albo &#96;-y', potem `<b>tekst</b>` i `cd ` ze spacją."
    assert clean_page(raw, "html") == expected


def test_real_code_after_multiword_quote_stays_code() -> None:
    page = clean_page("<p>`x' i `make install', potem `<b>x</b>`.</p>", "html")
    assert page == "&#96;x' i &#96;make install', potem `<b>x</b>`."
    assert _shown(page) == "`x' i `make install', potem <b>x</b>."


def test_backtick_closing_a_quote_pair_can_still_open_code() -> None:
    page = clean_page("<p>Wybierz `make' lub wpisz `cat <plik>`.</p>", "html")
    assert page == "Wybierz &#96;make' lub wpisz `cat <plik>`."
    assert _shown(page) == "Wybierz `make' lub wpisz cat <plik>."


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<p>`x' i `y'.</p>\n<p>`echo '<plik>' `.</p>", "&#96;x' i &#96;y'.\n\n`echo '<plik>' `."),
        ("<p>`x' i `y', potem `echo '<plik>' `.</p>", "&#96;x' i &#96;y', potem `echo '<plik>' `."),
    ],
    ids=["nastepny-wiersz", "ten-sam-wiersz"],
)
def test_command_with_apostrophes_after_quotes_keeps_argument(raw: str, expected: str) -> None:
    page = clean_page(raw, "html")
    assert page == expected
    assert "echo '<plik>'" in _shown(page)


@pytest.mark.parametrize(
    "piece",
    ["`a <!-- b` c --> ", "`<!--` i `-->` ", "`a <!-- b ` c\n", "`<!--` c\nd --> "],
    ids=["zamkniety", "przyklady", "otwarty", "wielowierszowy"],
)
def test_long_page_with_comment_marks_by_backticks_is_cleaned_quickly(piece: str) -> None:
    import time

    count = 20_000
    raw = "<p>" + piece * count + "</p>\n```\nx\n```"
    start = time.perf_counter()
    page = clean_page(raw, "html")
    assert time.perf_counter() - start < 20  # liniowo to ułamek sekundy
    if "-->" in piece:  # komentarz zamknięty przed ogrodzeniem, więc blok pod nim zostaje kodem
        assert page.endswith("\n\n```\nx\n```")


def test_long_page_with_comment_marks_in_code_is_cleaned_quickly() -> None:
    import time

    count = 20_000
    raw = "<p>" + "`grep '<!--' x` i " * count + "</p>\n``` $ make\n" + "x\n" * count + "```"
    start = time.perf_counter()
    page = clean_page(raw, "html")
    assert time.perf_counter() - start < 20  # liniowo to ułamek sekundy
    assert page.count("grep '&lt;!--' x") == count
    assert page.endswith("\n```\n$ make\n" + "x\n" * count + "```")
