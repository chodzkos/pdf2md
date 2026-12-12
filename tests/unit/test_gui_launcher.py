"""E01: ``pdf2md-gui`` bez dodatku ``gui`` kończy się czytelnym komunikatem.

Launcher (``pdf2md.gui.launcher``) jest Qt-free, więc te testy działają także w
środowisku headless (bez PySide6). Brak dodatku symulujemy wpisem ``None`` w
``sys.modules`` — wtedy ``importlib.util.find_spec`` zwraca ``None``, jak dla
niezainstalowanego pakietu.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from pdf2md.gui import launcher

_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _no_native_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    # Testy na runnerach Windows nie mogą czekać na kliknięcie modalnego okna.
    monkeypatch.setattr(launcher, "_windows_message_box", lambda _text: None)


def _hide(monkeypatch: pytest.MonkeyPatch, *modules: str) -> None:
    for name in modules:
        monkeypatch.setitem(sys.modules, name, None)


@pytest.mark.parametrize("missing", ["PySide6", "chodzkos_gui_kit"])
def test_missing_gui_extra_exits_with_install_hint(
    missing: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Brak PySide6 albo gui-kit → SystemExit(1) i komunikat z poleceniem instalacji."""
    _hide(monkeypatch, missing)
    # Gdyby launcher mimo braku sięgnął po aplikację Qt, test ma to wykazać.
    _hide(monkeypatch, "pdf2md.gui.app")

    with pytest.raises(SystemExit) as exc_info:
        launcher.main()

    assert exc_info.value.code == 1
    err = capsys.readouterr().err
    assert "dodatku „gui”" in err
    assert missing in err
    assert "uv sync --extra gui" in err
    assert "pdf2md[gui]" in err
    assert "Traceback" not in err


def test_missing_gui_extra_without_stderr_still_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gui-script na Windows nie ma konsoli (``sys.stderr is None``) — wyjście bez wyjątku."""
    _hide(monkeypatch, "PySide6", "pdf2md.gui.app")
    monkeypatch.setattr(sys, "stderr", None)

    with pytest.raises(SystemExit) as exc_info:
        launcher.main()

    assert exc_info.value.code == 1


def test_missing_gui_extra_on_windows_shows_message_box(monkeypatch: pytest.MonkeyPatch) -> None:
    """Na Windows (gui-script bez konsoli) komunikat trafia też do natywnego okna."""
    shown: list[str] = []
    _hide(monkeypatch, "PySide6", "pdf2md.gui.app")
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(launcher, "_is_windows_platform", lambda: True)
    monkeypatch.setattr(launcher, "_windows_message_box", shown.append)

    with pytest.raises(SystemExit):
        launcher.main()

    assert len(shown) == 1
    assert "uv sync --extra gui" in shown[0]


def test_unrelated_import_error_is_not_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dodatek jest, ale aplikacja nie daje się zaimportować z innego powodu → błąd przechodzi."""
    monkeypatch.setattr(launcher, "missing_gui_modules", lambda: [])
    _hide(monkeypatch, "pdf2md.gui.app")

    with pytest.raises(ImportError) as exc_info:
        launcher.main()

    assert not isinstance(exc_info.value, SystemExit)
    assert "pdf2md.gui.app" in str(exc_info.value)


def test_gui_present_delegates_to_app_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """Z dodatkiem launcher przekazuje sterowanie do ``pdf2md.gui.app.main``."""
    calls: list[str] = []

    class _FakeApp:
        @staticmethod
        def main() -> None:
            calls.append("app.main")

    monkeypatch.setattr(launcher, "missing_gui_modules", lambda: [])
    monkeypatch.setitem(sys.modules, "pdf2md.gui.app", _FakeApp)

    launcher.main()

    assert calls == ["app.main"]


