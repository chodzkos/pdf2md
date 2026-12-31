"""Dobór silnika dla ``engine=auto`` w ``POST /api/jobs`` (E16).

Zasady:

- **Tylko lokalne silniki z krótkiej, stałej listy** :data:`AUTO_ENGINES`, w tej kolejności,
  i tylko dozwolone oraz dostępne w tej usłudze. Silniki serwerowe (``vlm-endpoint``,
  ``paddleocr-vl``), ``scan-pipeline`` oraz silniki „tylko na jawny wybór” (``liteparse``,
  ``marker``) nigdy nie są wybierane automatycznie; ich dostępność nie jest nawet sprawdzana.
- **Skan, PDF mieszany i obraz wymagają silnika z OCR.** PDF z tekstem na każdej stronie
  dostaje pierwszy dostępny silnik z listy. Strona, na której widoczne obrazy zakrywają
  łącznie co najmniej połowę powierzchni (części wspólne liczą się raz), a tekst jest
  znikomy, liczy się jak skan. Znikomy tekst to najwyżej 100 znaków (bez białych znaków)
  w dowolnym miejscu strony albo dłuższy tekst w całości w stopce (dolne 10% strony).
  Dłuższy tekst poza stopką zostaje tekstem, a krótki tekst bez takich obrazów wystarcza
  do konwersji bez OCR.
- **Typ PDF rozpoznaje osobny, krótki proces** (``pdf2md.detection.pdf_type``): PyMuPDF nie
  jest bezpieczny dla wątków, a uszkodzony plik nie może zawiesić ani wywrócić serwera.
  Proces rusza bez powłoki, z limitem czasu i bez zmiennych ``PDF2MD_SERVE_*`` (token).
  Błąd, limit czasu albo nieczytelna odpowiedź znaczą „wymaga OCR” — wybór ostrożny.

Moduł nie importuje FastAPI ani PyMuPDF. Funkcje blokują (podproces, sondy silników),
więc API woła je w wątku roboczym.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from pdf2md.service.runner import ConversionRunner

__all__ = [
    "AUTO",
    "AUTO_ENGINES",
    "DETECT_TIMEOUT_S",
    "auto_engine",
    "needs_ocr",
    "select_auto_engine",
]

#: Wartość opcji ``engine`` zlecająca dobór silnika usłudze.
AUTO = "auto"
#: Silniki dobierane automatycznie, od najlżejszego. Wyłącznie lokalne.
AUTO_ENGINES: tuple[str, ...] = ("pymupdf4llm", "docling", "mineru")
#: Limit czasu procesu rozpoznającego typ PDF, w sekundach.
DETECT_TIMEOUT_S = 20.0

_SECRET_ENV = "PDF2MD_SERVE_"  # zmienne usługi (token) nie trafiają do procesu potomnego
_CHILD = (
    "import json, sys\n"
    "from pdf2md.detection.pdf_type import detect_pdf_type\n"
    "print(json.dumps(detect_pdf_type(sys.argv[1])['type']))\n"
)


def needs_ocr(path: Path) -> bool:
    """Czy plik wymaga OCR: obraz, skan (także z samą stopką), PDF mieszany albo niezbadany."""
    if path.suffix != ".pdf":
        return True
    # -P: katalog roboczy serwera nie trafia na ścieżkę importów procesu potomnego.
    command = [sys.executable, "-P", "-c", _CHILD, str(path)]
    env = {name: value for name, value in os.environ.items() if not name.startswith(_SECRET_ENV)}
    try:
        done = subprocess.run(  # stałe polecenie jako lista argumentów, bez powłoki
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=DETECT_TIMEOUT_S,  # po limicie proces jest zabijany
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return True
    return done.returncode != 0 or done.stdout.strip() != '"native"'


def select_auto_engine(
    rows: Iterable[Mapping[str, Any]], ocr_needed: Callable[[], bool]
) -> str | None:
    """Pierwszy silnik z :data:`AUTO_ENGINES` pasujący do dokumentu albo ``None``.

    ``rows`` to wiersze ``describe_engines()``, czyli także ``GET /api/engines`` (z tej funkcji
    korzysta serwer MCP, E17). ``ocr_needed`` jest wołane dopiero wtedy, gdy jakiś silnik
    z listy jest dozwolony i dostępny — inaczej i tak nie ma czym konwertować.
    """
    known = {str(row.get("key")): row for row in rows}
    usable = [
        key
        for key in AUTO_ENGINES
        if key in known and known[key].get("allowed") and known[key].get("available")
    ]
    if not usable:
        return None
    ocr = ocr_needed()
    return next((key for key in usable if known[key].get("ocr") or not ocr), None)


def auto_engine(conversion: ConversionRunner, path: Path) -> str | None:
    """Klucz silnika dla przesłanego pliku albo ``None``, gdy żaden z listy się nie nadaje."""
    return select_auto_engine(conversion.describe_engines(AUTO_ENGINES), lambda: needs_ocr(path))
