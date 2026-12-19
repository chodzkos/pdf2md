"""Testy jednostkowe adaptera Docling bez uruchamiania konwersji ML."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from pdf2md.engines import docling_engine
from pdf2md.engines.docling_engine import DoclingEngine

TEXT_PDF = Path(__file__).resolve().parents[1] / "fixtures" / "test_text_1page.pdf"


class _FakeAcceleratorDevice(StrEnum):
    AUTO = "auto"
    CPU = "cpu"
    CUDA = "cuda"


class _FakeAcceleratorOptions:
    def __init__(self, device: _FakeAcceleratorDevice, num_threads: int = 4) -> None:
        self.device = device
        self.num_threads = num_threads


class _FakeOcrOptions:
    """Atrapa `OcrOptions` z Docling 2.159: `lang` to lista kodów (natywne albo `iso:`)."""

    kind: ClassVar[str] = ""
    default_lang: ClassVar[list[str]] = []

    def __init__(self, **kwargs: object) -> None:
        self.lang: list[str] = list(self.default_lang)
        self.init_kwargs = dict(kwargs)
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeOcrAutoOptions(_FakeOcrOptions):
    kind = "auto"


class _FakeRapidOcrOptions(_FakeOcrOptions):
    kind = "rapidocr"
    default_lang: ClassVar[list[str]] = ["ch"]


class _FakeEasyOcrOptions(_FakeOcrOptions):
    kind = "easyocr"
    default_lang: ClassVar[list[str]] = ["en", "es", "fr", "de"]


class _FakeTesseractCliOcrOptions(_FakeOcrOptions):
    kind = "tesseract"
    default_lang: ClassVar[list[str]] = ["eng", "spa", "fra", "deu"]


class _FakeTesseractOcrOptions(_FakeOcrOptions):
    kind = "tesserocr"
    default_lang: ClassVar[list[str]] = ["eng", "spa", "fra", "deu"]


class _FakePdfPipelineOptions:
    def __init__(self) -> None:
        self.accelerator_options: _FakeAcceleratorOptions | None = None
        self.generate_page_images = False
        self.generate_picture_images = False
        self.images_scale = 1.0
        self.do_ocr = True
        self.ocr_options: _FakeOcrOptions = _FakeOcrAutoOptions()


class _FakeAutoInlineVlmEngineOptions:
    engine_type = "auto_inline"


class _FakeVlmConvertOptions:
    def __init__(self, preset_id: str, engine_options: object | None) -> None:
        self.preset_id = preset_id
        self.engine_options = engine_options

    @classmethod
    def from_preset(
        cls, preset_id: str, engine_options: object | None = None
    ) -> _FakeVlmConvertOptions:
        return cls(preset_id, engine_options)


class _FakeVlmPipelineOptions:
    """Atrapa `VlmPipelineOptions`: bez OCR i bez opcji tabel (tak jak w Doclingu)."""

    def __init__(self, **kwargs: object) -> None:
        self.accelerator_options: _FakeAcceleratorOptions | None = None
        self.generate_page_images = True
        self.generate_picture_images = False
        self.images_scale = 1.0
        self.force_backend_text = False
        self.enable_remote_services = False
        self.vlm_options: object | None = None
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeVlmPipeline:
    """Atrapa klasy pipeline'u VLM — nigdy nie ładuje modelu."""


class _FakePdfFormatOption:
    def __init__(self, pipeline_options: object, pipeline_cls: object | None = None) -> None:
        self.pipeline_options = pipeline_options
        self.pipeline_cls = pipeline_cls


