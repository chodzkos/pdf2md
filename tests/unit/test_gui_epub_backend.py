"""Testy wyboru backendu EPUB w GUI i fallbacku eksportu."""

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtWidgets import QApplication, QMessageBox

import pdf2md.exporters as exporters
from pdf2md.gui import main_window as mw
from pdf2md.gui.widgets import profile_selector as ps
from pdf2md.gui.widgets.profile_selector import ProfileEditDialog
from pdf2md.scan import profiles
from pdf2md.scan.profiles import load_profile

pytestmark = pytest.mark.gui


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover - środowisko bez Qt
        pytest.skip(f"Qt niedostępne: {exc}")


class _MessageBoxStub:
    def exec(self) -> None:
        return None


def _set_backends(
    monkeypatch: pytest.MonkeyPatch, *, pandoc: bool, native: bool, calibre: bool
) -> None:
    """Ustawia sondy we wspólnym źródle dostępności (``pdf2md.exporters``)."""
    monkeypatch.setattr(exporters, "check_pandoc", lambda: pandoc)
    monkeypatch.setattr(exporters, "native_epub_available", lambda: native)
    monkeypatch.setattr(exporters, "check_calibre", lambda: calibre)


def _combo_backends(dialog: ProfileEditDialog) -> list[object]:
    combo = dialog._epub_backend
    return [combo.itemData(index) for index in range(combo.count())]


