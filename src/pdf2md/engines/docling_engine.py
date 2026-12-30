"""Adapter silnika Docling."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import shutil
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

from loguru import logger

from pdf2md.core.config import DOCLING_OCR_ENGINES, DOCLING_PIPELINES, get_settings
from pdf2md.core.staging import StagedOutput, atomic_write_text, commit_output
from pdf2md.detection.hardware import cuda_usable
from pdf2md.engines.base import ConversionEngine, ConversionResult

#: Haczyki na testy: binarka Tesseracta i pakiety OCR są opcjonalne i zależą od maszyny.
_which = shutil.which
_find_spec = importlib.util.find_spec
_run = subprocess.run

#: Preset modelu dla eksperymentalnego pipeline'u VLM (wagi: granite-docling, Apache-2.0).
VLM_PRESET = "granite_docling_v2_500m"


class _OcrLanguage(NamedTuple):
    tesseract: str  # nazwa pliku traineddata (Tesseract)
    iso: str  # ISO 639-1 = kod EasyOCR i podstawa tagu `iso:` Doclinga
    script: str  # ISO 15924: Latn albo Cyrl


#: Języki, które adapter umie przełożyć na format każdego silnika OCR Doclinga.
#: Klucz: kod Tesseracta (format `--lang`, np. `pol+eng`); dopuszczalne też kody ISO 639-1.
_OCR_LANGUAGES: dict[str, _OcrLanguage] = {
    code: _OcrLanguage(code, iso, script)
    for code, iso, script in (
        ("pol", "pl", "Latn"),
        ("eng", "en", "Latn"),
        ("deu", "de", "Latn"),
        ("fra", "fr", "Latn"),
        ("spa", "es", "Latn"),
        ("ita", "it", "Latn"),
        ("por", "pt", "Latn"),
        ("nld", "nl", "Latn"),
        ("ces", "cs", "Latn"),
        ("slk", "sk", "Latn"),
        ("hun", "hu", "Latn"),
        ("ron", "ro", "Latn"),
        ("lit", "lt", "Latn"),
        ("lav", "lv", "Latn"),
        ("est", "et", "Latn"),
        ("swe", "sv", "Latn"),
        ("dan", "da", "Latn"),
        ("nor", "no", "Latn"),
        ("hrv", "hr", "Latn"),
        ("slv", "sl", "Latn"),
        ("tur", "tr", "Latn"),
        ("rus", "ru", "Cyrl"),
        ("ukr", "uk", "Cyrl"),
        ("bel", "be", "Cyrl"),
        ("bul", "bg", "Cyrl"),
    )
}
_OCR_LANGUAGES_BY_ISO = {language.iso: language for language in _OCR_LANGUAGES.values()}
#: Model pisma RapidOCR (PP-OCR), który czyta kilka języków jednego pisma naraz.
_RAPIDOCR_SCRIPT_MODELS = {"Latn": "latin", "Cyrl": "cyrillic"}
_TESSERACT_ENGINES = frozenset({"tesseract_cli", "tesserocr"})
_OCR_OPTION_CLASSES = {
    "auto": "OcrAutoOptions",
    "rapidocr": "RapidOcrOptions",
    "easyocr": "EasyOcrOptions",
    "tesseract_cli": "TesseractCliOcrOptions",
    "tesserocr": "TesseractOcrOptions",
}


def _split_lang(lang: str) -> list[str]:
    """Kody z `pol+eng` (albo `pol,eng`) w pisowni użytkownika — wielkość liter zostaje."""
    return [part.strip() for part in lang.replace(",", "+").split("+") if part.strip()]


def docling_ocr_lang(ocr_engine: str, lang: str) -> list[str]:
    """Przekłada język OCR w formacie `pol+eng` na `OcrOptions.lang` wybranego silnika Doclinga.

    * ``auto`` — tagi BCP-47 (``iso:pl``); z jednym językiem silnik wybiera Docling, a kilka
      języków adapter rozstrzyga sam (``select_auto_ocr``), bo Docling czytałby tylko pierwszy;
    * ``easyocr`` — kody EasyOCR (``pl``, ``en``); cyrylicę łączy tylko z angielskim;
    * ``tesseract_cli`` / ``tesserocr`` — nazwy plików traineddata (``pol``, ``eng``); znane
      kody są normalizowane bez względu na wielkość liter (``PL`` → ``pol``), a każda inna nazwa
      (``script/Latin``, własny traineddata) przechodzi dokładnie tak, jak ją zapisano —
      brak pliku zgłasza Docling;
    * ``rapidocr`` — jeden język: tag ``iso:``; kilka języków jednego pisma: model pisma
      (``latin``), bo RapidOCR czyta jednym modelem naraz.

    Raises:
        ValueError: nieznany język albo kombinacja, której silnik nie przeczyta — zamiast
            cichego pominięcia języka.
    """
    codes = _split_lang(lang)
    if not codes:
        raise ValueError(f"Pusty język OCR dla Docling: {lang!r}")

    if ocr_engine in _TESSERACT_ENGINES:
        return list(
            dict.fromkeys(
                _lookup_language(code).tesseract if _known(code) else code for code in codes
            )
        )

    languages = _known_languages(ocr_engine, codes)

    if ocr_engine == "auto":
        return [f"iso:{language.iso}" for language in languages]
    if ocr_engine == "easyocr":
        problem = _easyocr_problem(languages)
        if problem:
            raise ValueError(f"easyocr nie łączy tych języków ({lang}): {problem}")
        return [language.iso for language in languages]
    if ocr_engine == "rapidocr":
        if len(languages) == 1:
            return [f"iso:{languages[0].iso}"]
        if _rapidocr_problem(languages):
            raise ValueError(
                f"rapidocr czyta jednym modelem naraz, a {lang} miesza pisma "
                "(łacińskie i cyrylicę). Wybierz języki jednego pisma albo inny silnik OCR "
                "(docling_ocr_engine = easyocr / tesseract_cli)"
            )
        return [_RAPIDOCR_SCRIPT_MODELS[languages[0].script]]
    raise ValueError(_choice_error("docling_ocr_engine", DOCLING_OCR_ENGINES, ocr_engine))


def _known_languages(ocr_engine: str, codes: list[str]) -> list[_OcrLanguage]:
    unknown = [code for code in codes if not _known(code)]
    if unknown:
        supported = ", ".join(sorted(_OCR_LANGUAGES))
        raise ValueError(
            f"Nieznany język OCR dla Docling ({ocr_engine}): {', '.join(unknown)}. "
            f"Obsługiwane: {supported}"
        )
    return list(dict.fromkeys(_lookup_language(code) for code in codes))


def _easyocr_problem(languages: list[_OcrLanguage]) -> str:
    """Dlaczego EasyOCR nie przeczyta zestawu naraz (pusty napis = przeczyta)."""
    # EasyOCR: modele cyrylicy znają też angielski, ale nie inne języki łacińskie.
    scripts = {language.script for language in languages if language.iso != "en"}
    if len(scripts) > 1:
        return "cyrylicę można łączyć tylko z angielskim (eng)"
    return ""


def _rapidocr_problem(languages: list[_OcrLanguage]) -> str:
    """Dlaczego RapidOCR nie przeczyta zestawu jednym modelem (pusty napis = przeczyta)."""
    if len({language.script for language in languages}) > 1:
        return "czyta jednym modelem pisma naraz, a zestaw miesza pismo łacińskie i cyrylicę"
    return ""


def _known(code: str) -> bool:
    normalized = code.lower()
    return normalized in _OCR_LANGUAGES or normalized in _OCR_LANGUAGES_BY_ISO


def _lookup_language(code: str) -> _OcrLanguage:
    normalized = code.lower()
    return _OCR_LANGUAGES.get(normalized) or _OCR_LANGUAGES_BY_ISO[normalized]


class OcrEnvironment(NamedTuple):
    """Co jest zainstalowane — wejście wyboru silnika OCR w trybie ``auto`` (atrapa w testach)."""

    has_module: Callable[[str], bool]
    #: Języki zainstalowane w Tesseract (``tesseract --list-langs``); ``None`` = brak programu.
    tesseract_languages: Callable[[], frozenset[str] | None]


class AutoOcrSelection(NamedTuple):
    """Silnik OCR Doclinga wybrany dla całego zestawu języków."""

    engine: str  # klucz _OCR_OPTION_CLASSES
    lang: list[str]  # OcrOptions.lang w formacie tego silnika
    options: dict[str, object]  # dodatkowe pola opcji (np. backend RapidOCR)
    label: str  # nazwa do dziennika i komunikatów


def _module_available(name: str) -> bool:
    try:
        return _find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _installed_tesseract_languages() -> frozenset[str] | None:
    """Języki z ``tesseract --list-langs`` (bez pobierania czegokolwiek); ``None`` = brak."""
    binary = _which("tesseract")
    if binary is None:
        return None
    try:
        completed = _run(
            [binary, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"Nie udało się odczytać języków Tesseracta: {exc}")
        return None
    if completed.returncode != 0:
        logger.warning(f"tesseract --list-langs: kod wyjścia {completed.returncode}")
        return None
    # Tesseract 3 wypisywał listę na stderr; nagłówek „List of available languages …”.
    output = completed.stdout or completed.stderr or ""
    return frozenset(
        line.strip().replace("\\", "/")
        for line in output.splitlines()
        if line.strip() and not line.lower().startswith("list of available languages")
    )


def default_ocr_environment() -> OcrEnvironment:
    return OcrEnvironment(_module_available, _installed_tesseract_languages)


def select_auto_ocr(lang: str, environment: OcrEnvironment) -> AutoOcrSelection:
    """Wybiera silnik OCR, który czyta naraz **wszystkie** języki z `lang` (tryb ``auto``).

    Docling w trybie auto bierze pierwszy dostępny silnik, a RapidOCR (pierwszy na liście)
    czyta jeden język i po cichu odrzuca resztę. Tu wybór obejmuje cały zestaw, w kolejności
    kandydatów Doclinga i bez nowych źródeł pobierania:

    1. RapidOCR (onnxruntime) — zestaw jednego pisma, jednym modelem pisma (``latin``);
    2. EasyOCR — gdy zainstalowany i zestaw zgodny (cyrylica tylko z angielskim);
    3. RapidOCR (torch) — jak 1.;
    4. Tesseract CLI — gdy ``tesseract --list-langs`` ma wszystkie języki.

    Raises:
        ValueError: żaden zainstalowany silnik nie czyta całego zestawu; komunikat podaje
            powód dla każdego kandydata, w tym brakujące języki Tesseracta.
    """
    languages = _known_languages("auto", _split_lang(lang))
    requested = "+".join(language.tesseract for language in languages)
    rejected: list[str] = []

    rapidocr_problem = _rapidocr_problem(languages)
    rapidocr_lang = [] if rapidocr_problem else docling_ocr_lang("rapidocr", requested)
    rapidocr_installed = environment.has_module("rapidocr")

    def rapidocr(backend: str) -> AutoOcrSelection | None:
        label = f"rapidocr ({backend})"
        if not (rapidocr_installed and environment.has_module(backend)):
            rejected.append(f"{label}: niezainstalowany (pakiety rapidocr i {backend})")
        elif rapidocr_problem:
            rejected.append(f"{label}: {rapidocr_problem}")
        else:
            return AutoOcrSelection("rapidocr", rapidocr_lang, {"backend": backend}, label)
        return None

    def easyocr() -> AutoOcrSelection | None:
        problem = _easyocr_problem(languages)
        if not environment.has_module("easyocr"):
            rejected.append("easyocr: niezainstalowany (pakiet easyocr)")
        elif problem:
            rejected.append(f"easyocr: {problem}")
        else:
            return AutoOcrSelection(
                "easyocr", [language.iso for language in languages], {}, "easyocr"
            )
        return None

    def tesseract() -> AutoOcrSelection | None:
        codes = [language.tesseract for language in languages]
        installed = environment.tesseract_languages()
        if installed is None:
            rejected.append(
                f"tesseract_cli: brak programu `tesseract` w PATH (potrzebne języki: "
                f"{', '.join(codes)})"
            )
            return None
        missing = [code for code in codes if code not in installed]
        if missing:
            rejected.append(
                f"tesseract_cli: brak danych języka: {', '.join(missing)} "
                f"(zainstaluj traineddata, np. pakiet tesseract-ocr-{missing[0]})"
            )
            return None
        return AutoOcrSelection("tesseract_cli", codes, {}, "tesseract_cli")

    candidates: Iterable[Callable[[], AutoOcrSelection | None]] = (
        lambda: rapidocr("onnxruntime"),
        easyocr,
        lambda: rapidocr("torch"),
        tesseract,
    )
    for candidate in candidates:
        selection = candidate()
        if selection is not None:
            return selection
    reasons = "\n".join(f"  - {reason}" for reason in rejected)
    raise ValueError(
        f"Docling OCR (auto): żaden dostępny silnik nie czyta naraz wszystkich języków "
        f"{requested}:\n{reasons}\nDoinstaluj brakujący silnik albo dane języka, wybierz "
        "docling_ocr_engine ręcznie albo zmień --lang. Język nie jest pomijany po cichu."
    )


def _ocr_text_in_pictures(result: object) -> bool:
    """Czy OCR rozpoznał tekst wewnątrz obrazu (figury) choć na jednej stronie.

    Docling zostawia w ``ConversionResult.pages[*].assembled`` elementy figur z klastrem
    układu: tekst wewnątrz figury to klastry-dzieci (w dokumencie: dzieci ``PictureItem``),
    a komórki z OCR mają ``from_ocr = True``. Sam dokument nie mówi, skąd tekst pochodzi,
    więc PDF z tekstem (np. etykiety wykresu z warstwy tekstu) zostaje eksportowany jak dotąd.
    """
    for page in getattr(result, "pages", None) or ():
        assembled = getattr(page, "assembled", None)
        for element in getattr(assembled, "elements", None) or ():
            label = getattr(element, "label", None)
            if getattr(label, "value", label) != "picture":
                continue
            cluster = getattr(element, "cluster", None)
            for child in getattr(cluster, "children", None) or ():
                for cell in getattr(child, "cells", None) or ():
                    if (
                        getattr(cell, "from_ocr", False) is True
                        and str(getattr(cell, "text", "")).strip()
                    ):
                        return True
    return False


def _choice_error(key: str, allowed: tuple[str, ...], value: object) -> str:
    return f"{key} musi mieć wartość: {', '.join(allowed)} (jest {value!r})"


class DoclingEngine(ConversionEngine):
    """Adapter konwertera Docling."""

    name = "Docling"
    description = "Enterprise-grade, precyzyjne tabele, integracje RAG (IBM Research)"
    supports_ocr = True
    supports_llm = False
    supports_deferred_output = True

    _CONVERT_KWARGS: ClassVar[set[str]] = {
        "headers",
        "raises_on_error",
        "max_num_pages",
        "max_file_size",
        "page_range",
    }

    _PIPELINE_OPTION_KEYS: ClassVar[set[str]] = {
        "do_ocr",
        "do_table_structure",
        "do_code_enrichment",
        "do_formula_enrichment",
        "force_backend_text",
        "generate_page_images",
        "generate_picture_images",
        "generate_table_images",
        "generate_parsed_pages",
        "ocr_batch_size",
        "layout_batch_size",
        "document_timeout",
        "images_scale",
    }

    #: Podzbiór `_PIPELINE_OPTION_KEYS`, który istnieje też w `VlmPipelineOptions`.
    _VLM_OPTION_KEYS: ClassVar[set[str]] = {
        "force_backend_text",
        "generate_page_images",
        "generate_picture_images",
        "document_timeout",
        "images_scale",
    }

    @property
    def ocr_enabled(self) -> bool:
        """Czy konwersja w bieżącej konfiguracji używa OCR.

        ``supports_ocr`` to ogólna zdolność silnika; tu liczy się ``docling_pipeline`` —
        ten sam wybór co w ``_build_converter``. Pipeline ``vlm`` czyta strony modelem,
        bez OCR. Niczego nie importuje ani nie sonduje.
        """
        return self._choice({}, "docling_pipeline", DOCLING_PIPELINES) != "vlm"

    def is_available(self) -> bool:
        """Sprawdza obecność pakietu bez importowania Docling."""
        try:
            importlib.metadata.version("docling")
        except importlib.metadata.PackageNotFoundError:
            return False
        return True

    def convert(self, pdf_path: str, device: object = "auto", **kwargs: object) -> ConversionResult:
        """Konwertuje PDF do Markdown przez Docling.

        Z ``output_path`` Docling pisze Markdown i obrazy (``<stem>_artifacts/``) do
        prywatnego katalogu tymczasowego obok celu, nigdy wprost pod ``output_path``:

        * domyślnie (silnik wołany bezpośrednio): niepusty wynik jest zatwierdzany od
          razu jako zestaw (``commit_output``): obrazy trafiają do katalogu wyniku,
          a Markdown jest atomowo zapisywany pod ``output_path``; błąd zapisu wycofuje
          obrazy, a pusty wynik nie zostawia żadnego śladu;
        * ``defer_commit=True`` (tak zawsze woła ``Converter``): silnik niczego nie
          zapisuje w katalogu wyniku; obrazy czekają w ``ConversionResult.staged_output``
          na ``commit_output()`` razem z ostatecznym Markdown (inaczej ``discard()``),
          który zapisuje wołający — raz, w ostatecznej postaci.

        Przy błędzie katalog tymczasowy jest usuwany, a poprzedni wynik zostaje nietknięty.
        """
        if not self.is_available():
            raise RuntimeError(
                "Silnik Docling nie jest zainstalowany. "
                "Zainstaluj go poleceniem: uv sync --extra engines-core"
            )

        path = Path(pdf_path)
        output_path = kwargs.pop("output_path", None)
        defer_commit = bool(kwargs.pop("defer_commit", False))
        staged: StagedOutput | None = None
        try:
            converter = self._build_converter(device=str(device), kwargs=kwargs)
            convert_kwargs = self._extract_convert_kwargs(kwargs)
            logger.info(f"Konwertuję {path} przez Docling")
            result = converter.convert(str(path), **convert_kwargs)
            markdown, staged = self._export_markdown(
                result.document, output_path, traverse_pictures=_ocr_text_in_pictures(result)
            )
            pages = self._page_count(result, path)
            if staged is not None and not defer_commit:
                if markdown.strip():
                    final_markdown = markdown
                    commit_output(
                        staged,
                        lambda: atomic_write_text(Path(str(output_path)), final_markdown),
                    )
                else:
                    staged.discard()
                staged = None
        except BaseException as exc:
            if staged is not None:
                staged.discard()
            if isinstance(exc, Exception):
                logger.exception(f"Docling nie zdołał przekonwertować pliku: {path}")
            raise

        return ConversionResult(
            markdown=str(markdown),
            engine_used=self.name,
            pages=pages,
            metadata={"source": str(path)},
            staged_output=staged,
        )

    def _build_converter(self, device: str, kwargs: dict[str, object]) -> Any:
        docling_converter: Any = importlib.import_module("docling.document_converter")
        base_models: Any = importlib.import_module("docling.datamodel.base_models")
        pipeline_options_module: Any = importlib.import_module("docling.datamodel.pipeline_options")
        accelerator_module: Any = importlib.import_module("docling.datamodel.accelerator_options")

        pipeline = self._choice(kwargs, "docling_pipeline", DOCLING_PIPELINES)
        ocr_engine = self._choice(kwargs, "docling_ocr_engine", DOCLING_OCR_ENGINES)
        raw_lang = kwargs.pop("lang", None)
        lang = str(raw_lang).strip() if raw_lang not in (None, "") else ""

        resolved_device = self._resolve_device(str(kwargs.pop("docling_device", device)))
        threads = self._coerce_positive_int(
            kwargs.pop("docling_num_threads", 2),
            default=2,
        )
        accelerator_options = accelerator_module.AcceleratorOptions(
            device=resolved_device,
            num_threads=threads,
        )

        if pipeline == "vlm":
            return self._build_vlm_converter(
                docling_converter, base_models, pipeline_options_module, accelerator_options, kwargs
            )

        pipeline_options = pipeline_options_module.PdfPipelineOptions()
        pipeline_options.generate_picture_images = True
        pipeline_options.images_scale = 2.0
        pipeline_options.accelerator_options = accelerator_options
        if not kwargs.get("do_ocr", True):
            # Bez OCR nie ma czego konfigurować: żadnej walidacji języka, zależności ani
            # sondowania silników (np. brak programu `tesseract` nie blokuje PDF z tekstem).
            logger.info("Docling: do_ocr = False — pomijam konfigurację OCR")
        elif lang:
            # Przed budową konwertera: nieznany język to błąd, nie ciche pominięcie.
            pipeline_options.ocr_options = self._ocr_options(
                pipeline_options_module, ocr_engine, lang
            )
        elif ocr_engine != "auto":
            pipeline_options.ocr_options = self._ocr_options(pipeline_options_module, ocr_engine)

        for option_key in self._PIPELINE_OPTION_KEYS:
            if option_key in kwargs:
                setattr(pipeline_options, option_key, kwargs.pop(option_key))

        return docling_converter.DocumentConverter(
            format_options={
                base_models.InputFormat.PDF: docling_converter.PdfFormatOption(
                    pipeline_options=pipeline_options
                )
            }
        )

    def _choice(self, kwargs: dict[str, object], key: str, allowed: tuple[str, ...]) -> str:
        """Wartość z kwargs (nadpisanie na jeden przebieg) albo z konfiguracji."""
        raw = kwargs.pop(key) if key in kwargs else getattr(get_settings(), key)
        value = str(raw).lower().strip()
        if value not in allowed:
            raise ValueError(_choice_error(key, allowed, raw))
        return value

    def _ocr_options(self, pipeline_options_module: Any, ocr_engine: str, lang: str = "") -> Any:
        """Opcje OCR Doclinga dla wybranego silnika, z językiem w jego formacie."""
        if ocr_engine == "auto" and lang and len(docling_ocr_lang("auto", lang)) > 1:
            # Kilka języków: Docling (auto) wziąłby pierwszy — wybieramy silnik dla całości.
            selection = select_auto_ocr(lang, default_ocr_environment())
            logger.info(
                f"Docling OCR auto: język {lang} → {selection.label}, lang={selection.lang}"
            )
            options_cls = getattr(pipeline_options_module, _OCR_OPTION_CLASSES[selection.engine])
            return options_cls(lang=selection.lang, **selection.options)
        if ocr_engine == "tesseract_cli" and _which("tesseract") is None:
            raise RuntimeError(
                "docling_ocr_engine = tesseract_cli wymaga programu `tesseract` w PATH "
                "(z danymi języków, np. pol i eng). Zainstaluj Tesseract albo wybierz "
                "docling_ocr_engine = auto."
            )
        options_cls = getattr(pipeline_options_module, _OCR_OPTION_CLASSES[ocr_engine])
        if not lang:
            return options_cls()
        ocr_lang = docling_ocr_lang(ocr_engine, lang)
        logger.info(f"Docling OCR: {ocr_engine}, język {lang} → {ocr_lang}")
        return options_cls(lang=ocr_lang)

    def _build_vlm_converter(
        self,
        docling_converter: Any,
        base_models: Any,
        pipeline_options_module: Any,
        accelerator_options: Any,
        kwargs: dict[str, object],
    ) -> Any:
        """Eksperymentalny pipeline VLM: lokalny model (AUTO_INLINE), bez usług zdalnych.

        Pipeline VLM czyta strony modelem, bez osobnego OCR — `lang` i `docling_ocr_engine`
        nie mają tu zastosowania. Opcje tylko pipeline'u standard są błędem.
        """
        vlm_engine_options: Any = importlib.import_module("docling.datamodel.vlm_engine_options")
        vlm_pipeline_module: Any = importlib.import_module("docling.pipeline.vlm_pipeline")

        unsupported = sorted(
            key for key in self._PIPELINE_OPTION_KEYS - self._VLM_OPTION_KEYS if key in kwargs
        )
        if unsupported:
            raise ValueError(
                "Opcje pipeline'u standard nie działają z docling_pipeline = vlm: "
                + ", ".join(unsupported)
            )
        logger.info(
            "Docling: eksperymentalny pipeline VLM (lokalny model, bez OCR — język OCR nieużywany)"
        )
        vlm_options = pipeline_options_module.VlmConvertOptions.from_preset(
            VLM_PRESET,
            engine_options=vlm_engine_options.AutoInlineVlmEngineOptions(),
        )
        pipeline_options = pipeline_options_module.VlmPipelineOptions(
            vlm_options=vlm_options,
            enable_remote_services=False,
            accelerator_options=accelerator_options,
            generate_picture_images=True,
            images_scale=2.0,
        )
        for option_key in self._VLM_OPTION_KEYS:
            if option_key in kwargs:
                setattr(pipeline_options, option_key, kwargs.pop(option_key))

        return docling_converter.DocumentConverter(
            format_options={
                base_models.InputFormat.PDF: docling_converter.PdfFormatOption(
                    pipeline_cls=vlm_pipeline_module.VlmPipeline,
                    pipeline_options=pipeline_options,
                )
            }
        )

    def _resolve_device(self, device: str) -> object:
        accelerator_module: Any = importlib.import_module("docling.datamodel.accelerator_options")
        normalized = device.lower().strip()
        if normalized not in {"auto", "cpu", "cuda"}:
            raise ValueError("Docling device musi mieć wartość: auto, cpu albo cuda")

        if normalized == "cpu":
            return accelerator_module.AcceleratorDevice.CPU

        if cuda_usable():
            return accelerator_module.AcceleratorDevice.CUDA

        if normalized == "cuda":
            logger.warning("CUDA niedostępna lub nieużywalna dla Docling — używam CPU.")
        return accelerator_module.AcceleratorDevice.CPU

    def _extract_convert_kwargs(self, kwargs: dict[str, object]) -> dict[str, object]:
        convert_kwargs: dict[str, object] = {}
        for key in list(kwargs):
            if key in self._CONVERT_KWARGS:
                convert_kwargs[key] = kwargs.pop(key)
        return convert_kwargs

    def _export_markdown(
        self, document: Any, output_path: object, *, traverse_pictures: bool = False
    ) -> tuple[str, StagedOutput | None]:
        """Eksportuje Markdown; ze ścieżką wyniku — do katalogu tymczasowego (bez zapisu celu).

        ``traverse_pictures``: tekst rozpoznany przez OCR wewnątrz obrazu (np. skan strony,
        którą układ uznał za obraz) Docling trzyma jako dzieci ``PictureItem``, a serializer
        Markdown domyślnie je pomija — zostałby sam obraz. Z flagą tekst trafia zaraz po
        obrazie, na tej samej stronie; podpisy i przypisy serializer wypisuje raz.

        Returns:
            Markdown z odwołaniami do obrazów względem katalogu wyniku oraz otwarty
            ``StagedOutput`` z obrazami (``None``, gdy nie podano ``output_path``).
        """
        # Bez flagi wywołanie jest identyczne jak dotąd (PDF z tekstem bez zmian).
        extra: dict[str, object] = {"traverse_pictures": True} if traverse_pictures else {}
        if output_path in (None, ""):
            return str(document.export_to_markdown(**extra)), None

        output = Path(str(output_path))
        image_ref_mode_module: Any = importlib.import_module("docling_core.types.doc.base")
        artifacts_dir = Path(f"{output.stem}_artifacts")
        # Markdown z katalogu tymczasowego nigdy nie jest przenoszony: ostateczną treść
        # (po LLM) zapisuje wołający. Przenoszone są tylko obrazy — pod te same nazwy.
        staged = StagedOutput(output.parent, exclude=(output.name,))
        try:
            staged_markdown = staged.path_for(output.name)
            document.save_as_markdown(
                staged_markdown,
                artifacts_dir=artifacts_dir,
                image_mode=image_ref_mode_module.ImageRefMode.REFERENCED,
                **extra,
            )
            markdown = staged_markdown.read_text(encoding="utf-8")
            markdown = self._make_artifact_refs_relative(markdown, staged.stage_dir)
            markdown = self._make_artifact_refs_relative(markdown, output.parent)
        except BaseException:
            staged.discard()
            raise
        return markdown, staged

    def _make_artifact_refs_relative(self, markdown: str, output_dir: Path) -> str:
        resolved = output_dir.resolve()
        prefixes = {
            f"{resolved.as_posix()}/",
            f"{resolved!s}{os.sep}",
        }
        # Tylko pełne ścieżki bezwzględne: krótkie prefiksy względne (`./`, `out/`)
        # mogłyby trafić w zwykły tekst dokumentu.
        normalized = markdown
        for prefix in sorted(prefixes, key=len, reverse=True):
            normalized = normalized.replace(prefix, "")
        return normalized

    def _coerce_positive_int(self, value: object, default: int) -> int:
        try:
            parsed = int(str(value))
        except (TypeError, ValueError):
            return default
        return parsed if parsed > 0 else default

    def _page_count(self, result: object, path: Path) -> int:
        document = getattr(result, "document", None)
        pages = getattr(document, "pages", None)
        if pages is not None:
            try:
                return len(pages)
            except TypeError:
                pass

        pymupdf: Any = importlib.import_module("pymupdf")
        doc = pymupdf.open(str(path))
        try:
            return len(doc)
        finally:
            doc.close()
