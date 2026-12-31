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

Kod Markdown (zob. `_split_code()`) jest we wszystkich funkcjach przenoszony dosłownie: bez
czyszczenia znaczników, tagów, encji i białych znaków. W trybie HTML kod otwiera tylko backtick
lub ogrodzenie w widocznym tekście, a kod w backtickach także zamyka tylko widoczny backtick
(zob. `_split_html_code()`): backtick w tagu,
komentarzu albo `<script>` przepada razem z nimi, a kod w backtickach nie przechodzi przez
komentarz, tag z atrybutem ani pomijany element. Sąsiedni tekst
nie może kodu otworzyć ani zamknąć: backtick poza kodem to `&#96;`, ukośnik wsteczny przed
kodem to `&#92;`, a `~~~` na początku wiersza tekstu to `&#126;~~`. `<pre>` daje blok kodu z ogrodzeniem dłuższym niż backticki w treści;
`clean_page()` zostawia w nim dosłownie także znaczniki pozycji i pusty `<think></think>`.
LIMITY: kod wcięty czterema spacjami i ogrodzenie bez zamknięcia to zwykły tekst; kod
w backtickach musi mieścić się w jednym wierszu; w komórce tabeli `|` w kodzie to `\\|`;
blok kodu w liście, komórce i nagłówku staje się kodem jednowierszowym (bez ogrodzeń i nazwy
języka; wiersze łączy spacja, odstępy wewnątrz wiersza zostają). W trybie HTML blok
z ogrodzeniem musi otwierać się w widocznym tekście, a jego wnętrze nie jest czytane jako
HTML: zamknięcia szuka się w surowych wierszach, więc komentarz lub `<script>` w kodzie go
nie ukrywa, a parser HTML czyta dalej dopiero za blokiem. Ogrodzenie zamykające może stać
tuż przed komentarzem, tagiem z atrybutem albo pomijanym elementem;
`<a b>` w kodzie w backtickach (także `a<b and c>d`) to tag z atrybutem, więc taki kod staje
się zwykłym tekstem bez tego tagu.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from html import unescape
from html.parser import HTMLParser

# ── kod Markdown ──────────────────────────────────────────────────────────────

_LINE_RE = re.compile(r"[^\n]*\n|[^\n]+")
_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)", re.DOTALL)
_TICKS_RE = re.compile(r"`+")
_BLANK_HEAD_RE = re.compile(r"\A(?:[^\S\n]*\n)+")


def _split_spans(line: str, plain: list[str], add_code: Callable[[str], None]) -> None:
    """Wydziel z wiersza kod w backtickach: zamyka go najbliższy ciąg tej samej długości."""
    runs = list(_TICKS_RE.finditer(line))
    last = {len(run[0]): idx for idx, run in enumerate(runs)}
    pos = idx = 0
    while idx < len(runs):
        start, size = runs[idx].start(), len(runs[idx][0])
        first = start
        while first and line[first - 1] == "\\":
            first -= 1
        if last[size] == idx or (start - first) % 2:  # brak zamknięcia albo `\``
            idx += 1
            continue
        idx = next(k for k in range(idx + 1, len(runs)) if len(runs[k][0]) == size)
        plain.append(line[pos:start])
        pos = runs[idx].end()
        add_code(line[start:pos])
        idx += 1
    plain.append(line[pos:])


def _split_code(text: str, lines: re.Pattern[str] = _LINE_RE) -> list[str]:
    """Podziel na przemian: tekst, kod, tekst, … — nieparzyste indeksy to kod Markdown.

    Kod to zamknięty blok z ogrodzeniem (``` lub ~~~) albo fragment w backtickach w jednym
    wierszu. `"".join(wynik) == text`; czas liniowy względem długości tekstu. `lines` dzieli
    tekst na wiersze bez gubienia znaków (maska HTML ma własny podział: `_MASK_LINE_RE`).
    """
    parts: list[str] = []
    plain: list[str] = []
    block: list[str] = []
    fence = ""

    def add_code(code: str) -> None:
        parts.extend(("".join(plain), code))
        plain.clear()

    for line in lines.findall(text):
        found = _FENCE_RE.match(line)
        if fence:
            block.append(line)
            if found and found[1].startswith(fence) and not found[2].strip():
                add_code("".join(block))
                fence = ""
        elif found and (found[1][0] == "~" or "`" not in found[2]):
            fence, block = found[1], [line]
        else:
            _split_spans(line, plain, add_code)
    for line in block if fence else ():  # ogrodzenie bez zamknięcia to zwykły tekst
        _split_spans(line, plain, add_code)
    parts.append("".join(plain))
    return parts


