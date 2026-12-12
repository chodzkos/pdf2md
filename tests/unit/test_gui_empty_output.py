"""GUI (E02): pusty wynik silnika to błąd `empty_output` z komunikatem, bez zapisu pliku."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtWidgets import QApplication

from pdf2md.core import history
from pdf2md.core.converter import Converter
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.gui import main_window as mw
from pdf2md.gui.main_window import MainWindow
from pdf2md.gui.workers import ConversionWorker

pytestmark = pytest.mark.gui

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class _SignalStub:
    def connect(self, _callback: Callable[[object], None]) -> None:
        return None


class _ThemeManagerStub:
    setting = "auto"
    theme_changed = _SignalStub()

    def attach_titlebar(self, _window: object) -> None:
        return None


class _Engine(ConversionEngine):
    """Atrapa silnika bez OCR: pusty Markdown dla plików `skan*`, tekst dla pozostałych."""

    name = "TextLayer"
    description = "atrapa bez OCR"
    supports_ocr = False
    supports_llm = False

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        markdown = " \n" if Path(pdf_path).name.startswith("skan") else "# tekst\n"
        return ConversionResult(markdown=markdown, engine_used=self.name, pages=1)


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover - środowisko bez Qt
        pytest.skip(f"Qt niedostępne: {exc}")


def _copy(name: str, dst: Path) -> Path:
    dst.write_bytes((FIXTURES / name).read_bytes())
    return dst


def test_worker_reports_empty_output_as_file_error(qapp: QApplication, tmp_path: Path) -> None:
    scan = _copy("test_scan.pdf", tmp_path / "skan.pdf")
    text = _copy("test_text_1page.pdf", tmp_path / "tekst.pdf")
    out_dir = tmp_path / "out"
    worker = ConversionWorker(
        files=[str(scan), str(text)], engine_name="TextLayer", output_dir=str(out_dir)
    )
    errors: list[tuple[str, str]] = []
    done_files: list[tuple[str, str, float]] = []
    done: list[tuple[int, int, float]] = []
    worker.file_error.connect(lambda path, message: errors.append((path, message)))
    worker.file_done.connect(lambda src, dst, t: done_files.append((src, dst, t)))
    worker.all_done.connect(lambda s, e, t: done.append((s, e, t)))

    worker._convert_all(Converter(), _Engine(), None)

    assert [path for path, _ in errors] == [str(scan)]
    assert "empty_output" in errors[0][1]
    assert "Pusty wynik" in errors[0][1]
    assert [src for src, _, _ in done_files] == [str(text)]
    assert done[0][:2] == (1, 1)  # 1 sukces, 1 błąd — batch leci dalej
    assert sorted(path.name for path in out_dir.iterdir()) == ["tekst.md"]  # pusty niezapisany
    entries = {Path(entry.input_path).name: entry for entry in history.list_recent()}
    assert entries["skan.pdf"].status == "error"
    assert "empty_output" in entries["skan.pdf"].error_msg
    assert entries["tekst.pdf"].status == "ok"


def test_worker_empty_output_with_fake_converter_still_errors(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Worker sam sprawdza pusty wynik — nie polega wyłącznie na ostrzeżeniu Convertera."""

    class _EmptyConverter:
        def convert(self, *args: object, **kwargs: object) -> ConversionResult:
            return ConversionResult(markdown="", engine_used="X", pages=1)

    pdf = _copy("test_scan.pdf", tmp_path / "skan.pdf")
    worker = ConversionWorker(files=[str(pdf)], engine_name="X", output_dir=str(tmp_path / "out"))
    errors: list[tuple[str, str]] = []
    done_files: list[str] = []
    worker.file_error.connect(lambda path, message: errors.append((path, message)))
    worker.file_done.connect(lambda src, dst, t: done_files.append(src))

    worker._convert_all(_EmptyConverter(), SimpleNamespace(name="X", supports_ocr=False), None)

    assert len(errors) == 1
    assert "empty_output" in errors[0][1]
    assert done_files == []


def test_window_shows_empty_output_message(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.core.converter import empty_output_message

    monkeypatch.setattr(
        mw,
        "get_settings",
        lambda: SimpleNamespace(
            default_engine="pymupdf4llm", default_output_dir="", default_language="pol+eng"
        ),
    )
    window = MainWindow(_ThemeManagerStub())
    try:
        window._on_file_error("/tmp/skan.pdf", empty_output_message("TextLayer"))

        text = window._log_panel.toPlainText()
        assert "skan.pdf" in text
        assert "Pusty wynik" in text
        assert "empty_output" in text
        assert "OCR" in text  # podpowiedź, co zrobić
    finally:
        window.deleteLater()
