"""Scan Pipeline z prawdziwym adapterem Marker 2.x i atrapą wnioskowania Markera (E12).

Prawdziwe: ``ScanPipelineEngine``, ``MarkerEngine`` (podział na strony, anulowanie, zapis
ilustracji), składanie, raport, eksport Markdown/EPUB i CLI ``scan``. Atrapa: API Markera
(``FakeMarker`` z ``test_marker_engine``) — bez modeli, sieci i GPU. PDF-y generowane pypdf.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest

from pdf2md.engines import marker_engine
from pdf2md.engines.base import ConversionCancelled, ConversionResult
from pdf2md.engines.marker_engine import MarkerEngine
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine
from tests.unit.test_marker_engine import FakeMarker, _blank_pdf, _settings

_REPORT_ROW_RE = re.compile(r"<tr[^>]*><td>(\d+)</td><td>(\d+)</td>")

PAGES = {
    0: "Pierwsza strona skanu.",
    1: "Druga strona: wyraźnie dłuższa niż pierwsza, z dodatkowym zdaniem.",
    2: "Trzecia, najdłuższa strona — jej tekst ma jeszcze więcej znaków niż obie poprzednie.",
}


class _EchoLLM:
    """Dostawca korekty-atrapa: zwraca tekst bez zmian i zapisuje każdy payload."""

    name = "EchoLLM"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def correct(self, text: str, *, system_prompt: str, temperature: float = 0.0) -> str:
        self.calls.append(text)
        return text


def _patch_marker(monkeypatch: pytest.MonkeyPatch, fake: FakeMarker) -> None:
    """Prawdziwy adapter Markera z atrapą API: dostępny, bez zmian środowiska procesu."""
    monkeypatch.setattr(MarkerEngine, "is_available", lambda self: True)
    monkeypatch.setattr(MarkerEngine, "_configure_torch_device", lambda self, device: None)
    monkeypatch.setattr(MarkerEngine, "_configure_worker_env", lambda self, workers: None)
    monkeypatch.setattr(MarkerEngine, "_load_marker_api", lambda self: fake.api())
    monkeypatch.setattr(marker_engine, "get_settings", lambda: _settings())


def _scan(
    pdf: Path,
    out: Path,
    *,
    llm: object = None,
    epub: bool = False,
    should_cancel: Any = None,
) -> ConversionResult:
    return ScanPipelineEngine().convert(
        str(pdf),
        output_dir=str(out),
        ocr_engine=MarkerEngine(),
        llm_provider=llm,
        should_cancel=should_cancel,
        profile={"output": {"epub": epub, "quality_report": True}},
    )


def _report_rows(out: Path) -> list[tuple[int, int]]:
    report = (out / "report.html").read_text(encoding="utf-8")
    return [(int(page), int(chars)) for page, chars in _REPORT_ROW_RE.findall(report)]


# ── 1. granice stron: raport i korekta LLM ───────────────────────────────────


def test_pipeline_sends_each_marker_page_to_llm_separately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeMarker(page_texts=PAGES)
    _patch_marker(monkeypatch, fake)
    llm = _EchoLLM()
    out = tmp_path / "out"

    result = _scan(_blank_pdf(tmp_path / "skan.pdf", 3), out, llm=llm)

    assert llm.calls == [PAGES[0], PAGES[1], PAGES[2]]  # trzy osobne payloady
    assert result.pages == 3
    rows = _report_rows(out)
    assert rows == [(1, len(PAGES[0])), (2, len(PAGES[1])), (3, len(PAGES[2]))]
    assert len({chars for _, chars in rows}) == 3  # trzy różne wyniki stron


def test_pipeline_keeps_blank_marker_page_in_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Pusta strona zachowuje pozycję w raporcie, a do LLM nie trafia."""
    texts = {0: PAGES[0], 1: "", 2: PAGES[1], 3: PAGES[2]}
    fake = FakeMarker(page_texts=texts)
    _patch_marker(monkeypatch, fake)
    llm = _EchoLLM()
    out = tmp_path / "out"

    _scan(_blank_pdf(tmp_path / "skan.pdf", 4), out, llm=llm)

    assert _report_rows(out) == [
        (1, len(PAGES[0])),
        (2, 0),
        (3, len(PAGES[1])),
        (4, len(PAGES[2])),
    ]
    assert llm.calls == [PAGES[0], PAGES[1], PAGES[2]]