def _outside_code(text: str, clean: Callable[[str], str]) -> str:
    """Zastosuj `clean` tylko do tekstu poza kodem Markdown."""
    return "".join(part if idx % 2 else clean(part) for idx, part in enumerate(_split_code(text)))


def _wrap_code(code: str, sep: str) -> str:
    """Otocz kod backtickami dłuższymi niż każdy ich ciąg w kodzie (`sep`: `\\n` albo spacja)."""
    ticks = "`" * max(3, 1 + max(map(len, _TICKS_RE.findall(code)), default=0))
    return f"{ticks}{sep}{code}{sep}{ticks}"


def _trim_blank_edges(text: str) -> str:
    """Usuń puste wiersze z brzegów; wcięcie pierwszego wiersza zostaje."""
    return _BLANK_HEAD_RE.sub("", text.rstrip())


# ── znaczniki ugruntowania i rozumowania ──────────────────────────────────────

# Zawartość ograniczona długością i bez `<`, żeby niedomknięte znaczniki nie dawały
# kwadratowego czasu wyszukiwania.
_REF_DET_RE = re.compile(r"<\|ref\|>[^<]{0,200}<\|/ref\|>\s*<\|det\|>[^<]{0,4096}<\|/det\|>")
_DET_RE = re.compile(r"<\|det\|>[^<]{0,4096}<\|/det\|>")
_STRAY_TAG_RE = re.compile(r"<\|/?(?:ref|det)\|>")
# Razem z pustymi wierszami po bloku, ale bez wcięcia następnego wiersza.
_EMPTY_THINK_RE = re.compile(r"<think>\s*</think>(?:[^\S\n]*\n)*")
# Wszystkie powyższe w jednym przebiegu (tryb `html`): dopasowanie przechodzi przez parser HTML.
# Pusty `<think>` może stać między etykietą a `<|det|>` — w trybie `text` znika wcześniej.
_MARKER_RE = re.compile(
    "|".join(
        (
            r"<\|ref\|>[^<]{0,200}<\|/ref\|>\s*(?:<think>\s*</think>\s*)*" + _DET_RE.pattern,
            _EMPTY_THINK_RE.pattern,
            _DET_RE.pattern,
            _STRAY_TAG_RE.pattern,
        )
    )
)


def _strip_grounding(text: str) -> str:
    text = _REF_DET_RE.sub("", text)
    text = _DET_RE.sub("", text)
    return _STRAY_TAG_RE.sub("", text)


def _strip_think(text: str) -> str:
    return _EMPTY_THINK_RE.sub("", text)


def strip_grounding(text: str) -> str:
    """Usuń `<|det|>` z etykietą `<|ref|>`; `<|ref|>` bez `<|det|>` zostawia sam tekst."""
    return _outside_code(text, _strip_grounding)


def strip_empty_think(text: str) -> str:
    """Usuń tylko puste bloki `<think>…</think>`; niepusty zostaje nietknięty."""
    cleaned = _outside_code(text, _strip_think)
    return text if cleaned == text else _trim_blank_edges(cleaned)


# ── HTML → Markdown ──────────────────────────────────────────────────────────