class _FakeDocumentConverter:
    built_devices: ClassVar[list[_FakeAcceleratorDevice]] = []
    built_pipeline_options: ClassVar[list[Any]] = []
    built_format_options: ClassVar[list[dict[object, _FakePdfFormatOption]]] = []
    document: ClassVar[object | None] = None

    def __init__(self, format_options: dict[object, _FakePdfFormatOption]) -> None:
        option = next(iter(format_options.values()))
        accelerator_options = option.pipeline_options.accelerator_options
        assert accelerator_options is not None
        self.built_devices.append(accelerator_options.device)
        self.built_pipeline_options.append(option.pipeline_options)
        self.built_format_options.append(format_options)

    def convert(self, _pdf_path: str, **_kwargs: object) -> object:
        if self.document is not None:
            return SimpleNamespace(document=self.document)
        document = SimpleNamespace(
            pages=[object()],
            export_to_markdown=lambda: "# Docling",
        )
        return SimpleNamespace(document=document)


def _fake_settings(ocr_engine: str = "auto", pipeline: str = "standard") -> SimpleNamespace:
    return SimpleNamespace(docling_ocr_engine=ocr_engine, docling_pipeline=pipeline)


def _install_fake_docling(
    monkeypatch: pytest.MonkeyPatch,
    cuda_is_usable: bool,
    settings: SimpleNamespace | None = None,
    *,
    use_real_settings: bool = False,
) -> None:
    """Podmienia moduły Doclinga na atrapy; z ``use_real_settings`` adapter czyta config."""
    _FakeDocumentConverter.built_devices = []
    _FakeDocumentConverter.built_pipeline_options = []
    _FakeDocumentConverter.built_format_options = []
    _FakeDocumentConverter.document = None
    image_ref_mode = SimpleNamespace(REFERENCED="referenced")

    modules = {
        "docling.document_converter": SimpleNamespace(
            DocumentConverter=_FakeDocumentConverter,
            PdfFormatOption=_FakePdfFormatOption,
        ),
        "docling.datamodel.base_models": SimpleNamespace(InputFormat=SimpleNamespace(PDF="pdf")),
        "docling.datamodel.pipeline_options": SimpleNamespace(
            PdfPipelineOptions=_FakePdfPipelineOptions,
            OcrAutoOptions=_FakeOcrAutoOptions,
            RapidOcrOptions=_FakeRapidOcrOptions,
            EasyOcrOptions=_FakeEasyOcrOptions,
            TesseractCliOcrOptions=_FakeTesseractCliOcrOptions,
            TesseractOcrOptions=_FakeTesseractOcrOptions,
            VlmPipelineOptions=_FakeVlmPipelineOptions,
            VlmConvertOptions=_FakeVlmConvertOptions,
        ),
        "docling.datamodel.vlm_engine_options": SimpleNamespace(
            AutoInlineVlmEngineOptions=_FakeAutoInlineVlmEngineOptions,
        ),
        "docling.pipeline.vlm_pipeline": SimpleNamespace(VlmPipeline=_FakeVlmPipeline),
        "docling.datamodel.accelerator_options": SimpleNamespace(
            AcceleratorDevice=_FakeAcceleratorDevice,
            AcceleratorOptions=_FakeAcceleratorOptions,
        ),
        "docling_core.types.doc.base": SimpleNamespace(ImageRefMode=image_ref_mode),
    }

    def fake_import_module(name: str) -> Any:
        if name in modules:
            return modules[name]
        raise AssertionError(f"Nieoczekiwany import: {name}")

    monkeypatch.setattr("importlib.import_module", fake_import_module)
    monkeypatch.setattr(docling_engine, "cuda_usable", lambda: cuda_is_usable)
    monkeypatch.setattr(DoclingEngine, "is_available", lambda _self: True)
    # Binarka Tesseracta jest opcjonalna — testy nie zależą od tego, co ma maszyna.
    monkeypatch.setattr(docling_engine, "_which", lambda cmd: f"/usr/bin/{cmd}", raising=False)
    if not use_real_settings:
        chosen = settings or _fake_settings()
        monkeypatch.setattr(docling_engine, "get_settings", lambda: chosen)


