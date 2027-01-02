"""Odnośniki z niedozwolonym schematem w wyniku `clean_page` (#199).

Wynik jest renderowany markdown-it z `validateLink` zawsze `True`, czyli bez własnej ochrony
czytnika: bezpieczeństwo ma wynikać z samego Markdownu.
"""

from __future__ import annotations

import re

import pytest
from markdown_it import MarkdownIt

from pdf2md.engines.vlm_cleanup import clean_page, html_to_markdown

MODES = ("text", "html")
_ALLOWED = {"http", "https", "mailto"}


def _reader(preset: str) -> MarkdownIt:
    reader = MarkdownIt(preset).enable("table")
    reader.validateLink = lambda url: True  # type: ignore[method-assign]
    return reader


_READERS = [_reader("commonmark"), _reader("js-default")]


def _render(markdown: str, readers: list[MarkdownIt] = _READERS) -> tuple[list[str], str]:
    """Adresy odnośników i obrazów oraz widoczny tekst, domyślnie ze wszystkich czytników."""
    targets: list[str] = []
    visible: list[str] = []
    for reader in readers:
        for block in reader.parse(markdown):
            for token in [block, *(block.children or [])]:
                if token.type in ("link_open", "image"):
                    targets.append(str(token.attrs.get("href", token.attrs.get("src", ""))))
                if token.type in ("text", "code_inline", "fence", "code_block"):
                    visible.append(token.content)
    return targets, "".join(visible)


def _scheme(url: str) -> str:
    """Schemat tak, jak odczyta go przeglądarka: bez znaków sterujących na początku i TAB/CR/LF."""
    url = re.sub(r"[\t\r\n]", "", url.lstrip("".join(map(chr, range(33)))))
    found = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", url)
    return found[1].lower() if found else ""


def _before_links(source: str, mode: str) -> str:
    """Wynik bez ochrony odnośników: w `html` strona jest wcześniej składana na nowo."""
    return html_to_markdown(source) if mode == "html" else source


def _assert_safe(markdown: str) -> None:
    targets, _ = _render(markdown)
    assert [url for url in targets if _scheme(url) not in _ALLOWED | {""}] == [], markdown


# (źródło, widoczna etykieta, widoczny adres)
BLOCKED = [
    ("[klik](javascript:alert(1))", "klik", "javascript:alert(1)"),
    ("<p>[klik](javascript:alert(1))</p>", "klik", "javascript:alert(1)"),
    ("<p><code>[klik](javascript:alert(1))</code></p>", "klik", "javascript:alert(1)"),
    ("[klik](data:text/html,x)", "klik", "data:text/html,x"),
    ("[klik](vbscript:x)", "klik", "vbscript:x"),
    ("<javascript:alert(1)>", "javascript:alert(1)", "javascript:alert(1)"),
    ("zob. <data:text/html,x> tutaj", "zob.", "data:text/html,x"),
    ("[k][1]\n\n[1]: javascript:alert(1)", "[k][1]", "javascript:alert(1)"),
    ("[k][1]\n\n[1]:\n  javascript:alert(1)", "[k][1]", "javascript:alert(1)"),
    ("[k][1]\n\n[1]: <javascript:alert(1)>", "[k][1]", "javascript:alert(1)"),
    ("![opis](javascript:alert(1))", "opis", "javascript:alert(1)"),
    ("![opis](data:image/svg+xml,x)", "opis", "data:image/svg+xml,x"),
    ("[klik](dowolny-schemat:x)", "klik", "dowolny-schemat:x"),
    ("[klik](file:///plik.txt)", "klik", "file:///plik.txt"),
    ("[klik](JavaScript:alert(1))", "klik", "JavaScript:alert(1)"),
    ("[klik](JAVASCRIPT:alert(1))", "klik", "JAVASCRIPT:alert(1)"),
    ("<JAVASCRIPT:alert(1)>", "", "JAVASCRIPT:alert(1)"),
    ("[klik](java&#115;cript:alert(1))", "klik", "javascript:alert(1)"),
    ("[klik](java&#x73;cript&colon;alert(1))", "klik", "javascript:alert(1)"),
    ("[klik](javascript\\:alert(1))", "klik", "alert(1)"),
    ("[klik](\x01javascript:x)", "klik", "javascript:x"),
    ("[klik](<\x01javascript:x>)", "klik", "javascript:x"),
    ("[klik](< javascript:x>)", "klik", "javascript:x"),
    ("[klik]( javascript:x)", "klik", "javascript:x"),
    ("[klik](\n\tjavascript:x)", "klik", "javascript:x"),
    ("[klik](&#9;javascript:x)", "klik", "javascript:x"),
    ("[klik](<java\tscript:x>)", "klik", "script:x"),
    ("[a](<javascript:x>)", "a", "javascript:x"),
    ('[a](javascript:x "tytuł")', "a", "javascript:x"),
    ("> [a](\n> javascript:x)", "a", "javascript:x"),
    ("- [a](javascript:x)\n- [b](data:x)", "b", "data:x"),
    ("| a |\n| --- |\n| [a](javascript:x) |", "a", "javascript:x"),
    ("[a](<javascript:x\u00a0y>)", "a", "javascript:x"),
    ("<javascript:x\u00a0y>", "javascript:x", "javascript:x"),  # twarda spacja nie kończy autolinku
    ("<javascript:x\u2003y>", "javascript:x", "javascript:x"),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("source", "label", "address"), BLOCKED)
