"""Testy jednostkowe adaptera Docling bez uruchamiania konwersji ML."""

from __future__ import annotations

from collections.abc import Iterable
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
    #: `ConversionResult.pages` (z `assembled`); None = wynik bez stron, jak dotąd.
    pages: ClassVar[list[object] | None] = None

    def __init__(self, format_options: dict[object, _FakePdfFormatOption]) -> None:
        option = next(iter(format_options.values()))
        accelerator_options = option.pipeline_options.accelerator_options
        assert accelerator_options is not None
        self.built_devices.append(accelerator_options.device)
        self.built_pipeline_options.append(option.pipeline_options)
        self.built_format_options.append(format_options)

    def convert(self, _pdf_path: str, **_kwargs: object) -> object:
        if self.pages is not None:
            return SimpleNamespace(document=self.document, pages=self.pages)
        if self.document is not None:
            return SimpleNamespace(document=self.document)
        document = SimpleNamespace(
            pages=[object()],
            export_to_markdown=lambda: "# Docling",
        )
        return SimpleNamespace(document=document)


def _fake_settings(ocr_engine: str = "auto", pipeline: str = "standard") -> SimpleNamespace:
    return SimpleNamespace(docling_ocr_engine=ocr_engine, docling_pipeline=pipeline)


#: Domyślnie „zainstalowany” zestaw OCR w atrapie: RapidOCR z onnxruntime (jak dodatek ocr-lite).
_DEFAULT_OCR_MODULES = frozenset({"rapidocr", "onnxruntime"})


def _fake_ocr_modules(monkeypatch: pytest.MonkeyPatch, modules: Iterable[str]) -> list[str]:
    """Atrapa `find_spec` dla pakietów OCR; zwraca listę sprawdzonych nazw."""
    available = frozenset(modules)
    probed: list[str] = []

    def find_spec(name: str) -> object | None:
        probed.append(name)
        return object() if name in available else None

    monkeypatch.setattr(docling_engine, "_find_spec", find_spec)
    return probed


def _fake_tesseract_langs(
    monkeypatch: pytest.MonkeyPatch, langs: Iterable[str] | None
) -> list[list[str]]:
    """Atrapa `tesseract --list-langs` (None = brak programu); zwraca wykonane polecenia."""
    calls: list[list[str]] = []
    if langs is None:
        monkeypatch.setattr(docling_engine, "_which", lambda _cmd: None)
    listed = list(langs or [])

    def run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(list(cmd))
        header = f'List of available languages in "/usr/share/tessdata/" ({len(listed)}):'
        return SimpleNamespace(stdout="\n".join([header, *listed]) + "\n", stderr="", returncode=0)

    monkeypatch.setattr(docling_engine, "_run", run)
    return calls


