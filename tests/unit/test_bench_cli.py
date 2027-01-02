"""Testy komendy `pdf2md bench` (E04): korpus, tabela wyników i kontrakt `--json` z E02.

Silniki są atrapami — bez sieci, GPU i prawdziwych modeli. Wartości miar w asercjach są
policzone ręcznie (rachunek w komentarzach).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pypdf
import pytest
from click.testing import CliRunner, Result
from rich.console import Console

pytest.importorskip("rapidfuzz")

from pdf2md.cli.main import cli
from pdf2md.core import config, quality
from pdf2md.core.registry import engine_registry
from pdf2md.engines.base import ConversionEngine, ConversionResult

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"
TEXT_PDF = FIXTURES / "test_text_1page.pdf"
BENCH_CORPUS = FIXTURES / "bench"

PANGRAM = "Zażółć gęślą jaźń"  # 17 znaków, 9 polskich

ENVELOPE_KEYS = {"schema_version", "pdf2md_version", "command", "ok", "exit_code", "error", "data"}
ERROR_KEYS = {"code", "message"}
BENCH_KEYS = {"corpus", "lang", "items", "skipped", "engines", "summary"}
BENCH_SKIP_KEYS = {"input", "reason"}
BENCH_ENGINE_KEYS = {
    "engine",
    "status",
    "cer",
    "polish_accuracy",
    "duration_s",
    "seconds_per_page",
    "pages",
    "measured",
    "errors",
    "skipped",
    "error",
    "results",
}
BENCH_RESULT_KEYS = {
    "input",
    "input_type",
    "status",
    "reason",
    "pages",
    "duration_s",
    "ref_chars",
    "edit_distance",
    "polish_total",
    "polish_correct",
    "cer",
    "polish_accuracy",
    "error",
}
BENCH_SUMMARY_KEYS = {"engines", "ok", "failed", "unavailable"}
BENCH_ENGINE_STATUSES = {"ok", "failed", "unavailable"}
BENCH_RESULT_STATUSES = {"ok", "error", "skipped"}
BENCH_SKIP_REASONS = {"missing_reference", "empty_reference", "unreadable_reference"}
BENCH_ERROR_CODES = {"empty_corpus", "missing_dependency"}


class MapEngine(ConversionEngine):
    """Atrapa: Markdown wybierany po nazwie pliku; wyjątek dla nazw z ``raises``."""

    def __init__(
        self,
        name: str,
        outputs: dict[str, str] | None = None,
        *,
        default: str = "",
        ocr: bool = False,
        available: bool = True,
        raises: dict[str, Exception] | None = None,
        noise: str = "",
    ) -> None:
        self.name = name
        self.description = "atrapa"
        self.supports_ocr = ocr
        self.supports_llm = False
        self.requires_gpu = False
        self._outputs = outputs or {}
        self._default = default
        self._available = available
        self._raises = raises or {}
        self._noise = noise
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.availability_checks = 0

    def is_available(self) -> bool:
        self.availability_checks += 1
        return self._available

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append((pdf_path, kwargs))
        if self._noise:
            print(self._noise)
        name = Path(pdf_path).name
        if name in self._raises:
            raise self._raises[name]
        return ConversionResult(
            markdown=self._outputs.get(name, self._default), engine_used=self.name, pages=1
        )


class UntouchableEngine(ConversionEngine):
    """Silnik, którego `bench` bez `--engine` nie może nawet zapytać o dostępność."""

    name = "ZdalnyVLM"
    description = "atrapa usługi zdalnej"
    supports_ocr = True
    supports_llm = False

    def is_available(self) -> bool:
        raise AssertionError("bench bez --engine sprawdził dostępność silnika zdalnego")

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        raise AssertionError("bench bez --engine uruchomił silnik zdalny")


class TextLayerEngine(ConversionEngine):
    """Atrapa bez OCR czytająca warstwę tekstu przez `pypdf` (zależność bazowa)."""

    name = "TextLayer"
    description = "atrapa bez OCR"
    supports_ocr = False
    supports_llm = False

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        reader = pypdf.PdfReader(pdf_path)
        text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
        return ConversionResult(markdown=text, engine_used=self.name, pages=len(reader.pages))


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izoluje config i rejestr silników."""
    import pdf2md.engines  # noqa: F401 — rejestracja prawdziwych silników PRZED podmianą listy

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False, **_: None)
    monkeypatch.setattr(engine_registry, "_engines", [])
    return tmp_path