def test_profile_editor_shows_only_available_epub_backends(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Combo backendu pokazuje tylko wykryte backendy i blokuje pojedynczy wybór."""
    _set_backends(monkeypatch, pandoc=True, native=True, calibre=False)

    dialog = ProfileEditDialog("balanced")
    try:
        assert _combo_backends(dialog) == ["pandoc", "native"]
        assert dialog._epub_backend.isEnabled() is True
    finally:
        dialog.deleteLater()


def test_profile_editor_saves_epub_backend_choice(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wybór Calibre w edytorze profilu jest zapisywany w profilu użytkownika."""
    monkeypatch.setattr(profiles, "_USER_PROFILES_DIR", tmp_path / "profiles")
    _set_backends(monkeypatch, pandoc=True, native=True, calibre=True)
    monkeypatch.setattr(ps, "themed_message_box", lambda *args, **kwargs: _MessageBoxStub())

    dialog = ProfileEditDialog("balanced")
    try:
        calibre_idx = dialog._epub_backend.findData("calibre")
        assert calibre_idx >= 0
        dialog._epub_backend.setCurrentIndex(calibre_idx)
        dialog._name.setText("balanced-calibre")

        dialog._on_save()
    finally:
        dialog.deleteLater()

    assert load_profile("balanced-calibre").output.epub_backend == "calibre"


def test_epub_backend_falls_back_from_missing_pandoc_to_calibre(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regresja #115: bez Pandoca i bez ebooklib jedynym backendem jest Calibre.

    Dawniej ``native`` był oferowany bezwarunkowo, więc wygrywał z Calibre mimo braku ebooklib.
    """
    _set_backends(monkeypatch, pandoc=False, native=False, calibre=True)

    backend, warning = mw._resolve_epub_backend("pandoc")

    assert backend == "calibre"
    assert warning is not None
    assert "Pandoc" in warning
    assert "Calibre" in warning


def test_epub_backend_missing_native_falls_back_to_calibre(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Profil z ``native`` bez ebooklib nie dostaje niedziałającego backendu."""
    _set_backends(monkeypatch, pandoc=False, native=False, calibre=True)

    backend, warning = mw._resolve_epub_backend("native")

    assert backend == "calibre"
    assert warning is not None
    assert "Native" in warning
    assert "Calibre" in warning


def test_epub_backend_prefers_native_over_calibre_when_pandoc_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kolejność zastępstwa to Pandoc, Native, Calibre — z działającym ebooklib wygrywa Native."""
    _set_backends(monkeypatch, pandoc=False, native=True, calibre=True)

    backend, warning = mw._resolve_epub_backend("pandoc")

    assert backend == "native"
    assert warning is not None
    assert "Pandoc" in warning
    assert "Native" in warning


@pytest.mark.parametrize("preferred", ["calibre", "native"])
def test_epub_backend_preferred_available_wins(
    monkeypatch: pytest.MonkeyPatch, preferred: str
) -> None:
    """Dostępny backend z profilu wygrywa z kolejnością zastępstwa — bez ostrzeżenia."""
    _set_backends(monkeypatch, pandoc=False, native=True, calibre=True)

    assert mw._resolve_epub_backend(preferred) == (preferred, None)


def test_epub_backend_falls_back_from_missing_calibre_to_pandoc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preferowane Calibre przełącza się na Pandoc, gdy tylko Pandoc jest dostępny."""
    _set_backends(monkeypatch, pandoc=True, native=False, calibre=False)

    backend, warning = mw._resolve_epub_backend("calibre")

    assert backend == "pandoc"
    assert warning is not None
    assert "Calibre" in warning
    assert "Pandoc" in warning


def test_epub_backend_none_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bez żadnego backendu eksport jest odmawiany z komunikatem, a nie kierowany do Native."""
    _set_backends(monkeypatch, pandoc=False, native=False, calibre=False)

    backend, warning = mw._resolve_epub_backend("native")

    assert backend is None
    assert warning is not None
    assert "Nie można wyeksportować EPUB" in warning


@pytest.mark.parametrize(
    ("pandoc", "native", "calibre"),
    [
        (False, False, True),
        (False, True, True),
        (True, True, True),
        (True, False, False),
        (False, False, False),
    ],
)
def test_profile_editor_combo_matches_usable_backends(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    pandoc: bool,
    native: bool,
    calibre: bool,
) -> None:
    """Prawdziwe combo ``ProfileEditDialog`` zawiera dokładnie backendy używane przy eksporcie."""
    _set_backends(monkeypatch, pandoc=pandoc, native=native, calibre=calibre)
    usable = list(exporters.available_epub_backends())
    assert usable == [
        name
        for name, present in (("pandoc", pandoc), ("native", native), ("calibre", calibre))
        if present
    ]

    dialog = ProfileEditDialog("balanced")
    try:
        offered = _combo_backends(dialog)
        if usable:
            assert offered == usable
            # Każda pozycja combo jest przyjmowana przez eksport bez zastępstwa.
            for backend in offered:
                assert mw._resolve_epub_backend(str(backend)) == (backend, None)
        else:
            assert offered == [None]
            assert dialog._epub_backend.isEnabled() is False
    finally:
        dialog.deleteLater()


def test_native_probe_fails_without_ebooklib(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sonda ``native`` wykonuje prawdziwe importy buildera — brak ebooklib ją wyłącza."""
    for name in [m for m in sys.modules if m == "ebooklib" or m.startswith("ebooklib.")]:
        monkeypatch.delitem(sys.modules, name)
    for name in (
        "pdf2md.exporters.native_epub_exporter",
        "pdf2md.exporters.epub",
        "pdf2md.exporters.epub.builder",
    ):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setitem(sys.modules, "ebooklib", None)  # import ebooklib → ImportError
    monkeypatch.setattr(exporters, "check_pandoc", lambda: False)
    monkeypatch.setattr(exporters, "check_calibre", lambda: True)

    assert exporters.native_epub_available() is False
    assert exporters.available_epub_backends() == ("calibre",)
    assert mw._resolve_epub_backend("native")[0] == "calibre"


def test_gui_export_writes_native_epub_with_chapter_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Przy wykrytym Calibre i braku Pandoca GUI wybiera Native i zapisuje nim EPUB."""
    pytest.importorskip("ebooklib")
    pytest.importorskip("markdown_it")
    monkeypatch.setattr(exporters, "check_pandoc", lambda: False)
    monkeypatch.setattr(exporters, "check_calibre", lambda: True)
    assert exporters.available_epub_backends() == ("native", "calibre")

    shown: list[tuple[QMessageBox.Icon, str]] = []

    def record_box(_parent: object, icon: QMessageBox.Icon, _title: str, text: str) -> object:
        shown.append((icon, text))
        return _MessageBoxStub()

    monkeypatch.setattr(mw, "themed_message_box", record_box)

    sample = "Zażółć gęślą jaźń w rozdziale próbnym."
    markdown_path = tmp_path / "ksiazka.md"
    markdown_path.write_text(f"# Rozdział pierwszy\n\n{sample}\n", encoding="utf-8")
    window = SimpleNamespace(
        _selected_profile_epub_backend=lambda: "pandoc",  # profil woli niedostępnego Pandoca
        _last_markdown_outputs=[markdown_path],
    )

    mw.MainWindow._export_last_outputs_to_epub(window)  # type: ignore[arg-type]

    assert [icon for icon, _ in shown] == [QMessageBox.Icon.Warning, QMessageBox.Icon.Information]
    assert "Native" in shown[0][1]
    assert "Wyeksportowano 1" in shown[1][1]

    epub_path = tmp_path / "ksiazka.epub"
    assert epub_path.is_file()
    with zipfile.ZipFile(epub_path) as archive:
        assert archive.testzip() is None
        assert archive.read("mimetype") == b"application/epub+zip"
        chapters = [
            archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if name.endswith((".xhtml", ".html"))
        ]
    assert any(sample in chapter for chapter in chapters)
    assert any("Rozdział pierwszy" in chapter for chapter in chapters)