def _no_ocr_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Każde sondowanie silników OCR (pakiety, `tesseract`) kończy test błędem."""

    def forbidden(*args: object, **_kwargs: object) -> object:
        raise AssertionError(f"Nieoczekiwane sondowanie OCR: {args}")

    monkeypatch.setattr(docling_engine, "_find_spec", forbidden)
    monkeypatch.setattr(docling_engine, "_run", forbidden)
    monkeypatch.setattr(docling_engine, "_which", forbidden)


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
    _FakeDocumentConverter.pages = None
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
    # Pakiety OCR też: atrapa zamiast importlib.util.find_spec, a nigdy prawdziwy subprocess.
    _fake_ocr_modules(monkeypatch, _DEFAULT_OCR_MODULES)
    _fake_tesseract_langs(monkeypatch, [])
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


@pytest.mark.parametrize("lang", ["pol+eng", "eng+pol"])
def test_docling_auto_reads_whole_pol_eng_set_with_latin_model(
    monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    """Auto z kilkoma językami: silnik wybiera adapter dla całego zestawu.

    Wcześniej `OcrAutoOptions(lang=["iso:pl", "iso:en"])` — Docling brał RapidOCR, który po
    cichu czytał tylko pierwszy język (dla `eng+pol` sam angielski, bez polskich znaków).
    Teraz w obu kolejnościach ten sam model pisma łacińskiego, który obejmuje pl i en.
    """
    _install_fake_docling(monkeypatch, cuda_is_usable=False)

    DoclingEngine().convert("doc.pdf", lang=lang)

    ocr_options = _built_ocr_options()
    assert type(ocr_options) is _FakeRapidOcrOptions
    assert ocr_options.init_kwargs == {"lang": ["latin"], "backend": "onnxruntime"}


@pytest.mark.parametrize(
    ("ocr_engine", "options_cls", "expected_lang"),
    [
        ("auto", _FakeRapidOcrOptions, ["latin"]),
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
        # auto + kilka języków: adapter wybiera silnik dla całego zestawu (model łaciński).
        (None, _FakeRapidOcrOptions, ["latin"]),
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


# --- Audyt E11: wybór silnika auto dla całego zestawu języków (szew wyboru modelu) ----------


def _env(
    modules: Iterable[str] = (), tesseract: Iterable[str] | None = None
) -> docling_engine.OcrEnvironment:
    available = frozenset(modules)
    installed = None if tesseract is None else frozenset(tesseract)
    return docling_engine.OcrEnvironment(lambda name: name in available, lambda: installed)


_ALL_PY_OCR = ("rapidocr", "onnxruntime", "torch", "easyocr")


@pytest.mark.parametrize("lang", ["pol+eng", "eng+pol"])
def test_select_auto_ocr_same_latin_model_for_both_orders(lang: str) -> None:
    selection = docling_engine.select_auto_ocr(lang, _env(_ALL_PY_OCR, ["eng", "pol"]))

    assert selection == docling_engine.AutoOcrSelection(
        "rapidocr", ["latin"], {"backend": "onnxruntime"}, "rapidocr (onnxruntime)"
    )


def test_select_auto_ocr_uses_easyocr_when_rapidocr_missing() -> None:
    selection = docling_engine.select_auto_ocr("eng+pol", _env(["easyocr", "torch"]))

    assert (selection.engine, selection.lang) == ("easyocr", ["en", "pl"])


def test_select_auto_ocr_falls_back_to_rapidocr_torch() -> None:
    selection = docling_engine.select_auto_ocr("pol+eng", _env(["rapidocr", "torch"]))

    assert (selection.engine, selection.lang, selection.options) == (
        "rapidocr",
        ["latin"],
        {"backend": "torch"},
    )


def test_select_auto_ocr_mixed_scripts_choose_tesseract_with_both_languages() -> None:
    """pol+rus: RapidOCR (jeden model pisma) i EasyOCR (cyrylica tylko z eng) odpadają."""
    selection = docling_engine.select_auto_ocr(
        "pol+rus", _env(_ALL_PY_OCR, ["eng", "osd", "pol", "rus"])
    )

    assert (selection.engine, selection.lang, selection.options) == (
        "tesseract_cli",
        ["pol", "rus"],
        {},
    )


def test_select_auto_ocr_mixed_scripts_error_names_missing_language() -> None:
    with pytest.raises(ValueError) as excinfo:
        docling_engine.select_auto_ocr("pol+rus", _env(_ALL_PY_OCR, ["eng", "pol"]))

    message = str(excinfo.value)
    assert "pol+rus" in message
    assert "tesseract_cli: brak danych języka: rus" in message
    assert "tesseract-ocr-rus" in message
    assert "rapidocr (onnxruntime): czyta jednym modelem pisma" in message
    assert "easyocr: cyrylicę można łączyć tylko z angielskim" in message
    assert "docling_ocr_engine" in message


def test_select_auto_ocr_mixed_scripts_without_tesseract_binary() -> None:
    with pytest.raises(ValueError, match=r"brak programu `tesseract`.*pol, rus"):
        docling_engine.select_auto_ocr("pol+rus", _env(_ALL_PY_OCR, None))


def test_select_auto_ocr_cyrillic_with_english_uses_compatible_easyocr() -> None:
    selection = docling_engine.select_auto_ocr("rus+eng", _env(_ALL_PY_OCR, None))

    assert (selection.engine, selection.lang) == ("easyocr", ["ru", "en"])


def test_select_auto_ocr_reports_every_missing_engine() -> None:
    with pytest.raises(ValueError) as excinfo:
        docling_engine.select_auto_ocr("pol+eng", _env((), None))

    message = str(excinfo.value)
    for reason in (
        "rapidocr (onnxruntime): niezainstalowany",
        "easyocr: niezainstalowany",
        "rapidocr (torch): niezainstalowany",
        "tesseract_cli: brak programu",
    ):
        assert reason in message


def test_installed_tesseract_languages_parses_list_langs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docling_engine, "_which", lambda cmd: f"/opt/bin/{cmd}")
    calls = _fake_tesseract_langs(monkeypatch, ["eng", "pol", "script\\Latin"])

    assert docling_engine._installed_tesseract_languages() == frozenset(
        {"eng", "pol", "script/Latin"}
    )
    assert calls == [["/opt/bin/tesseract", "--list-langs"]]


def test_docling_auto_mixed_scripts_reach_tesseract_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Przez adapter: pol+rus → TesseractCliOcrOptions z oboma językami (sonda --list-langs)."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    _fake_ocr_modules(monkeypatch, _ALL_PY_OCR)
    calls = _fake_tesseract_langs(monkeypatch, ["eng", "pol", "rus"])

    DoclingEngine().convert("doc.pdf", lang="pol+rus")

    ocr_options = _built_ocr_options()
    assert type(ocr_options) is _FakeTesseractCliOcrOptions
    assert ocr_options.init_kwargs == {"lang": ["pol", "rus"]}
    assert calls == [["/usr/bin/tesseract", "--list-langs"]]


def test_docling_auto_mixed_scripts_fail_before_building_converter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    _fake_ocr_modules(monkeypatch, _ALL_PY_OCR)
    _fake_tesseract_langs(monkeypatch, ["eng", "pol"])

    with pytest.raises(ValueError, match="brak danych języka: rus"):
        DoclingEngine().convert("doc.pdf", lang="pol+rus")
    assert _FakeDocumentConverter.built_pipeline_options == []


def test_docling_auto_single_language_stays_with_docling_auto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Jeden język nie ma czego obcinać: wybór zostaje Doclingowi, bez sondowania."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    _no_ocr_probes(monkeypatch)

    DoclingEngine().convert("doc.pdf", lang="pol")

    ocr_options = _built_ocr_options()
    assert type(ocr_options) is _FakeOcrAutoOptions
    assert ocr_options.lang == ["iso:pl"]


# --- Audyt E11: wielkość liter natywnych kodów Tesseracta ------------------------------------


@pytest.mark.parametrize("ocr_engine", ["tesseract_cli", "tesserocr"])
def test_docling_tesseract_keeps_case_of_native_tokens(
    monkeypatch: pytest.MonkeyPatch, ocr_engine: str
) -> None:
    """`script/Latin` i własne traineddata bez zmian; znane kody normalizowane (`PL` → `pol`)."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings(ocr_engine))

    DoclingEngine().convert("doc.pdf", lang="PL+script/Latin+Fraktur_GT+ENG+pol")

    assert _built_ocr_options().lang == ["pol", "script/Latin", "Fraktur_GT", "eng"]