#: Tagi, których CAŁA zawartość jest odrzucana.
_SKIP_TAGS = frozenset(
    {"script", "style", "template", "iframe", "object", "noscript", "svg", "head", "select"}
)
_HEADINGS = {f"h{i}": i for i in range(1, 7)}
_BLOCK_TAGS = frozenset(
    {
        "p", "div", "section", "article", "blockquote", "figure", "figcaption",
        "header", "footer", "main", "aside", "nav", "address", "pre", "dl", "dt", "dd",
        "body", "html",
    }
)  # fmt: skip
_CELL_TAGS = frozenset({"td", "th"})
_MAX_COLSPAN = 50
_WS_RE = re.compile(r"\s+")
_TAG_OPEN_RE = re.compile(r"<(?=[A-Za-z/!?])")
_ENTITY_LIKE_RE = re.compile(r"&(?=#?[A-Za-z0-9]+;)")
# Kod (a w `clean_page()` także znaczniki pozycji i pusty `<think>`) czeka w tekście jako
# `\x00<indeks>\x00`. Bez kolizji: znak NUL jest wcześniej usuwany z tekstu poza kodem,
# a parser HTML nie tworzy go z encji.
_MARK_RE = re.compile(r"\x00([0-9]+)\x00")
_CODE_ESCAPE_RE = re.compile(r"(?<!\\)\\+(?=[\x00`])")
# Granica HTML w masce `_CodeMask`: stoi w miejscu `<` komentarza, deklaracji, tagu z atrybutem
# i pomijanego elementu. Istnieje tylko w masce; ten sam znak z wejścia jest w niej zasłaniany,
# więc wejście nie może granicy podrobić.
_CUT = "\x01"
# Ukryty backtick i ukryta `~` to zwykły znak: nie otwierają kodu ani ogrodzenia; długość
# tekstu zostaje bez zmian.
_HIDDEN = str.maketrans({"`": "x", "~": "x", _CUT: "x"})
# Wiersze maski: jak `_LINE_RE`, ale wiersz kończy się też PRZED `_CUT`, a `_CUT` zaczyna
# następny. Ogrodzenie może więc zamknąć blok tuż przed granicą, bez zabierania jej znaku,
# a kod w backtickach przez granicę nie przechodzi. Bez nawrotów: czas liniowy.
_MASK_LINE_RE = re.compile(rf"\n|[^\n][^\n{_CUT}]*\n?")
_NOT_NEWLINE_RE = re.compile(r"[^\n]")
# `<` pseudo-tagu z porównania (`i<n`): po nazwie nie ma `>` ani `=` aż do następnego `<` lub
# końca tekstu. Kwantyfikator zachłanny bez nawrotów (Python 3.11+): czas liniowy.
_COMPARISON_RE = re.compile(r"<(?=[A-Za-z][^<>=]*+(?:<|\Z))")


def _neutralize(text: str) -> str:
    """Tekst nie może otworzyć tagu HTML, utworzyć encji ani zmienić granic kodu."""
    text = _ENTITY_LIKE_RE.sub("&amp;", text)
    # `~~~` na początku wiersza tekstu otworzyłoby ogrodzenie: pierwsza tylda jako encja.
    text = re.sub(r"(?m)^~~~", "&#126;~~", text)
    text = _TAG_OPEN_RE.sub("&lt;", text)
    text = _CODE_ESCAPE_RE.sub(lambda m: "&#92;" * len(m[0]), text).replace("`", "&#96;")
    return text.replace("\x00\x00", "\x00 \x00")  # sąsiednie fragmenty kodu nie mogą się zlać


def _finish_inline(parts: list[str], codes: list[str]) -> str:
    lines = (re.sub(r" {2,}", " ", line).strip() for line in "".join(parts).split("\n"))
    text = _neutralize("\n".join(line for line in lines if line))
    return _MARK_RE.sub(lambda m: codes[int(m[1])], text)


