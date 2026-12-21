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
    keep_work: bool = False,
) -> ConversionResult:
    return ScanPipelineEngine().convert(
        str(pdf),
        output_dir=str(out),
        ocr_engine=MarkerEngine(),
        llm_provider=llm,
        should_cancel=should_cancel,
        keep_work=keep_work,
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


@pytest.mark.parametrize("keep_work", [False, True])
def test_cancelled_marker_scan_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keep_work: bool
) -> None:
    """Anulowanie po stronie 1: poprzednie book.md/EPUB nietknięte, żadnych nowych obrazów.

    Katalog roboczy znika, chyba że ``keep_work`` — wtedy zostaje z pracą 1. strony.
    """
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
            keep_work=keep_work,
        )

    assert fake.rendered_pages == [0]
    assert fake.shutdown_calls == [{"inference_manager": "atrapa"}]
    for path, content in previous.items():
        assert path.read_bytes() == content
    assert not (out / "images").exists()
    assert not (out / "report.html").exists()
    work_dirs = list(out.glob("pdf2md_scanpipe_*"))
    # Poza katalogiem roboczym w wyniku nie przybył ani nie zmienił się żaden plik.
    assert sorted(p.name for p in out.iterdir() if p not in work_dirs) == ["book.epub", "book.md"]
    if keep_work:
        (work,) = work_dirs
        assert (work / "images" / "_page_0_Picture_1.png").is_file()  # praca 1. strony
    else:
        assert work_dirs == []


def test_already_cancelled_marker_scan_loads_no_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeMarker(page_texts=PAGES)
    _patch_marker(monkeypatch, fake)

    with pytest.raises(ConversionCancelled):
        _scan(_blank_pdf(tmp_path / "skan.pdf", 3), tmp_path / "out", should_cancel=lambda: True)

    assert fake.api_loads == 0
    assert fake.model_dict_calls == 0


# ── 3. `convert -e scan-pipeline` z osobnego CWD i `-o` w innym katalogu ─────

FIXTURE_PDF = Path(__file__).resolve().parents[1] / "fixtures" / "marker_bars.pdf"
FIGURE_REF = "images/_page_0_Figure_2.png"


def _tree(root: Path) -> dict[str, bytes | None]:
    """Migawka katalogu: ścieżka względna → bajty pliku (``None`` dla katalogu)."""
    return {
        path.relative_to(root).as_posix(): (None if path.is_dir() else path.read_bytes())
        for path in sorted(root.rglob("*"))
    }


def _bars_marker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[FakeMarker, Path]:
    """Publiczny ``marker_bars.pdf`` z atrapą wnioskowania: strona 1 ma wykres (PNG)."""
    from pypdf import PdfReader

    pdf = tmp_path / "zrodlo" / "marker_bars.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(FIXTURE_PDF.read_bytes())
    total = len(PdfReader(str(pdf)).pages)
    texts = {page: f"Strona {page + 1}: tekst pod wykresem." for page in range(total)}
    texts[0] = "# Słupki\n\n![](_page_0_Figure_2.jpeg)\n\nWykres słupkowy z pliku testowego."
    fake = FakeMarker(
        page_texts=texts,
        page_images={0: {"_page_0_Figure_2.jpeg": _png((10, 200, 30), (8, 5))}},
    )
    _patch_marker(monkeypatch, fake)
    return fake, pdf


def _xhtml_images(epub_path: Path) -> list[tuple[str, bytes]]:
    """(cel ``<img src>``, bajty spakowanego pliku) dla każdego obrazu w XHTML rozdziałów."""
    import posixpath

    found: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(epub_path) as epub:
        names = set(epub.namelist())
        for name in sorted(names):
            if not re.fullmatch(r"EPUB/chap_\d+\.xhtml", name):
                continue
            for src in re.findall(r'<img[^>]*\ssrc="([^"]+)"', epub.read(name).decode("utf-8")):
                packaged = posixpath.normpath(posixpath.join(posixpath.dirname(name), src))
                assert packaged in names, f"{src} z {name} nie jest spakowany"
                found.append((src, epub.read(packaged)))
    return found


