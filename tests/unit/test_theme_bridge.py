"""Testy mostu motywu (gui/theme_bridge.SettingsMapping).

Backend bez GUI oraz jeden test `gui` z klasą ThemeManager z pakietu chodzkos_gui_kit —
w podprocesie, żeby globalny styl i paleta Qt nie przeciekały do pozostałych testów.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pdf2md.core import config
from pdf2md.gui.theme_bridge import SettingsMapping

_ENV_VARS_TO_CLEAR = ("THEME",)

# Start jak w gui/app.py; argv[1] = config.toml. Wypisuje tło okna po starcie i po apply("dark").
_QT_THEME_SCRIPT = """
import sys
from pathlib import Path

from chodzkos_gui_kit.qt.theme import ThemeManager
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QWidget

from pdf2md.core import config
from pdf2md.gui.theme_bridge import SettingsMapping

config._CONFIG_FILE = Path(sys.argv[1])
config._CONFIG_DIR = config._CONFIG_FILE.parent

app = QApplication([])
window = QWidget()


def window_bg():
    app.processEvents()
    return window.palette().color(QPalette.ColorRole.Window).name()


theme_manager = ThemeManager(app, SettingsMapping())
theme_manager.apply(theme_manager.setting)
print(window_bg())
theme_manager.apply("dark")
print(window_bg())
"""


@pytest.fixture()
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izoluje config.toml do tmp i odcina env/.env (jak w test_config, wzór D6)."""
    config_dir = tmp_path / "config"
    config_file = config_dir / "config.toml"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(config, "_settings_cache", None)
    for var in _ENV_VARS_TO_CLEAR:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return config_file


def test_default_theme_is_auto(isolated_config: Path) -> None:
    assert SettingsMapping()["theme"] == "auto"


def test_set_theme_persists_and_reloads(isolated_config: Path) -> None:
    """Zapis przez most trafia do config.toml i jest czytany po reloadzie cache."""
    mapping = SettingsMapping()
    mapping["theme"] = "dark"

    assert 'theme = "dark"' in isolated_config.read_text(encoding="utf-8")

    config._settings_cache = None  # reload z dysku
    assert SettingsMapping()["theme"] == "dark"


def test_get_with_default_for_theme(isolated_config: Path) -> None:
    """get('theme') zwraca wartość; bez configu — i tak tworzony jest domyślny 'auto'."""
    assert SettingsMapping().get("theme") == "auto"


def test_unknown_key_getitem_raises_keyerror(isolated_config: Path) -> None:
    with pytest.raises(KeyError, match="tylko klucz 'theme'"):
        _ = SettingsMapping()["nieznany"]


def test_unknown_key_setitem_raises_keyerror(isolated_config: Path) -> None:
    with pytest.raises(KeyError, match="tylko klucz 'theme'"):
        SettingsMapping()["nieznany"] = "x"


def test_get_unknown_key_returns_default(isolated_config: Path) -> None:
    """MutableMapping.get łapie KeyError → zwraca default (nie cicha utrata, ale nie wybucha)."""
    assert SettingsMapping().get("nieznany") is None
    assert SettingsMapping().get("nieznany", "fallback") == "fallback"


def test_iter_and_len_expose_only_theme(isolated_config: Path) -> None:
    mapping = SettingsMapping()
    assert list(mapping) == ["theme"]
    assert len(mapping) == 1


def test_delitem_raises(isolated_config: Path) -> None:
    with pytest.raises(KeyError):
        del SettingsMapping()["theme"]


def test_theme_assignment_with_mcp_array_does_not_raise_or_touch_file(
    isolated_config: Path,
) -> None:
    """#173: `[[mcp]]` w config.toml nie może wywrócić startu GUI ani zmienić pliku.

    ThemeManager.apply przy starcie odczytuje motyw i przypisuje go z powrotem; odmowa zapisu
    (`ValidationError` z loc=("mcp",) z `update_settings`) nie może wyjść poza most.
    """
    content = b"[[mcp]]\nmcp_timeout = 30\n"
    isolated_config.parent.mkdir(parents=True)
    isolated_config.write_bytes(content)
    mapping = SettingsMapping()

    mapping["theme"] = mapping["theme"]  # jak ThemeManager.apply przy starcie
    mapping["theme"] = "dark"

    assert isolated_config.read_bytes() == content


@pytest.mark.gui
def test_theme_manager_switches_qt_palette_with_mcp_array(isolated_config: Path) -> None:
    """#173: przy `[[mcp]]` prawdziwy ThemeManager zmienia motyw okna Qt, a plik zostaje."""
    pytest.importorskip("chodzkos_gui_kit.qt.theme")  # dodatek [gui]: kit i PySide6
    from chodzkos_gui_kit.palette import DARK, LIGHT

    content = b'[ui]\ntheme = "light"\n\n[[mcp]]\nmcp_timeout = 30\n'
    isolated_config.parent.mkdir(parents=True)
    isolated_config.write_bytes(content)

    result = subprocess.run(
        [sys.executable, "-c", _QT_THEME_SCRIPT, str(isolated_config)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [LIGHT.bg.lower(), DARK.bg.lower()]
    assert isolated_config.read_bytes() == content
