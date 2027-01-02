"""Dekodowanie encji HTML w treści, która nie przechodzi przez parser HTML."""

from __future__ import annotations

import re
from html import unescape
from html.entities import html5

# Tylko ze średnikiem: `?a=1&copy=2` w poleceniu to nie encja.
_ENTITY_RE = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|([A-Za-z][A-Za-z0-9]{1,31}));")


def decode_entities(text: str) -> str:
    """Zdekoduj encje raz; nieznana nazwa (np. zmienna `&copyCount;`) zostaje bez zmian.

    Samo `html.unescape` dopasowuje też początek nazwy i zrobiłoby z niej `©Count;`.
    """
    return _ENTITY_RE.sub(
        lambda match: match[0] if match[1] and f"{match[1]};" not in html5 else unescape(match[0]),
        text,
    )
