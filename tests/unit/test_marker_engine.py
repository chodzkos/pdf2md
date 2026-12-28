"""Lekkie testy adaptera Marker 2.x (dodatek ``marker``) bez uruchamiania modeli.

Całe API Markera (ConfigParser, PdfConverter, create_model_dict, text_from_rendered,
convert_if_not_rgb, shutdown_models) zastępują atrapy; żaden test nie importuje ``marker``.
"""

from __future__ import annotations

import importlib.metadata
import os
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from pdf2md.engines import marker_engine
from pdf2md.engines.base import ConversionCancelled
from pdf2md.engines.marker_engine import MarkerEngine
from pdf2md.service import ConversionRunner, JobState, JobStore, Worker

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = _ROOT / "tests" / "fixtures"


def _settings(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "marker_device": "cpu",
        "marker_workers": 1,
        "marker_max_pages": 0,
        "marker_mode": "fast",
        "marker_torch_device": "",
        "marker_recognition_batch_size": 0,
        "marker_detector_batch_size": 0,
        "marker_layout_batch_size": 0,
        "marker_table_rec_batch_size": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeMarker:
    """Atrapa API Markera 2.x; zapisuje, co adapter przekazał."""

    def __init__(
        self,
        *,
        markdown: str = "# Marker\n\nTekst",
        images: dict[str, object] | None = None,
        page_count: object = 2,
        metadata: object = None,
        fail_on_call: Exception | None = None,
        page_texts: dict[int, str] | None = None,
        page_images: dict[int, dict[str, object]] | None = None,
        fail_on_page: int | None = None,
    ) -> None:
        self.markdown = markdown
        self.images = images or {}
        self.page_count = page_count
        self.metadata = {"title": "Doc"} if metadata is None else metadata
        self.fail_on_call = fail_on_call
        #: Atrapa wnioskowania per strona: treść zależy od `page_range` przebiegu (jak w
        #: Markerze, który z `page_range="i"` renderuje tylko stronę i).
        self.page_texts = page_texts
        self.page_images = page_images or {}
        self.fail_on_page = fail_on_page
        self.config: dict[str, object] | None = None
        self.configs: list[dict[str, object]] = []
        self.converter_kwargs: dict[str, object] | None = None
        self.model_dict_calls = 0
        self.model_options: tuple[bool, bool] | None = None
        self.shutdown_calls: list[object] = []
        self.converted: list[object] = []
        self.paths: list[str] = []
        self.rendered_pages: list[int] = []
        self.api_loads = 0

    def api(self) -> Any:
        fake = self
        fake.api_loads += 1

        class FakeConfigParser:
            def __init__(self, config: dict[str, object]) -> None:
                fake.config = dict(config)
                fake.configs.append(dict(config))
                self.cli_options = config

            def generate_config_dict(self) -> dict[str, object]:
                return {"generated": True, **self.cli_options}

            def get_processors(self) -> None:
                return None

            def get_renderer(self) -> str:
                return "marker.renderers.markdown.MarkdownRenderer"

            def get_llm_service(self) -> object:
                # Jak Marker 2.2.1: przy use_llm bez usługi zwraca chmurowe Gemini.
                if not self.cli_options.get("use_llm"):
                    return None
                return self.cli_options.get("llm_service") or (
                    "marker.services.gemini.GoogleGeminiService"
                )

        class FakePdfConverter:
            def __init__(self, **kwargs: object) -> None:
                fake.converter_kwargs = kwargs
                self.config = cast("dict[str, object]", kwargs["config"])
                self.page_count: object = None

            def __call__(self, path: str) -> object:
                fake.paths.append(path)
                if fake.fail_on_call is not None:
                    raise fake.fail_on_call
                if fake.page_texts is None:
                    self.page_count = fake.page_count
                    return SimpleNamespace(metadata=fake.metadata)
                page = int(str(self.config["page_range"]))
                if page == fake.fail_on_page:
                    raise RuntimeError(f"awaria Markera na stronie {page}")
                fake.rendered_pages.append(page)
                self.page_count = 1
                return SimpleNamespace(
                    metadata={"page_stats": [{"page_id": page}]},
                    markdown=fake.page_texts[page],
                    images=fake.page_images.get(page, {}),
                )

        def create_model_dict(*, load_indra: bool, no_server: bool) -> dict[str, object]:
            fake.model_options = (load_indra, no_server)
            fake.model_dict_calls += 1
            return {"inference_manager": "atrapa"}

        def text_from_rendered(rendered: object) -> tuple[str, str, dict[str, object]]:
            return (
                getattr(rendered, "markdown", fake.markdown),
                "md",
                getattr(rendered, "images", fake.images),
            )

        def convert_if_not_rgb(image: Any) -> Any:
            fake.converted.append(image)
            return image.convert("RGB")

        def shutdown_models(model_dict: dict[str, object]) -> None:
            fake.shutdown_calls.append(model_dict)

        return marker_engine.MarkerApi(
            config_parser=FakeConfigParser,
            pdf_converter=FakePdfConverter,
            create_model_dict=create_model_dict,
            text_from_rendered=text_from_rendered,
            convert_if_not_rgb=convert_if_not_rgb,
            shutdown_models=shutdown_models,
        )


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "doc.pdf"
    path.write_bytes(b"%PDF-1.7\n")
    return path


def _engine(monkeypatch: pytest.MonkeyPatch, fake: FakeMarker, **settings: object) -> MarkerEngine:
    engine = MarkerEngine()
    monkeypatch.setattr(engine, "is_available", lambda: True)
    monkeypatch.setattr(engine, "_configure_torch_device", lambda torch_device: None)
    monkeypatch.setattr(engine, "_configure_worker_env", lambda workers: None)
    monkeypatch.setattr(marker_engine, "get_settings", lambda: _settings(**settings))
    monkeypatch.setattr(engine, "_load_marker_api", fake.api)
    return engine


# ── dostępność: wersja z metadanych, bez importu ─────────────────────────────


@pytest.mark.parametrize("version", ["2.2.1", "2.2.0", "2.10"])
def test_is_available_for_marker_2_2_or_newer(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    def fake_version(package_name: str) -> str:
        assert package_name == "marker-pdf"
        return version

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    assert MarkerEngine().is_available() is True


@pytest.mark.parametrize("version", ["1.10.2", "2.1.9", "2.2rc1", "3.0.0", "nie-wersja"])
def test_is_unavailable_for_marker_older_than_2_2(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    """Marker 1.x (stare API) albo nieczytelne metadane → silnik niedostępny, bez importu."""
    monkeypatch.setattr(importlib.metadata, "version", lambda package_name: version)

    assert MarkerEngine().is_available() is False


def test_is_unavailable_when_marker_package_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_version(package_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(package_name)

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    assert MarkerEngine().is_available() is False


def test_is_available_does_not_import_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.metadata, "version", lambda package_name: "2.2.1")

    def no_import(name: str) -> object:
        raise AssertionError(f"is_available() zaimportował {name}")

    monkeypatch.setattr(marker_engine.importlib, "import_module", no_import)

    assert MarkerEngine().is_available() is True


def test_convert_without_marker_names_marker_extra(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    def fake_version(package_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(package_name)

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    with pytest.raises(RuntimeError, match="uv sync --extra marker") as excinfo:
        MarkerEngine().convert(str(pdf))
    assert "engines-core" not in str(excinfo.value)


def test_convert_with_marker_1x_reports_found_version(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    monkeypatch.setattr(importlib.metadata, "version", lambda package_name: "1.10.2")

    with pytest.raises(RuntimeError, match=r"2\.2.*1\.10\.2"):
        MarkerEngine().convert(str(pdf))


# ── konwersja przez API 2.x ──────────────────────────────────────────────────


def test_convert_uses_marker_2_api_with_fast_mode_by_default(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    result = engine.convert(str(pdf), lang="pl,en")

    assert result.markdown == "# Marker\n\nTekst"
    assert result.engine_used == "Marker"
    assert result.pages == 2
    assert result.metadata == {"title": "Doc", "marker_mode": "fast"}
    assert fake.config == {
        "output_format": "markdown",
        "mode": "fast",
        "use_llm": False,
        "disable_multiprocessing": True,
        "pdftext_workers": 1,
    }
    assert fake.converter_kwargs is not None
    assert fake.converter_kwargs["llm_service"] is None
    assert fake.converter_kwargs["renderer"] == "marker.renderers.markdown.MarkdownRenderer"
    assert fake.converter_kwargs["processor_list"] is None
    assert fake.converter_kwargs["artifact_dict"] == {"inference_manager": "atrapa"}
    assert fake.paths == [str(pdf)]


@pytest.mark.parametrize("mode", ["no_ocr", "fast", "balanced"])
def test_marker_mode_from_settings_is_passed_to_marker(
    monkeypatch: pytest.MonkeyPatch, pdf: Path, mode: str
) -> None:
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake, marker_mode=mode)

    result = engine.convert(str(pdf))

    assert fake.config is not None and fake.config["mode"] == mode
    assert result.metadata["marker_mode"] == mode
    assert fake.model_options == (True, mode != "balanced")


def test_marker_mode_kwarg_overrides_settings(monkeypatch: pytest.MonkeyPatch, pdf: Path) -> None:
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake, marker_mode="balanced")

    engine.convert(str(pdf), marker_mode="NO_OCR")

    assert fake.config is not None and fake.config["mode"] == "no_ocr"
    assert "marker_mode" not in fake.config


@pytest.mark.parametrize("mode", ["fast", "no_ocr"])
def test_raw_kwargs_cannot_override_validated_mode_or_llm(
    monkeypatch: pytest.MonkeyPatch, pdf: Path, mode: str
) -> None:
    """`mode`/`use_llm`/`llm_service` z kwargs nie omijają walidacji ani `no_server`."""
    warnings: list[str] = []
    monkeypatch.setattr(marker_engine.logger, "warning", lambda message: warnings.append(message))
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake, marker_mode=mode)

    engine.convert(
        str(pdf), mode="vllm", output_format="json", disable_multiprocessing=False, force_ocr=True
    )

    assert fake.config is not None
    assert fake.config["mode"] == mode
    assert fake.config["output_format"] == "markdown"
    assert fake.config["disable_multiprocessing"] is True
    assert fake.config["force_ocr"] is True
    assert fake.model_options == (True, True)
    assert any("mode" in message for message in warnings)


@pytest.mark.parametrize("mode", ["vllm", "surya", "accurate", "auto", "indra", ""])
def test_unsupported_marker_mode_fails_before_loading_models(
    monkeypatch: pytest.MonkeyPatch, pdf: Path, mode: str
) -> None:
    """Tylko no_ocr/fast/balanced; `vllm` (pełny VLM na każdej stronie) nie jest udostępniany."""
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    with pytest.raises(ValueError, match="no_ocr, fast, balanced"):
        engine.convert(str(pdf), marker_mode=mode)
    assert fake.model_dict_calls == 0


def test_balanced_mode_logs_local_inference_server(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(marker_engine.logger, "info", lambda message: messages.append(message))
    monkeypatch.delenv("SURYA_INFERENCE_URL", raising=False)
    engine = _engine(monkeypatch, FakeMarker(), marker_mode="balanced")

    engine.convert(str(pdf))

    assert any("serwer inferencji Surya" in message for message in messages)


def test_balanced_mode_with_inference_url_does_not_log_the_address(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(marker_engine.logger, "info", lambda message: messages.append(message))
    monkeypatch.setenv("SURYA_INFERENCE_URL", "http://prywatny-serwer:8000/v1")
    engine = _engine(monkeypatch, FakeMarker(), marker_mode="balanced")

    engine.convert(str(pdf))

    joined = "\n".join(messages)
    assert "SURYA_INFERENCE_URL" in joined
    assert "prywatny-serwer" not in joined


def test_language_is_not_passed_to_marker_2(monkeypatch: pytest.MonkeyPatch, pdf: Path) -> None:
    """Marker 2.x nie ma opcji ``languages`` (VLM Surya jest wielojęzyczny)."""
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    engine.convert(str(pdf), lang="pol+eng")

    assert fake.config is not None
    assert "languages" not in fake.config and "lang" not in fake.config


def test_pipeline_options_are_not_forwarded_to_marker_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf: Path
) -> None:
    """Scan Pipeline podaje dpi/batch_size/output_dir/should_cancel — to nie są opcje Markera."""
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    engine.convert(
        str(pdf),
        output_dir=str(tmp_path / "work"),
        dpi=400,
        batch_size=20,
        should_cancel=lambda: False,
        allow_empty=True,
        page_range="0",
    )

    assert fake.config is not None
    for key in ("output_dir", "dpi", "batch_size", "should_cancel", "allow_empty"):
        assert key not in fake.config
    assert fake.config["page_range"] == "0"  # opcje Markera przechodzą bez zmian


def test_models_are_shut_down_after_conversion(monkeypatch: pytest.MonkeyPatch, pdf: Path) -> None:
    """Serwer inferencji uruchomiony przez Markera (tryb balanced) jest zatrzymywany."""
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    engine.convert(str(pdf))

    assert fake.shutdown_calls == [{"inference_manager": "atrapa"}]


def test_models_are_shut_down_when_conversion_fails(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    fake = FakeMarker(fail_on_call=RuntimeError("awaria Markera"))
    engine = _engine(monkeypatch, fake)

    with pytest.raises(RuntimeError, match="awaria Markera"):
        engine.convert(str(pdf))
    assert fake.shutdown_calls == [{"inference_manager": "atrapa"}]


# ── LLM: bez cichej chmury ───────────────────────────────────────────────────


def test_use_llm_without_explicit_service_never_falls_back_to_gemini(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    """Domyślna usługa LLM Markera to chmurowe Gemini — adapter jej nie włącza po cichu."""
    warnings: list[str] = []
    monkeypatch.setattr(marker_engine.logger, "warning", lambda message: warnings.append(message))
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    result = engine.convert(str(pdf), use_llm=True)

    assert fake.config is not None and fake.config["use_llm"] is False
    assert "llm_service" not in fake.config
    assert fake.converter_kwargs is not None and fake.converter_kwargs["llm_service"] is None
    assert any("llm_service" in message for message in warnings)
    assert any("llm_service" in message for message in result.warnings)


def test_use_llm_with_explicit_service_is_passed_to_marker(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)
    service = "marker.services.ollama.OllamaService"

    engine.convert(str(pdf), use_llm=True, llm_service=service)

    assert fake.config is not None
    assert fake.config["use_llm"] is True and fake.config["llm_service"] == service
    assert fake.converter_kwargs is not None and fake.converter_kwargs["llm_service"] == service


def test_llm_service_without_use_llm_is_ignored(monkeypatch: pytest.MonkeyPatch, pdf: Path) -> None:
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    engine.convert(str(pdf), llm_service="marker.services.claude.ClaudeService")

    assert fake.config is not None and fake.config["use_llm"] is False
    assert "llm_service" not in fake.config
    assert fake.converter_kwargs is not None and fake.converter_kwargs["llm_service"] is None


# ── liczba stron: bez PyMuPDF ────────────────────────────────────────────────


def test_page_count_falls_back_to_pypdf_without_pymupdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dodatek ``marker`` nie instaluje PyMuPDF — liczba stron z pypdf (zależność główna)."""
    fake = FakeMarker(page_count=None)
    engine = _engine(monkeypatch, fake)

    def no_pymupdf(name: str) -> object:
        raise AssertionError(f"adapter Markera zaimportował {name}")

    monkeypatch.setattr(marker_engine.importlib, "import_module", no_pymupdf)

    result = engine.convert(str(_FIXTURES / "test_text_1page.pdf"))

    assert result.pages == 1


def test_page_count_prefers_marker_converter_count(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    engine = _engine(monkeypatch, FakeMarker(page_count=7))

    assert engine.convert(str(pdf)).pages == 7


# ── obrazy ───────────────────────────────────────────────────────────────────


def test_convert_saves_marker_inline_images_as_png_and_rewrites_refs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf: Path
) -> None:
    """Obrazy Markera (.jpeg z treścią PNG) zapisujemy jako .png i przepisujemy referencje."""
    pil_image: Any = pytest.importorskip("PIL.Image")
    image = pil_image.new("RGBA", (12, 10), color=(255, 0, 0, 128))
    nested_image = pil_image.new("RGB", (8, 8), color=(0, 255, 0))
    fake = FakeMarker(
        markdown="![](x.jpeg)\n\n![](sub/y.jpeg)\n",
        images={"x.jpeg": image, "sub/y.jpeg": nested_image},
    )
    engine = _engine(monkeypatch, fake)
    output_path = tmp_path / "out" / "doc.md"

    result = engine.convert(str(pdf), output_path=str(output_path))

    assert result.markdown == "![](x.png)\n\n![](sub/y.png)\n"
    assert (tmp_path / "out" / "x.png").is_file()
    assert (tmp_path / "out" / "sub" / "y.png").is_file()
    assert not (tmp_path / "out" / "x.jpeg").exists()
    assert fake.converted == [image, nested_image]


def test_images_go_to_output_dir_when_no_output_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf: Path
) -> None:
    """W Scan Pipeline (tylko ``output_dir``) obrazy nie lądują obok źródłowego PDF-a."""
    pil_image: Any = pytest.importorskip("PIL.Image")
    fake = FakeMarker(markdown="![](a.jpeg)", images={"a.jpeg": pil_image.new("RGB", (4, 4))})
    engine = _engine(monkeypatch, fake)
    work = tmp_path / "work"

    engine.convert(str(pdf), output_dir=str(work))

    assert (work / "a.png").is_file()
    assert not (pdf.parent / "a.png").exists()


def test_absolute_or_parent_image_names_are_never_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf: Path
) -> None:
    """Nazwa obrazu z Markera nie może wskazać pliku poza katalogiem wyniku."""
    pil_image: Any = pytest.importorskip("PIL.Image")
    outside = tmp_path / "poza.jpeg"
    fake = FakeMarker(
        markdown=f"![]({outside})\n\n![](../ucieczka.jpeg)\n\n![](ok.jpeg)",
        images={
            str(outside): pil_image.new("RGB", (4, 4)),
            "../ucieczka.jpeg": pil_image.new("RGB", (4, 4)),
            "ok.jpeg": pil_image.new("RGB", (4, 4)),
        },
    )
    engine = _engine(monkeypatch, fake)
    out = tmp_path / "out" / "doc.md"

    result = engine.convert(str(pdf), output_path=str(out))

    assert (tmp_path / "out" / "ok.png").is_file()
    assert not outside.with_suffix(".png").exists()
    assert not (tmp_path / "ucieczka.png").exists()
    assert "![](ok.png)" in result.markdown


# ── strona po stronie (Scan Pipeline: should_cancel) ─────────────────────────


def _blank_pdf(path: Path, pages: int) -> Path:
    """Prawdziwy PDF z ``pages`` pustymi stronami — liczba stron dla pypdf."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    with path.open("wb") as stream:
        writer.write(stream)
    return path


@pytest.fixture
def pdf3(tmp_path: Path) -> Path:
    return _blank_pdf(tmp_path / "trzy.pdf", 3)


THREE_PAGES = {0: "Pierwsza strona.", 1: "", 2: "Trzecia strona, dłuższa od pierwszej."}


def test_scan_call_returns_one_markdown_per_page_including_blanks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    """Granice stron z przebiegu (także pusta strona 2), a nie zgadywanie po separatorze."""
    fake = FakeMarker(page_texts=THREE_PAGES)
    engine = _engine(monkeypatch, fake)

    result = engine.convert(str(pdf3), output_dir=str(tmp_path / "work"), should_cancel=None)

    assert result.page_markdowns == [THREE_PAGES[0], "", THREE_PAGES[2]]
    assert result.pages == 3
    assert fake.rendered_pages == [0, 1, 2]
    assert [config["page_range"] for config in fake.configs] == ["0", "1", "2"]
    assert result.markdown == f"{THREE_PAGES[0]}\n\n{THREE_PAGES[2]}"
    assert result.metadata["marker_mode"] == "fast"


def test_scan_call_loads_models_once_and_releases_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    fake = FakeMarker(page_texts=THREE_PAGES)
    engine = _engine(monkeypatch, fake)

    engine.convert(str(pdf3), output_dir=str(tmp_path / "work"), should_cancel=lambda: False)

    assert fake.model_dict_calls == 1
    assert fake.converter_kwargs is not None
    assert fake.converter_kwargs["artifact_dict"] == {"inference_manager": "atrapa"}
    assert fake.shutdown_calls == [{"inference_manager": "atrapa"}]


def test_scan_call_already_cancelled_loads_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    fake = FakeMarker(page_texts=THREE_PAGES)
    engine = _engine(monkeypatch, fake)

    with pytest.raises(ConversionCancelled):
        engine.convert(str(pdf3), output_dir=str(tmp_path / "work"), should_cancel=lambda: True)

    assert fake.api_loads == 0
    assert fake.model_dict_calls == 0
    assert fake.rendered_pages == []
    assert fake.shutdown_calls == []


def test_scan_call_cancelled_after_first_page_stops_and_releases_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    fake = FakeMarker(page_texts=THREE_PAGES)
    engine = _engine(monkeypatch, fake)

    with pytest.raises(ConversionCancelled):
        engine.convert(
            str(pdf3),
            output_dir=str(tmp_path / "work"),
            should_cancel=lambda: bool(fake.rendered_pages),
        )

    assert fake.rendered_pages == [0]
    assert fake.model_dict_calls == 1
    assert fake.shutdown_calls == [{"inference_manager": "atrapa"}]


def test_queue_cancels_marker_between_pages_without_passing_callback_or_enabling_llm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue(pdf3, {"engine": "marker"})

    class CancelAfterPage(dict[int, str]):
        def __getitem__(self, page: int) -> str:
            store.cancel(job.id)
            return super().__getitem__(page)

    fake = FakeMarker(page_texts=CancelAfterPage(THREE_PAGES))
    engine = _engine(monkeypatch, fake)
    runner = ConversionRunner(tmp_path / "out", engines=lambda: [engine], default_lang="pol")
    with Worker(store, runner) as worker:
        result = worker.run_once()

    assert result is not None and result.state is JobState.CANCELLED
    assert fake.rendered_pages == [0]
    assert "should_cancel" not in fake.configs[0]
    assert fake.configs[0]["use_llm"] is False
    assert fake.converter_kwargs is not None and fake.converter_kwargs["llm_service"] is None


def test_scan_call_failure_on_a_page_releases_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    fake = FakeMarker(page_texts=THREE_PAGES, fail_on_page=1)
    engine = _engine(monkeypatch, fake)

    with pytest.raises(RuntimeError, match="stronie 1"):
        engine.convert(str(pdf3), output_dir=str(tmp_path / "work"), should_cancel=None)

    assert fake.rendered_pages == [0]
    assert fake.shutdown_calls == [{"inference_manager": "atrapa"}]


@pytest.mark.parametrize(
    ("settings", "options", "expected"),
    [
        ({"marker_max_pages": 2}, {}, [0, 1]),
        ({}, {"page_range": "2,0"}, [0, 2]),
        ({}, {"page_range": "0-9"}, [0, 1, 2]),
        ({"marker_max_pages": 1}, {"page_range": "1-2"}, [1]),
    ],
    ids=["limit", "page_range", "zakres-poza-dokumentem", "limit-i-zakres"],
)
def test_scan_call_respects_page_limit_and_page_range(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pdf3: Path,
    settings: dict[str, object],
    options: dict[str, object],
    expected: list[int],
) -> None:
    fake = FakeMarker(page_texts=THREE_PAGES)
    engine = _engine(monkeypatch, fake, **settings)

    result = engine.convert(
        str(pdf3), output_dir=str(tmp_path / "work"), should_cancel=None, **options
    )

    assert fake.rendered_pages == expected
    assert result.page_markdowns == [THREE_PAGES[page] for page in expected]
    assert result.pages == len(expected)


def test_direct_convert_stays_one_whole_document_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    """Bez ``should_cancel`` (CLI/GUI convert) Marker dostaje cały dokument jednym przebiegiem."""
    fake = FakeMarker(page_count=3)
    engine = _engine(monkeypatch, fake)

    result = engine.convert(str(pdf3), output_path=str(tmp_path / "out.md"))

    assert result.page_markdowns is None
    assert len(fake.paths) == 1
    assert len(fake.configs) == 1
    assert "page_range" not in fake.configs[0]
    assert result.pages == 3


def test_scan_call_saves_page_images_under_images_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf3: Path
) -> None:
    """Ilustracje stron trafiają do ``<output_dir>/images`` z odnośnikiem względnym."""
    pil_image: Any = pytest.importorskip("PIL.Image")
    picture = pil_image.new("RGB", (6, 4), color=(0, 0, 255))
    fake = FakeMarker(
        page_texts={0: "![](_page_0_Picture_1.jpeg)\n\nPodpis.", 1: "", 2: "Koniec."},
        page_images={0: {"_page_0_Picture_1.jpeg": picture}},
    )
    engine = _engine(monkeypatch, fake)
    work = tmp_path / "work"

    result = engine.convert(str(pdf3), output_dir=str(work), should_cancel=None)

    assert result.page_markdowns is not None
    assert result.page_markdowns[0] == "![](images/_page_0_Picture_1.png)\n\nPodpis."
    saved = work / "images" / "_page_0_Picture_1.png"
    with pil_image.open(saved) as image:
        assert image.format == "PNG"
        assert image.size == (6, 4)


def test_scan_call_on_unreadable_pdf_falls_back_to_one_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf: Path
) -> None:
    """Gdy pypdf nie poda liczby stron, jeden przebieg Markera — granice stron nieznane."""
    fake = FakeMarker()
    engine = _engine(monkeypatch, fake)

    result = engine.convert(str(pdf), output_dir=str(tmp_path / "work"), should_cancel=None)

    assert result.page_markdowns is None
    assert len(fake.paths) == 1


# ── limity stron i pomocnicze ────────────────────────────────────────────────


def test_default_converts_whole_document_no_page_range(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    fake = FakeMarker()
    _engine(monkeypatch, fake, marker_max_pages=0).convert(str(pdf))
    assert fake.config is not None and "page_range" not in fake.config


def test_explicit_max_pages_limits_page_range(monkeypatch: pytest.MonkeyPatch, pdf: Path) -> None:
    fake = FakeMarker()
    _engine(monkeypatch, fake, marker_max_pages=3).convert(str(pdf))
    assert fake.config is not None and fake.config["page_range"] == "0-2"


def test_marker_helper_methods_parse_limits_and_metadata() -> None:
    engine = MarkerEngine()

    assert engine._limited_page_range(None, 1) == "0"
    assert engine._limited_page_range("", 3) == "0-2"
    assert engine._limited_page_range("0-5,2", 3) == "0,1,2"
    assert engine._limited_page_range(range(5), 2) == "0,1"
    assert engine._limited_page_range({"3", "1"}, 5) == "1,3"
    assert engine._limited_page_range(object(), 2) is not None
    assert engine._coerce_positive_int("0", default=7) == 1
    assert engine._coerce_positive_int("bad", default=7) == 7
    assert engine._coerce_optional_positive_int("3") == 3
    assert engine._coerce_optional_positive_int("-1") is None
    assert engine._extract_metadata(SimpleNamespace(metadata={"a": 1})) == {"a": 1}
    assert engine._extract_metadata(SimpleNamespace(metadata=["bad"])) == {}


# ── środowisko przed importem Markera ────────────────────────────────────────


def test_marker_torch_device_sets_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TORCH_DEVICE", raising=False)

    MarkerEngine()._configure_marker_env(_settings(marker_torch_device="cuda"))

    assert os.environ["TORCH_DEVICE"] == "cuda"


def test_marker_1x_batch_settings_are_ignored_with_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batche modeli Surya 0.17 (Marker 1.x) nie istnieją w Markerze 2.x — bez zmiennych env."""
    for key in (
        "RECOGNITION_BATCH_SIZE",
        "DETECTOR_BATCH_SIZE",
        "LAYOUT_BATCH_SIZE",
        "TABLE_REC_BATCH_SIZE",
    ):
        monkeypatch.delenv(key, raising=False)
    warnings: list[str] = []
    monkeypatch.setattr(marker_engine.logger, "warning", lambda message: warnings.append(message))

    MarkerEngine()._configure_marker_env(
        _settings(marker_recognition_batch_size=64, marker_layout_batch_size=16)
    )

    for key in (
        "RECOGNITION_BATCH_SIZE",
        "DETECTOR_BATCH_SIZE",
        "LAYOUT_BATCH_SIZE",
        "TABLE_REC_BATCH_SIZE",
    ):
        assert key not in os.environ
    assert len(warnings) == 1
    assert "marker_recognition_batch_size" in warnings[0]
    assert "marker_layout_batch_size" in warnings[0]


def test_configure_worker_env_sets_worker_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PDFTEXT_WORKERS", raising=False)
    monkeypatch.delenv("NUM_WORKERS", raising=False)

    MarkerEngine()._configure_worker_env(2)

    assert os.environ["PDFTEXT_WORKERS"] == "2"
    assert os.environ["NUM_WORKERS"] == "2"


def test_configure_torch_device_respects_existing_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TORCH_DEVICE", "cuda")

    MarkerEngine()._configure_torch_device("cpu")

    assert os.environ["TORCH_DEVICE"] == "cuda"


def test_configure_torch_device_uses_explicit_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TORCH_DEVICE", raising=False)

    MarkerEngine()._configure_torch_device("cpu")

    assert os.environ["TORCH_DEVICE"] == "cpu"


def test_configure_torch_device_falls_back_to_cpu_without_torch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Marker 2.x nie wymaga torcha — jego brak przy `auto` oznacza CPU."""
    monkeypatch.delenv("TORCH_DEVICE", raising=False)

    def fake_import_module(name: str) -> object:
        assert name == "torch"
        raise ModuleNotFoundError("No module named 'torch'")

    monkeypatch.setattr(marker_engine.importlib, "import_module", fake_import_module)

    MarkerEngine()._configure_torch_device(None)

    assert os.environ["TORCH_DEVICE"] == "cpu"


def test_configure_torch_device_forces_cpu_for_unsupported_cuda(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TORCH_DEVICE", raising=False)

    class FakeCuda:
        @staticmethod
        def is_available() -> bool:
            return True

        @staticmethod
        def get_device_capability(_index: int) -> tuple[int, int]:
            return (6, 1)

        @staticmethod
        def get_arch_list() -> list[str]:
            return ["sm_75", "sm_86"]

    monkeypatch.setattr(
        marker_engine.importlib, "import_module", lambda name: SimpleNamespace(cuda=FakeCuda())
    )

    MarkerEngine()._configure_torch_device(None)

    assert os.environ["TORCH_DEVICE"] == "cpu"


def test_load_marker_api_returns_expected_objects(monkeypatch: pytest.MonkeyPatch) -> None:
    modules = {
        "marker.config.parser": SimpleNamespace(ConfigParser=object()),
        "marker.converters.pdf": SimpleNamespace(PdfConverter=object()),
        "marker.models": SimpleNamespace(create_model_dict=object(), shutdown_models=object()),
        "marker.output": SimpleNamespace(text_from_rendered=object(), convert_if_not_rgb=object()),
    }
    monkeypatch.setattr(marker_engine.importlib, "import_module", lambda name: modules[name])

    api = MarkerEngine()._load_marker_api()

    assert api.config_parser is modules["marker.config.parser"].ConfigParser
    assert api.pdf_converter is modules["marker.converters.pdf"].PdfConverter
    assert api.create_model_dict is modules["marker.models"].create_model_dict
    assert api.shutdown_models is modules["marker.models"].shutdown_models
    assert api.text_from_rendered is modules["marker.output"].text_from_rendered
    assert api.convert_if_not_rgb is modules["marker.output"].convert_if_not_rgb


# ── pakiet: dodatek `marker`, poza `engines-core` ────────────────────────────


def _extras() -> dict[str, list[str]]:
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras: dict[str, list[str]] = data["project"]["optional-dependencies"]
    return extras


def _names(deps: list[str]) -> set[str]:
    import re

    return {re.split(r"[<>=!~\[; ]", dep, maxsplit=1)[0].lower() for dep in deps}


def test_engines_core_does_not_contain_marker_or_surya() -> None:
    names = _names(_extras()["engines-core"])
    assert "marker-pdf" not in names
    assert "surya-ocr" not in names


def test_marker_extra_requires_marker_2_2() -> None:
    (spec,) = [dep for dep in _extras()["marker"] if dep.lower().startswith("marker-pdf")]
    assert ">=2.2" in spec
    assert "<2" not in spec.replace("<2.", "")  # stary pin `<2` usunięty
    assert spec.split(">=")[1].split(",")[0] == marker_engine.MIN_MARKER


def test_no_extra_pins_standalone_surya() -> None:
    for name, deps in _extras().items():
        assert "surya-ocr" not in _names(deps), f"dodatek {name} instaluje samodzielną Surya"
