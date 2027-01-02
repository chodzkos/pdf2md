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
# Koniec komentarza w tym samym wierszu, bez nowego komentarza i kodu po drodze.
_COMMENT_END_RE = re.compile(r"(?:(?!<!--)[^`\n])*?-->")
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
    także wielowierszowym, `<pre>` i ogrodzenia są ignorowane aż do `-->`.
    """
    done: list[str] = []
    block: list[str] = []
    fence = lang = ""
    indent = 0
    in_pre = in_comment = False
    for line in text.split("\n"):
        if fence:
            closing = line.lstrip(" ")
            if (
                len(line) - len(closing) <= 3
                and closing.startswith(fence)
                and not closing.rstrip().strip(fence[0])
            ):
                attr = f' data-lang="{lang}"' if _LANG_RE.fullmatch(lang) else ""
                code = "\n".join(row[:indent].lstrip(" ") + row[indent:] for row in block[1:])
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
            if not in_pre:
                line, opened, _ = _NOT_MARKUP_RE.sub("", line).partition("<!--")
                in_comment = in_comment or bool(opened)
            for slash in _PRE_TAG_RE.findall(line):
                in_pre = not slash
    return "\n".join(done + block)


def _is_open(tag: str, match: re.Match[str]) -> bool:
    """Czy element `tag` jest otwarty w miejscu, w którym zaczyna się kod."""
    before = match.string[max(0, match.start() - 20_000) : match.start()].lower()
    opened = max(before.rfind(f"<{tag.lower()}{end}") for end in (">", " ", "\n", "\t"))
    return opened > before.rfind(f"</{tag.lower()}")


def _mark_span(match: re.Match[str]) -> str:
    if match[1] is None:  # cały komentarz albo `<pre>…</pre>` — bez zmian, dla parsera HTML
        return match[0]
    # Dwa luźne grawisy w różnych elementach albo sięgające komentarza to nie kod. Granicą jest
    # `</li><li>` tylko wtedy, gdy `<li>` otwarto przed grawisem; inaczej to przykład kodu.
    # Komentarz w całości między grawisami jest kodem, więc badanie go pomija. Samo `<!--` też jest
    # kodem, chyba że grawis zamykający leży wewnątrz komentarza, czyli zaraz za nim jest `-->`.
    code = _COMMENT_RE.sub("", match[2])
    hidden = "<!--" in code.rstrip().removesuffix("<!--") and _COMMENT_END_RE.match(
        match.string, match.end()
    )
    if hidden or any(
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
    builder.feed(_PRE_OR_SPAN_RE.sub(_mark_span, _mark_fences(html)))
    return builder.finish()


# ── odnośniki Markdown ───────────────────────────────────────────────────────

_SAFE_SCHEMES = frozenset({"http", "https", "mailto"})
# Miejsca, w których może zacząć się adres: `](`, definicja `]:` i autolink `<…>`. Po `](` i `]:`
# adres może stać w następnym wierszu, także cytatu (`>`).
_TARGET_RE = re.compile(r"\]([(:])[\s>]*|<(?=\s*[^\s<>]*>)")
# Koniec najpóźniej przed następnym `]` lub `<`: nie skanuj wielokrotnie reszty strony.
_HEAD_RE = re.compile(r"<?[^\]<>()]+")
_ESCAPE_RE = re.compile(r"\\(?=[!-/:-@\[-`{-~])")
_SCHEME_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
# Przeglądarka pomija znaki sterujące i spacje przed adresem oraz TAB, CR i LF w jego środku.
_URL_EDGE = "".join(map(chr, range(33))) + "<"
_URL_IGNORED = {9: None, 10: None, 13: None}

# Co przed grawisem może sprawić, że nie otworzy on kodu: tag albo autolink, adres, tytuł lub
# etykieta odnośnika (czytniki różnie je wyznaczają).
# Zamknięty adres bez tytułu, także z parą nawiasów, nie przejmie grawisu.
_CLOSED_URL = r"(?:[^\s()`\\]|\([^\s()`\\]*\))*\)"
_NOT_PLAIN_RE = re.compile(rf"<[A-Za-z/!?]|\](?:[:\[]|\((?!{_CLOSED_URL}))")
_TICKS_RE = re.compile(r"`+")
# Autolink e-mail: nazwa skrzynki może zaczynać się cyfrą lub znakiem i zawierać grawis (nadzbiór
# czytnika). Dopasowanie kończy się najpóźniej przed następnym `<`, więc skan wiersza jest liniowy.
_EMAIL_AUTOLINK_RE = re.compile(r"<[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+>")
# Końce wierszy jak w MarkdownIt, żeby numery wierszy tokenów odpowiadały pozycjom w tekście.
_NEWLINE_RE = re.compile(r"\r\n?|\n")


def _block_parser(html: bool) -> MarkdownIt:
    """Parser blokowy filtra odnośników: te same bloki co `_TABLE_PARSER` plus definicje.

    Niczego nie renderuje, więc `validateLink` przepuszcza każdy adres: definicja z zablokowanym
    adresem też ma być rozpoznana. `inline_definitions` daje token `definition` z numerami
    wierszy dla każdej definicji, także powtórzonej.
    """
    parser = MarkdownIt("commonmark", {"html": html, "inline_definitions": True})
    parser.enable("table").disable("inline")
    parser.validateLink = lambda url: True  # type: ignore[method-assign]
    return parser


_HTML_PARSER = _block_parser(html=True)
# Bez HTML (jak czytnik js-default): `<!--` czy `<div>` nie zaczyna bloku, więc ogrodzenie
# i definicja w jego wnętrzu są rozpoznawane.
_NO_HTML_PARSER = _block_parser(html=False)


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


def _block_rows(parser: MarkdownIt, text: str) -> tuple[set[int], set[int]]:
    """Numery wierszy według `parser`: treści bloków ogrodzonych i definicji odnośników.

    Treść ogrodzenia obejmuje wiersz zamknięcia, ale nie otwarcia.
    """
    fences: set[int] = set()
    definitions: set[int] = set()
    for token in parser.parse(text):
        if token.type == "fence" and token.map:
            fences.update(range(token.map[0] + 1, token.map[1]))
        elif token.type == "definition" and token.map:
            definitions.update(range(*token.map))
    return fences, definitions


def _code_ranges(text: str) -> Iterator[tuple[int, int]]:
    """Początki i końce fragmentów, które czytnik Markdown uzna za kod.

    Granice bloków ogrodzonych wyznacza blokowy parser MarkdownIt (`_HTML_PARSER`): ogrodzenie
    w bloku HTML, także w komentarzu, niczego nie otwiera, blok kończy się najpóźniej z elementem
    listy, a poza listą mniejsze wcięcie go nie przerywa. Czytnik bez HTML widzi granice inaczej,
    więc przy `<` w tekście kodem są tylko wiersze treści wspólne dla obu parserów. Wiersz
    otwierający nigdy nie jest kodem.

    Definicja odnośnika jest blokiem, więc ma pierwszeństwo przed kodem wierszowym: grawisy
    w jej etykiecie i tytule niczego nie ogradzają. Wystarczy, że definicję widzi jeden z parserów.
    Tekst jest parsowany tylko wtedy, gdy ma ``` lub `~~~` albo `]:` razem z grawisem.

    Kod wierszowy liczy się tylko w jednym wierszu, bez `|` (tabela dzieli go między komórki)
    i dopóki wcześniej w akapicie nic nie mogło przejąć grawisu.
    """
    rows: set[int] = set()
    definitions: set[int] = set()
    defined = "]:" in text and "`" in text
    if defined or "```" in text or "~~~" in text:
        rows, definitions = _block_rows(_HTML_PARSER, text)
        if "<" in text and (rows or defined):
            other_rows, other_definitions = _block_rows(_NO_HTML_PARSER, text)
            rows &= other_rows
            definitions |= other_definitions
    # Wiersze dzielone jak w MarkdownIt, a pozycje liczone w oryginalnym tekście (także z CR).
    bounds = [0, *(hit.end() for hit in _NEWLINE_RE.finditer(text)), len(text)]
    plain = True  # w tym akapicie grawisy na pewno wyznaczają kod
    for row, line in enumerate(_NEWLINE_RE.split(text)):
        start = bounds[row]
        if row in rows:
            yield start, bounds[row + 1]
            plain = True
        elif row in definitions:
            plain = False  # jak po każdym `]:`: do końca akapitu granice kodu nie są pewne
        elif not line.strip(" \t") or _FENCE_RE.fullmatch(line):
            plain = True  # po pustym wierszu i po ogrodzeniu zaczyna się nowy blok
        elif plain:
            runs = list(_TICKS_RE.finditer(line))
            idx = done = 0
            while plain and idx < len(runs):
                first = runs[idx]
                size = len(first[0])
                idx = next((k for k in range(idx + 1, len(runs)) if len(runs[k][0]) == size), -1)
                # Grawis wewnątrz autolinku e-mail (`<1`@example.com>`) nie otwiera kodu; samo
                # `x<3` przed kodem niczego nie zmienia.
                angle = line.rfind("<", done, first.start())
                email = _EMAIL_AUTOLINK_RE.match(line, angle) if angle >= 0 else None
                if (
                    idx < 0
                    or line[done : first.start()].endswith("\\")
                    or (email is not None and email.end() > first.start())
                    or _NOT_PLAIN_RE.search(line, done, first.start())
                    or "|" in line[first.end() : runs[idx].start()]
                ):
                    plain = False
                else:
                    done = runs[idx].end()
                    yield start + first.start(), start + done
                    idx += 1
            plain = plain and not _NOT_PLAIN_RE.search(line, done)


