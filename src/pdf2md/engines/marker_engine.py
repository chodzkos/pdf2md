"""Adapter silnika Marker 2.x (dodatek ``marker``: ``uv sync --extra marker``).

Marker (``marker-pdf`` >= 2.2) ma kod na licencji Apache-2.0; wagi modeli Datalab (Indra, Surya)
są na zmodyfikowanej licencji AI Pubs OpenRAIL-M — zob. ``docs/ENGINES.md``. Adapter udostępnia
trzy tryby Markera (``marker_mode``):

- ``no_ocr`` — warstwa tekstu PDF i układ strony (Indra ONNX) na CPU, bez OCR;
- ``fast`` (domyślny w pdf2md) — układ i OCR Indra ONNX w procesie, CPU, bez serwera;
- ``balanced`` — jak ``fast``, ale tabele, wzory i skany trafiają do VLM Surya 2.5 przez serwer
  inferencji: Marker sam uruchamia lokalny serwer (vLLM w Dockerze na GPU NVIDIA albo
  ``llama-server`` z llama.cpp) albo używa serwera wskazanego w ``SURYA_INFERENCE_URL``.

Trybu ``vllm`` Markera (pełny VLM na każdej stronie) adapter nie udostępnia. Surya, z której
korzysta Marker 2.x, to jego zależność — nie ma nic wspólnego z usuniętym silnikiem ``surya``
(Surya 0.17) z pdf2md 1.x.

Bez cichej chmury: ``use_llm`` Markera domyślnie woła chmurowe Gemini, więc adapter włącza LLM
tylko z jawnie podaną usługą (``llm_service``). Import Markera następuje dopiero w ``convert``.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger
from packaging.version import InvalidVersion, Version

from pdf2md.core.config import MARKER_MODES, get_settings
from pdf2md.engines.base import ConversionEngine, ConversionResult

#: Pakiet i minimalna wersja (API 2.x: ``mode``, Indra ONNX, serwer inferencji Surya).
MARKER_PACKAGE = "marker-pdf"
MIN_MARKER = "2.2"
INSTALL_HINT = "uv sync --extra marker"

#: Opcje pdf2md (CLI, Scan Pipeline), które nie są opcjami Markera — nie trafiają do jego configu.
_PDF2MD_ONLY_OPTIONS = ("lang", "dpi", "batch_size", "output_dir", "should_cancel", "allow_empty")

#: Opcje configu Markera, którymi steruje wyłącznie adapter — kwargs ich nie nadpisują.
_ADAPTER_CONTROLLED_KEYS = frozenset(
    {
        "mode",
        "use_llm",
        "llm_service",
        "output_format",
        "disable_multiprocessing",
        "pdftext_workers",
    }
)

#: Ustawienia batchy modeli Surya 0.17 z Markera 1.x. Marker 2.x ich nie czyta (układ i tabele
#: liczy Indra ONNX, OCR VLM — serwer inferencji), więc adapter tylko o nich ostrzega.
_MARKER_1X_BATCH_SETTINGS = (
    "marker_recognition_batch_size",
    "marker_detector_batch_size",
    "marker_layout_batch_size",
    "marker_table_rec_batch_size",
)


@dataclass(frozen=True)
class MarkerApi:
    """Obiekty API Markera 2.x używane przez adapter (importowane leniwie)."""

    config_parser: Any
    pdf_converter: Any
    create_model_dict: Any
    text_from_rendered: Any
    convert_if_not_rgb: Any
    shutdown_models: Any = None


def _installed_marker_version() -> str | None:
    """Wersja ``marker-pdf`` z metadanych albo None — bez importowania Markera."""
    try:
        return importlib.metadata.version(MARKER_PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return None


def _supported(version: str | None) -> bool:
    """Czy wersja spełnia minimum 2.2 (PEP 440; wydanie próbne poprzedza końcowe)."""
    if version is None:
        return False
    try:
        parsed = Version(version)
        return parsed.major == 2 and parsed >= Version(MIN_MARKER)
    except InvalidVersion:
        return False


class MarkerEngine(ConversionEngine):
    """Adapter uniwersalnego konwertera Marker 2.x."""

    name = "Marker"
    description = (
        "Uniwersalny konwerter Marker 2.x: tryby no_ocr / fast (CPU, domyślny) / balanced."
    )
    supports_ocr = True
    supports_llm = True

    def is_available(self) -> bool:
        """Marker >= 2.2 po metadanych pakietu, bez importowania Markera."""
        return _supported(_installed_marker_version())

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        """Konwertuje PDF do Markdown przez Marker 2.x."""
        version = _installed_marker_version()
        if not self.is_available():
            found = f"jest {version}" if version else "brak pakietu marker-pdf"
            raise RuntimeError(
                f"Silnik Marker wymaga marker-pdf >= {MIN_MARKER}, < 3 ({found}). "
                f"Zainstaluj go poleceniem: {INSTALL_HINT}"
            )

        path = Path(pdf_path)
        settings = get_settings()
        mode = self._marker_mode(kwargs.pop("marker_mode", None), settings)
        warnings: list[str] = []
        use_llm, llm_service = self._llm_choice(
            bool(kwargs.pop("use_llm", False)), kwargs.pop("llm_service", None), warnings
        )
        marker_device = kwargs.pop("marker_device", settings.marker_device)
        torch_device = kwargs.pop("torch_device", marker_device)
        marker_workers_value = kwargs.pop("marker_workers", None)
        if marker_workers_value is None:
            marker_workers_value = kwargs.pop("pdftext_workers", settings.marker_workers)
        else:
            kwargs.pop("pdftext_workers", None)
        marker_workers = self._coerce_positive_int(marker_workers_value, default=1)
        output_path = kwargs.pop("output_path", None)
        output_dir = kwargs.get("output_dir")
        marker_max_pages = self._coerce_optional_positive_int(
            kwargs.pop("marker_max_pages", settings.marker_max_pages)
        )
        for key in _PDF2MD_ONLY_OPTIONS:
            kwargs.pop(key, None)

        if output_path:
            marker_output_path = Path(str(output_path))
        elif output_dir:
            marker_output_path = Path(str(output_dir)) / f"{path.stem}.md"
        else:
            marker_output_path = path.with_suffix(".md")

        model_dict: dict[str, Any] | None = None
        api: MarkerApi | None = None
        try:
            self._configure_worker_env(marker_workers)
            self._configure_marker_env(settings)
            self._configure_torch_device(torch_device)
            self._log_mode(mode)
            api = self._load_marker_api()

            config = self._build_config(
                mode=mode,
                use_llm=use_llm,
                llm_service=llm_service,
                kwargs=kwargs,
                workers=marker_workers,
                max_pages=marker_max_pages,
            )
            config_parser = api.config_parser(config)
            model_dict = api.create_model_dict(load_indra=True, no_server=mode != "balanced")
            converter = api.pdf_converter(
                config=config_parser.generate_config_dict(),
                artifact_dict=model_dict,
                processor_list=config_parser.get_processors(),
                renderer=config_parser.get_renderer(),
                llm_service=llm_service,
            )

            logger.info(f"Konwertuję {path} przez Marker {version} (tryb {mode})")
            rendered = converter(str(path))
            markdown, _, images = api.text_from_rendered(rendered)
            markdown = self._save_inline_images(
                images, marker_output_path, api.convert_if_not_rgb, str(markdown)
            )
            pages = self._converted_page_count(converter, path)
        except Exception:
            logger.exception(f"Marker nie zdołał przekonwertować pliku: {path}")
            raise
        finally:
            if api is not None and model_dict is not None:
                self._shutdown(api, model_dict)

        metadata = self._extract_metadata(rendered)
        metadata["marker_mode"] = mode
        return ConversionResult(
            markdown=str(markdown),
            engine_used=self.name,
            pages=pages,
            warnings=warnings,
            metadata=metadata,
        )

    @staticmethod
    def _marker_mode(override: object, settings: Any) -> str:
        """Tryb z kwargs (na jeden przebieg) albo z ``marker_mode`` w konfiguracji."""
        raw = override if override is not None else getattr(settings, "marker_mode", "fast")
        mode = str(raw).strip().lower()
        if mode not in MARKER_MODES:
            raise ValueError(
                f"marker_mode musi mieć wartość: {', '.join(MARKER_MODES)} (jest {raw!r})"
            )
        return mode

    @staticmethod
    def _llm_choice(
        use_llm: bool, llm_service: object, warnings: list[str]
    ) -> tuple[bool, str | None]:
        """LLM Markera tylko z jawną usługą — nigdy domyślne (chmurowe) Gemini."""
        if not use_llm:
            return False, None
        if isinstance(llm_service, str) and llm_service.strip():
            logger.info(f"Marker: use_llm z usługą {llm_service.strip()}")
            return True, llm_service.strip()
        message = (
            "Marker: use_llm bez jawnej usługi (llm_service) — domyślna usługa Markera to "
            "chmurowe Gemini, więc konwertuję bez LLM."
        )
        logger.warning(message)
        warnings.append(message)
        return False, None

    @staticmethod
    def _log_mode(mode: str) -> None:
        if mode != "balanced":
            return
        if os.environ.get("SURYA_INFERENCE_URL"):
            # Bez wartości: adres może wskazywać prywatny serwer.
            logger.info(
                "Marker balanced: VLM Surya przez serwer z SURYA_INFERENCE_URL (ustawiony "
                "poza pdf2md)."
            )
        else:
            logger.info(
                "Marker balanced: przy pierwszym trudnym fragmencie Marker uruchomi lokalny "
                "serwer inferencji Surya (vLLM w Dockerze na GPU NVIDIA albo llama-server)."
            )

    def _build_config(
        self,
        *,
        mode: str,
        use_llm: bool,
        llm_service: str | None,
        kwargs: dict[str, object],
        workers: int,
        max_pages: int | None,
    ) -> dict[str, object]:
        """Buduje opcje dla ``ConfigParser`` Markera 2.x.

        Klucze, którymi steruje adapter (tryb, LLM, format, workery), nie mogą zostać nadpisane
        przez dowolne kwargs — inaczej np. ``mode="balanced"`` ominąłby walidację ``marker_mode``
        i rozjechał się z ``no_server`` przy ładowaniu modeli.
        """
        overridden = sorted(key for key in kwargs if key in _ADAPTER_CONTROLLED_KEYS)
        if overridden:
            logger.warning(
                f"Marker: ignoruję opcje {', '.join(overridden)} — tryb ustawia się przez "
                "marker_mode, a LLM przez use_llm z jawnym llm_service."
            )
        config: dict[str, object] = {
            key: value for key, value in kwargs.items() if key not in _ADAPTER_CONTROLLED_KEYS
        }
        config["output_format"] = "markdown"
        config["mode"] = mode
        config["use_llm"] = use_llm
        if llm_service is not None:
            config["llm_service"] = llm_service
        limited_page_range = self._limited_page_range(config.get("page_range"), max_pages)
        if limited_page_range is not None:
            config["page_range"] = limited_page_range
        config["disable_multiprocessing"] = True
        config["pdftext_workers"] = workers
        return config

    def _load_marker_api(self) -> MarkerApi:
        """Importuje Marker dopiero w momencie konwersji."""
        config_module = importlib.import_module("marker.config.parser")
        converter_module = importlib.import_module("marker.converters.pdf")
        models_module = importlib.import_module("marker.models")
        output_module = importlib.import_module("marker.output")
        return MarkerApi(
            config_parser=config_module.ConfigParser,
            pdf_converter=converter_module.PdfConverter,
            create_model_dict=models_module.create_model_dict,
            text_from_rendered=output_module.text_from_rendered,
            convert_if_not_rgb=output_module.convert_if_not_rgb,
            shutdown_models=getattr(models_module, "shutdown_models", None),
        )

    @staticmethod
    def _shutdown(api: MarkerApi, model_dict: dict[str, Any]) -> None:
        """Zatrzymuje serwer inferencji, jeśli uruchomił go ten proces (tryb balanced)."""
        if api.shutdown_models is None:
            return
        try:
            api.shutdown_models(model_dict)
        except Exception as exc:
            logger.warning(f"Marker: nie udało się zatrzymać serwera inferencji: {exc}")

    def _extract_metadata(self, rendered: object) -> dict[str, object]:
        """Wyciąga metadane z obiektu renderowanego, jeśli Marker je zwraca."""
        metadata = getattr(rendered, "metadata", {})
        return dict(metadata) if isinstance(metadata, dict) else {}

    def _save_inline_images(
        self,
        images: object,
        output_path: Path,
        convert_if_not_rgb: Any,
        markdown: str,
    ) -> str:
        """Zapisuje obrazy Markera jako prawdziwe PNG i przepisuje referencje w Markdown.

        Marker nazywa obrazy z rozszerzeniem ``.jpeg``, ale zwraca je jako obrazy PIL zapisywane
        tutaj w formacie PNG. Zapisujemy pod nazwą z suffixem ``.png`` (zgodnym z faktycznym
        formatem) i podmieniamy każdą referencję w Markdownie. Zwraca zaktualizowany Markdown.
        """
        if not isinstance(images, dict) or not images:
            return markdown

        renames: dict[str, str] = {}
        saved = 0
        for img_name, img in images.items():
            if not isinstance(img_name, str):
                continue
            # Zachowaj strukturę podkatalogów, zmień wyłącznie suffix. as_posix() — referencje
            # w Markdownie zawsze z ukośnikiem, także na Windows.
            png_name = Path(img_name).with_suffix(".png").as_posix()
            image_path = self._inline_image_path(output_path, png_name)
            image_path.parent.mkdir(parents=True, exist_ok=True)
            converted = convert_if_not_rgb(img)
            converted.save(image_path, format="PNG")
            saved += 1
            if png_name != img_name:
                renames[img_name] = png_name
        if saved:
            logger.info(f"Zapisano obrazy Markera: {saved} plik(ów)")
        for old_name, new_name in renames.items():
            markdown = markdown.replace(old_name, new_name)
        return markdown

    def _inline_image_path(self, output_path: Path, img_name: str) -> Path:
        image_path = Path(img_name)
        if image_path.is_absolute():
            return image_path
        return output_path.parent / image_path

    def _converted_page_count(self, converter: object, path: Path) -> int:
        """Liczba stron przetworzonych przez Marker; zapasowo z pypdf (bez PyMuPDF)."""
        page_count = getattr(converter, "page_count", None)
        if isinstance(page_count, int) and page_count > 0:
            return page_count

        from pypdf import PdfReader

        return len(PdfReader(str(path)).pages)

    def _configure_marker_env(self, settings: Any) -> None:
        """Ustawia ``TORCH_DEVICE`` przed importem Markera; ostrzega o ustawieniach Markera 1.x.

        W Markerze 2.x ``TORCH_DEVICE`` wybiera urządzenie małych modeli lokalnych. Batche modeli
        Surya 0.17 (``marker_*_batch_size``) nie mają już odpowiednika — nie ustawiamy dla nich
        zmiennych środowiskowych. Istniejących zmiennych nie nadpisujemy.
        """
        if settings.marker_torch_device:
            os.environ.setdefault("TORCH_DEVICE", settings.marker_torch_device)
        stale = [key for key in _MARKER_1X_BATCH_SETTINGS if getattr(settings, key, 0)]
        if stale:
            logger.warning(
                f"Ustawienia {', '.join(stale)} dotyczą Markera 1.x (modele Surya 0.17) i są "
                "ignorowane przez Marker 2.x. Ustaw je na 0 albo usuń z config.toml."
            )

    def _configure_worker_env(self, workers: int) -> None:
        """Ustawia limity workerów przed importem Markera."""
        worker_count = str(workers)
        os.environ["PDFTEXT_WORKERS"] = worker_count
        os.environ["NUM_WORKERS"] = worker_count

    def _configure_torch_device(self, torch_device: object) -> None:
        """Ustawia urządzenie Markera przed importem jego modułów.

        Marker 2.x nie wymaga torcha: jego brak (albo błąd) przy pustym urządzeniu oznacza CPU.
        """
        if os.environ.get("TORCH_DEVICE"):
            return

        if torch_device not in (None, ""):
            os.environ["TORCH_DEVICE"] = str(torch_device)
            return

        try:
            torch: Any = importlib.import_module("torch")
            if not torch.cuda.is_available():
                return
            major, minor = torch.cuda.get_device_capability(0)
            device_arch = f"sm_{major}{minor}"
            supported_arches = set(torch.cuda.get_arch_list())
        except Exception as exc:
            os.environ["TORCH_DEVICE"] = "cpu"
            logger.warning(f"Nie udało się zweryfikować CUDA dla Markera, wymuszam CPU: {exc}")
            return

        if supported_arches and device_arch not in supported_arches:
            os.environ["TORCH_DEVICE"] = "cpu"
            logger.warning(
                "CUDA widoczna, ale nieobsługiwana przez zainstalowany PyTorch "
                f"({device_arch}; obsługiwane: {', '.join(sorted(supported_arches))}). "
                "Marker zostanie uruchomiony na CPU."
            )

    def _limited_page_range(self, page_range: object, max_pages: int | None) -> object:
        """Ogranicza zakres stron do konserwatywnego maksimum."""
        if max_pages is None:
            return page_range
        if page_range in (None, ""):
            return "0" if max_pages == 1 else f"0-{max_pages - 1}"

        pages = self._parse_page_range(page_range)
        if pages is None:
            return page_range
        return ",".join(str(page) for page in pages[:max_pages])

    def _parse_page_range(self, page_range: object) -> list[int] | None:
        if isinstance(page_range, str):
            pages: list[int] = []
            for item in page_range.split(","):
                if not item:
                    continue
                if "-" in item:
                    start, end = item.split("-", maxsplit=1)
                    pages.extend(range(int(start), int(end) + 1))
                else:
                    pages.append(int(item))
            return sorted(set(pages))
        if isinstance(page_range, range):
            return list(page_range)
        if isinstance(page_range, (list, tuple, set)):
            return sorted({int(page) for page in page_range})
        return None

    def _coerce_positive_int(self, value: object, default: int) -> int:
        if not isinstance(value, (int, str, float)):
            return default
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return max(1, number)

    def _coerce_optional_positive_int(self, value: object) -> int | None:
        if value in (None, "", 0, "0"):
            return None
        if not isinstance(value, (int, str, float)):
            return None
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None