def _use(monkeypatch: pytest.MonkeyPatch, *engines: ConversionEngine) -> None:
    monkeypatch.setattr(engine_registry, "_engines", list(engines))


def _corpus(root: Path, pairs: dict[str, str | None], *, image: bool = False) -> Path:
    """Korpus z kopii fixture'u PDF (albo PNG) i wzorców; ``None`` = brak wzorca."""
    root.mkdir(parents=True, exist_ok=True)
    for name, reference in pairs.items():
        document = root / name
        document.parent.mkdir(parents=True, exist_ok=True)
        if image:
            document.write_bytes((BENCH_CORPUS / "test_text_1page-s001-czysta.png").read_bytes())
        else:
            document.write_bytes(TEXT_PDF.read_bytes())
        if reference is not None:
            document.with_suffix(".txt").write_text(reference, encoding="utf-8")
    return root


def _run(*args: str) -> Result:
    return CliRunner().invoke(cli, list(args))


def _payload(result: Result) -> dict[str, Any]:
    payload = json.loads(result.stdout)  # cały stdout = dokładnie jeden dokument JSON
    assert set(payload) == ENVELOPE_KEYS
    assert payload["command"] == "bench"
    assert payload["exit_code"] == result.exit_code
    assert payload["ok"] is (result.exit_code == 0)
    if payload["ok"]:
        assert payload["error"] is None
    else:
        assert set(payload["error"]) == ERROR_KEYS
    if payload["data"] is not None:
        _assert_bench_schema(payload["data"])
    return payload


def _assert_bench_schema(data: dict[str, Any]) -> None:
    assert set(data) == BENCH_KEYS
    assert set(data["summary"]) == BENCH_SUMMARY_KEYS
    for skip in data["skipped"]:
        assert set(skip) == BENCH_SKIP_KEYS
        assert skip["reason"] in BENCH_SKIP_REASONS
    for row in data["engines"]:
        assert set(row) == BENCH_ENGINE_KEYS
        assert row["status"] in BENCH_ENGINE_STATUSES
        assert (row["error"] is None) is (row["status"] == "ok")
        for item in row["results"]:
            assert set(item) == BENCH_RESULT_KEYS
            assert item["status"] in BENCH_RESULT_STATUSES
            assert (item["error"] is None) is (item["status"] != "error")
            if item["error"] is not None:
                assert set(item["error"]) == ERROR_KEYS


# ── wynik i miary ────────────────────────────────────────────────────────────


def test_bench_json_metrics_hand_computed(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM + "\n", "b.pdf": "kota\n"})
    engine = MapEngine("Atrapa", {"a.pdf": "# Zażółć **gęśla** jaźń\n", "b.pdf": "kot"})
    _use(monkeypatch, engine)

    result = _run("bench", str(corpus), "--engine", "atrapa", "--json")

    assert result.exit_code == 0, result.output
    data = _payload(result)["data"]
    assert data["corpus"] == str(corpus)
    assert data["items"] == 2
    assert data["skipped"] == []
    assert data["summary"] == {"engines": 1, "ok": 1, "failed": 0, "unavailable": 0}
    [row] = data["engines"]
    assert row["engine"] == "Atrapa"
    assert row["status"] == "ok"
    # a: 1 podstawienie (ą→a) / 17, polskie 8/9; b: 1 usunięcie / 4, brak polskich.
    # Łącznie: (1 + 1) / (17 + 4), polskie 8 / 9.
    assert row["cer"] == pytest.approx(2 / 21, abs=1e-6)
    assert row["polish_accuracy"] == pytest.approx(8 / 9, abs=1e-6)
    assert (row["pages"], row["measured"], row["errors"], row["skipped"]) == (2, 2, 0, 0)
    assert row["seconds_per_page"] == pytest.approx(row["duration_s"] / 2, abs=2e-3)
    first, second = row["results"]
    assert first["input"] == "a.pdf"
    assert first["input_type"] == "pdf"
    assert first["status"] == "ok"
    assert (first["ref_chars"], first["edit_distance"]) == (17, 1)
    assert (first["polish_total"], first["polish_correct"]) == (9, 8)
    assert first["cer"] == pytest.approx(1 / 17, abs=1e-6)
    assert first["polish_accuracy"] == pytest.approx(8 / 9, abs=1e-6)
    assert second["input"] == "b.pdf"
    assert (second["ref_chars"], second["edit_distance"]) == (4, 1)
    assert (second["polish_total"], second["polish_correct"]) == (0, 0)
    assert second["polish_accuracy"] is None


