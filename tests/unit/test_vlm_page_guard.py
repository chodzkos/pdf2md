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
    assert clean_page(raw, "html") == "Wpisz `echo '<!-- uwaga -->'`."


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
    ("before", "code"),
    [
        ("[opis](adres", "x)"),
        ("[opis](", "x)"),
        ("[opis](a(b", "x))"),
        ("[opis](a\\)", "x)"),
        ("[opis](<1", "x>)"),
        ('[opis](a "b)', 'x")'),
    ],
    ids=["adres", "sam-poczatek", "zagniezdzony", "po-ukosniku", "katowy", "tytul"],
)
def test_unclosed_link_before_inline_code_cannot_activate_html(before: str, code: str) -> None:
    from html import escape

    from markdown_it import MarkdownIt

    cleaned = clean_page(f"<p>{before}`{code}<b>tekst</b>`</p>", "html")
    rendered = MarkdownIt("commonmark", {"html": True}).render(cleaned)
    assert rendered.startswith("<p>[opis](")
    assert rendered.count("<code>") == 1
    assert f"<code>{escape(code)}&lt;b&gt;tekst&lt;/b&gt;</code></p>" in rendered
    assert "<b>" not in rendered and "<a " not in rendered
    if before in ("[opis](adres", "[opis]("):  # cały przykład dosłownie, nic nie ginie
        assert rendered == f"<p>{before}<code>x)&lt;b&gt;tekst&lt;/b&gt;</code></p>\n"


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


_SLASH_BREAK = f'[opis](a\\<br>"b)`"){_ACTIVE}`'


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (f'<p>[opis](a\\<br> "(b")`)){_ACTIVE}`</p>', f")){_ACTIVE}"),
        (f"<p>{_SLASH_BREAK}</p>", f'"){_ACTIVE}'),
        (f"<h1>{_SLASH_BREAK}</h1>", f'"){_ACTIVE}'),
        (f"<ul><li>{_SLASH_BREAK}</li></ul>", f'"){_ACTIVE}'),
        (f"<table><tr><td>{_SLASH_BREAK}</td></tr></table>", f'"){_ACTIVE}'),
        (f"<p>[opis](<1\\<br>2>)`x){_ACTIVE}`</p>", f"x){_ACTIVE}"),
    ],
    ids=["tytul-w-nawiasie", "akapit", "naglowek", "lista", "tabela", "katowy"],
)
def test_link_target_with_backslash_before_break_cannot_take_code(raw: str, code: str) -> None:
    from html import escape

    from markdown_it import MarkdownIt

    markdown = clean_page(raw, "html")
    assert "[opis]&#40;" in markdown  # czytniki różnie czytają ukośnik przed nowym wierszem
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)
    assert rendered.count("<code>") == 1
    assert f"<code>{escape(code)}</code>" in rendered  # cały przykład zostaje kodem
    assert "<a " not in rendered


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
    pieces += ["https://a.pl/", "`x y`", f"`a {_ACTIVE}`"]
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


@pytest.mark.parametrize("wrap", ["<p>{}</p>", "<h2>{}</h2>", "<ul><li>{}</li></ul>"])
@pytest.mark.parametrize("before", ["<", "<_", "a <$", "**Adres:** <x"])
def test_open_angle_before_inline_code_cannot_make_autolink(before: str, wrap: str) -> None:
    from markdown_it import MarkdownIt

    code = f"b@c.pl>{_ACTIVE}"
    markdown = clean_page(wrap.format(f"{escape(before)}`{code}`"), "html")
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)
    # `<` i reszta tekstu są widoczne, a cały przykład jest jednym kodem
    shown = escape(before).replace("**Adres:**", "<strong>Adres:</strong>")
    assert f"{shown}<code>{escape(code)}</code>" in rendered
    assert "<a " not in rendered


def test_open_angle_before_inline_code_in_table_cell() -> None:
    from markdown_it import MarkdownIt

    raw = f"<table><tr><td>&lt;_`b@c.pl>{_ACTIVE}`</td></tr></table>"
    markdown = clean_page(raw, "html")
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)
    assert f"<th>&lt;_<code>b@c.pl&gt;{escape(_ACTIVE)}</code></th>" in rendered


@pytest.mark.parametrize("before", ["www.a.pl/", "https://a.pl/", "a@b.pl"])
def test_bare_address_glued_to_code_with_tag_is_not_a_link(before: str) -> None:
    """Qt i GFM dołączają grawis do gołego adresu; markdown-it bez linkify tego nie pokaże."""
    from markdown_it import MarkdownIt

    markdown = clean_page(f"<p>{before}`{_ACTIVE}`</p>", "html")
    assert before not in markdown  # znak zaczynający adres jest encją
    rendered = MarkdownIt("commonmark", {"html": True}).render(markdown)
    assert rendered == f"<p>{before}<code>{escape(_ACTIVE)}</code></p>\n"