@pytest.mark.parametrize("suffix", [".md", ".epub"])
def test_cli_convert_scan_pipeline_publishes_figure_next_to_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path, suffix: str
) -> None:
    """CWD ≠ katalog `-o`: ilustracja obok wyniku, w CWD nic; natywny EPUB z tym samym PNG."""
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    if suffix == ".epub":
        pytest.importorskip("ebooklib")
    fake, pdf = _bars_marker(monkeypatch, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "book.md").write_text("cudzy book.md w CWD", encoding="utf-8")
    (cwd / "images").mkdir()
    (cwd / "images" / "_page_0_Figure_2.png").write_bytes(b"cudzy obraz w CWD")
    cwd_before = _tree(cwd)
    monkeypatch.chdir(cwd)
    dest = tmp_path / "dest"
    output = dest / f"wynik{suffix}"

    result = CliRunner().invoke(
        cli,
        [
            "convert",
            str(pdf),
            "--engine",
            "scan-pipeline",
            "-o",
            str(output),
            "--epub-backend",
            "native",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    entry = json.loads(result.stdout)["data"]["files"][0]
    assert entry["status"] == "ok", entry
    assert Path(entry["output"]) == output
    assert fake.rendered_pages[0] == 0
    # CWD bez zmian: ani book.md/EPUB/raportu, ani obrazów, ani katalogu roboczego.
    assert _tree(cwd) == cwd_before
    # Katalog wyniku: tylko dokument i jego ilustracja w `<nazwa>_images/` pod nazwą
    # z treści — bez book.*, raportu i śmieci.
    tree = _tree(dest)
    assert tree["wynik_images"] is None
    (figure_ref,) = [name for name in tree if name.startswith("wynik_images/")]
    assert re.fullmatch(r"wynik_images/[0-9a-f]{32}\.png", figure_ref)
    assert sorted(tree) == sorted(["wynik_images", figure_ref, output.name])
    figure = (dest / figure_ref).read_bytes()
    published = _decode_png(figure)
    assert published.size == (8, 5) and published.getpixel((0, 0)) == (10, 200, 30)
    if suffix == ".md":
        assert f"![](<{figure_ref}>)" in output.read_text(encoding="utf-8")
    else:
        ((src, packaged),) = _xhtml_images(output)
        assert re.fullmatch(r"images/[0-9a-f]{32}\.png", src) and packaged == figure


def _convert_cli(pdf: Path, output: Path) -> Any:
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    return CliRunner().invoke(
        cli,
        [
            "convert",
            str(pdf),
            "-e",
            "scan-pipeline",
            "-o",
            str(output),
            "--epub-backend",
            "native",
            "--json",
        ],
    )


def test_cli_convert_scan_pipeline_documents_in_one_dir_keep_own_figures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path
) -> None:
    """Dwa dokumenty (ze spacją w nazwie) i MD+EPUB o tym samym stemie: każdy widzi swój obraz."""
    pytest.importorskip("ebooklib")
    pdf = _blank_pdf(tmp_path / "skan.pdf", 1)
    dest = tmp_path / "dest"
    colors = {
        "moja książka.md": (200, 0, 0),
        "moja książka.epub": (0, 200, 0),
        "inna.md": (0, 0, 200),
    }
    for name, color in colors.items():
        fake = FakeMarker(
            page_texts={0: "# Rozdział\n\n![Ryc. 1](_page_0_Figure_2.jpeg)\n\nTekst."},
            page_images={0: {"_page_0_Figure_2.jpeg": _png(color, (3, 3))}},
        )
        _patch_marker(monkeypatch, fake)
        result = _convert_cli(pdf, dest / name)
        assert result.exit_code == 0, result.output

    for name in ("moja książka.md", "inna.md"):
        text = (dest / name).read_text(encoding="utf-8")
        (ref,) = re.findall(r"!\[Ryc\. 1\]\(<([^>]+)>\)", text)
        assert ref.startswith(f"{Path(name).stem}_images/")
        assert _decode_png((dest / ref).read_bytes()).getpixel((0, 0)) == colors[name]
    ((_, packaged),) = _xhtml_images(dest / "moja książka.epub")
    assert _decode_png(packaged).getpixel((0, 0)) == colors["moja książka.epub"]
    assert len(list((dest / "moja książka_images").iterdir())) == 2  # MD i EPUB obok siebie


def _linked_figure(document: Path) -> Path:
    """Plik wskazany jedynym odnośnikiem ``![](<url>)`` dokumentu — URL dekodowany raz."""
    from urllib.parse import unquote

    (url,) = re.findall(r"!\[[^\]]*\]\(<([^>]+)>\)", document.read_text(encoding="utf-8"))
    return document.parent / unquote(url)


def test_public_converter_scan_pipeline_writes_only_output_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``Converter().convert(pdf, ScanPipelineEngine(), output_path=…)`` z innego CWD.

    Jedynym dokumentem jest ``output_path`` (zapisany raz, przez Converter), ilustracja
    w ``<nazwa>_images/`` obok niego, a w CWD nic — ani book.md/raportu, ani katalogu roboczego.
    """
    from pdf2md.core.converter import Converter

    fake, pdf = _bars_marker(monkeypatch, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    output = tmp_path / "dest" / "wynik.md"

    result = Converter().convert(str(pdf), ScanPipelineEngine(), output_path=str(output))

    assert fake.rendered_pages[0] == 0
    assert _tree(cwd) == {}
    assert result.staged_output is None
    assert result.metadata["book_md_path"] == ""  # silnik nie pisał własnego dokumentu
    assert output.read_text(encoding="utf-8") == result.markdown
    figure = _linked_figure(output)
    assert figure.parent.name == "wynik_images"
    assert sorted(_tree(output.parent)) == sorted(
        ["wynik.md", "wynik_images", f"wynik_images/{figure.name}"]
    )
    published = _decode_png(figure.read_bytes())
    assert published.size == (8, 5) and published.getpixel((0, 0)) == (10, 200, 30)


def test_public_converter_scan_pipeline_write_error_rolls_back_figures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Błąd jedynego zapisu dokumentu wycofuje ilustracje: katalog wyniku i CWD bez zmian."""
    from pdf2md.core import converter as converter_module

    _, pdf = _bars_marker(monkeypatch, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    dest = tmp_path / "dest"
    dest.mkdir()
    output = dest / "wynik.md"
    output.write_text("poprzedni wynik", encoding="utf-8")
    before = _tree(dest)

    def failing_write(path: object, text: str) -> None:
        raise OSError("dysk pełny")

    monkeypatch.setattr(converter_module, "atomic_write_text", failing_write)
    with pytest.raises(OSError, match="dysk pełny"):
        converter_module.Converter().convert(
            str(pdf), ScanPipelineEngine(), output_path=str(output)
        )

    assert _tree(dest) == before
    assert _tree(cwd) == {}


_BOOK_PROFILE = {"output": {"epub": False, "quality_report": True}}


def _assert_bars_figure(document: Path, book_figure: Path) -> None:
    """Jedyny ``<img src>`` wyrenderowanego ``document`` otwiera PNG Markera z zestawu książki."""
    from tests.unit.test_image_extraction import rendered_image_files

    (linked,) = rendered_image_files(document.read_text(encoding="utf-8"), document.parent)
    assert linked.resolve() == book_figure.resolve()
    payload = linked.read_bytes()
    published = _decode_png(payload)
    source = _png((10, 200, 30), (8, 5))  # obraz wydany przez atrapę Markera (`_bars_marker`)
    reference = io.BytesIO()
    source.save(reference, format="PNG")
    assert payload == reference.getvalue()
    assert published.size == source.size
    assert published.convert("RGB").tobytes() == source.tobytes()


@pytest.mark.parametrize(
    "document",
    [None, "dest/raport.md", "ksiazka/raport.md", "ksiazka/book.md"],
    ids=["no-document", "other-dir", "same-dir", "book-md-itself"],
)
def test_public_converter_scan_pipeline_explicit_output_dir_keeps_book_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, document: str | None
) -> None:
    """Jawne ``output_dir`` wygrywa: pełny zestaw książki w nim, także z ``output_path``.

    Odnośniki ilustracji z OBU dokumentów (``book.md`` i ``output_path``) po wyrenderowaniu
    otwierają ten sam PNG Markera; dokument w katalogu zestawu (GUI) ma odnośnik bez zmian.
    """
    from pdf2md.core.converter import Converter

    _, pdf = _bars_marker(monkeypatch, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    out_dir = tmp_path / "ksiazka"
    output = tmp_path / document if document else None

    result = Converter().convert(
        str(pdf),
        ScanPipelineEngine(),
        output_path=str(output) if output else None,
        engine_kwargs={"output_dir": str(out_dir), "profile": _BOOK_PROFILE},
    )

    assert result.metadata["book_md_path"] == str(out_dir / "book.md")
    book_set = {"book.md", "report.html", "images", FIGURE_REF}
    if output is not None and output.parent == out_dir:
        book_set.add(output.name)
    assert set(_tree(out_dir)) == book_set  # komplet, bez katalogu roboczego i śmieci
    assert _tree(cwd) == {}
    book_figure = out_dir / FIGURE_REF
    _assert_bars_figure(out_dir / "book.md", book_figure)
    assert f"![]({FIGURE_REF})" in (out_dir / "book.md").read_text(encoding="utf-8")
    if output is None:
        return
    assert output.read_text(encoding="utf-8") == result.markdown
    _assert_bars_figure(output, book_figure)
    if output.parent == out_dir:
        # Ten sam katalog (GUI): treść i odnośnik dokładnie jak w book.md.
        assert result.markdown == (out_dir / "book.md").read_text(encoding="utf-8")
    else:
        # Inny katalog: sam dokument, ilustracje nie są kopiowane drugi raz.
        assert set(_tree(output.parent)) == {output.name}
        assert "![](<../ksiazka/images/_page_0_Figure_2.png>)" in result.markdown


def test_public_converter_scan_pipeline_document_link_keeps_url_semantics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Katalog zestawu z ``#``, ``%`` i spacją: odnośnik z ``output_path`` dalej otwiera PNG."""
    from pdf2md.core.converter import Converter

    _, pdf = _bars_marker(monkeypatch, tmp_path)
    out_dir = tmp_path / "Książka #1 50%20"
    output = tmp_path / "dest" / "pod katalog" / "Raport #1.md"

    Converter().convert(
        str(pdf),
        ScanPipelineEngine(),
        output_path=str(output),
        engine_kwargs={"output_dir": str(out_dir), "profile": _BOOK_PROFILE},
    )

    _assert_bars_figure(out_dir / "book.md", out_dir / FIGURE_REF)
    _assert_bars_figure(output, out_dir / FIGURE_REF)


def test_public_converter_scan_pipeline_document_on_other_volume_links_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Brak ścieżki względnej (inny dysk Windows): odnośnik dokumentu to ścieżka bezwzględna."""
    import os

    from pdf2md.core.converter import Converter

    _, pdf = _bars_marker(monkeypatch, tmp_path)
    out_dir = tmp_path / "ksiazka"
    output = tmp_path / "dest" / "raport.md"

    def no_relative_path(path: object, start: object = None) -> str:
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(os.path, "relpath", no_relative_path)
    Converter().convert(
        str(pdf),
        ScanPipelineEngine(),
        output_path=str(output),
        engine_kwargs={"output_dir": str(out_dir), "profile": _BOOK_PROFILE},
    )

    assert "![](</" in output.read_text(encoding="utf-8")
    assert f"![]({FIGURE_REF})" in (out_dir / "book.md").read_text(encoding="utf-8")
    _assert_bars_figure(output, out_dir / FIGURE_REF)


def test_public_converter_scan_pipeline_document_rebases_only_generated_images(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Przepisywane są tylko odnośniki ilustracji wygenerowanych w tym przebiegu."""
    from pdf2md.core.converter import Converter

    foreign = [
        "![zdalny](https://example.invalid/images/_page_0_Figure_2.png)",
        "![obok](../poza.png)",
        "![brak](images/nie_ma.png)",
        "[zwykły odnośnik](images/_page_0_Figure_2.png)",
    ]
    fake = FakeMarker(
        page_texts={
            0: "# Rozdział\n\n![Ryc. 1](_page_0_Figure_2.jpeg)\n\n" + "\n\n".join(foreign),
        },
        page_images={0: {"_page_0_Figure_2.jpeg": _png((10, 200, 30), (8, 5))}},
    )
    _patch_marker(monkeypatch, fake)
    pdf = _blank_pdf(tmp_path / "skan.pdf", 1)
    out_dir = tmp_path / "ksiazka"
    output = tmp_path / "dest" / "raport.md"

    Converter().convert(
        str(pdf),
        ScanPipelineEngine(),
        output_path=str(output),
        engine_kwargs={"output_dir": str(out_dir), "profile": _BOOK_PROFILE},
    )

    text = output.read_text(encoding="utf-8")
    assert "![Ryc. 1](<../ksiazka/images/_page_0_Figure_2.png>)" in text
    for link in foreign:
        assert link in text
    assert text.count("../ksiazka/") == 1


@pytest.mark.parametrize("output_dir", [None, ""], ids=["none", "empty"])
def test_public_converter_scan_pipeline_unset_output_dir_is_like_omitted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, output_dir: str | None
) -> None:
    """``engine_kwargs={"output_dir": None}`` to to samo co brak klucza: w CWD nic nie powstaje."""
    from pdf2md.core.converter import Converter

    _, pdf = _bars_marker(monkeypatch, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    output = tmp_path / "dest" / "wynik.md"

    result = Converter().convert(
        str(pdf),
        ScanPipelineEngine(),
        output_path=str(output),
        engine_kwargs={"output_dir": output_dir},
    )

    assert _tree(cwd) == {}
    assert result.staged_output is None
    assert result.metadata["book_md_path"] == ""
    assert output.read_text(encoding="utf-8") == result.markdown
    figure = _linked_figure(output)
    assert figure.parent.name == "wynik_images"
    assert sorted(_tree(output.parent)) == sorted(
        ["wynik.md", "wynik_images", f"wynik_images/{figure.name}"]
    )
    _assert_bars_figure(output, figure)


def test_public_converter_scan_pipeline_book_set_rolls_back_with_document(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Błąd zapisu ``output_path`` wycofuje zestaw książki: poprzedni wynik bajt w bajt."""
    from pdf2md.core import converter as converter_module

    _, pdf = _bars_marker(monkeypatch, tmp_path)
    out_dir = tmp_path / "ksiazka"
    (out_dir / "images").mkdir(parents=True)
    (out_dir / "book.md").write_text(f"stara książka ![]({FIGURE_REF})", encoding="utf-8")
    (out_dir / "report.html").write_text("stary raport", encoding="utf-8")
    (out_dir / FIGURE_REF).write_bytes(b"stary obraz")
    output = tmp_path / "dest" / "raport.md"
    output.parent.mkdir()
    output.write_text("stary raport.md", encoding="utf-8")
    before = _tree(out_dir), _tree(output.parent)

    def failing_write(path: object, text: str) -> None:
        raise OSError("dysk pełny")

    monkeypatch.setattr(converter_module, "atomic_write_text", failing_write)
    with pytest.raises(OSError, match="dysk pełny"):
        converter_module.Converter().convert(
            str(pdf),
            ScanPipelineEngine(),
            output_path=str(output),
            engine_kwargs={"output_dir": str(out_dir), "profile": _BOOK_PROFILE},
        )

    assert (_tree(out_dir), _tree(output.parent)) == before


@pytest.mark.parametrize(
    "stems",
    [("Raport%20roczny", "Raport roczny"), ("Raport roczny", "Raport%20roczny")],
    ids=["literal-percent-first", "space-first"],
)
def test_cli_convert_scan_pipeline_epub_names_with_percent_and_space(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cli_marker_profile: Path,
    stems: tuple[str, str],
) -> None:
    """``Raport%20roczny.epub`` i ``Raport roczny.epub`` w jednym katalogu: każdy EPUB pakuje
    dokładnie bajty własnego, wygenerowanego PNG — ``%20`` z nazwy pliku nie jest spacją."""
    pytest.importorskip("ebooklib")
    pdf = _blank_pdf(tmp_path / "skan.pdf", 1)
    dest = tmp_path / "dest"
    colors = {"Raport%20roczny": (200, 0, 0), "Raport roczny": (0, 0, 200)}
    for run, stem in enumerate(stems):
        fake = FakeMarker(
            page_texts={0: "# Rozdział\n\n![Ryc. 1](_page_0_Figure_2.jpeg)\n\nTekst."},
            page_images={0: {"_page_0_Figure_2.jpeg": _png(colors[stem], (3, 3))}},
        )
        _patch_marker(monkeypatch, fake)
        if run == 0:
            # Pierwszy przebieg: drugiego katalogu ilustracji jeszcze nie ma — nic nie maskuje.
            assert not dest.exists()
        result = _convert_cli(pdf, dest / f"{stem}.epub")
        assert result.exit_code == 0, result.output

        (figure,) = (dest / f"{stem}_images").iterdir()
        ((src, packaged),) = _xhtml_images(dest / f"{stem}.epub")
        assert re.fullmatch(r"images/[0-9a-f]{32}\.png", src)
        assert packaged == figure.read_bytes()
        assert _decode_png(packaged).getpixel((0, 0)) == colors[stem]


def test_convert_markdown_link_with_percent_in_name_decodes_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path
) -> None:
    """Odnośnik w ``Raport%20roczny.md`` po jednym dekodowaniu URL wskazuje własny PNG."""
    pdf = _blank_pdf(tmp_path / "skan.pdf", 1)
    fake = FakeMarker(
        page_texts={0: "# Rozdział\n\n![](_page_0_Figure_2.jpeg)\n\nTekst."},
        page_images={0: {"_page_0_Figure_2.jpeg": _png((200, 0, 0), (3, 3))}},
    )
    _patch_marker(monkeypatch, fake)
    output = tmp_path / "dest" / "Raport%20roczny.md"

    result = _convert_cli(pdf, output)

    assert result.exit_code == 0, result.output
    assert "](<Raport%2520roczny_images/" in output.read_text(encoding="utf-8")
    figure = _linked_figure(output)
    assert figure.parent.name == "Raport%20roczny_images" and figure.is_file()
    assert _decode_png(figure.read_bytes()).getpixel((0, 0)) == (200, 0, 0)


# ── 4. `scan --json`: błąd publikacji nie narusza poprzedniego wyniku ─────────


def _previous_scan_output(out: Path) -> dict[str, bytes | None]:
    """Komplet poprzedniego wyniku (z plikami towarzyszącymi) i jego migawka."""
    out.mkdir()
    (out / "book.md").write_text("# poprzednia książka\n", encoding="utf-8")
    (out / "book.epub").write_bytes(b"POPRZEDNI-EPUB")
    (out / "report.html").write_text("<p>poprzedni raport</p>", encoding="utf-8")
    (out / "notatki.txt").write_text("moje notatki", encoding="utf-8")
    return _tree(out)


def _scan_cli(pdf: Path, out: Path, profile: Path) -> Any:
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    return CliRunner().invoke(
        cli, ["scan", str(pdf), "--profile", str(profile), "-o", str(out), "--json"]
    )


def _figure_marker(monkeypatch: pytest.MonkeyPatch) -> FakeMarker:
    fake = FakeMarker(
        page_texts={0: "# Rozdział\n\n![](_page_0_Figure_2.jpeg)\n\nTekst.", 1: "Druga strona."},
        page_images={0: {"_page_0_Figure_2.jpeg": _png((200, 0, 0), (4, 4))}},
    )
    _patch_marker(monkeypatch, fake)
    return fake


def _assert_failed_json(result: Any, mentioned: Path) -> None:
    assert result.exit_code != 0, result.output
    document = json.loads(result.stdout)
    assert document["ok"] is False
    entry = document["data"]["file"]
    assert entry["status"] == "error"
    message = entry["error"]["message"]
    assert str(mentioned) in message, message  # wskazuje ścieżkę do poprawienia
    assert "usuń" in message.lower() or "przenieś" in message.lower(), message


@pytest.mark.parametrize("variant", ["images_is_file", "figure_is_dir"])
def test_cli_scan_json_keeps_previous_outputs_when_images_cannot_be_published(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path, variant: str
) -> None:
    pytest.importorskip("ebooklib")
    _figure_marker(monkeypatch)
    out = tmp_path / "out"
    _previous_scan_output(out)
    if variant == "images_is_file":
        (out / "images").write_bytes(b"plik zamiast katalogu")
        blocker = out / "images"
    else:
        blocker = out / FIGURE_REF
        blocker.mkdir(parents=True)
        (blocker / "cudzy.txt").write_text("cudza zawartość", encoding="utf-8")
    before = _tree(out)

    result = _scan_cli(_blank_pdf(tmp_path / "skan.pdf", 2), out, cli_marker_profile)

    _assert_failed_json(result, blocker)
    assert _tree(out) == before  # bajt w bajt, bez katalogu roboczego i stagingu


def test_cli_scan_mid_publication_failure_rolls_back_all_outputs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path
) -> None:
    """Awaria w połowie publikacji (po book.md/EPUB): wszystko wraca do poprzedniej wersji."""
    import os

    from pdf2md.core import staging

    pytest.importorskip("ebooklib")
    _figure_marker(monkeypatch)
    out = tmp_path / "out"
    before = _previous_scan_output(out)
    real_replace = os.replace
    moved: list[str] = []

    def flaky_replace(src: Any, dst: Any) -> None:
        if Path(dst).name == "_page_0_Figure_2.png":
            raise OSError(28, "No space left on device (atrapa)")
        real_replace(src, dst)
        moved.append(Path(dst).name)

    monkeypatch.setattr(staging.os, "replace", flaky_replace)

    result = _scan_cli(_blank_pdf(tmp_path / "skan.pdf", 2), out, cli_marker_profile)

    assert result.exit_code != 0, result.output
    assert json.loads(result.stdout)["data"]["file"]["status"] == "error"
    assert "book.md" in moved  # publikacja faktycznie ruszyła przed awarią
    assert _tree(out) == before


# ── 5. `scan`: błąd EPUB-u — IO przerywa zestaw, brak ebooklib zostawia book.md ─


def test_cli_scan_epub_write_error_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_marker_profile: Path
) -> None:
    pytest.importorskip("ebooklib")
    from pdf2md.exporters.epub import builder

    _figure_marker(monkeypatch)
    out = tmp_path / "out"
    before = _previous_scan_output(out)

    def failing_write(name: str, book: Any, options: Any = None) -> bool:
        Path(name).write_bytes(b"PK-obciete")
        raise OSError(28, "No space left on device (atrapa)")

    monkeypatch.setattr(builder.epub, "write_epub", failing_write)

    result = _scan_cli(_blank_pdf(tmp_path / "skan.pdf", 2), out, cli_marker_profile)

    assert result.exit_code != 0, result.output
    entry = json.loads(result.stdout)["data"]["file"]
    assert entry["status"] == "error" and entry["error"]["code"] == "io_error", entry
    assert _tree(out) == before  # bajt w bajt, bez katalogu roboczego i stagingu


def test_scan_epub_non_io_failure_keeps_markdown_and_previous_epub(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Brak opcjonalnego ebooklib: book.md i raport powstają, poprzedni book.epub zostaje."""
    from pdf2md.scan import export

    _figure_marker(monkeypatch)
    out = tmp_path / "out"
    _previous_scan_output(out)

    def missing_ebooklib(*args: Any, **kwargs: Any) -> str:
        raise ModuleNotFoundError("No module named 'ebooklib'")

    monkeypatch.setattr(export, "_export_epub_native", missing_ebooklib)

    result = _scan(_blank_pdf(tmp_path / "skan.pdf", 2), out, epub=True)

    assert result.metadata["epub_path"] == ""
    assert "Tekst." in (out / "book.md").read_text(encoding="utf-8")
    assert (out / "book.epub").read_bytes() == b"POPRZEDNI-EPUB"
    assert (out / FIGURE_REF).is_file()
