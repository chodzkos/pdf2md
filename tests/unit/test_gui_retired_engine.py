"""GUI po usunięciu silnika (E05): stary ``default_engine`` nie może cicho przełączyć silnika.

Nazwa usuniętego silnika pochodzi wyłącznie z ``pdf2md.core.retired_engines``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtWidgets import QApplication

import pdf2md.engines  # noqa: F401 - rejestruje silniki w engine_registry
from pdf2md.core import config
from pdf2md.core.retired_engines import (
    REPLACEMENT_ENGINE_KEY,
    RETIRED_ENGINE_KEY,
    RETIRED_ENGINE_NAME,
)
from pdf2md.gui import main_window as mw
from pdf2md.gui.main_window import MainWindow
from pdf2md.gui.settings_dialog import SettingsDialog
from pdf2md.gui.widgets.engine_selector import EngineSelectorWidget

pytestmark = pytest.mark.gui

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class _SignalStub:
    def connect(self, _callback: Callable[..., object]) -> None:
        return None


class _ThemeManagerStub:
    setting = "auto"
    theme_changed = _SignalStub()

    def attach_titlebar(self, _window: object) -> None:
        return None


class _WorkerStub:
    """Atrapa ConversionWorker — zapamiętuje, z jakim silnikiem GUI chciało konwertować."""

    created: ClassVar[list[dict[str, object]]] = []

    def __init__(self, **kwargs: object) -> None:
        _WorkerStub.created.append(kwargs)
        self.progress = self.file_done = self.file_error = _SignalStub()
        self.all_done = self.cancelled = _SignalStub()

    def start(self) -> None:
        return None

    def isRunning(self) -> bool:  # noqa: N802 - API Qt
        return False


class _BoxStub:
    shown: ClassVar[list[str]] = []

    def __init__(self, _parent: object, _icon: object, title: str, text: str) -> None:
        _BoxStub.shown.append(f"{title}: {text}")

    def exec(self) -> int:
        return 0


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover - środowisko bez Qt
        pytest.skip(f"Qt niedostępne: {exc}")


@pytest.fixture(autouse=True)
def no_real_availability_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prawdziwa sonda woła is_available() silników (torch, HTTP) w wątku — w testach nigdy.

    Wynik sondy test podaje sam przez ``_apply_availability``, w znanym momencie.
    """
    monkeypatch.setattr(EngineSelectorWidget, "_start_availability_probe", lambda self: None)


class _SettingsDialogStub:
    """Atrapa okna Ustawień: ``exec`` zwraca wynik i (przy akceptacji) „zapisuje" default."""

    result: ClassVar[int] = 0
    saved_default: ClassVar[str | None] = None
    current: ClassVar[SimpleNamespace]

    def __init__(self, _parent: object = None) -> None:
        return None

    def exec(self) -> int:
        if _SettingsDialogStub.result and _SettingsDialogStub.saved_default is not None:
            _SettingsDialogStub.current.default_engine = _SettingsDialogStub.saved_default
        return _SettingsDialogStub.result


