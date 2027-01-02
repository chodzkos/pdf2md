"""Czyszczenie surowego wyniku strony VLM-OCR — czyste funkcje, bez sieci i modeli.

- `strip_grounding()` — usuwa znaczniki ugruntowania `<|det|>…<|/det|>` (współrzędne bloków)
  wraz z poprzedzającą je etykietą `<|ref|>…<|/ref|>`.
- `strip_empty_think()` — usuwa PUSTY blok `<think></think>` (modele z wyłączonym rozumowaniem).
- `html_to_markdown()` — zamienia blokowy HTML (np. Chandra) na Markdown.

Bezpieczeństwo `html_to_markdown()`: HTML z modelu jest niezaufany. W trybie `html` znaczniki
z przykładów kodu mają być widoczne jako tekst, a nie interpretowane jako HTML. Treść `<script>`,
`<style>` i podobnych jest odrzucana, adresy (`href`, `src`) i obrazy pomijane, a każdy `<` mogący
otworzyć tag w tekście jest zapisywany jako `&lt;`. LIMIT: tekst nie jest ucieczkowany pod kątem
składni Markdown (np. dosłowne `[a](b)` w treści zostaje), bo zniszczyłoby to zwykły tekst stron.

Kod (`` `…` ``, blok ogrodzony, `<pre>`) zostaje kodem z dosłownymi `<argumentami>`. Wyjątek: kod
wierszowy z HTML, który mógłby zadziałać (tag z atrybutem, `<script>`, `<!--`), jest zwykłym tekstem
z encjami. Czytniki Markdown różnie wyznaczają granice kodu wierszowego, więc bezpieczeństwo nie
może od nich zależeć. LIMIT: kod wierszowy musi się mieścić w jednym wierszu i w jednym elemencie.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from html import escape
from html.parser import HTMLParser
from itertools import groupby

from markdown_it import MarkdownIt

from pdf2md.core.entities import decode_entities

# ── znaczniki ugruntowania i rozumowania ──────────────────────────────────────

# Zawartość ograniczona długością i bez `<`, żeby niedomknięte znaczniki nie dawały
# kwadratowego czasu wyszukiwania.
_REF_DET_RE = re.compile(r"<\|ref\|>[^<]{0,200}<\|/ref\|>\s*<\|det\|>[^<]{0,4096}<\|/det\|>")
_DET_RE = re.compile(r"<\|det\|>[^<]{0,4096}<\|/det\|>")
_STRAY_TAG_RE = re.compile(r"<\|/?(?:ref|det)\|>")
# Po bloku znikają tylko puste wiersze: wcięcie pierwszego wiersza treści może być kodem.
_EMPTY_THINK_RE = re.compile(r"<think>\s*</think>(?:[ \t]*\n)*")
_BLANK_START_RE = re.compile(r"\A(?:[ \t]*\n)+")


def _trim_blank_edges(text: str) -> str:
    """Usuń puste wiersze z początku i białe znaki z końca, bez wcięcia pierwszego wiersza."""
    return _BLANK_START_RE.sub("", text).rstrip()


def strip_grounding(text: str) -> str:
    """Usuń `<|det|>` z etykietą `<|ref|>`; `<|ref|>` bez `<|det|>` zostawia sam tekst."""
    text = _REF_DET_RE.sub("", text)
    text = _DET_RE.sub("", text)
    return _STRAY_TAG_RE.sub("", text)


def strip_empty_think(text: str) -> str:
    """Usuń tylko puste bloki `<think>…</think>`; niepusty zostaje nietknięty."""
    if not _EMPTY_THINK_RE.search(text):
        return text
    return _trim_blank_edges(_EMPTY_THINK_RE.sub("", text))


# ── HTML → Markdown ──────────────────────────────────────────────────────────

#: Tagi, których CAŁA zawartość jest odrzucana.
_SKIP_TAGS = frozenset(
    {"script", "style", "template", "iframe", "object", "noscript", "svg", "head", "select"}
)
_HEADINGS = {f"h{i}": i for i in range(1, 7)}
_BLOCK_TAGS = frozenset(
    {
        "p", "div", "section", "article", "blockquote", "figure", "figcaption",
        "header", "footer", "main", "aside", "nav", "address", "dl", "dt", "dd",
        "body", "html",
    }
)  # fmt: skip
_CELL_TAGS = frozenset({"td", "th"})
#: Tagi, których początek i koniec wewnątrz `<pre>` dzielą kod na wiersze.
_PRE_LINE_TAGS = (
    _BLOCK_TAGS | frozenset(_HEADINGS) | {"li", "ul", "ol", "table", "tr", "caption", "hr"}
)
_MAX_COLSPAN = 50
_WS_RE = re.compile(r"\s+")
_TAG_OPEN_RE = re.compile(r"<(?=[A-Za-z/!?]|\Z)")  # na końcu: dalej może stać kod
_ENTITY_LIKE_RE = re.compile(r"&(?=#?[A-Za-z0-9]+;)")


def _neutralize(text: str) -> str:
    """Tekst nie może otworzyć tagu HTML, utworzyć encji ani zmienić granic kodu obok.

    Kod zawiera dosłowny HTML, więc luźny grawis albo `~~~` z tekstu mógłby przesunąć
    ogrodzenie i uruchomić jego treść.
    """
    text = _ENTITY_LIKE_RE.sub("&amp;", text)
    text = _TAG_OPEN_RE.sub("&lt;", text)
    return re.sub(r"~(?=~~)", "&#126;", text.replace("`", "&#96;"))


# Kod Markdown jest podmieniany na własne znaczniki przed parsowaniem HTML.
_FENCE_RE = re.compile(r"( {0,3})(`{3,}+|~{3,}+)([^`]*)")
_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)([^\n]{0,2000}?[^`\n])\1(?!`)")
_COMMENT_RE = re.compile(r"<!--.*?-->")
_COMMENT_EDGE_RE = re.compile(r"<!--|-->")
_SPAN_REST_RE = re.compile(r"[^`\n]*`")  # do najbliższego grawisu w tym samym wierszu
_PRE_TAG_RE = re.compile(r"<(/?)pre(?=[\s/>])", re.I)
# Poza `<pre>` kod wierszowy i jednowierszowy komentarz nie zawierają prawdziwego tagu `<pre>`.
_NOT_MARKUP_RE = re.compile(_COMMENT_RE.pattern + "|" + _SPAN_RE.pattern)
# Zamknięty komentarz (także wielowierszowy) jest dopasowany w całości, więc `<pre>` w jego
# treści nie otwiera bloku sięgającego prawdziwego `</pre>`.
_PRE_OR_SPAN_RE = re.compile(r"(?s:<!--.*?-->)|(?is:<pre[ >].*?</pre>)|" + _SPAN_RE.pattern)
# Granica elementów: zamknięcie i zaraz po nim otwarcie następnego.
_ELEMENT_EDGE_RE = re.compile(r"</([A-Za-z][\w-]*)\s*>\s*<[A-Za-z]")
_CODE_TAG = "pdf2md-kod"
# Cała odpowiedź w jednym ogrodzeniu wyraźnie oznaczonym `html`, której treść po białych
# znakach zaczyna się od `<` (dowolny tag albo komentarz): to strona, a nie przykład kodu,
# więc ogrodzenie jest tylko opakowaniem dodanym przez model.
_WRAPPED_PAGE_RE = re.compile(
    r"\s*(`{3,}|~{3,})html[ \t]*\n(?=\s*<)((?:(?!\n {0,3}\1).)*)\n {0,3}\1[`~]*\s*",
    re.I | re.S,
)
_LANG_RE = re.compile(r"[\w+#.-]{1,30}")
_QUOTE_START_RE = re.compile(r"[\w$/~-]")  # początek słowa w cytacie: `make', `-y', `/usr'
# Pierwszy apostrof zamyka cytat: stoi tuż za znakiem niebiałym i nie zaczyna słowa
# (`-y', `make install'), inaczej niż apostrof otwierający argument (`echo '<plik>' `).
_QUOTE_END_RE = re.compile(r"[^']+(?<!\s)'(?!\w)")


class _Code(str):
    """Surowa treść kodu wierszowego w buforze akapitu — odróżniona typem od zwykłego tekstu.

    Grawisy dodaje dopiero `_finish_inline`, raz na grupę sąsiadujących fragmentów: osobno
    ogrodzone fragmenty zlałyby się w jedno ogrodzenie z treścią poza kodem.
    """


def _mark_fences(text: str) -> str:
    """Zamień bloki ogrodzone na `<pre>`; blok bez zamknięcia zostaje zwykłym tekstem.

    Otwarcie i zamknięcie mogą mieć niezależnie do trzech spacji wcięcia; z wierszy treści znika
    najwyżej tyle spacji, ile ma otwarcie (jak w Markdown). Wewnątrz HTML `<pre>` ogrodzenie
    jest dosłowną treścią, a `<pre>` wewnątrz ogrodzenia — dosłownym kodem. W komentarzu HTML,
    także wielowierszowym, `<pre>` i ogrodzenia są ignorowane aż do `-->`. Tekst za otwarciem,
    który nie jest samą nazwą języka (```` ``` $ make ````), staje się pierwszym wierszem kodu.
    """
    done: list[str] = []
    block: list[str] = []
    fence = lang = ""
    indent = 0
    in_pre = in_comment = False
    pos = 0  # początek następnego wiersza w `text`

    def span_mark(span: re.Match[str]) -> str:
        # Kod, którego grawis zamykający leży w komentarzu, zostawia po sobie otwarcie komentarza.
        end = pos - 1 - len(span.string) + span.end()
        if span[1] and _comment_end(_COMMENT_RE.sub("", span[2]), text, end):
            return "<!--"
        return ""

    for line in text.split("\n"):
        pos += len(line) + 1
        if fence:
            closing = line.lstrip(" ")
            if (
                len(line) - len(closing) <= 3
                and closing.startswith(fence)
                and not closing.rstrip().strip(fence[0])
            ):
                rows = [row[:indent].lstrip(" ") + row[indent:] for row in block[1:]]
                attr = ""
                if _LANG_RE.fullmatch(lang):
                    attr = f' data-lang="{lang}"'
                elif lang:  # to nie sama nazwa języka, tylko treść: pierwszy wiersz kodu
                    rows.insert(0, lang)
                code = "\n".join(rows)
                done.append(f"<pre{attr}>\n{escape(code)}</pre>")
                block, fence = [], ""
            else:
                block.append(line)
        elif not in_pre and not in_comment and (opening := _FENCE_RE.fullmatch(line)):
            indent, fence, lang, block = len(opening[1]), opening[2], opening[3].strip(), [line]
        else:
            done.append(line)  # oryginalny wiersz; niżej `line` to tylko część z prawdziwymi tagami
            if in_comment:
                _, closed, line = line.partition("-->")
                in_comment = not closed
            if not in_pre and "<!--" in line:
                line = _COMMENT_RE.sub("", _NOT_MARKUP_RE.sub(span_mark, line))
                line, opened, _ = line.partition("<!--")
                in_comment = in_comment or bool(opened)
            elif not in_pre and "`" in line:
                line = _SPAN_RE.sub("", line)
            for slash in _PRE_TAG_RE.findall(line):
                in_pre = not slash
    return "\n".join(done + block)


def _is_open(tag: str, match: re.Match[str]) -> bool:
    """Czy element `tag` jest otwarty w miejscu, w którym zaczyna się kod."""
    before = match.string[max(0, match.start() - 20_000) : match.start()].lower()
    opened = max(before.rfind(f"<{tag.lower()}{end}") for end in (">", " ", "\n", "\t"))
    return opened > before.rfind(f"</{tag.lower()}")


def _comment_end(code: str, text: str, end: int) -> int | None:
    """Zwróć koniec komentarza, jeśli grawis tuż przed `end` leży w jego wnętrzu.

    Tak jest, gdy kod ma niezamknięte `<!--`, a pierwszym znacznikiem komentarza za nim, także
    w dalszym wierszu, jest `-->`. Grawisy po drodze nie przerywają szukania, bo treść komentarza
    jest dowolna. Wyjątek: `-->` w osobnym kodzie wierszowym to przykład (`` `<!--` i `-->` ``).
    Jedno wyszukiwanie kończy się najpóźniej na `<!--` następnego takiego kodu, więc długa strona
    nie jest przeglądana wielokrotnie.
    """
    if "<!--" not in code:
        return None
    edge = _COMMENT_EDGE_RE.search(text, end)
    if edge is None or edge[0] == "<!--":  # nowy komentarz: `<!--` w kodzie było przykładem
        return None
    # Tylko dosłowny ogranicznik (sam lub w cudzysłowie, np. `echo '-->' y`) może być
    # osobnym przykładem. Inaczej grawis w komentarzu mógłby się połączyć z kodem za nim.
    quote = text[edge.start() - 1]
    if quote not in "`'\"" or not text.startswith(quote, edge.end()):
        return edge.end()
    line = max(end, text.rfind("\n", end, edge.start()) + 1)
    in_span = text.count("`", line, edge.start()) % 2 and _SPAN_REST_RE.match(text, edge.end())
    return None if in_span else edge.end()


def _mark_spans(text: str) -> str:
    """Pomiń cały komentarz, nawet jeśli pierwszy grawis w nim wygląda jak koniec kodu."""
    parts: list[str] = []
    pos = copied = 0
    while match := _PRE_OR_SPAN_RE.search(text, pos):
        pos = match.end()
        if match[1] is None:  # cały komentarz albo `<pre>…</pre>` — bez zmian, dla parsera HTML
            continue
        code = _COMMENT_RE.sub("", match[2])
        if after := _comment_end(code, text, pos):
            pos = after
            continue
        if _opens_quote(match):
            # Para to tekst, ale jej ostatni grawis może jeszcze otwierać kod (`cat <plik>`).
            pos -= len(match[1])
            continue
        parts.extend((text[copied : match.start()], _mark_span(match, code)))
        copied = pos
    parts.append(text[copied:])
    return "".join(parts)


def _opens_quote(match: re.Match[str]) -> bool:
    """Czy ostatni grawis pary otwiera cytat albo kod, zamiast zamykać kod.

    Tak jest po odstępie i tuż przed słowem (`make' … `make install'); kropka, nawias czy tag
    za grawisem to koniec kodu (`cat <cel> `.). Przed `<` grawis otwiera kod tylko wtedy, gdy
    pierwszy apostrof pary zamyka cytat (`-y', potem `<b>…</b>`, także `make install', …);
    apostrof otwierający argument polecenia (`echo '<plik>' `) niczego nie zmienia.
    """
    inner, text, end = match[2], match.string, match.end()
    if not inner[-1].isspace() or inner[0].isspace():
        return False
    if _QUOTE_START_RE.match(text, end):
        return True
    return text.startswith("<", end) and bool(_QUOTE_END_RE.match(inner))


def _mark_span(match: re.Match[str], code: str) -> str:
    # Dwa pojedyncze grawisy z odstępami wokół elementu HTML w środku prozy to znaki z tekstu.
    # Sam odstęp (` `), polecenia z argumentami (` cat <cel> `) i sam przykład HTML
    # (` <b>tekst</b> `) zostają kodem.
    inner = match[2].strip()
    if (
        match[1] == "`"
        and match[2][0].isspace()
        and match[2][-1].isspace()
        and "</" in inner
        and not (inner.startswith("<") and inner.endswith(">"))
    ):
        return match[0]
    # Dwa luźne grawisy w różnych elementach to nie kod. Granicą jest
    # `</li><li>` tylko wtedy, gdy `<li>` otwarto przed grawisem; inaczej to przykład kodu.
    # Komentarz w całości między grawisami jest kodem, więc badanie go pomija.
    if any(
        f"<{edge[1]}" not in code[: edge.start()] and _is_open(edge[1], match)
        for edge in _ELEMENT_EDGE_RE.finditer(code)
    ):
        return match[0]
    # W HTML `&lt;cel&gt;` to zapis `<cel>`, a w kodzie Markdown encja byłaby widoczna dosłownie.
    return f"<{_CODE_TAG}>{escape(decode_entities(match[2]))}</{_CODE_TAG}>"


def _fence_for(code: str, shortest: int) -> str:
    """Ciąg grawisów dłuższy niż jakikolwiek w kodzie."""
    return "`" * max([shortest, *(len(run) + 1 for run in re.findall(r"`+", code))])


def _code_span(code: str) -> str:
    fence = _fence_for(code, 1)
    pad = " " if code.startswith("`") or code.endswith("`") else ""
    return f"{fence}{pad}{code}{pad}{fence}"


# Tylko bloki: do rozpoznania wierszy tabel treść wierszowa nie jest potrzebna.
_TABLE_PARSER = MarkdownIt("commonmark").enable("table").disable("inline")
# Wiersz, który czytnik mógłby uznać za separator tabeli (także w cytacie).
_SEPARATOR_LIKE_RE = re.compile(r"[ >|:-]*")


def _table_rows(text: str) -> set[int]:
    """Numery wierszy `text`, które czytnik Markdown uzna za tabelę."""
    rows: set[int] = set()
    for token in _TABLE_PARSER.parse(text):
        if token.type == "table_open" and token.map:
            rows.update(range(*token.map))
    return rows


def _escape_table_code(plain: str, escaped: str) -> str:
    """Wybierz wiersze z `\\|` w kodzie tam, gdzie akapit jest tabelą Markdown.

    `plain` i `escaped` różnią się tylko kreskami w kodzie wierszowym. Tabele są rozpoznawane
    w `escaped`, bo kreska w kodzie nagłówka zmienia liczbę kolumn, a z nią rozpoznanie tabeli.
    Poza tabelą kod wraca do `plain`, ale goła kreska mogłaby zrobić z wiersza nagłówek, jeśli
    następny wygląda jak separator. Pierwsze `|` separatora staje się wtedy encją: czytnik
    pokaże to samo, a wiersz z `&` separatorem nie jest. Separator bez `|` nie wymaga zmiany,
    bo nie da dwóch kolumn, a tylko wtedy kreska w kodzie tworzy nagłówek.
    """
    rows = _table_rows(escaped)
    plain_lines = plain.split("\n")
    lines = list(plain_lines)
    for idx, (line, safe) in enumerate(zip(plain_lines, escaped.split("\n"), strict=True)):
        if idx in rows:
            lines[idx] = safe
        elif (
            line != safe
            and idx + 1 < len(lines)
            and idx + 1 not in rows
            and _SEPARATOR_LIKE_RE.fullmatch(lines[idx + 1])
        ):
            lines[idx + 1] = lines[idx + 1].replace("|", "&#124;", 1)
    return "\n".join(lines)


# Kod wierszowy z takim HTML nigdy nie trafia do wyniku w grawisach: czytniki Markdown różnie
# wyznaczają granice kodu, więc tekst obok mógłby go uruchomić. Po kolei: komentarz i podobne,
# tag z atrybutem, tag z atrybutem aktywnym nawet przy niepoprawnym zapisie, tagi zmieniające
# sposób czytania dalszego tekstu. Zwykły kod (`i<n; i+=2`, `<input.txt`) i tag bez atrybutów
# (`<cel>`, `<plik wejściowy>`, `<input>`) są nieszkodliwe także poza kodem.
_UNSAFE_CODE_RE = re.compile(
    r"<(?:!--|!\[|!doctype|\?|(?:javascript|vbscript|data):"
    r"|[a-z][a-z0-9-]*(?:\s+[a-z_:][\w.:-]*)*\s+[a-z_:][\w.:-]*\s*="
    r"|[a-z][^<>]*[\s/\"'](?:on[a-z]+|src|srcdoc|srcset|href|xlink:href|action|formaction|style"
    r"|poster|background)\s*="
    r"|/?(?:script|style|iframe|noscript|noembed|noframes|xmp|plaintext|textarea|svg|math)"
    r"(?=[\s/>]|\Z))",
    re.I,
)
# Znaki, które w środku tekstu budują składnię Markdown, i te, które robią to na jego początku.
_SYNTAX_RE = re.compile(r"[\\`*_\[\]()|~]|\A[#+=:-]")


def _literal(text: str) -> str:
    """Zapisz składnię encjami: czytnik pokaże to samo, ale niczego nie zbuduje."""
    text = text.replace("&", "&amp;")
    text = _SYNTAX_RE.sub(lambda match: f"&#{ord(match[0])};", text)
    return text.replace("<", "&lt;").replace(">", "&gt;")


class _MarkdownBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self._buf: list[str] = []
        self._skip_depth = 0
        self._code: list[str] | None = None  # treść otwartego `<pre>` albo kodu wierszowego
        self._pre_lang = ""
        self._code_block = False  # otwarty kod to `<pre>`, a nie kod wierszowy
        self._code_sep = ""  # odłożona granica elementu w `<pre>`: nowy wiersz albo spacja
        self._pre_line_start = True  # koniec kodu w `<pre>` to początek wiersza albo jego wcięcie
        self._heading: int | None = None
        # listy
        self._lists: list[list[object]] = []  # [rodzaj, licznik]
        self._list_lines: list[str] = []
        self._li_prefix: str | None = None
        # tabele (tylko najbardziej zewnętrzna ma strukturę; zagnieżdżone → tekst)
        self._table_depth = 0
        self._rows: list[list[str]] = []
        self._cell: list[str] | None = None
        self._cell_span = 1
        self._saved_buf: list[str] = []

    # ── pomocnicze ──
    def _emit(self, block: str) -> None:
        if block:
            self.blocks.append(block)

    def _finish_inline(self, parts: list[str], single_line: bool = False) -> str:
        """Złóż akapit; `single_line` (nagłówek, lista, komórka) zamienia nowe wiersze na spacje.

        Kod z groźnym HTML (`_UNSAFE_CODE_RE`) jest zapisywany jako zwykły tekst z encjami. W
        akapicie wielowierszowym `|` w kodzie na wierszu tabeli Markdown dostaje ukośnik, jak w
        komórce tabeli HTML — inaczej kreska podzieliłaby kod między komórki.
        """
        done: list[str] = []
        piped: list[int] = []  # pozycje grup kodu z kreską
        line_end = " " if single_line else "\n"
        for is_code, group in groupby(parts, key=lambda part: isinstance(part, _Code)):
            text = "".join(group)
            if not is_code:
                text = re.sub(r" *\n[ \n]*", line_end, re.sub(r" {2,}", " ", text))
                done.append(_neutralize(text))
            else:
                if done:
                    # Ukośnik tuż przed kodem wyłączyłby jego pierwszy znak; podwojony jest widoczny.
                    done[-1] += "\\" * (len(done[-1]) - len(done[-1].rstrip("\\")))
                if _UNSAFE_CODE_RE.search(text):
                    done.append(_literal(text))
                    continue
                if "|" in text:
                    piped.append(len(done))
                done.append(_code_span(text))  # jedno ogrodzenie na całą grupę sąsiadującego kodu
        result = "".join(done).strip()
        if single_line or not piped or "\n" not in result:
            return result  # bez kodu z kreską albo bez nowych wierszy nie ma czego parsować
        for idx in piped:
            done[idx] = done[idx].replace("|", "\\|")
        return _escape_table_code(result, "".join(done).strip())

    def _code_edge(self, tag: str) -> None:
        """W `<pre>` granica bloku to nowy wiersz, a komórki — spacja; dopisze je `handle_data`.

        Separator czeka na następny tekst, więc stykające się granice dają jeden podział,
        a granica na końcu wiersza (także po jego wcięciu) albo kodu — żadnego.
        """
        if not self._code_block:
            return
        if tag in _PRE_LINE_TAGS:
            self._code_sep = "\n"
        elif tag in _CELL_TAGS and not self._code_sep:
            self._code_sep = " "

    def _end_code(self, block: bool) -> None:
        if self._code is None:
            return
        code = re.sub(r"\r\n?", "\n", "".join(self._code))  # sam CR też kończy wiersz Markdown
        self._code = None
        if block:
            code = code.removeprefix("\n").rstrip()
        if not (code.strip() if block else code):
            return  # kod wierszowy z samych spacji to treść, np. opis separatora
        if block and self._cell is None and not self._lists and self._heading is None:
            fence = _fence_for(code, 3)
            self._emit(f"{fence}{self._pre_lang}\n{code}\n{fence}")
            return
        # Tabela, lista i nagłówek mieszczą tylko kod wierszowy; grawisy doda `_finish_inline`.
        self._buf.append(_Code(code.replace("\n", " ")))
        if block:
            self._buf.append(" ")  # `<pre>` to osobny blok, więc dalszy tekst się nie skleja

    def _flush(self) -> None:
        """Zakończ akapit (poza listą/komórką — tam granica bloku to tylko odstęp)."""
        if self._cell is not None or self._lists:
            self._buf.append(" ")
            return
        text = self._finish_inline(self._buf, single_line=self._heading is not None)
        self._buf = []
        if self._heading is not None:
            text = "#" * self._heading + " " + text if text else ""
        self._emit(text)

    def _commit_li(self) -> None:
        if self._li_prefix is None:
            return
        text = self._finish_inline(self._buf, single_line=True)
        self._buf = []
        indent = "  " * (len(self._lists) - 1)
        self._list_lines.append(f"{indent}{self._li_prefix}{text}".rstrip())
        self._li_prefix = None

    def _end_cell(self) -> None:
        if self._cell is None:
            return
        text = self._finish_inline(self._cell, single_line=True).replace("|", "\\|")
        if self._rows:
            self._rows[-1].extend([text] + [""] * (self._cell_span - 1))
        self._cell = None
        self._buf = self._saved_buf

    def _end_table(self) -> None:
        self._end_cell()
        rows = [r for r in self._rows if r]
        self._rows = []
        if not rows:
            return
        width = max(len(r) for r in rows)
        lines = []
        for idx, row in enumerate(rows):
            row = row + [""] * (width - len(row))
            lines.append("| " + " | ".join(row) + " |")
            if idx == 0:
                lines.append("| " + " | ".join(["---"] * width) + " |")
        self._emit("\n".join(lines))

    # ── HTMLParser ──
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth:
            if tag in _SKIP_TAGS:
                self._skip_depth += 1
            return
        if tag in _SKIP_TAGS:
            self._skip_depth = 1
            return
        # HTMLParser traktuje np. `<javascript:x>` jak nieznany tag. Zachowaj adres
        # jako tekst, zanim zniknie (znak `<` zabezpieczy potem `_neutralize`).
        raw = self.get_starttag_text() or ""
        if self._code is None and " " not in raw and _is_unsafe_target(raw):
            self.handle_data(raw)
            return
        if self._code is not None:  # w kodzie `<br>` i granice bloków dzielą wiersze, reszta znika
            if tag == "br":
                if self._code_sep == "\n" and not self._pre_line_start:
                    self._code.append("\n")  # `<br>` w osobnym bloku to pusty wiersz
                self._code_sep = ""
                self._code.append("\n")
                self._pre_line_start = True
            else:
                self._code_edge(tag)
            return
        if self._table_depth > 1 or (self._table_depth == 1 and tag == "table"):
            if tag == "table":
                self._table_depth += 1
            self._buf.append(" ")
            return
        if tag == _CODE_TAG:
            self._code = []
            self._code_block = False
            self._code_sep = ""  # granica odłożona na końcu wcześniejszego `<pre>` tu nie dzieli
        elif tag == "pre":
            if self._heading is not None:
                self._buf.append(" ")  # kod zostaje w tym samym nagłówku co tekst przed nim
            else:
                self._flush()
            self._code = []
            self._code_block = True
            self._code_sep = ""
            self._pre_line_start = True
            lang = dict(attrs).get("data-lang") or ""
            self._pre_lang = lang if _LANG_RE.fullmatch(lang) else ""
        elif tag == "br":
            self._buf.append("\n")
        elif tag == "hr":
            self._flush()
            if self._cell is None and not self._lists:
                self._emit("---")
        elif tag in _HEADINGS:
            self._flush()
            if self._cell is None and not self._lists:
                self._heading = _HEADINGS[tag]
        elif tag in _BLOCK_TAGS:
            self._flush()
        elif tag in ("ul", "ol"):
            if self._cell is not None:
                self._buf.append(" ")
                return
            if not self._lists:
                self._flush()
            self._commit_li()
            start = 1
            if tag == "ol":
                raw = dict(attrs).get("start") or ""
                if raw.isdigit() and len(raw) < 7:
                    start = int(raw)
            self._lists.append([tag, start])
        elif tag == "li":
            if not self._lists or self._cell is not None:
                self._buf.append(" ")
                return
            self._commit_li()
            kind, counter = self._lists[-1]
            if kind == "ol":
                self._li_prefix = f"{counter}. "
                self._lists[-1][1] = int(counter) + 1  # type: ignore[call-overload]
            else:
                self._li_prefix = "- "
        elif tag == "table":
            self._flush()
            self._table_depth = 1
            self._rows = []
        elif self._table_depth == 1 and tag == "tr":
            self._end_cell()
            self._rows.append([])
        elif self._table_depth == 1 and tag in _CELL_TAGS:
            self._end_cell()
            if not self._rows:
                self._rows.append([])
            span = dict(attrs).get("colspan") or "1"
            self._cell_span = min(int(span), _MAX_COLSPAN) if span.isdigit() and span != "0" else 1
            self._saved_buf = self._buf
            self._cell = []
            self._buf = self._cell
        elif self._table_depth == 1 and tag == "caption":
            self._buf.append(" ")
        # pozostałe tagi (b, i, span, a, img, sup, …) są przezroczyste: tylko ich tekst,
        # bez atrybutów — `href`/`src`/`on*` nigdy nie trafiają do wyniku.

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "hr"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth:
            if tag in _SKIP_TAGS:
                self._skip_depth -= 1
            return
        if self._code is not None:
            if tag in ("pre", _CODE_TAG):
                self._end_code(block=tag == "pre")
            else:
                self._code_edge(tag)
            return
        if self._table_depth > 1:
            if tag == "table":
                self._table_depth -= 1
            self._buf.append(" ")
            return
        if tag in _HEADINGS:
            self._flush()
            self._heading = None
        elif tag in _BLOCK_TAGS:
            self._flush()
        elif tag == "li":
            self._commit_li()
        elif tag in ("ul", "ol"):
            if not self._lists or self._cell is not None:
                return
            self._commit_li()
            self._lists.pop()
            if not self._lists:
                self._emit("\n".join(self._list_lines))
                self._list_lines = []
        elif tag == "table" and self._table_depth == 1:
            self._end_table()
            self._table_depth = 0
        elif self._table_depth == 1 and tag in _CELL_TAGS:
            self._end_cell()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._code is None:
            self._buf.append(_WS_RE.sub(" ", data))
            return
        if not data:
            return
        sep, self._code_sep = self._code_sep, ""
        if sep == "\n":
            # Bez podziału na początku wiersza (także po wcięciu) i przed końcem wiersza.
            if not self._pre_line_start and not data.lstrip(" \t").startswith(("\r", "\n")):
                self._code.append("\n")
                self._pre_line_start = True
        elif (
            sep and self._code and self._code[-1][-1] not in " \t\r\n" and data[0] not in " \t\r\n"
        ):
            # komórki: bez spacji obok istniejącego odstępu
            self._code.append(" ")
        self._code.append(data)
        if tail := data.rstrip(" \t"):  # samo wcięcie nie zmienia stanu wiersza
            self._pre_line_start = tail[-1] in "\r\n"

    def finish(self) -> str:
        self.close()
        self._skip_depth = 0  # niezamknięty `<script>` nie może zablokować domykania list
        self._end_code(block=True)
        if self._table_depth:
            self._end_table()
            self._table_depth = 0
        while self._lists:
            self.handle_endtag(str(self._lists[-1][0]))
        self._flush()
        return "\n\n".join(self.blocks).strip()


def html_to_markdown(html: str) -> str:
    """Zamień blokowy HTML strony na Markdown bez aktywnych znaczników (zob. docstring modułu)."""
    if wrapped := _WRAPPED_PAGE_RE.fullmatch(html):
        html = wrapped[2]
    builder = _MarkdownBuilder()
    # Ogrodzenia najpierw: po podmianie ich treść nie ma już grawisów na początku wiersza.
    # Co zaczyna się wcześniej, wygrywa: komentarz i `<pre>` chronią swoją treść, a kod
    # wierszowy — swój `<pre>`.
    builder.feed(_mark_spans(_mark_fences(html)))
    return builder.finish()


# ── odnośniki Markdown ───────────────────────────────────────────────────────

_SAFE_SCHEMES = frozenset({"http", "https", "mailto"})
# Miejsca, w których może zacząć się adres: `](`, definicja `]:` i autolink `<…>`. Po `](` i `]:`
# adres może stać w następnym wierszu, także cytatu (`>`).
# W autolinku gramatyka wyklucza tylko spację i znaki sterujące, więc np. twarda spacja go nie
# kończy. Przed `<` też: gdy ten drugi znak stanie się encją, autolink sięgnie dalej.
_TARGET_RE = re.compile(r"\]([(:])[\s>]*|<(?=[\s\x00-\x20]*[^<>\x00-\x20]*[<>])")
# Zwykły kod: `<host:port>`, `<std::string>`. Same słowa, więc nawet jako odnośnik są nieszkodliwe.
_PLACEHOLDER_RE = re.compile(r"<(?!(?:javascript|vbscript|data|file):)[a-z][\w.-]*:[\w:.-]*>", re.I)
# Koniec najpóźniej przed następnym `]` lub `<`: nie skanuj wielokrotnie reszty strony.
_HEAD_RE = re.compile(r"<?[^\]<>()]+")
_ESCAPE_RE = re.compile(r"\\(?=[!-/:-@\[-`{-~])")
_SCHEME_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
# Przeglądarka pomija znaki sterujące i spacje przed adresem oraz TAB, CR i LF w jego środku.
_URL_EDGE = "".join(map(chr, range(33))) + "<"
_URL_IGNORED = {9: None, 10: None, 13: None}

# Wiersze dzielone jak w MarkdownIt, żeby odpowiadały numerom wierszy tokenów.
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+")


def _block_parser(html: bool) -> MarkdownIt:
    """Parser blokowy filtra odnośników: te same bloki co `_TABLE_PARSER`, bez treści wierszy."""
    return MarkdownIt("commonmark", {"html": html}).enable("table").disable("inline")


_HTML_PARSER = _block_parser(html=True)
# Bez HTML (jak czytnik js-default): `<!--` czy `<div>` nie zaczyna bloku, więc ogrodzenie
# w jego wnętrzu jest rozpoznawane.
_NO_HTML_PARSER = _block_parser(html=False)
# Tylko do szukania definicji, nigdy do renderowania: przyjmuje każdy adres, żeby widzieć także
# definicje z `javascript:` czy `data:`.
_DEFINITION_PARSER = (
    MarkdownIt("commonmark", {"inline_definitions": True}).enable("table").disable("inline")
)
_DEFINITION_PARSER.validateLink = lambda url: True  # type: ignore[method-assign]


def _is_unsafe_target(target: str) -> bool:
    """Odczytaj schemat po zdjęciu ukośników, encji i pomijanych znaków."""
    head = (
        decode_entities(_ESCAPE_RE.sub("", target))
        .lstrip(_URL_EDGE)
        .lstrip()
        .translate(_URL_IGNORED)
    )
    scheme = _SCHEME_RE.match(head)
    return scheme is not None and scheme[1].lower() not in _SAFE_SCHEMES


def _fence_rows(text: str) -> set[int]:
    """Numery wierszy z treścią bloków ogrodzonych (z wierszem zamknięcia, bez otwarcia).

    Granice wyznacza blokowy parser MarkdownIt: ogrodzenie w bloku HTML, także w komentarzu,
    niczego nie otwiera, a blok kończy się najpóźniej z elementem listy. Czytnik bez HTML widzi
    granice inaczej, więc przy `<` w tekście liczą się tylko wiersze wspólne dla obu parserów.

    Ogrodzenie tuż pod tabelą lub cytatem (bez pustego wiersza) Qt potrafi uznać za ich dalszy
    ciąg, a wtedy jego zamknięcie otwiera nowy blok. Od takiego miejsca granice nie są pewne,
    więc dalsze bloki się nie liczą.
    """
    if "```" not in text and "~~~" not in text:
        return set()
    lines = _LINE_RE.findall(text)
    parsers = (_HTML_PARSER, _NO_HTML_PARSER) if "<" in text else (_HTML_PARSER,)
    found: list[set[int]] = []
    for parser in parsers:
        rows: set[int] = set()
        for token in parser.parse(text):
            if token.type != "fence" or not token.map:
                continue
            above = token.map[0] - 1
            while above >= 0 and above not in rows and lines[above].strip(" \t\r\n>"):
                if "|" in lines[above] or ">" in lines[above]:
                    break
                above -= 1
            else:
                rows.update(range(token.map[0] + 1, token.map[1]))
                continue
            break
        found.append(rows)
    return set.intersection(*found)


def _unsafe_marks(text: str) -> Iterator[int]:
    """Pozycje znaków składni (`(`, `:`, `<`) tuż przed niedozwolonym adresem."""
    for hit in _TARGET_RE.finditer(text):
        head = _HEAD_RE.match(text, hit.end())
        if head and _is_unsafe_target(head[0]):
            yield hit.start() + bool(hit[1])  # po `]` stoi `(` albo `:`, autolink zaczyna `<`


def _definition_gaps(text: str, neutralized: set[int]) -> set[int]:
    """Wiersze, w których zaczyna się nietknięta definicja tuż pod neutralizowaną.

    `neutralized` to wiersze z zamienianym `]:`. Liczą się tylko definicje sąsiadujące w tym
    samym bloku (kolejne tokeny), więc np. osobne elementy listy nie są parą.
    """
    gaps: set[int] = set()
    above: list[int] | None = None
    for token in _DEFINITION_PARSER.parse(text):
        current = token.map if token.type == "definition" else None
        if (
            above
            and current
            and above[1] == current[0]
            and not neutralized.isdisjoint(range(*above))
            and neutralized.isdisjoint(range(*current))
        ):
            gaps.add(current[0])
        above = current
    return gaps


def _blank_above(line: str) -> str:
    """Dodaj przed `line` pusty wiersz; w cytacie z jego znakami `>`, żeby go nie przerwać."""
    return line[: len(line) - len(line.lstrip(" >"))].rstrip() + "\n" + line


def _unsafe_span_to_text(span: re.Match[str]) -> str:
    code = span[2]
    unsafe = any(not _PLACEHOLDER_RE.match(code, mark) for mark in _unsafe_marks(code))
    return _literal(code.strip()) if unsafe else span[0]


def _neutralize_links(text: str) -> str:
    """Zamień odnośniki, obrazy, autolinki i definicje o niedozwolonym schemacie na zwykły tekst.

    Znak składni tuż przed adresem staje się encją, więc czytnik pokaże to samo, ale odnośnika
    nie zbuduje. Dotyczy to całego tekstu poza blokami ogrodzonymi: czytniki różnie wyznaczają
    granice kodu wierszowego, więc ochrona od nich nie zależy. Kod wierszowy z niedozwolonym
    adresem jest zapisywany jako zwykły tekst o tej samej treści (jak groźny HTML, #187); zostaje
    w nim tylko nieszkodliwy symbol zastępczy, np. `<host:port>`.
    Neutralizowana definicja staje się akapitem, który wchłonąłby definicję z następnego wiersza,
    więc między taką parą dochodzi pusty wiersz.
    LIMIT: w kodzie wciętym i w kodzie wierszowym z kilku wierszy widać zapis encji.
    """
    if next(_unsafe_marks(text), None) is None:
        return text
    fences = _fence_rows(text)
    lines = _LINE_RE.findall(text)
    # Najpierw kod na tekst: bez grawisów adres może się odsłonić, więc ochrona idzie po nim.
    text = "".join(
        line if row in fences else _SPAN_RE.sub(_unsafe_span_to_text, line)
        for row, line in enumerate(lines)
    )
    fences = _fence_rows(text)
    ends = [0, *(line.end() for line in _LINE_RE.finditer(text))]
    spans = _SPAN_RE.finditer(text)
    span = next(spans, None)
    parts: list[str] = []
    colons: set[int] = set()  # wiersze z zamienionym `]:`, czyli możliwe definicje
    done = row = 0
    for mark in _unsafe_marks(text):
        while ends[row + 1] <= mark:
            row += 1
        if row in fences:
            continue
        if _PLACEHOLDER_RE.match(text, mark):
            while span and span.end() <= mark:
                span = next(spans, None)
            if span and span.start() < mark:
                continue
        parts += text[done:mark], f"&#{ord(text[mark])};"
        done = mark + 1
        if text[mark] == ":":
            colons.add(row)
    parts.append(text[done:])
    cleaned = "".join(parts)
    # Parser definicji tylko wtedy, gdy poza zamienionymi `]:` jest jeszcze jakieś inne.
    if not colons or text.count("]:") <= len(colons):
        return cleaned
    gaps = _definition_gaps(text, colons)
    if not gaps:
        return cleaned
    # Zamiana znaku na encję nie zmienia podziału na wiersze, więc numery wierszy są te same.
    return "".join(
        _blank_above(line) if row in gaps else line
        for row, line in enumerate(_LINE_RE.findall(cleaned))
    )


# ── całość ───────────────────────────────────────────────────────────────────

CLEAN_MODES = ("none", "text", "html")


def clean_page(raw: str, mode: str) -> str:
    """Wyczyść surowy tekst strony.

    - `none` — bez zmian,
    - `text` — usuń pusty `<think>` i znaczniki ugruntowania,
    - `html` — jak `text`, potem HTML → Markdown.

    W `text` i `html` odnośniki o schemacie innym niż `http`, `https`, `mailto` stają się na
    końcu zwykłym tekstem (`_neutralize_links`).
    """
    if mode == "none":
        return raw
    if mode not in CLEAN_MODES:
        raise ValueError(
            f"nieznany tryb czyszczenia: {mode!r} (dozwolone: {', '.join(CLEAN_MODES)})"
        )
    raw = raw.replace("\r\n", "\n")
    text = _trim_blank_edges(strip_grounding(strip_empty_think(raw)))
    if mode == "html":
        text = html_to_markdown(text)
    return _neutralize_links(text)
