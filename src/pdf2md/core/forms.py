"""Ekstrakcja pól formularzy PDF (AcroForm) do JSON / CSV / Markdown.

Warstwa niezależna od CLI: czyta pola przez ``pypdf`` i serializuje do trzech
formatów. `pypdf.PdfReader.get_fields()` agreguje pola z całego dokumentu
(także wielostronicowego), więc obsługa wielu stron jest darmowa.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypdf.generic import DictionaryObject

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
    if value is None:
        return ""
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


def _qualified_name(field: DictionaryObject) -> str:
    """Składa pełną nazwę pola tak jak pypdf, ale z członów dekodowanych osobno.

    ``/TM`` zastępuje całą nazwę i kończy przejście; inaczej ``/Parent`` + ``.`` + ``/T``.
    ``get_fields()`` zwraca nazwę złożoną jako zwykły ``str`` (bez bajtów źródłowych),
    dlatego składamy ją z członów sami. Zapętlone ``/Parent`` przerywa przejście.
    """
    from pypdf.generic import DictionaryObject

    parts: list[str] = []
    visited: set[int] = set()
    node = field
    while id(node) not in visited:
        visited.add(id(node))
        if "/TM" in node:
            parts.append(_name_part(node["/TM"]))
            break
        parts.append(_name_part(node["/T"]) if "/T" in node else "")
        if "/Parent" not in node:
            break
        parent = node["/Parent"]
        if not isinstance(parent, DictionaryObject):
            break
        node = parent
    return ".".join(reversed(parts))


def extract_form_fields(pdf_path: str | Path) -> list[FormField]:
    """Zwraca pola formularza PDF w kolejności dokumentu.

    Brak warstwy AcroForm (PDF bez pól) → pusta lista. Wielostronicowe formularze
    obsługiwane są przez ``get_fields()``, które zbiera pola z całego dokumentu.
    Nazwy pól składa ``_qualified_name`` (nazwy UTF-8 bez BOM, #193).
    """
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    fields = reader.get_fields()
    if not fields:
        return []
    return [
        FormField(
            name=_qualified_name(field),
            value=_stringify(getattr(field, "value", None)),
            field_type=_label_type(getattr(field, "field_type", None)),
        )
        for field in fields.values()
    ]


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