@pytest.mark.parametrize("name", ["m", "", "-"])
def test_no_accidental_engine_selection(
    name: str, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    marker, miner = MapEngine("Marker", default=PANGRAM), MapEngine("MinerU", default=PANGRAM)
    _use(monkeypatch, marker, miner)
    result = _run("bench", str(corpus), "-e", name, "--json")
    assert result.exit_code == 2
    assert _payload(result)["error"]["code"] == "unknown_engine"
    assert not marker.calls and not miner.calls


def test_counts_pdf_pages_not_markdown_files(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    (corpus / "a.pdf").write_bytes((FIXTURES / "test_text_3pages.pdf").read_bytes())
    _use(monkeypatch, MapEngine("Docling", default=PANGRAM))  # jeden plik Markdown
    (row,) = _payload(_run("bench", str(corpus), "-e", "docling", "--json"))["data"]["engines"]
    assert row["pages"] == row["results"][0]["pages"] == 3


def _marker_pages(spec: object, count: int) -> list[int]:
    """Strony (od 0) wybrane przez ``page_range`` Markera: brak = cały dokument."""
    if spec in (None, ""):
        return list(range(count))
    pages: list[int] = []
    for part in str(spec).split(","):
        first, _, last = part.partition("-")
        pages.extend(range(int(first), int(last or first) + 1))
    return pages


def test_bench_marker_measures_whole_document_despite_page_limit(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trwały `marker_max_pages = 1` nie obcina pomiaru, a zostaje dla zwykłych konwersji."""
    from types import SimpleNamespace

    from pdf2md.engines.marker_engine import MarkerApi, MarkerEngine

    three_pages = FIXTURES / "test_text_3pages.pdf"
    page_texts = [page.extract_text() or "" for page in pypdf.PdfReader(three_pages).pages]
    normalized_pages = [quality.normalize_text(text) for text in page_texts]
    assert len(page_texts) == 3 and all(normalized_pages)
    assert len(set(normalized_pages)) == 3  # każda strona ma inną treść
    reference = "\n\n".join(page_texts)
    corpus = env / "korpus"
    corpus.mkdir()
    (corpus / "trzy.pdf").write_bytes(three_pages.read_bytes())
    (corpus / "trzy.txt").write_text(reference, encoding="utf-8")

    config.save_settings(config.get_settings().model_copy(update={"marker_max_pages": 1}))
    config_bytes = config._CONFIG_FILE.read_bytes()
    monkeypatch.setattr(config, "_settings_cache", None)  # CLI czyta config z pliku

    clock = [100.0]  # symulowany zegar pomiaru: 1 s na każdą przetworzoną stronę
    monkeypatch.setattr("pdf2md.core.bench.time", SimpleNamespace(monotonic=lambda: clock[0]))
    page_ranges: list[object] = []
    outputs: list[str] = []

    class FakeConfigParser:
        def __init__(self, marker_config: dict[str, object]) -> None:
            self.marker_config = dict(marker_config)

        def generate_config_dict(self) -> dict[str, object]:
            return self.marker_config

        def get_processors(self) -> list[object]:
            return []

        def get_renderer(self) -> str:
            return "markdown"

        def get_llm_service(self) -> None:
            return None

    class FakePdfConverter:
        """Atrapa Markera: zwraca warstwę tekstu dokładnie tych stron, które wskazał page_range."""

        def __init__(self, *, config: dict[str, object], **_: object) -> None:
            self.config = config
            self.page_count = 0

        def __call__(self, path: str) -> object:
            spec = self.config.get("page_range")
            page_ranges.append(spec)
            reader = pypdf.PdfReader(path)
            selected = _marker_pages(spec, len(reader.pages))
            self.page_count = len(selected)
            clock[0] += len(selected)
            markdown = "\n\n".join(reader.pages[i].extract_text() or "" for i in selected)
            outputs.append(markdown)
            return SimpleNamespace(markdown=markdown, metadata={})

    engine = MarkerEngine()
    monkeypatch.setattr(engine, "is_available", lambda: True)
    for hook in ("_configure_worker_env", "_configure_marker_env", "_configure_torch_device"):
        monkeypatch.setattr(engine, hook, lambda *_: None)
    monkeypatch.setattr(
        engine,
        "_load_marker_api",
        lambda: MarkerApi(
            config_parser=FakeConfigParser,
            pdf_converter=FakePdfConverter,
            create_model_dict=lambda **_: {},
            text_from_rendered=lambda rendered: (rendered.markdown, "md", {}),
            convert_if_not_rgb=lambda image: image,
        ),
    )
    _use(monkeypatch, engine)

    result = _run("bench", str(corpus), "-e", "marker", "--json")

    assert result.exit_code == 0, result.output
    [row] = _payload(result)["data"]["engines"]
    [item] = row["results"]
    assert page_ranges == [None]  # bez ograniczenia stron
    assert quality.normalize_text(outputs[0], markdown=True) == quality.normalize_text(reference)
    assert item["ref_chars"] == len(quality.normalize_text(reference))
    assert (item["edit_distance"], item["cer"]) == (0, 0.0)
    assert (row["cer"], row["pages"], item["pages"]) == (0.0, 3, 3)
    assert (row["duration_s"], item["duration_s"], row["seconds_per_page"]) == (3.0, 3.0, 1.0)

    # Trwały config i zwykła konwersja: limit 1 strony nadal obowiązuje.
    assert config._CONFIG_FILE.read_bytes() == config_bytes
    assert config.get_settings().marker_max_pages == 1
    monkeypatch.setattr(config, "_settings_cache", None)
    assert config.get_settings().marker_max_pages == 1
    engine.convert(str(corpus / "trzy.pdf"), output_path=str(env / "zwykla.md"))
    assert page_ranges[-1] == "0"


def test_bench_text_mode_prints_table(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM, "b.pdf": "kota"})
    _use(monkeypatch, MapEngine("Atrapa", {"a.pdf": "Zażółć gęśla jaźń", "b.pdf": "kot"}))
    # Stała, szeroka konsola bez ANSI: nagłówki nie zawijają się niezależnie od terminala.
    monkeypatch.setattr("pdf2md.cli.main.console", Console(width=400, force_terminal=False))

    result = _run("bench", str(corpus), "--engine", "atrapa")

    assert result.exit_code == 0, result.output
    out = " ".join(result.stdout.split())
    for header in ("Silnik", "Błąd znakowy", "Polskie znaki", "Czas [s]", "Strony", "Błędy"):
        assert header in out
    assert "Atrapa" in out
    assert "9,5%" in out  # 2/21 = 9,52%
    assert "88,9%" in out  # 8/9 = 88,89%
    assert not result.stdout.lstrip().startswith("{")


def test_bench_default_engine_is_pymupdf4llm_only(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    local = MapEngine("PyMuPDF4LLM", default=PANGRAM)
    _use(monkeypatch, UntouchableEngine(), local)

    result = _run("bench", str(corpus), "--json")

    assert result.exit_code == 0, result.output
    data = _payload(result)["data"]
    assert [row["engine"] for row in data["engines"]] == ["PyMuPDF4LLM"]
    assert data["engines"][0]["cer"] == 0.0
    assert len(local.calls) == 1


def test_bench_several_engines_in_given_order(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    first = MapEngine("Pierwszy", default=PANGRAM)
    second = MapEngine("Drugi", default="Zazolc gesla jazn")
    _use(monkeypatch, first, second)

    result = _run("bench", str(corpus), "-e", "drugi", "-e", "pierwszy", "-e", "drugi", "--json")

    assert result.exit_code == 0, result.output
    rows = _payload(result)["data"]["engines"]
    assert [row["engine"] for row in rows] == ["Drugi", "Pierwszy"]  # bez powtórzeń
    assert rows[0]["cer"] == pytest.approx(9 / 17, abs=1e-6)
    assert rows[0]["polish_accuracy"] == 0.0
    assert rows[1]["cer"] == 0.0


def test_bench_passes_lang_to_ocr_engines_only(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    ocr = MapEngine("Ocr", default=PANGRAM, ocr=True)
    plain = MapEngine("Plain", default=PANGRAM)
    _use(monkeypatch, ocr, plain)

    result = _run("bench", str(corpus), "-e", "ocr", "-e", "plain", "--lang", "pol", "--json")

    assert result.exit_code == 0, result.output
    assert _payload(result)["data"]["lang"] == "pol"
    assert ocr.calls[0][1].get("lang") == "pol"
    assert "lang" not in plain.calls[0][1]


def test_bench_builtin_corpus_with_text_layer_engine(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wbudowany korpus: PDF z warstwą tekstu jest mierzony, obrazy silnik bez OCR pomija."""
    _use(monkeypatch, TextLayerEngine())

    result = _run("bench", str(BENCH_CORPUS), "--engine", "textlayer", "--json")

    assert result.exit_code == 0, result.output
    data = _payload(result)["data"]
    assert data["items"] == 3
    [row] = data["engines"]
    assert (row["measured"], row["skipped"], row["errors"], row["pages"]) == (1, 2, 0, 1)
    assert isinstance(row["cer"], float)
    assert isinstance(row["polish_accuracy"], float)
    statuses = {item["input"]: (item["status"], item["reason"]) for item in row["results"]}
    assert statuses == {
        "test_text_1page-s001-czysta.png": ("skipped", "ocr_required"),
        "test_text_1page-s001-tekst.pdf": ("ok", None),
        "test_text_1page-s001-zepsuta.jpg": ("skipped", "ocr_required"),
    }


# ── korpus ───────────────────────────────────────────────────────────────────


def test_bench_corpus_discovery(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(
        env / "korpus",
        {"a.pdf": PANGRAM, "bez.pdf": None, "pusty.pdf": " \n\t\n", "pod/c.pdf": PANGRAM},
    )
    (corpus / "sierota.txt").write_text("wzorzec bez dokumentu", encoding="utf-8")
    (corpus / "zly.pdf").write_bytes(TEXT_PDF.read_bytes())
    (corpus / "zly.txt").write_bytes(b"\xff\xfe\xfa nie utf-8 \xc3")
    (corpus / "notatki.md").write_text("nie dokument", encoding="utf-8")
    engine = MapEngine("Atrapa", default=PANGRAM)
    _use(monkeypatch, engine)

    result = _run("bench", str(corpus), "--engine", "atrapa", "--json")

    assert result.exit_code == 0, result.output
    data = _payload(result)["data"]
    assert data["items"] == 2
    assert [item["input"] for item in data["engines"][0]["results"]] == ["a.pdf", "pod/c.pdf"]
    assert data["skipped"] == [
        {"input": "bez.pdf", "reason": "missing_reference"},
        {"input": "pusty.pdf", "reason": "empty_reference"},
        {"input": "zly.pdf", "reason": "unreadable_reference"},
    ]
    assert len(engine.calls) == 2


def test_bench_does_not_write_into_corpus(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    before = sorted(path.name for path in corpus.rglob("*"))
    _use(monkeypatch, MapEngine("Atrapa", default=PANGRAM))

    result = _run("bench", str(corpus), "--engine", "atrapa")

    assert result.exit_code == 0, result.output
    assert sorted(path.name for path in corpus.rglob("*")) == before


def test_bench_redirects_engine_sidecars(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class SidecarEngine(MapEngine):
        accepts_scan_profile = True

        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            output = Path(str(kwargs.get("output_dir", Path.cwd())))
            output.mkdir(exist_ok=True, parents=True)
            (output / "book.md").write_text("wynik", encoding="utf-8")
            return super().convert(pdf_path, **kwargs)

    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    monkeypatch.chdir(corpus)
    book = corpus / "book.md"
    book.write_text("oryginał", encoding="utf-8")
    _use(monkeypatch, SidecarEngine("Scan Pipeline", default=PANGRAM))
    assert _run("bench", ".", "-e", "scan-pipeline", "--json").exit_code == 0
    assert book.read_text(encoding="utf-8") == "oryginał"


def test_bench_image_needs_ocr_engine(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"skan.png": PANGRAM}, image=True)
    plain = MapEngine("Plain", default=PANGRAM)
    ocr = MapEngine("Ocr", default=PANGRAM, ocr=True)
    _use(monkeypatch, plain, ocr)

    result = _run("bench", str(corpus), "-e", "plain", "-e", "ocr", "--json")

    assert result.exit_code == 0, result.output
    plain_row, ocr_row = _payload(result)["data"]["engines"]
    assert plain.calls == []
    assert plain_row["status"] == "ok"
    assert (plain_row["measured"], plain_row["skipped"], plain_row["pages"]) == (0, 1, 0)
    assert plain_row["cer"] is None
    assert plain_row["seconds_per_page"] is None
    [item] = plain_row["results"]
    assert (item["status"], item["reason"], item["input_type"]) == (
        "skipped",
        "ocr_required",
        "image",
    )
    assert ocr_row["measured"] == 1
    assert ocr_row["results"][0]["input_type"] == "image"


# ── obsłużone błędy ──────────────────────────────────────────────────────────


def test_bench_engine_exception_is_item_error_exit_1(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM, "b.pdf": PANGRAM})
    _use(
        monkeypatch,
        MapEngine("Atrapa", default=PANGRAM, raises={"a.pdf": RuntimeError("silnik padł")}),
    )

    result = _run("bench", str(corpus), "--engine", "atrapa", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "conversion_failed"
    [row] = payload["data"]["engines"]
    assert row["status"] == "failed"
    assert row["error"]["code"] == "conversion_failed"
    assert (row["measured"], row["errors"], row["pages"]) == (1, 1, 1)
    assert row["cer"] == 0.0  # liczone tylko z udanych pomiarów
    failed, ok = row["results"]
    assert failed["status"] == "error"
    assert failed["error"] == {"code": "engine_error", "message": "silnik padł"}
    assert failed["pages"] is None
    assert failed["cer"] is None
    assert ok["status"] == "ok"
    assert payload["data"]["summary"] == {"engines": 1, "ok": 0, "failed": 1, "unavailable": 0}
    assert "silnik padł" in result.stderr


def test_bench_empty_output_is_error(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    _use(monkeypatch, MapEngine("Atrapa", default="  \n"))

    result = _run("bench", str(corpus), "--engine", "atrapa", "--json")

    assert result.exit_code == 1
    [item] = _payload(result)["data"]["engines"][0]["results"]
    assert item["status"] == "error"
    assert item["error"]["code"] == "empty_output"
    assert item["pages"] == 1


def test_bench_unavailable_engine_is_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    missing = MapEngine("Brak", default=PANGRAM, available=False)
    present = MapEngine("Jest", default=PANGRAM)
    _use(monkeypatch, missing, present)

    result = _run("bench", str(corpus), "-e", "brak", "-e", "jest", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "engine_unavailable"
    missing_row, present_row = payload["data"]["engines"]
    assert missing_row["status"] == "unavailable"
    assert missing_row["error"]["code"] == "engine_unavailable"
    assert missing_row["results"] == []
    assert missing.calls == []
    assert present_row["status"] == "ok"
    assert payload["data"]["summary"] == {"engines": 2, "ok": 1, "failed": 0, "unavailable": 1}


def test_bench_text_mode_failure_exit_1(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    _use(monkeypatch, MapEngine("Atrapa", raises={"a.pdf": RuntimeError("silnik padł")}))

    result = _run("bench", str(corpus), "--engine", "atrapa")

    assert result.exit_code == 1
    assert "silnik padł" in result.output
    assert "Atrapa" in result.stdout  # tabela wyników mimo błędu


def test_bench_missing_rapidfuzz(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    engine = MapEngine("Atrapa", default=PANGRAM)
    _use(monkeypatch, engine)
    monkeypatch.setitem(sys.modules, "rapidfuzz", None)
    monkeypatch.setitem(sys.modules, "rapidfuzz.distance", None)
    monkeypatch.setattr(quality, "_levenshtein", None)

    result = _run("bench", str(corpus), "--engine", "atrapa", "--json")

    assert result.exit_code == 1
    payload = _payload(result)
    assert payload["error"]["code"] == "missing_dependency"
    assert "--extra bench" in payload["error"]["message"]
    assert payload["data"] is None
    assert engine.calls == []


def test_bench_json_stdout_clean_despite_engine_noise(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    _use(monkeypatch, MapEngine("Atrapa", default=PANGRAM, noise="SZUM SILNIKA"))

    result = _run("bench", str(corpus), "--engine", "atrapa", "--json")

    assert result.exit_code == 0
    _payload(result)
    assert "SZUM SILNIKA" in result.stderr


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("missing-dir", "file_not_found"),
        ("not-a-dir", "usage_error"),
        ("unknown-engine", "unknown_engine"),
        ("empty-corpus", "empty_corpus"),
        ("missing-argument", "usage_error"),
    ],
)
def test_bench_usage_errors_exit_2(
    env: Path, monkeypatch: pytest.MonkeyPatch, case: str, code: str
) -> None:
    engine = MapEngine("Atrapa", default=PANGRAM)
    _use(monkeypatch, engine)
    corpus = _corpus(env / "korpus", {"a.pdf": PANGRAM})
    empty = env / "pusty"
    empty.mkdir()
    (empty / "bez.pdf").write_bytes(TEXT_PDF.read_bytes())
    args = {
        "missing-dir": ["bench", str(env / "brak"), "-e", "atrapa"],
        "not-a-dir": ["bench", str(corpus / "a.pdf"), "-e", "atrapa"],
        "unknown-engine": ["bench", str(corpus), "-e", "nie-ma-takiego"],
        "empty-corpus": ["bench", str(empty), "-e", "atrapa"],
        "missing-argument": ["bench"],
    }[case]

    json_result = _run(*args, "--json")
    text_result = _run(*args)

    assert json_result.exit_code == 2
    payload = _payload(json_result)
    assert payload["error"]["code"] == code
    assert payload["data"] is None
    assert payload["error"]["message"] in json_result.stderr
    assert text_result.exit_code == 2
    assert text_result.stdout == ""
    assert engine.calls == []


# ── dokumentacja ─────────────────────────────────────────────────────────────


def test_bench_help_documents_options(env: Path) -> None:
    result = _run("bench", "--help")

    assert result.exit_code == 0
    for option in ("--engine", "--lang", "--json"):
        assert option in result.output


def test_usage_md_documents_bench_schema_and_codes() -> None:
    usage = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")

    names = (
        BENCH_KEYS
        | BENCH_SKIP_KEYS
        | BENCH_ENGINE_KEYS
        | BENCH_RESULT_KEYS
        | BENCH_SUMMARY_KEYS
        | BENCH_SKIP_REASONS
        | BENCH_ERROR_CODES
        | {"ocr_required", "unavailable", "skipped", "failed"}
    )
    assert sorted(name for name in names if f"`{name}`" not in usage) == []
    assert "pdf2md bench" in usage


def test_help_tab_documents_bench() -> None:
    import importlib.resources

    cli_help = (importlib.resources.files("pdf2md") / "help_docs" / "cli.md").read_text(
        encoding="utf-8"
    )

    assert "pdf2md bench" in cli_help
    for code in BENCH_ERROR_CODES:
        assert f"`{code}`" in cli_help
