"""Ekstrakcja pól formularzy PDF (AcroForm) do JSON / CSV / Markdown.

Warstwa niezależna od CLI: czyta drzewo pól ``/AcroForm`` przez ``pypdf`` i serializuje
do trzech formatów. Drzewo obejmuje cały dokument, także wielostronicowy.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypdf.generic import ArrayObject, DictionaryObject

#: Mapowanie surowych typów pól PDF (/FT) na czytelne etykiety.
_FIELD_TYPE_LABELS = {
    "/Tx": "text",
    "/Btn": "button",
    "/Ch": "choice",
    "/Sig": "signature",
}


@dataclass
class FormField:
    """Pojedyncze pole formularza PDF."""

    name: str
    value: str
    field_type: str


def _label_type(raw: object) -> str:
    if raw is None:
        return ""
    return _FIELD_TYPE_LABELS.get(str(raw), str(raw))


def _stringify(value: object) -> str:
    from pypdf.generic import EncodedStreamObject

    if value is None:
        return ""
    if isinstance(value, EncodedStreamObject):  # tak jak pypdf.generic.Field
        return value.get_data().decode()
    return str(value)


def _name_part(raw: object) -> str:
    """Dekoduje człon nazwy pola (``/T`` albo ``/TM``).

    PyMuPDF zapisuje nazwy jako UTF-8 bez BOM, a pypdf czyta takie bajty jako
    PDFDocEncoding (``duże`` → ``duÅ¼e``, #193). Dla UTF-16 i bajtów, które nie
    tworzą poprawnego UTF-8, zachowujemy wynik pypdf.
    """
    data = getattr(raw, "original_bytes", None)
    if not isinstance(data, bytes) or data.isascii() or getattr(raw, "autodetect_utf16", False):
        return str(raw)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return str(raw)


def _qualified_name(field: DictionaryObject, max_depth: int) -> str:
    """Składa pełną nazwę pola z członów dekodowanych osobno (#193).

    ``/TM`` zastępuje całą nazwę i kończy przejście; inaczej ``/Parent`` + ``.`` + ``/T``.
    Poziomy bez ``/T`` albo z pustym ``/T`` nie dają członu (``Adres.Miasto``, #197).
    Zapętlone ``/Parent`` przerywa przejście. Ścieżka ``/Parent`` może mieć najwyżej
    ``max_depth`` różnych węzłów (z polem i poziomami bez nazwy); kolejny zgłasza
    ``LimitReachedError``.
    """
    from pypdf.errors import LimitReachedError
    from pypdf.generic import DictionaryObject

    parts: list[str] = []
    visited: set[int] = set()
    node = field
    while id(node) not in visited:
        if len(visited) >= max_depth:
            raise LimitReachedError("Reached maximum allowed form field depth.")
        visited.add(id(node))
        if "/TM" in node:
            parts.append(_name_part(node["/TM"]))
            break
        if "/T" in node:
            part = _name_part(node["/T"])
            if part:  # pusty człon dałby „Adres..Miasto” albo końcową kropkę
                parts.append(part)
        if "/Parent" not in node:
            break
        parent = node["/Parent"]
        if not isinstance(parent, DictionaryObject):
            break
        node = parent
    return ".".join(reversed(parts))


def _resolved(node: DictionaryObject, key: str) -> object:
    """Jak ``get``, ale rozwiązuje też referencje pośrednie w słowniku PDF."""
    if key not in node:
        return None
    return node[key]


def _children(node: DictionaryObject, key: str, remaining: int) -> ArrayObject:
    """Sprawdza limit przed rozwinięciem tablicy ``/Fields`` albo ``/Kids``."""
    from pypdf.errors import LimitReachedError
    from pypdf.generic import ArrayObject

    array = _resolved(node, key)
    if not isinstance(array, ArrayObject):
        return ArrayObject()
    if len(array) > remaining:
        raise LimitReachedError("Exceeded maximum number of fields allowed.")
    return array


def _is_field(node: DictionaryObject, kids: ArrayObject) -> bool:
    """Czy węzeł daje rekord: ma ``/TM`` albo ``/T``, a przy pustym ``/T`` także dane.

    Węzeł z pustym ``/T`` i z ``/Kids`` jest polem tylko z własnym ``/V`` lub ``/FT``;
    inaczej to pusta grupa, np. z ``add_form_topname("")`` w pypdf (#197).
    """
    if "/TM" in node:
        return True
    if "/T" not in node:
        return False
    return not kids or "/V" in node or "/FT" in node or bool(_name_part(node["/T"]))


def extract_form_fields(pdf_path: str | Path) -> list[FormField]:
    """Zwraca pola formularza PDF w kolejności dokumentu.

    Brak warstwy AcroForm (PDF bez pól) → pusta lista. Drzewo ``/AcroForm /Fields``
    przechodzimy sami (DFS przez ``/Kids``), bo ``PdfReader.get_fields()`` zwraca słownik
    po nazwie i pomija poddrzewa węzłów bez nazwy (#197). Rekord daje każdy węzeł
    z ``/T`` lub ``/TM`` — także dwa osobne pola o tej samej nazwie; węzeł bez nazwy
    (widżet, poziom pośredni) i grupa z pustym ``/T`` bez własnych danych (``_is_field``)
    tylko prowadzą do potomków. Obiekt odwiedzamy raz, więc powtórna referencja ani cykl
    ``/Kids`` nie dublują pól. Limity głębokości i liczby wpisów są te same co w pypdf.
    """
    from pypdf import PdfReader, get_configuration
    from pypdf.errors import LimitReachedError
    from pypdf.generic import DictionaryObject

    root = PdfReader(str(pdf_path)).root_object
    acro_form = _resolved(root, "/AcroForm")
    if not isinstance(acro_form, DictionaryObject):
        return []

    limits = get_configuration()
    result: list[FormField] = []
    visited: set[int] = set()
    roots = _children(acro_form, "/Fields", limits.form_fields_maximum_entries)
    stack = [(ref, 0) for ref in reversed(roots)]
    remaining = limits.form_fields_maximum_entries - len(roots)
    while stack:
        ref, depth = stack.pop()
        node = ref.get_object()
        if not isinstance(node, DictionaryObject) or id(node) in visited:
            continue
        if depth >= limits.form_fields_maximum_depth:
            raise LimitReachedError("Reached maximum allowed form field depth.")
        visited.add(id(node))
        kids = _children(node, "/Kids", remaining)
        if _is_field(node, kids):
            # Field(node) wymaga referencji pośredniej, a pole może być wpisane wprost.
            result.append(
                FormField(
                    name=_qualified_name(node, limits.form_fields_maximum_depth),
                    value=_stringify(_resolved(node, "/V")),
                    field_type=_label_type(_resolved(node, "/FT")),
                )
            )
        remaining -= len(kids)
        stack.extend((kid, depth + 1) for kid in reversed(kids))
    return result


def to_json(fields: list[FormField]) -> str:
    """Serializuje pola do JSON (lista obiektów name/value/field_type)."""
    return json.dumps([asdict(field) for field in fields], ensure_ascii=False, indent=2)


def to_csv(fields: list[FormField]) -> str:
    """Serializuje pola do CSV z nagłówkiem ``name,value,type``."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["name", "value", "type"])
    for field in fields:
        writer.writerow([field.name, field.value, field.field_type])
    return buffer.getvalue()


def _md_escape(text: str) -> str:
    """Chroni komórkę tabeli Markdown: `|` i nowe linie łamią tabelę."""
    return (
        text.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def to_markdown(fields: list[FormField]) -> str:
    """Serializuje pola do tabeli Markdown (`Pole | Wartość | Typ`)."""
    lines = ["| Pole | Wartość | Typ |", "| --- | --- | --- |"]
    for field in fields:
        lines.append(
            f"| {_md_escape(field.name)} | {_md_escape(field.value)} | {_md_escape(field.field_type)} |"
        )
    return "\n".join(lines) + "\n"


def render(fields: list[FormField], output_format: str) -> str:
    """Renderuje pola w wybranym formacie: ``md`` / ``json`` / ``csv``."""
    renderers = {"md": to_markdown, "json": to_json, "csv": to_csv}
    return renderers[output_format](fields)