# --- Audyt E11: do_ocr = False pomija całą konfigurację OCR ----------------------------------


def _save_markdown_with_image(png: bytes) -> Any:
    def save_as_markdown(
        filename: str | Path, *, artifacts_dir: Path | None = None, image_mode: object = None
    ) -> None:
        assert artifacts_dir is not None
        image = Path(filename).parent / artifacts_dir / "image_000000.png"
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(png)
        Path(filename).write_text(
            f"# Tekst natywny\n\n![Image]({image.resolve().as_posix()})\n", encoding="utf-8"
        )

    return save_as_markdown


@pytest.mark.parametrize(
    ("ocr_engine", "lang"),
    [
        ("tesseract_cli", "pol+eng"),  # brak programu `tesseract`
        ("auto", "pol+rus"),  # żaden silnik nie czyta zestawu
        ("easyocr", "pol+xyz"),  # nieznany język
    ],
)
def test_docling_without_ocr_skips_ocr_validation_and_probes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ocr_engine: str, lang: str
) -> None:
    """PDF z tekstem, do_ocr=False: skonfigurowany brakujący OCR nie blokuje eksportu."""
    from pdf2md.core.converter import Converter

    _install_fake_docling(monkeypatch, cuda_is_usable=False, settings=_fake_settings(ocr_engine))
    _no_ocr_probes(monkeypatch)
    png = b"\x89PNG\r\n\x1a\nnatywny"
    _FakeDocumentConverter.document = SimpleNamespace(
        pages=[object()], save_as_markdown=_save_markdown_with_image(png)
    )
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(TEXT_PDF.read_bytes())
    out = tmp_path / "out" / "doc.md"

    result = Converter().convert(
        str(pdf),
        DoclingEngine(),
        output_path=str(out),
        engine_kwargs={"lang": lang},
        engine_options={"do_ocr": False},
        record_history=False,
    )

    assert not result.is_empty
    assert out.read_text(encoding="utf-8") == (
        "# Tekst natywny\n\n![Image](doc_artifacts/image_000000.png)\n"
    )
    assert (out.parent / "doc_artifacts" / "image_000000.png").read_bytes() == png
    pipeline_options = _FakeDocumentConverter.built_pipeline_options[0]
    assert pipeline_options.do_ocr is False
    assert type(pipeline_options.ocr_options) is _FakeOcrAutoOptions
    assert pipeline_options.ocr_options.init_kwargs == {}


