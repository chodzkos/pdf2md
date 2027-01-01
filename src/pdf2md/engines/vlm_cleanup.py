"""Czyszczenie surowego wyniku strony VLM-OCR — czyste funkcje, bez sieci i modeli.

- `strip_grounding()` — usuwa znaczniki ugruntowania `<|det|>…<|/det|>` (współrzędne bloków)
  wraz z poprzedzającą je etykietą `<|ref|>…<|/ref|>`.
- `strip_empty_think()` — usuwa PUSTY blok `<think></think>` (modele z wyłączonym rozumowaniem).
- `html_to_markdown()` — zamienia blokowy HTML (np. Chandra) na Markdown.

Bezpieczeństwo `html_to_markdown()`: HTML z modelu jest niezaufany. Wynik zawiera wyłącznie
tekst i składnię Markdown — nigdy tagów ani atrybutów. Treść `<script>`, `<style>` i podobnych
jest odrzucana, adresy (`href`, `src`) i obrazy pomijane, a każdy `<` mogący otworzyć tag
w tekście jest zapisywany jako `&lt;`. LIMIT: tekst nie jest ucieczkowany pod kątem składni
Markdown (np. dosłowne `[a](b)` w treści zostaje), bo zniszczyłoby to zwykły tekst stron.

Kod (`` `…` ``, blok ogrodzony, `<pre>`) zostaje dosłownie, także gdy wygląda jak HTML: trafia do
wyniku wyłącznie jako kod Markdown, więc niczego nie uruchomi. LIMIT: kod wierszowy musi się
mieścić w jednym wierszu i w jednym elemencie HTML. WYJĄTEK: kod w tabeli z nieparzystą liczbą
ukośników przed `|` jest zapisywany encjami jako zwykły tekst, gdy on sam albo inny kod tej samej
komórki HTML lub tego samego wiersza tabeli Markdown ma `<` (zob. `_join`).
"""

from __future__ import annotations

import re
from html import escape, unescape
from html.parser import HTMLParser
from itertools import accumulate, groupby