def test_launcher_module_is_qt_free() -> None:
    """Import launchera w świeżym interpreterze nie wczytuje Qt ani gui-kit."""
    code = (
        "import sys\n"
        "import pdf2md.gui.launcher\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in "
        "('PySide6', 'shiboken6', 'chodzkos_gui_kit')]\n"
        "print(bad)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def _skip_without_working_gui() -> None:
    """Pomija test tylko tam, gdzie GUI nie da się uruchomić (headless / Linux bez bibliotek Qt)."""
    missing = launcher.missing_gui_modules()
    if missing:
        pytest.skip(f"brak dodatku gui: {', '.join(missing)}")
    if sys.platform.startswith("linux"):
        probe = subprocess.run(
            [sys.executable, "-c", "import PySide6.QtWidgets"], capture_output=True, text=True
        )
        if probe.returncode != 0 and "ImportError" in probe.stderr:
            pytest.skip(f"Qt nie ładuje się (brak bibliotek systemowych): {probe.stderr[-200:]}")


@pytest.mark.parametrize(
    ("io_encoding", "expected_lines"),
    [
        # Konsola Windows z CP1252: „ó” się koduje, „ą” nie — pomoc ma wyjść w całości i po polsku.
        (
            "cp1252:strict",
            [
                "Usage: pdf2md-gui [PDF/obraz ...]",
                "Uruchamia graficzny konwerter PDF/obrazów do Markdown.",
                "Podane pliki PDF/JPG/PNG/TIFF zostana dodane do listy konwersji.",
            ],
        ),
        # Strumień bez polskich znaków: zapis zastępczy bez znaków diakrytycznych, nie traceback.
        (
            "ascii:strict",
            [
                "Usage: pdf2md-gui [PDF/obraz ...]",
                "Uruchamia graficzny konwerter PDF/obrazow do Markdown.",
                "Podane pliki PDF/JPG/PNG/TIFF zostana dodane do listy konwersji.",
            ],
        ),
    ],
)
def test_gui_help_survives_narrow_stdout_encoding(
    io_encoding: str, expected_lines: list[str]
) -> None:
    """``pdf2md-gui --help`` przez realny launcher: kod 0 i pełna pomoc mimo wąskiego stdout.

    Regresja: pomoc zawierała „ą”, którego nie ma w CP1252 — ``print`` na konsoli Windows
    kończył się ``UnicodeEncodeError``.
    """
    _skip_without_working_gui()
    code = (
        "import sys\n"
        "sys.argv = ['pdf2md-gui', '--help']\n"
        "from pdf2md.gui.launcher import main\n"
        "main()\n"
    )
    env = {**os.environ, "PYTHONIOENCODING": io_encoding, "QT_QPA_PLATFORM": "offscreen"}
    env.pop("PYTHONUTF8", None)

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env)

    encoding = io_encoding.split(":")[0]
    stdout = result.stdout.decode(encoding)
    stderr = result.stderr.decode(encoding, errors="replace")
    assert result.returncode == 0, stderr
    assert "Traceback" not in stderr
    assert "UnicodeEncodeError" not in stderr
    assert [line for line in stdout.splitlines() if line] == expected_lines


def test_gui_script_points_to_launcher_and_qt_is_in_gui_extra() -> None:
    """``pdf2md-gui`` startuje przez launcher; Qt i gui-kit tylko w dodatku ``gui``."""
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert project["gui-scripts"]["pdf2md-gui"] == "pdf2md.gui.launcher:main"

    def _names(deps: list[str]) -> set[str]:
        return {
            dep.split("[")[0].split(">")[0].split("=")[0].split("<")[0].strip().lower()
            for dep in deps
        }

    main_deps = _names(project["dependencies"])
    assert "pyside6" not in main_deps
    assert "chodzkos-gui-kit" not in main_deps
    # CLI i sondy zostają przy chodzkos-detection.
    assert "chodzkos-detection" in main_deps

    gui_extra = project["optional-dependencies"]["gui"]
    assert _names(gui_extra) >= {"pyside6", "chodzkos-gui-kit"}
    assert any(dep.startswith("chodzkos-gui-kit[qt]") for dep in gui_extra)