@pytest.fixture()
def retired_window(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[MainWindow]:
    current = SimpleNamespace(
        default_engine=RETIRED_ENGINE_KEY, default_output_dir="", default_language="pol+eng"
    )
    monkeypatch.setattr(mw, "get_settings", lambda: current)
    _SettingsDialogStub.current = current
    _SettingsDialogStub.result = 0
    _SettingsDialogStub.saved_default = None
    monkeypatch.setattr(mw, "SettingsDialog", _SettingsDialogStub)
    _WorkerStub.created = []
    _BoxStub.shown = []
    monkeypatch.setattr(mw, "ConversionWorker", _WorkerStub)
    monkeypatch.setattr(mw, "themed_message_box", _BoxStub)
    monkeypatch.setattr(MainWindow, "_start_epub_tools_probe", lambda self: None)
    window = MainWindow(_ThemeManagerStub())
    pdf = tmp_path / "plik.pdf"
    pdf.write_bytes((FIXTURES / "test_text_1page.pdf").read_bytes())
    window._file_list.add_files([str(pdf)])
    yield window
    window.deleteLater()


def test_window_warns_about_retired_default_on_start(retired_window: MainWindow) -> None:
    text = retired_window._log_panel.toPlainText()
    assert RETIRED_ENGINE_NAME in text
    assert REPLACEMENT_ENGINE_KEY in text


def test_convert_blocked_until_engine_chosen_explicitly(retired_window: MainWindow) -> None:
    retired_window._on_convert()

    assert _WorkerStub.created == []  # żadnej cichej konwersji innym silnikiem
    assert any(RETIRED_ENGINE_NAME in shown for shown in _BoxStub.shown)

    # Jawny wybór użytkownika (sygnał `activated` combo) odblokowuje konwersję tym silnikiem.
    combo = retired_window._engine_selector._combo
    combo.setCurrentIndex(1)
    combo.activated.emit(1)
    retired_window._on_convert()

    assert len(_WorkerStub.created) == 1
    assert _WorkerStub.created[0]["engine_name"] == combo.itemText(1)


def _name_for_key(selector: EngineSelectorWidget, key: str) -> str:
    combo = selector._combo
    names = [combo.itemText(i) for i in range(combo.count())]
    return next(name for name in names if name.lower() == key.lower())


def _all_available_except(selector: EngineSelectorWidget, unavailable: str) -> dict[str, bool]:
    combo = selector._combo
    return {combo.itemText(i): combo.itemText(i) != unavailable for i in range(combo.count())}


def test_selector_distinguishes_automatic_from_explicit_selection(qapp: QApplication) -> None:
    selector = EngineSelectorWidget()
    try:
        replacement = _name_for_key(selector, REPLACEMENT_ENGINE_KEY)

        # Wybór z configu (automatyczny) — nie jest wyborem użytkownika, sonda może go zmienić.
        assert selector.set_engine_name(REPLACEMENT_ENGINE_KEY)
        assert not selector.user_selected()
        selector._apply_availability(_all_available_except(selector, replacement))
        assert selector.get_engine_name() != replacement

        # Wybór jawny — sonda nie podmienia go po cichu, nawet gdy silnik jest niedostępny.
        assert selector.set_engine_name(REPLACEMENT_ENGINE_KEY, explicit=True)
        assert selector.user_selected()
        selector._apply_availability(_all_available_except(selector, replacement))
        assert selector.get_engine_name() == replacement

        # Nieznana nazwa: brak zmiany wyboru, wynik False.
        assert not selector.set_engine_name(RETIRED_ENGINE_KEY, explicit=True)
        assert selector.get_engine_name() == replacement
    finally:
        selector.deleteLater()


def test_saving_replacement_default_in_settings_unblocks_with_that_engine(
    retired_window: MainWindow,
) -> None:
    selector = retired_window._engine_selector
    replacement = _name_for_key(selector, REPLACEMENT_ENGINE_KEY)
    _SettingsDialogStub.result = 1
    _SettingsDialogStub.saved_default = REPLACEMENT_ENGINE_KEY

    retired_window._open_settings()
    # Sonda przychodzi PO zapisie i zgłasza zamiennik jako niedostępny: bez cichej podmiany.
    selector._apply_availability(_all_available_except(selector, replacement))
    retired_window._on_convert()

    assert _BoxStub.shown == []
    assert len(_WorkerStub.created) == 1
    assert _WorkerStub.created[0]["engine_name"] == replacement


@pytest.mark.parametrize(
    ("result", "saved_default"),
    [(0, REPLACEMENT_ENGINE_KEY), (1, None), (1, RETIRED_ENGINE_KEY)],
    ids=["anulowanie", "zapis-innych-pol", "zapis-usunietego"],
)
def test_settings_cancel_or_unrelated_save_keeps_guard(
    retired_window: MainWindow, result: int, saved_default: str | None
) -> None:
    _SettingsDialogStub.result = result
    _SettingsDialogStub.saved_default = saved_default

    retired_window._open_settings()
    retired_window._on_convert()

    assert _WorkerStub.created == []
    assert any(RETIRED_ENGINE_NAME in shown for shown in _BoxStub.shown)
    assert not retired_window._engine_selector.user_selected()


def test_settings_dialog_keeps_retired_default_until_user_changes_it(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_file = config_dir / "config.toml"
    config_file.write_text(
        f'[conversion]\ndefault_engine = "{RETIRED_ENGINE_KEY}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(config, "_settings_cache", None)

    dialog = SettingsDialog()
    try:
        combo = dialog._default_engine
        assert RETIRED_ENGINE_NAME in combo.currentText()
        # Zapis innych pól nie podmienia po cichu domyślnego silnika.
        assert dialog._settings_from_fields().default_engine == RETIRED_ENGINE_KEY
        registered = [combo.itemData(i) for i in range(combo.count())]
        assert RETIRED_ENGINE_KEY in registered  # tylko jako pozycja-informacja
        combo.setCurrentIndex(registered.index(RETIRED_ENGINE_KEY) + 1)
        assert dialog._settings_from_fields().default_engine != RETIRED_ENGINE_KEY
    finally:
        dialog.deleteLater()