@pytest.fixture()
def cli_marker_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izolowany config; w rejestrze tylko Marker i Scan Pipeline; profil z OCR Marker."""
    import pdf2md.engines  # noqa: F401 — rejestracja silników PRZED podmianą listy
    from pdf2md.core import config
    from pdf2md.core.registry import engine_registry
    from pdf2md.scan import profiles

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr(profiles, "_USER_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(engine_registry, "_engines", [MarkerEngine(), ScanPipelineEngine()])
    profile = tmp_path / "marker.yaml"
    profile.write_text(
        "name: marker-test\nocr: {engine: marker}\nllm_cleanup: {enabled: false}\n"
        "output: {markdown: true, epub: true, quality_report: true}\n",
        encoding="utf-8",
    )
    return profile


def test_cli_scan_with_marker_reports_one_row_per_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path
) -> None:
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    fake = FakeMarker(page_texts=PAGES)
    _patch_marker(monkeypatch, fake)
    pdf = _blank_pdf(tmp_path / "skan.pdf", 3)
    out = tmp_path / "skan"

    result = CliRunner().invoke(
        cli, ["scan", str(pdf), "--profile", str(cli_marker_profile), "-o", str(out), "--json"]
    )

    assert result.exit_code == 0, result.output
    entry = json.loads(result.stdout)["data"]["file"]
    assert entry["status"] == "ok"
    assert entry["pages"] == 3
    rows = _report_rows(out)
    assert rows == [(1, len(PAGES[0])), (2, len(PAGES[1])), (3, len(PAGES[2]))]
    assert fake.rendered_pages == [0, 1, 2]
    assert fake.model_dict_calls == 1


# ── 2. ilustracje: book.md i book.epub po usunięciu katalogu roboczego ───────


def _png(color: tuple[int, int, int], size: tuple[int, int]) -> Any:
    pil_image: Any = pytest.importorskip("PIL.Image")
    return pil_image.new("RGB", size, color=color)


def _decode_png(data: bytes) -> Any:
    pil_image: Any = pytest.importorskip("PIL.Image")
    image = pil_image.open(io.BytesIO(data))
    assert image.format == "PNG"
    image.load()
    return image


def test_scan_keeps_marker_illustrations_in_book_md_and_epub(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path
) -> None:
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    pytest.importorskip("ebooklib")
    out = tmp_path / "out"
    out.mkdir()
    # Istniejące pliki użytkownika w katalogu wyniku zostają nietknięte.
    (out / "notatki.txt").write_text("moje notatki", encoding="utf-8")
    (out / "images").mkdir()
    (out / "images" / "stare.png").write_bytes(b"stary obraz")
    # Cele odnośników, których pipeline NIE może skopiować ani spakować.
    (out / "poza.png").write_bytes(b"plik obok katalogu roboczego")
    absolute = tmp_path / "bezwzgledny.png"
    absolute.write_bytes(b"plik spoza wyniku")
    texts = {
        0: "# Rozdział pierwszy\n\n![](_page_0_Picture_1.jpeg)\n\nTekst pod ilustracją.",
        1: "",
        2: (
            "# Rozdział drugi\n\nDruga ilustracja:\n\n![Mapa](_page_2_Figure_3.jpeg)\n\n"
            f"![](../poza.png)\n\n![]({absolute})\n\n![](https://example.invalid/x.png)"
        ),
    }
    fake = FakeMarker(
        page_texts=texts,
        page_images={
            0: {"_page_0_Picture_1.jpeg": _png((255, 0, 0), (6, 4))},
            2: {"_page_2_Figure_3.jpeg": _png((0, 0, 255), (5, 7))},
        },
    )
    _patch_marker(monkeypatch, fake)

    pdf = _blank_pdf(tmp_path / "skan.pdf", 3)
    result = CliRunner().invoke(
        cli, ["scan", str(pdf), "--profile", str(cli_marker_profile), "-o", str(out), "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["file"]["status"] == "ok"
    assert not list(out.glob("pdf2md_scanpipe_*"))  # katalog roboczy usunięty (bez keep-work)

    # book.md: te same względne odnośniki, pliki PNG obok book.md.
    book = (out / "book.md").read_text(encoding="utf-8")
    assert "![](images/_page_0_Picture_1.png)" in book
    assert "![Mapa](images/_page_2_Figure_3.png)" in book
    links = re.findall(r"!\[[^\]]*\]\((images/[^)]+)\)", book)
    first = _decode_png((out / links[0]).read_bytes())
    assert first.size == (6, 4) and first.getpixel((0, 0)) == (255, 0, 0)
    second = _decode_png((out / links[1]).read_bytes())
    assert second.size == (5, 7) and second.getpixel((0, 0)) == (0, 0, 255)

    # Bezpieczeństwo istniejących plików i odnośników spoza katalogu roboczego.
    assert (out / "notatki.txt").read_text(encoding="utf-8") == "moje notatki"
    assert (out / "images" / "stare.png").read_bytes() == b"stary obraz"
    assert (out / "poza.png").read_bytes() == b"plik obok katalogu roboczego"
    assert sorted(p.name for p in (out / "images").iterdir()) == [
        "_page_0_Picture_1.png",
        "_page_2_Figure_3.png",
        "stare.png",
    ]

    # book.epub: PNG spakowany i wskazany w XHTML rozdziału.
    with zipfile.ZipFile(out / "book.epub") as epub:
        names = epub.namelist()
        packaged = _decode_png(epub.read("EPUB/images/_page_0_Picture_1.png"))
        assert packaged.size == (6, 4) and packaged.getpixel((0, 0)) == (255, 0, 0)
        assert _decode_png(epub.read("EPUB/images/_page_2_Figure_3.png")).size == (5, 7)
        chapters = {
            name: epub.read(name).decode("utf-8")
            for name in names
            if re.fullmatch(r"EPUB/chap_\d+\.xhtml", name)
        }
        opf = epub.read("EPUB/content.opf").decode("utf-8")
    assert [n for n in names if n.endswith(".png")] == [
        "EPUB/images/_page_0_Picture_1.png",
        "EPUB/images/_page_2_Figure_3.png",
    ]
    (first_chapter,) = [x for x in chapters.values() if "Rozdział pierwszy" in x]
    (second_chapter,) = [x for x in chapters.values() if "Rozdział drugi" in x]
    assert '<img src="images/_page_0_Picture_1.png" alt=""' in first_chapter
    assert "_page_2_Figure_3" not in first_chapter
    assert '<img src="images/_page_2_Figure_3.png" alt="Mapa"' in second_chapter
    assert second_chapter.count("<img") == 1  # obcy/zdalny/bezwzględny cel nie jest obrazem
    assert 'href="images/_page_0_Picture_1.png"' in opf
    assert 'media-type="image/png"' in opf


def test_cancelled_marker_scan_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Anulowanie po stronie 1: poprzednie book.md/EPUB nietknięte, żadnych nowych obrazów."""
    out = tmp_path / "out"
    out.mkdir()
    previous = {out / "book.md": b"# poprzednia\n", out / "book.epub": b"POPRZEDNI-EPUB"}
    for path, content in previous.items():
        path.write_bytes(content)
    fake = FakeMarker(
        page_texts={0: "![](_page_0_Picture_1.jpeg)", 1: "B", 2: "C"},
        page_images={0: {"_page_0_Picture_1.jpeg": _png((0, 255, 0), (3, 3))}},
    )
    _patch_marker(monkeypatch, fake)

    with pytest.raises(ConversionCancelled):
        _scan(
            _blank_pdf(tmp_path / "skan.pdf", 3),
            out,
            epub=True,
            should_cancel=lambda: bool(fake.rendered_pages),
        )

    assert fake.rendered_pages == [0]
    assert fake.shutdown_calls == [{"inference_manager": "atrapa"}]
    for path, content in previous.items():
        assert path.read_bytes() == content
    assert not (out / "images").exists()
    assert not (out / "report.html").exists()


def test_already_cancelled_marker_scan_loads_no_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeMarker(page_texts=PAGES)
    _patch_marker(monkeypatch, fake)

    with pytest.raises(ConversionCancelled):
        _scan(_blank_pdf(tmp_path / "skan.pdf", 3), tmp_path / "out", should_cancel=lambda: True)

    assert fake.api_loads == 0
    assert fake.model_dict_calls == 0