@pytest.mark.parametrize(
    ("device", "cuda_is_usable", "expected"),
    [
        ("auto", True, _FakeAcceleratorDevice.CUDA),
        ("auto", False, _FakeAcceleratorDevice.CPU),
        ("cpu", False, _FakeAcceleratorDevice.CPU),
        ("cuda", True, _FakeAcceleratorDevice.CUDA),
        ("cuda", False, _FakeAcceleratorDevice.CPU),
    ],
)
def test_docling_builds_accelerator_device(
    monkeypatch: pytest.MonkeyPatch,
    device: str,
    cuda_is_usable: bool,
    expected: _FakeAcceleratorDevice,
) -> None:
    """DoclingEngine mapuje wybór device na używalny AcceleratorDevice."""
    _install_fake_docling(monkeypatch, cuda_is_usable=cuda_is_usable)

    result = DoclingEngine().convert("doc.pdf", device=device)

    assert result.markdown == "# Docling"
    assert _FakeDocumentConverter.built_devices == [expected]


def test_docling_cuda_falls_back_to_cpu_when_gpu_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """device='cuda' bez używalnej CUDA buduje AcceleratorOptions dla CPU."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    result = DoclingEngine().convert("doc.pdf", device="cuda")

    assert result.markdown == "# Docling"
    assert _FakeDocumentConverter.built_devices == [_FakeAcceleratorDevice.CPU]


def test_docling_default_device_is_auto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Brak parametru device używa domyślnego auto i wybiera CPU, gdy CUDA nieużywalna."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    result = DoclingEngine().convert("doc.pdf")

    assert result.markdown == "# Docling"
    assert _FakeDocumentConverter.built_devices == [_FakeAcceleratorDevice.CPU]


def test_docling_enables_picture_images_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Docling generuje obrazy figur, ale nie zrzuty całych stron."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    DoclingEngine().convert("doc.pdf")

    pipeline_options = _FakeDocumentConverter.built_pipeline_options[0]
    assert pipeline_options.generate_picture_images is True
    assert pipeline_options.generate_page_images is False
    assert pipeline_options.images_scale == 2.0


def test_docling_allows_overriding_picture_image_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Użytkownik może nadal nadpisać opcje pipeline przez kwargs."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    DoclingEngine().convert("doc.pdf", generate_picture_images=False, images_scale=1.0)

    pipeline_options = _FakeDocumentConverter.built_pipeline_options[0]
    assert pipeline_options.generate_picture_images is False
    assert pipeline_options.images_scale == 1.0


def test_docling_saves_markdown_with_referenced_images_when_output_path_known(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ze ścieżką wyniku Docling zapisuje artefakty i zwraca zapisany Markdown."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    output_path = tmp_path / "out" / "doc.md"
    calls: dict[str, object] = {}

    def save_as_markdown(
        filename: str | Path,
        *,
        artifacts_dir: Path | None = None,
        image_mode: object | None = None,
    ) -> None:
        calls["filename"] = Path(filename)
        calls["artifacts_dir"] = artifacts_dir
        calls["image_mode"] = image_mode
        assert artifacts_dir is not None
        artifact_dir = Path(filename).parent / artifacts_dir
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / "image_0.png").write_bytes(b"png")
        absolute_ref = (artifact_dir / "image_0.png").resolve().as_posix()
        Path(filename).write_text(f"![]({absolute_ref})\n", encoding="utf-8")

    document = SimpleNamespace(
        pages=[object()],
        export_to_markdown=lambda: pytest.fail("fallback export_to_markdown should not run"),
        save_as_markdown=save_as_markdown,
    )
    _FakeDocumentConverter.document = document

    result = DoclingEngine().convert("doc.pdf", output_path=str(output_path))

    assert result.markdown == "![](doc_artifacts/image_0.png)\n"
    # E02: Docling pisze do katalogu tymczasowego obok celu (ta sama nazwa pliku i katalogu
    # artefaktów), nigdy wprost pod ścieżkę wyniku; adapter zatwierdza niepusty wynik sam.
    staged_filename = calls.pop("filename")
    assert isinstance(staged_filename, Path)
    assert staged_filename.name == output_path.name
    assert staged_filename.parent.parent == output_path.parent
    assert staged_filename != output_path
    assert calls == {
        "artifacts_dir": Path("doc_artifacts"),
        "image_mode": "referenced",
    }
    assert (tmp_path / "out" / "doc_artifacts" / "image_0.png").read_bytes() == b"png"
    # Kontrakt wywołania bezpośredniego: plik wyniku istnieje (zapisany atomowo, już z
    # odwołaniami względnymi), a po katalogu tymczasowym nie ma śladu.
    assert output_path.read_text(encoding="utf-8") == "![](doc_artifacts/image_0.png)\n"
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["doc.md", "doc_artifacts"]


def test_docling_falls_back_to_export_to_markdown_without_output_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bez ścieżki wyniku Docling zachowuje stare zachowanie bez zapisu artefaktów."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    calls = {"export": 0}

    def export_to_markdown() -> str:
        calls["export"] += 1
        return "# Placeholder"

    document = SimpleNamespace(
        pages=[object()],
        export_to_markdown=export_to_markdown,
        save_as_markdown=lambda *args, **kwargs: pytest.fail("save_as_markdown should not run"),
    )
    _FakeDocumentConverter.document = document

    result = DoclingEngine().convert("doc.pdf")

    assert result.markdown == "# Placeholder"
    assert calls["export"] == 1


# --- E11: język OCR, wybór silnika OCR Doclinga i pipeline VLM ------------------------------


def _built_ocr_options() -> _FakeOcrOptions:
    pipeline_options = _FakeDocumentConverter.built_pipeline_options[0]
    assert isinstance(pipeline_options, _FakePdfPipelineOptions)
    return pipeline_options.ocr_options


def test_docling_passes_polish_to_default_auto_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pol+eng` trafia do OCR Doclinga jako tagi BCP-47 (auto wybiera silnik sam)."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    DoclingEngine().convert("doc.pdf", lang="pol+eng")

    ocr_options = _built_ocr_options()
    assert isinstance(ocr_options, _FakeOcrAutoOptions)
    assert ocr_options.lang == ["iso:pl", "iso:en"]


@pytest.mark.parametrize(
    ("ocr_engine", "options_cls", "expected_lang"),
    [
        ("auto", _FakeOcrAutoOptions, ["iso:pl", "iso:en"]),
        ("easyocr", _FakeEasyOcrOptions, ["pl", "en"]),
        ("tesseract_cli", _FakeTesseractCliOcrOptions, ["pol", "eng"]),
        ("tesserocr", _FakeTesseractOcrOptions, ["pol", "eng"]),
        # RapidOCR czyta jeden język naraz: model pisma łacińskiego obejmuje pl i en.
        ("rapidocr", _FakeRapidOcrOptions, ["latin"]),
    ],
)
def test_docling_maps_pol_eng_to_selected_ocr_engine_format(
    monkeypatch: pytest.MonkeyPatch,
    ocr_engine: str,
    options_cls: type[_FakeOcrOptions],
    expected_lang: list[str],
) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings(ocr_engine))

    DoclingEngine().convert("doc.pdf", lang="pol+eng")

    ocr_options = _built_ocr_options()
    assert type(ocr_options) is options_cls
    assert ocr_options.lang == expected_lang


def test_docling_rapidocr_single_language_uses_iso_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings("rapidocr"))

    DoclingEngine().convert("doc.pdf", lang="pol")

    assert _built_ocr_options().lang == ["iso:pl"]


def test_docling_accepts_two_letter_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_docling(
        monkeypatch, cuda_is_usable=False, settings=_fake_settings("tesseract_cli")
    )

    DoclingEngine().convert("doc.pdf", lang="pl+en")

    assert _built_ocr_options().lang == ["pol", "eng"]


def test_docling_kwarg_overrides_configured_ocr_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings("auto"))

    DoclingEngine().convert("doc.pdf", lang="pol+eng", docling_ocr_engine="easyocr")

    ocr_options = _built_ocr_options()
    assert isinstance(ocr_options, _FakeEasyOcrOptions)
    assert ocr_options.lang == ["pl", "en"]


def test_docling_without_lang_keeps_docling_default_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bez `lang` (bezpośrednie wywołanie) zostaje dotychczasowe zachowanie Doclinga."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    DoclingEngine().convert("doc.pdf")

    ocr_options = _built_ocr_options()
    assert isinstance(ocr_options, _FakeOcrAutoOptions)
    assert ocr_options.init_kwargs == {}


@pytest.mark.parametrize("ocr_engine", ["auto", "easyocr", "rapidocr"])
def test_docling_rejects_unknown_language_instead_of_ignoring_it(
    monkeypatch: pytest.MonkeyPatch, ocr_engine: str
) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings(ocr_engine))

    with pytest.raises(ValueError, match="xyz"):
        DoclingEngine().convert("doc.pdf", lang="pol+xyz")
    assert _FakeDocumentConverter.built_pipeline_options == []


def test_docling_tesseract_passes_unknown_traineddata_stem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tesseract przyjmuje własne pliki traineddata — nazwa idzie bez zmian (Docling sprawdzi)."""
    _install_fake_docling(
        monkeypatch, cuda_is_usable=False, settings=_fake_settings("tesseract_cli")
    )

    DoclingEngine().convert("doc.pdf", lang="pol+frk")

    assert _built_ocr_options().lang == ["pol", "frk"]