def _neutralize_links(text: str) -> str:
    """Zamień odnośniki, obrazy, autolinki i definicje o niedozwolonym schemacie na zwykły tekst.

    Znak składni tuż przed adresem staje się encją, więc czytnik pokaże to samo, ale odnośnika
    nie zbuduje. Kod zostaje bez zmian. LIMIT: gdy granice kodu nie są pewne (blok wcięty, kod
    wierszowy po niedomkniętym adresie), encja trafia także do kodu i jest w nim widoczna.
    """
    ranges = _code_ranges(text)
    code = (0, 0)
    parts: list[str] = []
    done = 0
    for hit in _TARGET_RE.finditer(text):
        head = _HEAD_RE.match(text, hit.end())
        if not head or not _is_unsafe_target(head[0]):
            continue
        # Oba ciągi są uporządkowane; każdy zakres kodu odwiedzamy najwyżej raz.
        while code[1] <= hit.start():
            code = next(ranges, (len(text), len(text)))
        if code[0] <= hit.start():
            continue
        mark = hit.start() + bool(hit[1])  # po `]` stoi `(` albo `:`, autolink zaczyna `<`
        parts += text[done:mark], f"&#{ord(text[mark])};"
        done = mark + 1
    parts.append(text[done:])
    return "".join(parts)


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