# --- Audyt E11: tekst OCR wewnątrz obrazu (skan uznany za obraz) ------------------------------


class _FakePictureDocument:
    """Atrapa `DoclingDocument` z serializacją jak w docling-core 2.x.

    Strona to lista elementów: ``("title", tekst)`` albo ``("picture", png, dzieci, podpis)``.
    Tekst rozpoznany wewnątrz obrazu to dzieci ``PictureItem``; serializer Markdown wypisuje
    podpis raz (przed obrazem), potem ``![Image](ścieżka)``, a dzieci tylko z
    ``traverse_pictures=True`` — inaczej zostaje sam obraz.
    """

    def __init__(self, pages: list[list[tuple[Any, ...]]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, object]] = []

    def _render(self, image_ref: Any, traverse_pictures: bool) -> str:
        parts: list[str] = []
        index = 0
        for items in self.pages:
            for item in items:
                if item[0] == "title":
                    parts.append(f"# {item[1]}")
                    continue
                _kind, png, children, caption = item
                if caption:
                    parts.append(caption)
                parts.append(f"![Image]({image_ref(index, png)})")
                index += 1
                if traverse_pictures:
                    parts.extend(children)
        return "\n\n".join(parts) + "\n"

    def save_as_markdown(self, filename: str | Path, **kwargs: Any) -> None:
        self.calls.append(dict(kwargs))
        artifacts = Path(filename).parent / kwargs["artifacts_dir"]
        artifacts.mkdir(parents=True, exist_ok=True)

        def image_ref(index: int, png: bytes) -> str:
            image = artifacts / f"image_{index:06d}.png"
            image.write_bytes(png)
            return image.resolve().as_posix()

        markdown = self._render(image_ref, bool(kwargs.get("traverse_pictures", False)))
        Path(filename).write_text(markdown, encoding="utf-8")

    def export_to_markdown(self, **kwargs: Any) -> str:
        self.calls.append(dict(kwargs))
        return self._render(
            lambda _i, _png: "<!-- image -->", bool(kwargs.get("traverse_pictures", False))
        )


def _figure(texts: list[str], *, from_ocr: bool) -> SimpleNamespace:
    """Element figury z `ConversionResult.pages[*].assembled` (klaster z dziećmi-tekstami)."""
    children = [
        SimpleNamespace(cells=[SimpleNamespace(text=text, from_ocr=from_ocr)]) for text in texts
    ]
    return SimpleNamespace(
        label=SimpleNamespace(value="picture"), cluster=SimpleNamespace(children=children)
    )


def _title_element(text: str) -> SimpleNamespace:
    return SimpleNamespace(label=SimpleNamespace(value="section_header"), text=text)


PNG_PAGE_1 = b"\x89PNG\r\n\x1a\nstrona-1"
PNG_PAGE_2 = b"\x89PNG\r\n\x1a\nstrona-2"
OCR_PAGE_1 = ["Zażółć gęślą jaźń — pierwsza linia skanu.", "Druga linia: Łódź, źdźbło."]
OCR_PAGE_2 = ["Strona druga, tekst rozpoznany przez OCR."]


def _scan_document() -> _FakePictureDocument:
    return _FakePictureDocument(
        [
            [("title", "Rozdział 1"), ("picture", PNG_PAGE_1, OCR_PAGE_1, None)],
            [("picture", PNG_PAGE_2, OCR_PAGE_2, "Rys. 2. Skan strony")],
        ]
    )