@pytest.mark.parametrize(
    ("ocr_engine", "lang"),
    [
        ("rapidocr", "pol+rus"),  # różne pisma, a RapidOCR czyta jeden model naraz
        ("rapidocr", "eng+rus"),
        ("easyocr", "pol+rus"),  # EasyOCR łączy cyrylicę tylko z angielskim
    ],
)
def test_docling_rejects_unsupported_language_combination(
    monkeypatch: pytest.MonkeyPatch, ocr_engine: str, lang: str
) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings(ocr_engine))

    with pytest.raises(ValueError, match=ocr_engine):
        DoclingEngine().convert("doc.pdf", lang=lang)


def test_docling_easyocr_allows_cyrillic_with_english(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings("easyocr"))

    DoclingEngine().convert("doc.pdf", lang="rus+eng")

    assert _built_ocr_options().lang == ["ru", "en"]


def test_docling_tesseract_cli_without_binary_fails_with_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_docling(
        monkeypatch, cuda_is_usable=False, settings=_fake_settings("tesseract_cli")
    )
    monkeypatch.setattr(docling_engine, "_which", lambda _cmd: None)

    with pytest.raises(RuntimeError, match="tesseract"):
        DoclingEngine().convert("doc.pdf", lang="pol+eng")


def test_docling_rejects_unknown_ocr_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    with pytest.raises(ValueError, match="docling_ocr_engine"):
        DoclingEngine().convert("doc.pdf", lang="pol", docling_ocr_engine="ocrmac")


