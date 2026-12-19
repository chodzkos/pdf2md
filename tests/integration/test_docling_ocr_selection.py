"""Wybór natywnych kodów w rzeczywistych backendach Doclinga, bez wag i inferencji."""

import pytest

from pdf2md.engines.docling_engine import OcrEnvironment, select_auto_ocr

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("lang", "expected"),
    [("pol+eng", ["latin"]), ("eng+pol", ["latin"]), ("pol+rus", ["pol", "rus"])],
)
def test_backend_resolves_all_requested_languages(lang: str, expected: list[str]) -> None:
    options = pytest.importorskip("docling.datamodel.pipeline_options")
    accelerator = pytest.importorskip("docling.datamodel.accelerator_options")
    installed_languages = ["eng", "pol", "rus"]
    selection = select_auto_ocr(
        lang,
        OcrEnvironment(
            {"rapidocr", "onnxruntime"}.__contains__, lambda: frozenset(installed_languages)
        ),
    )
    if selection.engine == "rapidocr":
        pytest.importorskip("rapidocr")
        model_cls = pytest.importorskip("docling.models.stages.ocr.rapid_ocr_model").RapidOcrModel
        opts = options.RapidOcrOptions(lang=selection.lang, **selection.options)
    else:
        assert selection.engine == "tesseract_cli"
        model_cls = pytest.importorskip(
            "docling.models.stages.ocr.tesseract_ocr_cli_model"
        ).TesseractOcrCliModel
        opts = options.TesseractCliOcrOptions(lang=selection.lang)
    # enabled=False nie uruchamia readerów. Rozwiązywanie nazw to ta sama metoda,
    # której używa backend podczas inicjalizacji, nie odczyt OcrOptions.lang.
    model = model_cls(
        enabled=False,
        artifacts_path=None,
        options=opts,
        accelerator_options=accelerator.AcceleratorOptions(device="cpu"),
    )
    if selection.engine == "tesseract_cli":
        model._tesseract_vocabulary = installed_languages
    assert model.resolve_ocr_languages() == expected