def test_niedozwolony_schemat_nie_jest_odnosnikiem(
    mode: str, source: str, label: str, address: str
) -> None:
    cleaned = clean_page(source, mode)
    targets, visible = _render(cleaned)
    assert targets == []
    assert label in visible
    assert address in visible


ALLOWED = [
    "[a](http://example.com/a?b=1#c)",
    "[a](https://example.com/a:b)",
    "[a](mailto:jan@example.com)",
    "[a](HTTPS://example.com)",
    "[a](doc/plik.md)",
    "[a](" + "a" * 260 + "/plik.md)",
    "[a](./plik:1.md)",
    "[a](/sciezka?x=a:b)",
    "[a](#kotwica)",
    "[a](//example.com/x)",
    '[a](https://example.com "tytuł: x")',
    "![opis](obrazy/rys.png)",
    "[k][1]\n\n[1]: https://example.com/x",
    "[k][1]\n\n[1]: #kotwica",
    "Wzór [1](2): a nie odnośnik oraz f[i](x) i [Uwaga]: zwykły tekst: dalej.",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("source", ALLOWED)
def test_dozwolone_odnosniki_bez_zmian(mode: str, source: str) -> None:
    cleaned = clean_page(source, mode)
    assert cleaned == _before_links(source, mode)
    if mode == "text":
        assert cleaned == source
        assert _render(cleaned)[0]


def test_dozwolone_autolinki_bez_zmian_w_trybie_text() -> None:
    source = "<https://example.com/x> i <jan@example.com>, a także a<b: c>d."
    assert clean_page(source, "text") == source
    assert len(_render(source)[0]) == 2 * len(_READERS)


CODE = [
    "```\n[a](javascript:x)\n[1]: javascript:x\n```",
    "Opis\n\n```md\n[a](javascript:x)\n```\n\nDalej `i<n` koniec.",
    "~~~\n<javascript:alert(1)>\n~~~",
    "Opis\n\n  ```\n[a](javascript:x)\n```",  # wcięte otwarcie poza listą, treść bez wcięcia
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("source", CODE)
def test_blok_kodu_bez_zmian(mode: str, source: str) -> None:
    cleaned = clean_page(source, mode)
    assert cleaned == _before_links(source, mode)
    assert "[a](javascript:x)" in cleaned or "<javascript:alert(1)>" in cleaned
    _assert_safe(cleaned)


# Czytniki różnie wyznaczają granice kodu wierszowego, więc ochrona od nich nie zależy:
# niedozwolony adres w kodzie wierszowym to zwykły tekst o tej samej treści.
INLINE_CODE = [
    ("`[a](javascript:x)`", "[a](javascript:x)"),
    ("Kod `[a](javascript:x)` w zdaniu.", "Kod [a](javascript:x) w zdaniu."),
    ("Kod ``<javascript:x>`` w zdaniu.", "Kod <javascript:x> w zdaniu."),
    ("Kod `` `[a](data:x)` `` w zdaniu.", "Kod `[a](data:x)` w zdaniu."),
    ("Wpis `[1]: data:x` koniec.", "Wpis [1]: data:x koniec."),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("source", "text"), INLINE_CODE)
def test_niedozwolony_adres_w_kodzie_wierszowym_to_tekst(mode: str, source: str, text: str) -> None:
    source = source if mode == "text" else source.replace("<", "&lt;").replace(">", "&gt;")
    cleaned = clean_page(source, mode)
    targets, visible = _render(cleaned)
    assert targets == []
    assert visible == text * len(_READERS)


@pytest.mark.parametrize("mode", MODES)
def test_zwykly_kod_wierszowy_bez_zmian(mode: str) -> None:
    source = (
        "Kod `i<n`, `[a](https://example.com)`, `a[i](x)`, `vector<std::string>` i `[b](doc.md)`."
    )
    assert clean_page(source, mode) == source


@pytest.mark.parametrize("mode", MODES)
def test_symbol_zastepczy_zostaje_w_kodzie_a_poza_nim_nie_jest_odnosnikiem(mode: str) -> None:
    source = "Wpisz `ssh <host:port>`."
    assert clean_page(source, mode) == source
    # Obok groźnego adresu w tym samym kodzie: cały kod staje się tekstem.
    for text in ("Podaj <host:port>.", "Kod `<host:port> [x](data:y)`.", "Kod `<ms-x:/id>`."):
        targets, visible = _render(clean_page(text, mode))
        assert targets == []
        assert visible == text.replace("`", "") * len(_READERS)


@pytest.mark.parametrize(
    "source",
    [
        "[z](`javascript:y[b](javascript:x)`)",  # bez grawisów: adres zewnętrznego odnośnika
        "<javascript:x<javascript:y>",  # bez wewnętrznego `<`: dłuższy autolink
        "<data:x[a](<data:x>)>",
        "<vbscript:y[a](<data:x>)](1.",
    ],
)
def test_zmiana_wewnatrz_nie_odslania_zewnetrznego_adresu(source: str) -> None:
    _assert_safe(clean_page(source, "text"))


# Grawisy, które tylko wyglądają na kod: czytnik widzi tu odnośnik.
FAKE_CODE = [
    "a ` b\n` [a](javascript:x) `c`",  # kod zaczęty wiersz wyżej
    "\\`[a](javascript:x)`",  # grawis po ukośniku
    "<http://x`>[a](javascript:x) `",  # grawis w autolinku
    "[x](<`>)[a](javascript:x) `",  # grawis w adresie
    '[x](y "t\n` ")[a](javascript:x) `',  # grawis w tytule
    "[x](`)[a](javascript:x)`)",
    "| a | b | c |\n| --- | --- | --- |\n| `a | [a](javascript:x) | b` |",  # kreska dzieli kod
    "- a\n  ```\n  kod\n[a](javascript:x)\n",  # ogrodzenie kończy się razem z listą
    "``` a ` b\n[a](javascript:x)\n```",  # grawis w opisie: to nie ogrodzenie
    "```\nkod\n```\n[a](javascript:x)",
    "~~~\nkod\n~~~~\n[a](javascript:x)\n~~~",
]


@pytest.mark.parametrize("source", FAKE_CODE)
def test_pozorny_kod_nie_chroni_odnosnika(source: str) -> None:
    _assert_safe(clean_page(source, "text"))


def test_wiersz_z_nbsp_nie_konczy_pozornego_kodu() -> None:
    # Wiersz z samą twardą spacją nie jest pusty: akapit i kod zaczęty wyżej trwają dalej.
    source = "a ` b\n\u00a0\n` [tekst](data:x) `c` i [ok](https://example.com)"
    targets, visible = _render(clean_page(source, "text"))
    assert targets == ["https://example.com"] * len(_READERS)
    assert "tekst" in visible
    assert "data:x" in visible


@pytest.mark.parametrize(("address", "active"), [("javascript:x", 0), ("https://example.org", 1)])
def test_grawisy_w_etykiecie_i_tytule_definicji_to_nie_kod(address: str, active: int) -> None:
    # Grawis w etykiecie i grawis w tytule nie tworzą kodu obejmującego `]:`.
    source = f'[test][a`]\n\n[a`]: {address} "t`"'
    cleaned = clean_page(source, "text")
    for reader in _READERS:
        assert _render(source, [reader])[0] == [address]
        assert _render(cleaned, [reader])[0] == [address] * active


def test_kolejne_definicje_bez_pustego_wiersza() -> None:
    # Druga definicja tuż pod niedozwoloną pozostaje definicją, a nie jej dalszym ciągiem.
    ftp, https = "ftp://example.org/stare", "https://example.org/pomoc"
    source = f"[Archiwum][a] i [Pomoc][p].\n\n[a]: {ftp}\n[p]: {https}"
    cleaned = clean_page(source, "text")
    for reader in _READERS:
        assert _render(source, [reader])[0] == [ftp, https]
        targets, visible = _render(cleaned, [reader])
        assert targets == [https]
        assert ftp in visible


def test_grawis_w_autolinku_email() -> None:
    # Grawis w nazwie skrzynki należy do autolinku, więc nie chroni odnośnika jako kod.
    source = "<1`@example.com> [a](javascript:x) `"
    targets, visible = _render(clean_page(source, "text"))
    assert [url for url in targets if not url.startswith("mailto:")] == []
    assert "javascript:x" in visible


def test_ogrodzenie_w_komentarzu_html_nie_chroni_odnosnika() -> None:
    # Czytnik z HTML: komentarz kończy się na wierszu z `-->`, a ``` w środku niczego nie otwiera.
    source = "<!--\n```\n-->\n[tekst](data:x) i [ok](https://example.com)"
    targets, visible = _render(clean_page(source, "text"), [_reader("commonmark")])
    assert targets == ["https://example.com"]
    assert "tekst" in visible
    assert "data:x" in visible


@pytest.mark.parametrize("above", ["| a |\n| --- |\n| b |\n", "a\n| --- |\nb\n", "> ```\n"])
def test_ogrodzenie_tuz_pod_tabela_lub_cytatem_nie_chroni_odnosnika(above: str) -> None:
    # Qt czyta takie `~~~` jako dalszy ciąg tabeli, a odnośnik pod nim jako odnośnik.
    fence = "~~~\n[a](javascript:x)\n~~~"
    assert "](javascript:" not in clean_page(above + fence, "text")
    # Niepewne zamknięcie mogło otworzyć nowy blok, więc dalsze ogrodzenia też nie chronią.
    assert "](javascript:" not in clean_page(above + "~~~\nx\n\ny\n~~~\n\n" + fence, "text")
    assert clean_page(above + "\n" + fence, "text") == above + "\n" + fence


def test_znak_sterujacy_przed_schematem_autolinku() -> None:
    assert clean_page("<\x01javascript:x>", "text").startswith("&#60;")


def test_tryb_none_nietkniety() -> None:
    source = "[klik](javascript:alert(1)) <javascript:x>\n\n[1]: data:x"
    assert clean_page(source, "none") == source


@pytest.mark.parametrize("mode", MODES)
def test_link_i_przyklad_w_jednym_wierszu(mode: str) -> None:
    cleaned = clean_page("[klik](javascript:alert(1)) i `[a](javascript:x)`", mode)
    targets, visible = _render(cleaned)
    assert targets == []
    assert visible == "[klik](javascript:alert(1)) i [a](javascript:x)" * len(_READERS)


def test_ochrona_html_bez_zmian() -> None:
    source = '<p><a href="javascript:x">a</a> <b>[k](data:x)</b> &lt;script&gt;</p>'
    cleaned = clean_page(source, "html")
    _assert_safe(cleaned)
    assert "<" not in cleaned
    assert "href" not in cleaned


def test_wiele_odnosnikow_i_niedomknietych_nawiasow() -> None:
    # Zamiast progu czasu zależnego od maszyny: długa strona i dokładny wynik.
    prefix = "](" * 20_000
    unit = "`[a](javascript:x)` [b](data:x)\n\n"
    cleaned = clean_page(prefix + "\n\n" + unit * 10_000, "text")
    expected = "&#91;a&#93;&#40;javascript:x&#41; [b]&#40;data:x)\n\n"
    assert cleaned.startswith(prefix + "\n\n")
    assert cleaned.count(expected.rstrip()) == 10_000
