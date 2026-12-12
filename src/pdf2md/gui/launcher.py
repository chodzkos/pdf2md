"""Punkt wejścia ``pdf2md-gui`` — Qt-free strażnik dodatku ``gui``.

PySide6 i ``chodzkos-gui-kit[qt]`` są w dodatku ``gui`` (instalacja serwerowa/CLI nie
ciągnie Qt). Ten moduł NIE importuje Qt: najpierw sprawdza, czy pakiety dodatku są
zainstalowane, i dopiero wtedy importuje właściwą aplikację (:mod:`pdf2md.gui.app`).

Komunikat o instalacji pojawia się tylko, gdy brakuje pakietu z dodatku. Każdy inny
błąd importu (np. brak biblioteki systemowej Qt albo niezwiązanej zależności)
przechodzi bez zmian — nie maskujemy go podpowiedzią o dodatku.
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys

# Pakiety (nazwy importu) dostarczane przez dodatek ``gui``.
GUI_EXTRA_MODULES: tuple[str, ...] = ("PySide6", "chodzkos_gui_kit")

INSTALL_HINT = (
    "pdf2md-gui wymaga dodatku „gui” (PySide6 + chodzkos-gui-kit). Brakuje: {missing}.\n"
    "\n"
    "Zainstaluj go jednym z poleceń:\n"
    "  w klonie repozytorium:  uv sync --extra gui\n"
    '  jako narzędzie uv:      uv tool install "pdf2md[gui] @ git+https://github.com/chodzkos/pdf2md"\n'
    "\n"
    "Bez dodatku działa CLI: pdf2md --help"
)


def missing_gui_modules() -> list[str]:
    """Zwraca pakiety dodatku ``gui``, których nie ma w środowisku."""
    return [name for name in GUI_EXTRA_MODULES if importlib.util.find_spec(name) is None]


def _is_windows_platform() -> bool:
    return sys.platform == "win32"


def _windows_message_box(text: str) -> None:
    """Natywne okno komunikatu (``MessageBoxW``) — bez Qt, przez ctypes; best-effort."""
    import ctypes

    # getattr: ``windll`` istnieje tylko na Windows (i tylko tam typeshed go deklaruje).
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return
    mb_iconerror = 0x10
    with contextlib.suppress(AttributeError, OSError):
        windll.user32.MessageBoxW(None, text, "pdf2md-gui", mb_iconerror)


def _report(text: str) -> None:
    """Pokazuje komunikat: stderr (jeśli jest) + okno na Windows.

    ``pdf2md-gui`` jest gui-scriptem: na Windows nie ma konsoli (``sys.stderr`` bywa
    ``None``, a nawet uruchomiony z terminala nie wypisuje do niego), więc tam
    komunikat musi trafić do natywnego okna.
    """
    if sys.stderr is not None:
        print(text, file=sys.stderr)
    if _is_windows_platform():
        _windows_message_box(text)


def main() -> None:
    """Uruchamia GUI albo kończy się (kod 1) komunikatem z poleceniem instalacji."""
    missing = missing_gui_modules()
    if missing:
        _report(INSTALL_HINT.format(missing=", ".join(missing)))
        raise SystemExit(1)

    from pdf2md.gui.app import main as app_main

    app_main()