from markdown_it import MarkdownIt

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
_MAX_COLSPAN = 50
_WS_RE = re.compile(r"\s+")
_TAG_OPEN_RE = re.compile(r"<(?=[A-Za-z/!?])")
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
_FENCE_RE = re.compile(r"( {0,3})(`{3,}|~{3,})([^`]*)")
_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)([^\n]{0,2000}?[^`\n])\1(?!`)")
_COMMENT_RE = re.compile(r"<!--.*?-->")
_PRE_TAG_RE = re.compile(r"<(/?)pre(?=[\s/>])", re.I)
# Poza `<pre>` kod wierszowy i jednowierszowy komentarz nie zawierają prawdziwego tagu `<pre>`.
_NOT_MARKUP_RE = re.compile(_COMMENT_RE.pattern + "|" + _SPAN_RE.pattern)
# Zamknięty komentarz (także wielowierszowy) jest dopasowany w całości, więc `<pre>` w jego
# treści nie otwiera bloku sięgającego prawdziwego `</pre>`.
_PRE_OR_SPAN_RE = re.compile(r"(?s:<!--.*?-->)|(?is:<pre[ >].*?</pre>)|" + _SPAN_RE.pattern)
# Granica elementów: zamknięcie i zaraz po nim otwarcie następnego.
_ELEMENT_EDGE_RE = re.compile(r"</([A-Za-z][\w-]*)\s*>\s*<[A-Za-z]")
# Tylko ze średnikiem: `?a=1&copy=2` w poleceniu to nie encja.
_ENTITY_RE = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
_CODE_TAG = "pdf2md-kod"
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


def _mark_span(match: re.Match[str]) -> str:
    if match[1] is None:  # cały komentarz albo `<pre>…</pre>` — bez zmian, dla parsera HTML
        return match[0]
    # Dwa luźne grawisy w różnych elementach albo sięgające komentarza to nie kod. Samotne
    # zamknięcie tagu (`echo '</div>'`) granicą nie jest — dopiero z otwarciem kolejnego elementu.
    # Komentarz w całości między grawisami jest kodem, więc badanie go pomija; kodem jest też
    # samo `<!--` na końcu, bo niczego ukrytego nie odsłania.
    code = _COMMENT_RE.sub("", match[2])
    edge = _ELEMENT_EDGE_RE.search(code)
    if "<!--" in code.rstrip().removesuffix("<!--") or (
        edge and f"<{edge[1]}" not in code[: edge.start()]
    ):
        return match[0]
    # W HTML `&lt;cel&gt;` to zapis `<cel>`, a w kodzie Markdown encja byłaby widoczna dosłownie.
    code = _ENTITY_RE.sub(lambda entity: unescape(entity[0]), match[2])
    return f"<{_CODE_TAG}>{escape(code)}</{_CODE_TAG}>"


def _fence_for(code: str, shortest: int) -> str:
    """Ciąg grawisów dłuższy niż jakikolwiek w kodzie."""
    return "`" * max([shortest, *(len(run) + 1 for run in re.findall(r"`+", code))])


def _code_span(code: str) -> str:
    fence = _fence_for(code, 1)
    pad = " " if code.startswith("`") or code.endswith("`") else ""
    return f"{fence}{pad}{code}{pad}{fence}"


def _close_link_targets(text: str) -> str:
    """Zapisz encją `(` z `](`, po którym nie widać pewnego zamknięcia odnośnika.

    Czytnik Markdown szuka końca adresu także za grawisem, więc niedomknięty adres wchłonąłby
    początek kodu obok, a reszta kodu stałaby się aktywnym HTML. Każdy fragment po `](` jest
    czytany raz, więc koszt jest liniowy.
    """
    head, *tails = text.split("](")
    return head + "".join(
        ("](" if _link_target_closed(tail) else "]&#40;") + tail for tail in tails
    )


def _skip_link_gap(text: str, pos: int) -> int:
    while text.startswith((" ", "\t", "\n"), pos):
        pos += 1
    return pos


def _ends_after_backslash(text: str, pos: int) -> bool:
    """Czy po ukośniku z `pos` jest koniec, odstęp albo znak sterujący."""
    following = text[pos + 1 : pos + 2]
    return following <= " " or following == "\x7f"


def _link_target_closed(rest: str) -> bool:
    """Czy `rest` zaczyna się od adresu, opcjonalnego tytułu i `)` — jak czyta to Markdown.

    Adres to `<…>` albo ciąg bez odstępów ze zbalansowanymi nawiasami; ukośnik wyłącza następny
    znak. `)` w `<…>` i w tytule nie zamyka odnośnika, a niedomknięty tytuł to brak zamknięcia.
    Ukośnik przed odstępem, znakiem sterującym albo końcem czytniki rozumieją różnie, więc
    taki adres nie jest pewnie zamknięty.
    """
    size = len(rest)
    pos = _skip_link_gap(rest, 0)
    if rest.startswith("<", pos):
        pos += 1
        while pos < size and rest[pos] not in "<>\n":
            if rest[pos] == "\\":
                if _ends_after_backslash(rest, pos):
                    return False
                pos += 1
            pos += 1
        if not rest.startswith(">", pos):
            return False
        pos += 1
    else:
        depth = 0
        while pos < size and rest[pos] > " " and rest[pos] != "\x7f":
            char = rest[pos]
            if char == "\\":
                if _ends_after_backslash(rest, pos):
                    return False
                pos += 1
            elif char == "(":
                depth += 1
            elif char == ")":
                if not depth:
                    break
                depth -= 1
            pos += 1
        if depth:
            return False
    after = _skip_link_gap(rest, pos)
    if after > pos and rest.startswith(('"', "'", "("), after):
        closing = ")" if rest[after] == "(" else rest[after]
        pos = after + 1
        while pos < size and rest[pos] != closing:
            if rest[pos] == "(" and closing == ")":
                return False
            pos += 2 if rest[pos] == "\\" else 1
        if pos >= size:
            return False
        after = _skip_link_gap(rest, pos + 1)
    return rest.startswith(")", after)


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


def _escape_table_code(plain: str, escaped: str, rows: set[int]) -> str:
    """Wybierz wiersze z `\\|` w kodzie tam, gdzie akapit jest tabelą Markdown.

    `plain` i `escaped` różnią się tylko zapisem kodu wierszowego z kreską. Wiersze tabel (`rows`)
    są rozpoznawane w `escaped`, bo kreska w kodzie nagłówka zmienia liczbę kolumn, a z nią
    rozpoznanie tabeli.
    Poza tabelą kod wraca do `plain`, ale goła kreska mogłaby zrobić z wiersza nagłówek, jeśli
    następny wygląda jak separator. Pierwsze `|` separatora staje się wtedy encją: czytnik
    pokaże to samo, a wiersz z `&` separatorem nie jest. Separator bez `|` nie wymaga zmiany,
    bo nie da dwóch kolumn, a tylko wtedy kreska w kodzie tworzy nagłówek.
    """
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


# Kontrola gotowego akapitu: tak samo jak czytnik, który dopuszcza HTML.
_READER = MarkdownIt("commonmark", {"html": True}).enable("table")
# Znaki, z których czytnik Markdown buduje odnośniki, tagi, tabele i inne konstrukcje.
_SYNTAX_RE = re.compile(r"[\\`*_\[\]()<>&|~!#:=+.@\"'$-]")
# Qt i GFM czytają to inaczej niż markdown-it, więc `_reads_as` tego nie wykryje: `<` w tekście
# przed kodem oraz goły adres www lub e-mail sklejony z kodem (dołączają do niego grawis).
# Etykieta prostego odnośnika lub obrazu: `[` nie po `\` ani `]`, bez zagnieżdżeń i `<>`,
# a `\` wyłącza następny znak, więc `\]` etykiety nie zamyka.
_LABEL = r"(?<![\\\]])\[(?:[^\[\]\\<>]|\\.)*\]"
_ANGLE_RE = re.compile(rf"({_LABEL}\(<[^<>\n]*>)|<")
_GLUED_RE = re.compile(r"[^\s<>]*")
_LINK_OR_URL_RE = re.compile(rf"({_LABEL}\([^\s()<>\\]*\))|(?<=www)\.|:(?=//)|@", re.I)
# Nieparzysta liczba ukośników przed kreską: po dopisaniu ukośnika w tabeli byłaby parzysta.
_ODD_SLASHES_PIPE_RE = re.compile(r"(?<!\\)\\(?:\\\\)*\|")


def _unglue(text: str) -> str:
    """Zapisz encją znak, od którego czytnik mógłby zacząć adres sięgający w głąb kodu obok.

    Bez zmian zostaje tylko pełny prosty odnośnik lub obraz (etykieta i cel); pozorny zapis,
    np. `[x][y](adres)` albo samo `](adres)`, nie chroni adresu. Reszta tekstu zostaje, a czytnik
    pokaże to samo. Każde wyrażenie czyta tekst raz, więc koszt jest liniowy.
    """
    text = _ANGLE_RE.sub(lambda m: m[1] or "&lt;", text)
    glued = _GLUED_RE.match(text[::-1])  # od końca, więc koszt jest liniowy
    split = len(text) - (glued.end() if glued else 0)
    # Adres grozi tylko w ogonie sklejonym z kodem, ale odnośnik może zaczynać się wcześniej.
    return _LINK_OR_URL_RE.sub(
        lambda m: m[0] if m[1] or m.start() < split else f"&#{ord(m[0])};", text
    )


def _literal(text: str) -> str:
    """Zapisz encjami każdy znak składni: czytnik pokaże to samo, ale niczego nie zbuduje."""
    return _SYNTAX_RE.sub(lambda match: f"&#{ord(match[0])};", text)


def _reads_as(text: str, codes: list[str], single_line: bool) -> bool:
    """Czy czytnik Markdown zobaczy w `text` dokładnie ten kod wierszowy i żadnego HTML."""
    readings = [_READER.parse(text)]
    if single_line:  # nagłówek i komórka nie mają bloków wewnątrz
        readings.append(_READER.parseInline(text))
    for blocks in readings:
        inline = [token for block in blocks for token in (block.children or [block])]
        if any(token.type in ("html_inline", "html_block") for token in inline):
            return False
        if [token.content for token in inline if token.type == "code_inline"] != codes:
            return False
    return True


class _MarkdownBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self._buf: list[str] = []
        self._skip_depth = 0
        self._code: list[str] | None = None  # treść otwartego `<pre>` albo kodu wierszowego
        self._pre_lang = ""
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

    def _finish_inline(
        self, parts: list[str], single_line: bool = False, table: bool = False
    ) -> str:
        """Złóż akapit; `single_line` (nagłówek, lista, komórka) zamienia nowe wiersze na spacje.

        Gotowy akapit z kodem jest odczytywany czytnikiem Markdown. Jeśli tekst obok zmienił
        granice kodu (niedomknięty odnośnik, `<` przed kodem itp.), składnia Markdown w tekście
        tego akapitu jest zapisywana dosłownie, więc kod na pewno zostaje kodem. `table` oznacza
        komórkę tabeli HTML (zob. `_join`).
        """
        groups: list[tuple[bool, str]] = []
        line_end = " " if single_line else "\n"
        for is_code, group in groupby(parts, key=lambda part: isinstance(part, _Code)):
            text = "".join(group)
            if not is_code:
                text = re.sub(r" *\n[ \n]*", line_end, re.sub(r" {2,}", " ", text))
            groups.append((is_code, text))
        result, literal = self._join(groups, single_line, table)
        # Kod zapisany dosłownie jest odtąd tekstem — także dla sprawdzenia i zapisu niżej.
        groups = [(is_code and idx not in literal, t) for idx, (is_code, t) in enumerate(groups)]
        codes = [text for is_code, text in groups if is_code]
        if not codes:
            return result
        # Czytnik zdejmuje po jednej spacji z obu stron kodu.
        seen = [c[1:-1] if c[0] == c[-1] == " " and c.strip() else c for c in codes]
        if _reads_as(result, seen, single_line):
            return result
        return "".join(_code_span(t) if code else _literal(t) for code, t in groups).strip()

    def _join(
        self, groups: list[tuple[bool, str]], single_line: bool, table: bool
    ) -> tuple[str, set[int]]:
        """Złóż tekst i kod, zachowując składnię Markdown w tekście.

        W akapicie wielowierszowym `|` w kodzie na wierszu tabeli Markdown dostaje ukośnik, jak
        w komórce tabeli HTML — inaczej kreska podzieliłaby kod między komórki. WYJĄTEK: kod
        z nieparzystą liczbą ukośników przed kreską miałby ich potem parzyście, a taki wiersz
        czytniki dzielą różnie i znacznik mógłby wyjść poza kod. Gdy `<` jest w nim albo w innym
        kodzie tej samej komórki HTML (`table`) lub tego samego wiersza tabeli Markdown, jego
        tekst jest więc zapisywany encjami, bez grawisów: widać to samo w tej samej komórce.
        Pozostały kod zachowuje grawisy. Drugi element wyniku to numery grup zapisanych encjami.
        """
        done: list[str] = []  # `done[i]` to zapis `groups[i]`
        piped: list[int] = []  # numery grup kodu z kreską
        for idx, (is_code, text) in enumerate(groups):
            if not is_code:
                done.append(_neutralize(text))
                continue
            if done:
                # Ukośnik tuż przed kodem wyłączyłby jego grawis; podwojony zostaje widoczny.
                # Adres (niedomknięty w odnośniku albo goły) wchłonąłby grawis i przesunął
                # granice także następnych przykładów w akapicie.
                before = _unglue(_close_link_targets(done[-1]))
                done[-1] = before + "\\" * (len(before) - len(before.rstrip("\\")))
            if "|" in text:
                piped.append(idx)
            done.append(_code_span(text))  # jedno ogrodzenie na całą grupę sąsiadującego kodu
        result = "".join(done).strip()
        if not piped or (not table and (single_line or "\n" not in result)):
            return result, set()  # bez kodu z kreską albo możliwej tabeli nie ma czego zmieniać
        done[0] = done[0].lstrip()  # wiersze liczone jak w `result`
        # Kod nie ma nowych wierszy; w komórce HTML wszystkie numery to 0.
        starts = list(accumulate(part.count("\n") for part in done))
        angled = {  # wiersze, na których jakikolwiek kod ma `<`
            starts[idx] for idx, (is_code, text) in enumerate(groups) if is_code and "<" in text
        }
        unsafe = {
            idx: _literal(groups[idx][1])
            for idx in piped
            if starts[idx] in angled and _ODD_SLASHES_PIPE_RE.search(groups[idx][1])
        }
        if table:
            for idx, shown in unsafe.items():
                done[idx] = shown
            return "".join(done).strip(), set(unsafe)
        for idx in piped:
            done[idx] = unsafe.get(idx) or done[idx].replace("|", "\\|")
        escaped = "".join(done).strip()
        rows = _table_rows(escaped)
        literal = {idx for idx in unsafe if starts[idx] in rows}
        return _escape_table_code(result, escaped, rows), literal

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
        text = self._finish_inline(self._cell, single_line=True, table=True).replace("|", "\\|")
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
        if self._code is not None:  # wewnątrz kodu tagi są przezroczyste
            if tag == "br":
                self._code.append("\n")
            return
        if self._table_depth > 1 or (self._table_depth == 1 and tag == "table"):
            if tag == "table":
                self._table_depth += 1
            self._buf.append(" ")
            return
        if tag == _CODE_TAG:
            self._code = []
        elif tag == "pre":
            self._flush()
            self._code = []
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
        if self._code is not None:
            self._code.append(data)
        else:
            self._buf.append(_WS_RE.sub(" ", data))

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
    builder = _MarkdownBuilder()
    # Ogrodzenia najpierw: po podmianie ich treść nie ma już grawisów na początku wiersza.
    # Co zaczyna się wcześniej, wygrywa: komentarz i `<pre>` chronią swoją treść, a kod
    # wierszowy — swój `<pre>`.
    builder.feed(_PRE_OR_SPAN_RE.sub(_mark_span, _mark_fences(html)))
    return builder.finish()


# ── całość ───────────────────────────────────────────────────────────────────

CLEAN_MODES = ("none", "text", "html")


def clean_page(raw: str, mode: str) -> str:
    """Wyczyść surowy tekst strony.

    - `none` — bez zmian,
    - `text` — usuń pusty `<think>` i znaczniki ugruntowania,
    - `html` — jak `text`, potem HTML → Markdown.
    """
    if mode == "none":
        return raw
    if mode not in CLEAN_MODES:
        raise ValueError(
            f"nieznany tryb czyszczenia: {mode!r} (dozwolone: {', '.join(CLEAN_MODES)})"
        )
    text = _trim_blank_edges(strip_grounding(strip_empty_think(raw)))
    if mode == "html":
        text = html_to_markdown(text)
    return text