class _MarkdownBuilder(HTMLParser):
    def __init__(self, codes: list[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self._buf: list[str] = []
        # Kod Markdown (zaczyna się od backticka, `~` lub spacji) i znaczniki pozycji (od `<`)
        # wskazywane przez `\x00<indeks>\x00`.
        self._codes = codes
        self._skip_depth = 0
        self._pre_depth = 0
        self._pre: list[str] = []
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

    def _flush(self) -> None:
        """Zakończ akapit (poza listą/komórką — tam granica bloku to tylko odstęp)."""
        if self._cell is not None or self._lists:
            self._buf.append(" ")
            return
        text = _finish_inline(self._buf, self._codes)
        self._buf = []
        if self._heading is not None:
            text = "#" * self._heading + " " + text.replace("\n", " ") if text else ""
        self._emit(text)

    def _add_code(self, block: str, flat: str) -> None:
        """Blok kodu to osobny blok, a w liście, komórce i nagłówku — kod jednowierszowy.

        Jednowierszowo łączone są wiersze (bez białych znaków z brzegów i pustych wierszy),
        nie słowa: odstępy wewnątrz wiersza zostają.
        """
        if self._cell is not None or self._lists or self._heading is not None:
            lines = (line.strip() for line in flat.splitlines())
            self._codes.append(_wrap_code(" ".join(line for line in lines if line), " "))
            self._buf.append(f"\x00{len(self._codes) - 1}\x00")
        else:
            self._flush()
            self.blocks.append(block)

    def _end_pre(self) -> None:
        self._pre_depth = 0
        # _wrap_code dodaje jeden koniec wiersza przed zamykającym ogrodzeniem.
        code = "".join(self._pre).removesuffix("\n")
        self._pre = []
        if code.strip():
            self._add_code(_wrap_code(code, "\n"), code)

    def _commit_li(self) -> None:
        if self._li_prefix is None:
            return
        text = _finish_inline(self._buf, self._codes).replace("\n", " ")
        self._buf = []
        indent = "  " * (len(self._lists) - 1)
        self._list_lines.append(f"{indent}{self._li_prefix}{text}".rstrip())
        self._li_prefix = None

    def _end_cell(self) -> None:
        if self._cell is None:
            return
        text = _finish_inline(self._cell, self._codes).replace("\n", " ").replace("|", "\\|")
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
        if self._pre_depth:  # w `<pre>` liczy się tylko treść i `<br>`
            if tag == "pre":
                self._pre_depth += 1
            elif tag == "br":
                self._pre.append("\n")
            return
        if self._table_depth > 1 or (self._table_depth == 1 and tag == "table"):
            if tag == "table":
                self._table_depth += 1
            self._buf.append(" ")
            return
        if tag == "br":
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
            if tag == "pre":
                self._pre_depth = 1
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
        if self._pre_depth:
            if tag == "pre":
                self._pre_depth -= 1
                if not self._pre_depth:
                    self._end_pre()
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
        if self._pre_depth:  # kod i znaczniki w `<pre>` to jego treść: te same encje co reszta
            text = _MARK_RE.sub(lambda m: unescape(self._codes[int(m[1])]), data)
            self._pre.append(text.replace("\r\n", "\n"))
            return
        for idx, part in enumerate(_MARK_RE.split(data)):  # nieparzyste: indeks kodu
            if idx % 2 == 0:
                self._buf.append(_WS_RE.sub(" ", part))
                continue
            code = self._codes[int(part)]
            if code.startswith("<"):  # znacznik pozycji lub pusty `<think>`: tylko w `<pre>`
                continue
            if "\n" in code:  # blok z ogrodzeniem; jednowierszowo sama treść między ogrodzeniami
                block = code.rstrip("\r\n")
                self._add_code(block, "\n".join(block.split("\n")[1:-1]))
            else:
                self._buf.append(f"\x00{part}\x00")

    def finish(self) -> str:
        self.close()
        self._skip_depth = 0
        if self._pre_depth:
            self._end_pre()
        if self._table_depth:
            self._end_table()
            self._table_depth = 0
        while self._lists:
            self.handle_endtag(str(self._lists[-1][0]))
        self._flush()
        return _trim_blank_edges("\n\n".join(self.blocks))


class _CodeMask(HTMLParser):
    """Kopia HTML (`chars`) tej samej długości, w której kod tworzy tylko widoczny tekst.

    Poza tekstem widocznym dla `_MarkdownBuilder` backticki i `~` są zasłonięte (`_HIDDEN`).
    Komentarz, deklaracja, tag z atrybutem i element z `_SKIP_TAGS` mają w miejscu swojego `<`
    granicę `_CUT`: wiersz maski kończy się przed nią (zob. `_MASK_LINE_RE`), więc kod
    w backtickach przez nie nie przechodzi, a ogrodzenie tuż przed granicą zamyka blok bez jej
    znaku. Tekst podaje parserowi `_html_mask()`: z pominięciem zamkniętych bloków
    z ogrodzeniem i ze spacją w miejscu `<` z porównania (`_COMPARISON_RE`). Żadna zamiana nie
    zmienia długości, a części i tak są wycinane z oryginału (zob. `_split_html_code()`).
    """

    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=False)  # dane bez dekodowania: długość jak w źródle
        self.chars = list(html.translate(_HIDDEN))
        self._skip_depth = 0
        self._line_starts = [0, *(found.end() for found in re.finditer("\n", html))]

    def in_text(self) -> bool:
        """Czy następny znak to widoczny tekst: poza pomijanym elementem i zaczętym tagiem."""
        return not self.rawdata and not self._skip_depth

    def _pos(self) -> int:
        line, offset = self.getpos()  # początek elementu: parser przesuwa pozycję po wywołaniu
        return self._line_starts[line - 1] + offset

    def _cut(self) -> None:
        self.chars[self._pos()] = _CUT

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if attrs or tag in _SKIP_TAGS:
            self._cut()
        self._skip_depth += tag in _SKIP_TAGS

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth and tag in _SKIP_TAGS:
            self._skip_depth -= 1

    def handle_comment(self, data: str) -> None:
        self._cut()

    def handle_decl(self, decl: str) -> None:
        self._cut()

    def handle_pi(self, data: str) -> None:
        self._cut()

    def unknown_decl(self, data: str) -> None:
        self._cut()

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            start = self._pos()
            self.chars[start : start + len(data)] = data.replace(_CUT, "x")


def _probe(text: str) -> _CodeMask:
    """Maska fragmentu czytanego od widocznego tekstu (bez `close()`)."""
    probe = _CodeMask(text)
    probe.feed(text)
    return probe


def _starts_hidden(source: str, pos: int) -> bool:
    """Czy `<` w `source[pos]` to granica HTML, tak jak w masce całego tekstu.

    Tag lub komentarz może kończyć się w dalszych wierszach: próba od 64 znaków podwaja
    długość, aż parser rozpozna jej początek albo obejmie tekst do końca. Łączny koszt jest
    liniowy względem długości rozpoznanego fragmentu.
    """
    size = 64
    while True:
        text = source[pos : pos + size]
        probe = _probe(text)
        if len(probe.rawdata) < len(text):  # początek rozpoznany
            return probe.chars[0] == _CUT
        if pos + size >= len(source):
            probe.close()
            return probe.chars[0] == _CUT
        size *= 2


def _block_end(lines: Iterator[re.Match[str]], fence: str, source: str) -> int | None:
    """Pozycja końca bloku z ogrodzeniem `fence`; `None` bez zamknięcia.

    Zużywa z `lines` wiersze po otwierającym, do zamykającego włącznie. Wiersze są surowe:
    wnętrze bloku nie jest HTML-em. Zamyka ogrodzenie nie krótsze niż otwierające, po którym
    do końca wiersza albo do granicy HTML są tylko białe znaki.
    """
    for line in lines:
        found = _FENCE_RE.match(line[0])
        if found and found[1].startswith(fence):
            end = line.end() - len(found[2].lstrip())
            if end == line.end() or (source[end] == "<" and _starts_hidden(source, end)):
                return end
    return None


def _html_mask(html: str) -> str:
    """Maska `_CodeMask` całego tekstu; zamknięty blok z ogrodzeniem jest w niej dosłowny.

    Jeden przebieg po surowych wierszach: przed wierszem zaczętym ogrodzeniem parser dostaje
    tekst sprzed niego, więc wiadomo, czy ogrodzenie stoi w widocznym tekście. Jeśli tak,
    zamknięcia szuka `_block_end()`, a parser zamiast bloku dostaje spacje (te same pozycje)
    i czyta dalej za blokiem. Wiersz otwierający ma maskę z `_probe()`: tag w nazwie języka
    nie zmienia stanu parsera. Po ogrodzeniu bez zamknięcia reszta idzie do parsera w całości.
    """
    source = _COMPARISON_RE.sub(" ", html)  # tylko dla parsera: te same pozycje co w `html`
    mask = _CodeMask(html)
    lines = _LINE_RE.finditer(html)
    pos = 0
    for line in lines:
        if not _FENCE_RE.match(line[0]):
            continue
        start, stop = line.span()
        mask.feed(source[pos:start])
        pos = start
        if not mask.in_text():
            continue
        head = "".join(_probe(source[start:stop]).chars)
        found = _FENCE_RE.match(head.split(_CUT, 1)[0])
        if not found or (found[1][0] == "`" and "`" in found[2]):
            continue
        end = _block_end(lines, found[1], source)  # zużywa wiersze bloku
        if end is not None:  # bez zamknięcia wiersze się skończyły: pętla też
            pos = end
            mask.feed(_NOT_NEWLINE_RE.sub(" ", html[start:pos]))
            mask.chars[start:pos] = head + html[stop:pos].replace(_CUT, "x")
    mask.feed(source[pos:])
    mask.close()
    return "".join(mask.chars)


def _split_html_code(html: str) -> list[str]:
    """Jak `_split_code()`, ale na masce z `_html_mask()`; części są wycinane z oryginału.

    Wiersze maski dzieli `_MASK_LINE_RE`: także przed granicami HTML (`_CUT`).
    """
    if "`" not in html and "~~~" not in html:  # bez kodu: bez drugiego parsowania HTML
        return _split_code(html)
    parts: list[str] = []
    pos = 0
    for part in _split_code(_html_mask(html), _MASK_LINE_RE):
        parts.append(html[pos : pos + len(part)])
        pos += len(part)
    return parts


def _to_markdown(parts: list[str], markers: bool = False) -> str:
    """HTML → Markdown dla wyniku `_split_html_code()`; kod przechodzi przez parser jako znacznik.

    Z `markers` tak samo przechodzą znaczniki pozycji i pusty `<think>`: wracają tylko w `<pre>`.
    """
    codes = parts[1::2]

    def hold(match: re.Match[str]) -> str:
        codes.append(match[0])
        return f"\x00{len(codes) - 1}\x00"

    html: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2:
            html.append(f"\x00{idx // 2}\x00")
        else:
            part = part.replace("\x00", "")
            html.append(_MARKER_RE.sub(hold, part) if markers else part)
    builder = _MarkdownBuilder(codes)
    builder.feed("".join(html))
    return builder.finish()


def html_to_markdown(html: str) -> str:
    """Zamień blokowy HTML strony na Markdown bez aktywnych znaczników (zob. docstring modułu)."""
    return _to_markdown(_split_html_code(html))


# ── całość ───────────────────────────────────────────────────────────────────

CLEAN_MODES = ("none", "text", "html")


def clean_page(raw: str, mode: str) -> str:
    """Wyczyść surowy tekst strony.

    - `none` — bez zmian,
    - `text` — usuń pusty `<think>` i znaczniki ugruntowania,
    - `html` — jak `text`, potem HTML → Markdown; w `<pre>` znaczniki zostają dosłownie.
    """
    if mode == "none":
        return raw
    if mode not in CLEAN_MODES:
        raise ValueError(
            f"nieznany tryb czyszczenia: {mode!r} (dozwolone: {', '.join(CLEAN_MODES)})"
        )
    if mode == "html":
        return _to_markdown(_split_html_code(raw), markers=True)
    parts = _split_code(raw)
    parts[::2] = [_strip_grounding(_strip_think(text)) for text in parts[::2]]
    return _trim_blank_edges("".join(parts))