@pytest.mark.parametrize("before", ["https://a.pl/", "www.a.pl/"])
def test_bare_address_before_harmless_code_cannot_shift_next_code(before: str) -> None:
    """Goły adres z doklejonym grawisem przesuwa pary grawisów — drugi kod przestaje być kodem."""
    from markdown_it import MarkdownIt

    markdown = clean_page(f"<p>{before}`x y` `{_ACTIVE}`</p>", "html")
    head = markdown.split("`")[0]
    assert before not in markdown and "&#" in head  # adres rozbrojony encją
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).render(markdown)
    assert rendered == f"<p>{before}<code>x y</code> <code>{escape(_ACTIVE)}</code></p>\n"


@pytest.mark.parametrize(
    "before",
    [
        "](https://a.pl/)",
        "\\[opis](https://a.pl/)",
        "[opis\\](https://a.pl/)",
        "[[x](y)](https://a.pl/)",
    ],
    ids=["sam-koniec", "ukosnik-na-poczatku", "ukosnik-przed-zamknieciem", "zagniezdzony"],
)
def test_apparent_link_address_before_inline_code_is_disarmed(before: str) -> None:
    """To nie odnośnik, więc czytnik z automatycznymi odnośnikami dokleja grawis do adresu."""
    from markdown_it import MarkdownIt

    markdown = clean_page(f"<p>{before}`a {_ACTIVE}`</p>", "html")
    assert "https:" not in markdown and "&#" in markdown.split("`")[0]
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).render(markdown)
    assert rendered.count("<code>") == 1
    assert f"](https://a.pl/)<code>a {escape(_ACTIVE)}</code></p>" in rendered
    assert 'href="https' not in rendered


@pytest.mark.parametrize(
    ("link", "attribute"),
    [
        ("[opis](https://a.pl/)", "href"),
        ("![opis](https://a.pl/)", "src"),
        ("[dłuższy opis](https://a.pl/)", "href"),
    ],
    ids=["odnosnik", "obrazek", "odstep-w-etykiecie"],
)
def test_real_link_or_image_glued_to_inline_code_is_kept(link: str, attribute: str) -> None:
    from markdown_it import MarkdownIt

    markdown = clean_page(f"<p>{link}`a {_ACTIVE}`</p>", "html")
    assert markdown == f"{link}`a {_ACTIVE}`"
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).render(markdown)
    assert f'{attribute}="https://a.pl/"' in rendered
    assert f"<code>a {escape(_ACTIVE)}</code></p>" in rendered


_PIPE_CODE = f"`a\\|{_ACTIVE}`"
_PIPE_SHOWN = f"a\\|{_ACTIVE}"
#: Parzysta, niezerowa liczba ukośników przed kreską: czytniki dzielą taki wiersz różnie.
_EVEN_SLASHES_BEFORE_PIPE = re.compile(r"(?<!\\)(?:\\\\)+\|")


@pytest.mark.parametrize(
    "raw",
    [
        f"<table><tr><th>A</th><th>B</th></tr><tr><td>{_PIPE_CODE}</td><td>x</td></tr></table>",
        f"<p>| A | B |<br>| --- | --- |<br>| {_PIPE_CODE} | x |</p>",
    ],
    ids=["html", "markdown"],
)
def test_table_code_with_slash_pipe_and_tag_has_no_parity_dependent_form(raw: str) -> None:
    from markdown_it import MarkdownIt

    markdown = clean_page(raw, "html")
    assert not ("<img" in markdown and _EVEN_SLASHES_BEFORE_PIPE.search(markdown)), markdown
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)
    assert "<th>A</th>\n<th>B</th>" in rendered
    # zwykły tekst zamiast kodu, ale cała treść z ukośnikiem i kreską jest w tej samej komórce
    assert f"<tr>\n<td>{escape(_PIPE_SHOWN)}</td>\n<td>x</td>\n</tr>" in rendered
    assert rendered.count("<td>") == 2


_TWO_CODES = "`a\\|b` i `<b>opis</b>`"


@pytest.mark.parametrize(
    "raw",
    [
        f"<table><tr><th>A</th><th>B</th></tr><tr><td>{_TWO_CODES}</td><td>x</td></tr></table>",
        f"<p>| A | B |<br>| --- | --- |<br>| {_TWO_CODES} | x |</p>",
    ],
    ids=["html", "markdown"],
)
def test_table_cell_with_slash_pipe_code_keeps_next_code_in_same_cell(raw: str) -> None:
    from markdown_it import MarkdownIt

    markdown = clean_page(raw, "html")
    assert not _EVEN_SLASHES_BEFORE_PIPE.search(markdown), markdown
    assert _active_html(markdown) == []
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)
    assert "<th>A</th>\n<th>B</th>" in rendered
    # pierwszy fragment zostaje zwykłym tekstem, ale nie zabiera grawisów drugiemu
    cell = "a\\|b i <code>&lt;b&gt;opis&lt;/b&gt;</code>"
    assert f"<tr>\n<td>{cell}</td>\n<td>x</td>\n</tr>" in rendered
    assert rendered.count("<td>") == 2
    assert rendered.count("<code>") == 1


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
    raw = "<p>`<!--` i `-->`</p><p>Dalej</p>"
    assert clean_page(raw, "html") == "`<!--` i `-->`\n\nDalej"
    assert clean_page("<p>`<!--` otwiera</p><p>Dalej</p>", "html") == "`<!--` otwiera\n\nDalej"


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