def test_docling_vlm_pipeline_uses_local_vlm_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """`docling_pipeline = vlm`: VlmPipeline + lokalny silnik VLM, bez usług zdalnych."""
    _install_fake_docling(
        monkeypatch, cuda_is_usable=False, settings=_fake_settings(pipeline="vlm")
    )

    result = DoclingEngine().convert("doc.pdf", lang="pol+eng")

    assert result.markdown == "# Docling"
    format_option = next(iter(_FakeDocumentConverter.built_format_options[0].values()))
    assert format_option.pipeline_cls is _FakeVlmPipeline
    options = format_option.pipeline_options
    assert isinstance(options, _FakeVlmPipelineOptions)
    assert options.enable_remote_services is False
    assert isinstance(options.vlm_options, _FakeVlmConvertOptions)
    assert options.vlm_options.preset_id == "granite_docling_v2_500m"
    assert isinstance(options.vlm_options.engine_options, _FakeAutoInlineVlmEngineOptions)
    assert options.accelerator_options is not None
    assert options.accelerator_options.device == _FakeAcceleratorDevice.CPU
    # Eksport obrazów działa tak samo jak w pipeline standard.
    assert options.generate_picture_images is True
    assert options.images_scale == 2.0


def test_docling_standard_pipeline_keeps_default_pipeline_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    DoclingEngine().convert("doc.pdf", lang="pol+eng")

    format_option = next(iter(_FakeDocumentConverter.built_format_options[0].values()))
    assert format_option.pipeline_cls is None  # domyślny StandardPdfPipeline Doclinga


