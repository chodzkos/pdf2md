"""Lokalne rozpoznanie typu PDF dla narzędzia MCP ``inspect`` — bez wysyłania dokumentu.

Uruchamiane jako osobny, krótki proces (``python -P -m pdf2md.mcp_server.detect PLIK``):
uszkodzony albo bardzo duży plik nie może zawiesić serwera MCP, a proces da się zabić po
limicie czasu. Na stdout trafia jeden dokument JSON.

Z PyMuPDF działa istniejąca detekcja :func:`pdf2md.detection.pdf_type.detect_pdf_type`
(ta sama, której używa ``engine=auto`` w usłudze). Sam dodatek ``mcp`` nie instaluje
PyMuPDF — wtedy liczy się uproszczona reguła na pypdf: strona z jakimkolwiek tekstem jest
tekstowa. Skan ze stopką albo numerem strony wyjdzie w niej jako strona tekstowa.
"""

from __future__ import annotations

import importlib
import json
import sys
from typing import Any

from pdf2md.detection.pdf_type import detect_pdf_type

__all__ = ["pdf_type", "pypdf_type"]


def _summary(pages: int, text_pages: int) -> dict[str, Any]:
    scan_pages = pages - text_pages
    kind = "unknown"
    if pages:
        kind = "native" if text_pages == pages else "mixed" if text_pages else "scanned"
    return {"type": kind, "pages": pages, "text_pages": text_pages, "scan_pages": scan_pages}


def pypdf_type(path: str) -> dict[str, Any]:
    """Typ PDF według pypdf; błąd odczytu i zaszyfrowany plik dają ``unknown``."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(path)
        if reader.is_encrypted:
            return _summary(0, 0)
        text_pages = sum(bool((page.extract_text() or "").strip()) for page in reader.pages)
        return _summary(len(reader.pages), text_pages)
    except Exception:
        return _summary(0, 0)


def pdf_type(path: str) -> dict[str, Any]:
    """Typ PDF: detekcja PyMuPDF, a gdy go nie ma — pypdf. Pole ``detector`` mówi, która."""
    try:
        importlib.import_module("pymupdf")
    except ImportError:
        return pypdf_type(path) | {"detector": "pypdf"}
    found = detect_pdf_type(path)
    fields = ("type", "pages", "text_pages", "scan_pages")  # bez ``reason``: tekst wyjątku
    return {name: found[name] for name in fields} | {"detector": "pymupdf"}


if __name__ == "__main__":
    print(json.dumps(pdf_type(sys.argv[1])))
