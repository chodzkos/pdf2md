"""Testy generatora korpusu `scripts/przygotuj_bench.py` (E04).

Generator renderuje strony PDF na CPU (pymupdf z dodatku `images`/`pymupdf`) — bez modeli
i bez sieci. Bez pymupdf testy są pomijane; w CI uruchamia je zadanie „bench”.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from types import ModuleType

import pytest

pymupdf = pytest.importorskip("pymupdf")
from PIL import Image

from pdf2md.core.quality import normalize_text

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"
SOURCE = FIXTURES / "test_text_1page.pdf"
CORPUS = FIXTURES / "bench"
SCRIPT = ROOT / "scripts" / "przygotuj_bench.py"

EXPECTED_NAMES = sorted(
    f"test_text_1page-s001-{variant}"
    for variant in (
        "tekst.pdf",
        "tekst.txt",
        "czysta.png",
        "czysta.txt",
        "zepsuta.jpg",
        "zepsuta.txt",
    )
)


def _load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("przygotuj_bench", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("przygotuj_bench", module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    return _load_generator()


def _text_layer(pdf: Path, page: int = 0) -> str:
    doc = pymupdf.open(str(pdf))
    try:
        return str(doc[page].get_text())
    finally:
        doc.close()


def _names(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def test_prepare_writes_document_and_reference_pairs(generator: ModuleType, tmp_path: Path) -> None:
    written = generator.prepare(SOURCE, tmp_path)

    assert sorted(path.name for path in written) == EXPECTED_NAMES
    assert _names(tmp_path) == EXPECTED_NAMES
    source_text = normalize_text(_text_layer(SOURCE))
    assert "Zawsze tylko tyle sobie przypominam" in source_text
    for reference in tmp_path.glob("*.txt"):
        content = reference.read_text(encoding="utf-8")
        assert normalize_text(content) == source_text  # wzorzec = warstwa tekstu strony
        assert all(line == line.rstrip() for line in content.splitlines())
        assert content.endswith("\n")


def test_page_pdf_keeps_text_layer(generator: ModuleType, tmp_path: Path) -> None:
    generator.prepare(SOURCE, tmp_path)

    page_pdf = tmp_path / "test_text_1page-s001-tekst.pdf"
    assert normalize_text(_text_layer(page_pdf)) == normalize_text(_text_layer(SOURCE))


def test_clean_and_broken_images(generator: ModuleType, tmp_path: Path) -> None:
    generator.prepare(SOURCE, tmp_path, dpi=150, broken_dpi=110)

    with Image.open(tmp_path / "test_text_1page-s001-czysta.png") as clean:
        # A4 (595,32 x 841,92 pt) w 150 DPI; pymupdf zaokrągla obszar pikseli w górę.
        assert clean.size == (math.ceil(595.32 * 150 / 72), math.ceil(841.92 * 150 / 72))
        assert clean.mode == "L"
    with Image.open(tmp_path / "test_text_1page-s001-zepsuta.jpg") as broken:
        assert broken.format == "JPEG"
        assert broken.size == (math.ceil(595.32 * 110 / 72), math.ceil(841.92 * 110 / 72))


def test_prepare_is_deterministic(generator: ModuleType, tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"

    generator.prepare(SOURCE, first)
    generator.prepare(SOURCE, second)

    for name in EXPECTED_NAMES:
        assert (first / name).read_bytes() == (second / name).read_bytes(), name


def test_seed_changes_only_broken_variant(generator: ModuleType, tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"

    generator.prepare(SOURCE, first, seed=1)
    generator.prepare(SOURCE, second, seed=2)

    broken = "test_text_1page-s001-zepsuta.jpg"
    clean = "test_text_1page-s001-czysta.png"
    assert (first / broken).read_bytes() != (second / broken).read_bytes()
    assert (first / clean).read_bytes() == (second / clean).read_bytes()


def test_page_without_text_layer_is_rejected(generator: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(generator.GeneratorError, match="warstwy tekstu"):
        generator.prepare(FIXTURES / "test_scan.pdf", tmp_path, pages=[1])
    assert list(tmp_path.iterdir()) == []


def test_page_out_of_range_is_rejected(generator: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(generator.GeneratorError, match="poza zakresem"):
        generator.prepare(SOURCE, tmp_path, pages=[2])


def test_main_reports_errors_with_exit_code_2(
    generator: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = generator.main([str(SOURCE), str(tmp_path), "--pages", "5"])

    assert code == 2
    assert "poza zakresem" in capsys.readouterr().err


def test_main_selects_pages(generator: ModuleType, tmp_path: Path) -> None:
    code = generator.main([str(FIXTURES / "test_text_3pages.pdf"), str(tmp_path), "--pages", "2"])

    assert code == 0
    assert {path.name.split("-")[1] for path in tmp_path.iterdir()} == {"s002"}


def test_committed_corpus_is_generator_output(generator: ModuleType, tmp_path: Path) -> None:
    """`tests/fixtures/bench/` powstał z generatora, wyłącznie z istniejącego fixture'u."""
    generator.prepare(SOURCE, tmp_path)

    assert _names(CORPUS) == EXPECTED_NAMES
    for name in EXPECTED_NAMES:
        if name.endswith(".txt"):
            assert (CORPUS / name).read_text(encoding="utf-8") == (tmp_path / name).read_text(
                encoding="utf-8"
            )
    for name in ("test_text_1page-s001-czysta.png", "test_text_1page-s001-zepsuta.jpg"):
        with Image.open(CORPUS / name) as committed, Image.open(tmp_path / name) as fresh:
            assert committed.size == fresh.size
            assert committed.mode == fresh.mode
    assert normalize_text(_text_layer(CORPUS / "test_text_1page-s001-tekst.pdf")) == (
        normalize_text(_text_layer(SOURCE))
    )
