"""Testy detekcji typu PDF."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pdf2md.detection import pdf_type

Bbox = tuple[float, float, float, float]


class _FakePage:
    """Strona A4 jak w PyMuPDF: ``rect`` uwzględnia obrót, ramki obrazów — nie."""

    def __init__(self, text: str, images: tuple[Bbox, ...] = (), rotation: int = 0) -> None:
        self._text = text
        self._images = images
        width, height = (595.0, 842.0) if rotation % 180 == 0 else (842.0, 595.0)
        self.rect = SimpleNamespace(width=width, height=height)
        self.rotation = rotation

    def get_text(self, mode: str) -> list[tuple[Any, ...]]:
        assert mode == "blocks"
        # Tekst w górnej części strony (poza stopką); blok obrazu (type 1) nie jest tekstem.
        blocks: list[tuple[Any, ...]] = [(72.0, 72.0, 523.0, 200.0, self._text, 0, 0)]
        blocks += [(*bbox, "<image>", number, 1) for number, bbox in enumerate(self._images, 1)]
        return blocks if self._text else blocks[1:]

    def get_image_info(self) -> list[dict[str, Any]]:
        return [{"bbox": bbox} for bbox in self._images]


class _FakeDoc:
    def __init__(self, pages: Sequence[str | _FakePage]) -> None:
        self._pages = [_FakePage(page) if isinstance(page, str) else page for page in pages]
        self.closed = False

    def __iter__(self) -> iter:
        return iter(self._pages)

    def __len__(self) -> int:
        return len(self._pages)

    def close(self) -> None:
        self.closed = True


def _patch_pymupdf(
    monkeypatch: pytest.MonkeyPatch,
    pages: Sequence[str | _FakePage],
) -> _FakeDoc:
    doc = _FakeDoc(pages)

    class FakePymupdf:
        @staticmethod
        def open(_path: str) -> _FakeDoc:
            return doc

    monkeypatch.setattr(pdf_type.importlib, "import_module", lambda name: FakePymupdf)
    return doc


def test_detect_pdf_type_missing_file() -> None:
    result = pdf_type.detect_pdf_type("/nie/ma/takiego.pdf")

    assert result["type"] == "unknown"
    assert result["reason"] == "plik nie istnieje"


@pytest.mark.parametrize(
    ("texts", "expected_type", "text_pages", "scan_pages"),
    [
        (["strona 1", "strona 2"], "native", 2, 0),
        (["", "   "], "scanned", 0, 2),
        (["tekst", ""], "mixed", 1, 1),
        ([], "unknown", 0, 0),
    ],
)
def test_detect_pdf_type_classifies_pages(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    texts: list[str],  # same strony bez obrazów
    expected_type: str,
    text_pages: int,
    scan_pages: int,
) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    doc = _patch_pymupdf(monkeypatch, texts)

    result = pdf_type.detect_pdf_type(str(pdf))

    assert result["type"] == expected_type
    assert result["pages"] == len(texts)
    assert result["text_pages"] == text_pages
    assert result["scan_pages"] == scan_pages
    assert doc.closed is True


FULL_PAGE: Bbox = (0.0, 0.0, 595.0, 842.0)
LOGO: Bbox = (40.0, 40.0, 140.0, 90.0)
LONG_TEXT = "Pełna warstwa tekstowa strony. " * 20


@pytest.mark.parametrize(
    ("page", "expected_type"),
    [
        # Krótka stopka i obraz na całą stronę (obok małego logo).
        (_FakePage("Strona 7 z 120\nArchiwum", (LOGO, FULL_PAGE)), "scanned"),
        # Kadrowanie: obraz jest duży, ale na stronie widać mniej niż połowę jej powierzchni.
        (_FakePage("7", ((400.0, 0.0, 1400.0, 842.0),)), "native"),
        # Obrót: ramka 330 x 842 to ponad połowa nieobróconej strony; przycięta do
        # obróconego ``rect`` (842 x 595) dałaby mniej niż połowę.
        (_FakePage("7", ((0.0, 0.0, 330.0, 842.0),), rotation=90), "scanned"),
        # Pełna warstwa tekstowa na tle skanu zostaje tekstem.
        (_FakePage(LONG_TEXT, (FULL_PAGE,)), "native"),
        # Dwa pionowe pasy z luką (lewy z dwóch nakładających się obrazów): suma pól 64%
        # i obwiednia 100% strony, ale pole sumy to 47%.
        (
            _FakePage(
                "7",
                ((0.0, 0.0, 140.0, 842.0), (0.0, 0.0, 140.0, 600.0), (455.0, 0.0, 595.0, 842.0)),
            ),
            "native",
        ),
        # Nakładające się obrazy, których suma zakrywa dokładnie połowę strony (595 x 421).
        (_FakePage("7", ((0.0, 0.0, 595.0, 300.0), (0.0, 200.0, 595.0, 421.0))), "scanned"),
    ],
    ids=["stopka", "kadrowanie", "obrot", "dlugi-tekst", "pasy-z-luka", "unia-rowna-polowie"],
)
def test_detect_pdf_type_scan_with_marginal_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    page: _FakePage,
    expected_type: str,
) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    _patch_pymupdf(monkeypatch, [page])

    result = pdf_type.detect_pdf_type(str(pdf))

    assert result["reason"] == ""  # klasyfikacja, a nie błąd detekcji
    assert result["type"] == expected_type
    assert result["text_pages"] + result["scan_pages"] == result["pages"] == 1


def test_detect_pdf_type_scan_with_footer_next_to_text_page_is_mixed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    _patch_pymupdf(monkeypatch, [LONG_TEXT, _FakePage("2", (FULL_PAGE,))])

    result = pdf_type.detect_pdf_type(str(pdf))

    assert (result["type"], result["text_pages"], result["scan_pages"]) == ("mixed", 1, 1)


def test_detect_pdf_type_returns_unknown_on_parser_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(b"broken")

    class BrokenPymupdf:
        @staticmethod
        def open(_path: str) -> Any:
            raise RuntimeError("cannot parse")

    monkeypatch.setattr(pdf_type.importlib, "import_module", lambda name: BrokenPymupdf)

    result = pdf_type.detect_pdf_type(str(pdf))

    assert result["type"] == "unknown"
    assert result["reason"] == "cannot parse"