def _assembled_pages(*, from_ocr: bool) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            assembled=SimpleNamespace(
                elements=[_title_element("Rozdział 1"), _figure(OCR_PAGE_1, from_ocr=from_ocr)]
            )
        ),
        SimpleNamespace(
            assembled=SimpleNamespace(elements=[_figure(OCR_PAGE_2, from_ocr=from_ocr)])
        ),
    ]


def test_cli_scan_picture_keeps_ocr_text_next_to_its_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Skan uznany za obraz: tekst OCR w zapisanym Markdown, przy swoim obrazie i stronie."""
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    _isolate_cli_with_fake_docling(monkeypatch, tmp_path)
    document = _scan_document()
    _FakeDocumentConverter.document = document
    _FakeDocumentConverter.pages = _assembled_pages(from_ocr=True)
    pdf = tmp_path / "skan.pdf"
    pdf.write_bytes(TEXT_PDF.read_bytes())
    out = tmp_path / "out" / "skan.md"

    result = CliRunner().invoke(
        cli, ["convert", str(pdf), "--engine", "docling", "--lang", "pol+eng", "-o", str(out)]
    )

    assert result.exit_code == 0, result.output
    saved = out.read_text(encoding="utf-8")
    assert saved == (
        "# Rozdział 1\n\n"
        "![Image](skan_artifacts/image_000000.png)\n\n"
        f"{OCR_PAGE_1[0]}\n\n{OCR_PAGE_1[1]}\n\n"
        "Rys. 2. Skan strony\n\n"
        "![Image](skan_artifacts/image_000001.png)\n\n"
        f"{OCR_PAGE_2[0]}\n"
    )
    for text in [*OCR_PAGE_1, *OCR_PAGE_2, "Rozdział 1", "Rys. 2. Skan strony"]:
        assert saved.count(text) == 1, text
    artifacts = out.parent / "skan_artifacts"
    assert (artifacts / "image_000000.png").read_bytes() == PNG_PAGE_1
    assert (artifacts / "image_000001.png").read_bytes() == PNG_PAGE_2
    assert document.calls[0]["traverse_pictures"] is True


def test_docling_native_picture_text_is_exported_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Tekst w obrazie z warstwy tekstu PDF (bez OCR): eksport jak przed zmianą."""
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    document = _scan_document()
    _FakeDocumentConverter.document = document
    _FakeDocumentConverter.pages = _assembled_pages(from_ocr=False)
    out = tmp_path / "doc.md"

    result = DoclingEngine().convert("doc.pdf", output_path=str(out))

    assert "traverse_pictures" not in document.calls[0]
    assert result.markdown == (
        "# Rozdział 1\n\n![Image](doc_artifacts/image_000000.png)\n\n"
        "Rys. 2. Skan strony\n\n![Image](doc_artifacts/image_000001.png)\n"
    )
    assert (tmp_path / "doc_artifacts" / "image_000001.png").read_bytes() == PNG_PAGE_2


def test_docling_picture_ocr_text_without_output_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_docling(monkeypatch, cuda_is_usable=False)
    document = _scan_document()
    _FakeDocumentConverter.document = document
    _FakeDocumentConverter.pages = _assembled_pages(from_ocr=True)

    result = DoclingEngine().convert("doc.pdf")

    assert document.calls == [{"traverse_pictures": True}]
    assert OCR_PAGE_1[1] in result.markdown
    assert result.markdown.index("<!-- image -->") < result.markdown.index(OCR_PAGE_1[0])


def test_ocr_text_in_pictures_ignores_empty_and_non_picture_cells() -> None:
    text_with_ocr = SimpleNamespace(
        label=SimpleNamespace(value="text"),
        cluster=SimpleNamespace(
            children=[SimpleNamespace(cells=[SimpleNamespace(text="x", from_ocr=True)])]
        ),
    )
    pages = [
        SimpleNamespace(assembled=None),
        SimpleNamespace(
            assembled=SimpleNamespace(elements=[text_with_ocr, _figure(["  "], from_ocr=True)])
        ),
    ]

    assert docling_engine._ocr_text_in_pictures(SimpleNamespace(pages=pages)) is False
    assert docling_engine._ocr_text_in_pictures(SimpleNamespace()) is False