def test_docling_vlm_pipeline_rejects_ocr_only_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opcja pipeline'u standard (np. do_ocr) w trybie VLM to błąd, nie ciche pominięcie."""
    _install_fake_docling(
        monkeypatch, cuda_is_usable=False, settings=_fake_settings(pipeline="vlm")
    )

    with pytest.raises(ValueError, match="do_ocr"):
        DoclingEngine().convert("doc.pdf", do_ocr=False)


def test_docling_rejects_unknown_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    with pytest.raises(ValueError, match="docling_pipeline"):
        DoclingEngine().convert("doc.pdf", docling_pipeline="api")


def _isolate_cli_with_fake_docling(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Prawdziwe CLI + prawdziwy Converter + prawdziwy adapter; atrapa tylko pakietów Doclinga."""
    import importlib
    import sys

    from pdf2md.cli import main as cli_main
    from pdf2md.core import config
    from pdf2md.core.registry import engine_registry

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setenv("PDF2MD_HISTORY_DB", str(tmp_path / "history.db"))
    monkeypatch.setattr(cli_main, "setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(engine_registry, "_engines", [DoclingEngine()])
    _install_fake_docling(monkeypatch, cuda_is_usable=False, use_real_settings=True)
    fake_import = importlib.import_module

    def import_module(name: str) -> object:
        if name.startswith("docling"):
            return fake_import(name)
        __import__(name)
        return sys.modules[name]

    monkeypatch.setattr(importlib, "import_module", import_module)


@pytest.mark.parametrize(
    ("configured_engine", "options_cls", "expected_lang"),
    [
        (None, _FakeOcrAutoOptions, ["iso:pl", "iso:en"]),
        ("easyocr", _FakeEasyOcrOptions, ["pl", "en"]),
        ("tesseract_cli", _FakeTesseractCliOcrOptions, ["pol", "eng"]),
    ],
)
def test_cli_convert_lang_reaches_docling_format_options(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    configured_engine: str | None,
    options_cls: type[_FakeOcrOptions],
    expected_lang: list[str],
) -> None:
    """`pdf2md convert --engine docling --lang pol+eng` → format_options z polskim OCR."""
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    _isolate_cli_with_fake_docling(monkeypatch, tmp_path)

    def save_as_markdown(
        filename: str | Path, *, artifacts_dir: Path | None = None, image_mode: object = None
    ) -> None:
        assert artifacts_dir is not None
        image = Path(filename).parent / artifacts_dir / "image_0.png"
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(b"png")
        Path(filename).write_text(
            f"# Docling\n\n![]({image.resolve().as_posix()})\n", encoding="utf-8"
        )

    _FakeDocumentConverter.document = SimpleNamespace(
        pages=[object()], save_as_markdown=save_as_markdown
    )
    runner = CliRunner()
    if configured_engine is not None:
        set_result = runner.invoke(cli, ["config", "set", "docling_ocr_engine", configured_engine])
        assert set_result.exit_code == 0, set_result.output
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(TEXT_PDF.read_bytes())
    out = tmp_path / "out" / "doc.md"

    result = runner.invoke(
        cli,
        ["convert", str(pdf), "--engine", "docling", "--lang", "pol+eng", "-o", str(out)],
    )

    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8") == "# Docling\n\n![](doc_artifacts/image_0.png)\n"
    assert (out.parent / "doc_artifacts" / "image_0.png").read_bytes() == b"png"
    format_options = _FakeDocumentConverter.built_format_options[0]
    assert list(format_options) == ["pdf"]
    pipeline_options = format_options["pdf"].pipeline_options
    assert pipeline_options.do_ocr is True
    assert type(pipeline_options.ocr_options) is options_cls
    assert pipeline_options.ocr_options.lang == expected_lang
