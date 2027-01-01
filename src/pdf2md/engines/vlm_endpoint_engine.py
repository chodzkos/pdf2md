"""Silnik „VLM-OCR przez endpoint” — klient HTTP serwera zgodnego z OpenAI (`/v1/chat/completions`).

pdf2md jest tylko klientem: nie uruchamia serwera modelu, nie importuje wag ani GPU. Model
(PaddleOCR-VL, DeepSeek-OCR, Chandra…) serwuje użytkownik — vLLM, llama.cpp, llama-swap.

Nazwane ustawienia modelu (`PRESETS`) określają nazwę modelu, prompt, limit tokenów i sposób
czyszczenia wyniku. Każda strona przechodzi przez:

1. `page_guard.completion_text()` — odpowiedź kompletna (nie ucięta limitem tokenów, nie
   odfiltrowana, poprawny JSON),
2. `page_image_check.extract_boxed_fragments()` — na surowym wyniku, PRZED czyszczeniem:
   fragmenty z ramką `<|det|>` w jawnej konwencji współrzędnych (`det_boxes`),
3. `vlm_cleanup.clean_page()` — usunięcie znaczników `<|det|>`, pustych `<think>`, HTML → Markdown,
4. `page_guard.check_page_text()` — brak pętli powtórzeń,
5. `page_image_check.count_unsupported()` — długi fragment z ramką na pustym, jasnym obszarze
   renderu strony → ostrzeżenie „brak potwierdzenia fragmentu w obrazie” (bez cytatu treści).
   Strona NIE jest odrzucana ani ponawiana, a treść zostaje w wyniku.

Strona odrzucona z powodu, który może zniknąć przy ponowieniu (pętla, limit tokenów, ucięcie),
jest ponawiana RAZ; druga porażka → strona oznaczona jako nieudana (ostrzeżenie z numerem
strony, `metadata["failed_pages"]`). Treść odrzucona NIGDY nie trafia do wyniku.

Połączenia sieciowe: silnik `vlm-endpoint` z pustym `vlm_endpoint_url` (domyślnie) jest wyłączony
i nie wykonuje żadnych połączeń — także w `list-engines`/`doctor`. Alias `paddleocr-vl`
(`PaddleOCRVLEngine`) zachowuje dotychczasowe klucze `paddleocr_vl_*` i zachowanie.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from loguru import logger

from pdf2md.core.config import get_settings
from pdf2md.core.page_numbers import format_page_numbers
from pdf2md.engines.base import ConversionCancelled, ConversionResult
from pdf2md.engines.page_guard import (
    PageRejected,
    check_page_text,
    completion_text,
)
from pdf2md.engines.page_image_check import (
    DET_BOX_MODES,
    DET_BOXES_NORM1000,
    DET_BOXES_OFF,
    count_unsupported,
    extract_boxed_fragments,
    unconfirmed_warning,
)
from pdf2md.engines.vlm_base import VLMEngine
from pdf2md.engines.vlm_cleanup import clean_page
from pdf2md.scan.preprocessing import iter_page_batches

#: Temperatura pierwszej próby (deterministycznie) i ponowienia (inny los próbkowania —
#: przy temperaturze 0 serwer zwykle zwróciłby tę samą pętlę).
FIRST_TEMPERATURE = 0.0
RETRY_TEMPERATURE = 0.3
#: Liczba ponowień strony odrzuconej z powodu ponawialnego (pętla, limit tokenów, ucięcie).
MAX_RETRIES = 1


@dataclass(frozen=True)
class ModelPreset:
    """Nazwane ustawienia modelu serwowanego przez endpoint."""

    key: str
    model: str
    prompt: str
    #: Tryb `vlm_cleanup.clean_page`: none / text / html.
    cleanup: str
    #: `max_tokens` wysyłane do serwera; None = nie wysyłaj (limit serwera). Ucięcie i tak
    #: wykrywa `finish_reason=length`. Domyślnie None, bo zbyt duża wartość względem
    #: `--max-model-len` serwera kończy się błędem HTTP 400 w vLLM.
    max_tokens: int | None = None
    description: str = ""
    #: Konwencja współrzędnych ramek `<|det|>` (`page_image_check.DET_BOX_MODES`): `off` =
    #: nieznana (ramki ignorowane, bez sprawdzania obrazu), `norm1000` = skala 0-1000.
    det_boxes: str = DET_BOXES_OFF


PRESETS: dict[str, ModelPreset] = {
    "paddleocr-vl": ModelPreset(
        key="paddleocr-vl",
        model="PaddlePaddle/PaddleOCR-VL-1.6",
        prompt="OCR:",
        cleanup="text",
        description="PaddleOCR-VL — prompt „OCR:”, wynik tekstowy/Markdown.",
    ),
    "deepseek-ocr": ModelPreset(
        key="deepseek-ocr",
        model="deepseek-ai/DeepSeek-OCR",
        prompt="Free OCR.",
        cleanup="text",
        description="DeepSeek-OCR — prompt „Free OCR.”, usuwane znaczniki <|ref|>/<|det|>.",
        # Ramki ugruntowania DeepSeek-OCR są znormalizowane do 0-999 (mieści się w 0-1000).
        det_boxes=DET_BOXES_NORM1000,
    ),
    "chandra": ModelPreset(
        key="chandra",
        model="datalab-to/chandra",
        # Uproszczony prompt pdf2md (nie oficjalny prompt Chandry): prosi o blokowy HTML,
        # który `html_to_markdown` zamienia na Markdown bez aktywnych znaczników.
        prompt=(
            "OCR this page to HTML. Keep the reading order. Use <h1>-<h6>, <p>, <ul>/<ol>/<li> "
            "and <table> blocks. Output only the HTML."
        ),
        cleanup="html",
        description="Chandra — wynik HTML z blokami zamieniany na Markdown.",
    ),
}

DEFAULT_PRESET = "paddleocr-vl"


def preset_names() -> list[str]:
    """Nazwy wbudowanych ustawień modelu (do walidacji konfiguracji i komunikatów)."""
    return list(PRESETS)


@dataclass(frozen=True)
class EndpointConfig:
    """Efektywne ustawienia jednego wywołania silnika (preset + nadpisania z configu)."""

    url: str
    model: str
    prompt: str
    cleanup: str
    max_tokens: int | None
    timeout: float
    preset: str
    #: Konwencja ramek `<|det|>`: `off` (nieznana) albo `norm1000`.
    det_boxes: str = DET_BOXES_OFF


@dataclass(frozen=True)
class PageOutcome:
    """Wynik jednej próby strony: tekst i liczba fragmentów bez potwierdzenia w obrazie."""

    text: str
    unconfirmed: int = 0


class VLMEndpointServerError(RuntimeError):
    """Serwer nie odpowiada albo zwrócił błąd HTTP — przerywa całą konwersję."""


class VLMEndpointEngine(VLMEngine):
    """Silnik VLM-OCR jako klient HTTP endpointu zgodnego z OpenAI (nazwane ustawienia modelu)."""

    name = "VLM Endpoint"
    description = (
        "Klient serwera VLM zgodnego z OpenAI (vlm_endpoint_url); ustawienia: " + ", ".join(PRESETS)
    )
    package_name = ""
    # Obliczenia po stronie serwera (vLLM na GPU albo llama.cpp na CPU) — lokalne GPU zbędne.
    requires_gpu = False
    #: Komunikat pomocy, gdy serwer nie odpowiada.
    server_hint = "uruchom serwer modelu i ustaw vlm_endpoint_url (docs/ENGINES.md)"

    # ------------------------------------------------------------------
    # Konfiguracja
    # ------------------------------------------------------------------

    def _get_settings(self) -> Any:
        return get_settings()

    def endpoint_config(self) -> EndpointConfig:
        """Preset `vlm_endpoint_preset` + niepuste nadpisania `vlm_endpoint_*`."""
        s = self._get_settings()
        preset_key = str(getattr(s, "vlm_endpoint_preset", DEFAULT_PRESET) or DEFAULT_PRESET)
        preset = PRESETS.get(preset_key)
        if preset is None:
            raise ValueError(
                f"Nieznane ustawienia modelu: {preset_key!r} (dozwolone: {', '.join(PRESETS)})"
            )
        max_tokens = int(getattr(s, "vlm_endpoint_max_tokens", 0) or 0)
        model = str(getattr(s, "vlm_endpoint_model", "") or "").strip() or preset.model
        det_boxes = str(getattr(s, "vlm_endpoint_det_boxes", "") or "").strip().lower()
        if not det_boxes:
            # Konwencja ramek z ustawień tylko dla TEGO modelu; inny model → nieznana (off),
            # chyba że użytkownik jawnie poda `norm1000`.
            det_boxes = preset.det_boxes if model == preset.model else DET_BOXES_OFF
        if det_boxes not in DET_BOX_MODES:
            raise ValueError(
                f"Nieznana konwencja ramek: {det_boxes!r} (dozwolone: {', '.join(DET_BOX_MODES)})"
            )
        return EndpointConfig(
            url=str(getattr(s, "vlm_endpoint_url", "") or "").strip().rstrip("/"),
            model=model,
            prompt=str(getattr(s, "vlm_endpoint_prompt", "") or "") or preset.prompt,
            cleanup=str(getattr(s, "vlm_endpoint_cleanup", "") or "") or preset.cleanup,
            max_tokens=max_tokens if max_tokens > 0 else preset.max_tokens,
            timeout=float(getattr(s, "vlm_endpoint_timeout", 120.0) or 120.0),
            preset=preset.key,
            det_boxes=det_boxes,
        )

    def is_configured(self) -> bool:
        """Czy adres serwera jest ustawiony (pusty = silnik wyłączony, zero połączeń)."""
        try:
            return bool(self.endpoint_config().url)
        except Exception:
            return False

    def _base_url(self) -> str:
        return self.endpoint_config().url

    # ------------------------------------------------------------------
    # Dostępność / model
    # ------------------------------------------------------------------

    def is_available(self) -> bool:
        """Ping serwera: GET {url}/models. Pusty adres → False bez żadnego połączenia.

        Nigdy nie rzuca i niczego ciężkiego nie importuje.
        """
        try:
            base = self._base_url()
        except Exception:
            return False
        if not base:
            return False
        try:
            with urllib.request.urlopen(f"{base}/models", timeout=3) as resp:
                return bool(resp.status == 200)
        except Exception:
            return False

    def load_model(self) -> None:
        """Silnik-usługa: model żyje na serwerze, nic do załadowania."""
        logger.debug(f"{self.name}: silnik-usługa, brak lokalnego modelu do załadowania")

    def unload_model(self) -> None:
        """No-op: pamięć modelu zwalnia się przez zatrzymanie serwera, nie z klienta."""
        logger.debug(f"{self.name}: serwer zewnętrzny — pamięć zwalnia zatrzymanie serwera")

    # ------------------------------------------------------------------
    # Pojedyncza strona
    # ------------------------------------------------------------------

    def _post_page(self, image_path: str, cfg: EndpointConfig, temperature: float) -> Any:
        """POST /chat/completions z obrazem strony; zwraca zdekodowany JSON odpowiedzi.

        Błędy sieci/HTTP → `VLMEndpointServerError`; niepoprawny JSON → `PageRejected`.
        """
        b64 = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
        body: dict[str, Any] = {
            "model": cfg.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{b64}"},
                        },
                        {"type": "text", "text": cfg.prompt},
                    ],
                }
            ],
            "temperature": temperature,
        }
        if cfg.max_tokens is not None:
            body["max_tokens"] = cfg.max_tokens
        req = urllib.request.Request(
            f"{cfg.url}/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=cfg.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            with suppress(Exception):
                detail = exc.read().decode("utf-8", errors="replace")
            logger.error(f"{self.name} HTTP {exc.code}: {detail[:500]}")
            raise VLMEndpointServerError(f"{self.name} HTTP {exc.code}: {detail[:500]}") from exc
        except OSError as exc:
            raise VLMEndpointServerError(
                f"Serwer {self.name} pod {cfg.url} nie odpowiada — {self.server_hint}"
            ) from exc
        try:
            return json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise PageRejected("malformed_response", "odpowiedź nie jest JSON-em") from exc

    def _attempt_page(
        self, image_path: str, cfg: EndpointConfig, temperature: float = FIRST_TEMPERATURE
    ) -> PageOutcome:
        """Jedna próba strony: żądanie → kontrola odpowiedzi → ramki (z surowego wyniku) →
        czyszczenie → kontrola pętli → zgodność długich fragmentów z obrazem (tylko licznik)."""
        data = self._post_page(image_path, cfg, temperature)
        raw = completion_text(data, cfg.max_tokens)
        fragments = extract_boxed_fragments(raw, cfg.det_boxes)
        text = clean_page(raw, cfg.cleanup)
        check_page_text(text)
        unconfirmed = count_unsupported(image_path, fragments) if fragments else 0
        return PageOutcome(text, unconfirmed)

    def _ocr_page(self, image_path: str) -> str:
        """OCR jednej strony bez ponowień (kontrakt `ocr_page`); odrzucenie → `PageRejected`."""
        outcome = self._attempt_page(image_path, self.endpoint_config())
        if outcome.unconfirmed:
            logger.warning(
                f"{self.name}: {Path(image_path).name}: brak potwierdzenia fragmentu w obrazie "
                f"({outcome.unconfirmed})"
            )
        return outcome.text

    def ocr_page_guarded(
        self,
        image_path: str,
        page_no: int,
        cfg: EndpointConfig,
        should_cancel: Callable[[], bool] | None = None,
    ) -> tuple[str | None, str | None]:
        """Strona z ponowieniem — nigdy odrzucona treść:

        - (tekst, None) — strona przyjęta,
        - (tekst, ostrzeżenie) — strona przyjęta, ale długi fragment nie ma potwierdzenia
          w obrazie (treść zostaje, bez ponowienia),
        - (None, ostrzeżenie) — strona nieudana.
        """
        attempt = 0
        while True:
            temperature = FIRST_TEMPERATURE if attempt == 0 else RETRY_TEMPERATURE
            try:
                outcome = self._attempt_page(image_path, cfg, temperature)
            except PageRejected as rej:
                if rej.retryable and attempt < MAX_RETRIES:
                    attempt += 1
                    logger.warning(
                        f"{self.name}: strona {page_no} odrzucona ({rej}) — ponawiam "
                        f"({attempt}/{MAX_RETRIES})"
                    )
                    if should_cancel is not None and should_cancel():
                        raise ConversionCancelled(
                            f"{self.name}: anulowano na stronie {page_no}"
                        ) from None
                    continue
                tries = attempt + 1
                msg = (
                    f"Strona {page_no}: odrzucona przez strażnika ({rej.reason}"
                    f"{': ' + rej.detail if rej.detail else ''}) po {tries} "
                    f"{'próbie' if tries == 1 else 'próbach'} — pominięta w wyniku"
                )
                logger.warning(f"{self.name}: {msg}")
                return None, msg
            if outcome.unconfirmed:
                msg = unconfirmed_warning(page_no, outcome.unconfirmed)
                logger.warning(f"{self.name}: {msg}")
                return outcome.text, msg
            return outcome.text, None

    # ------------------------------------------------------------------
    # Konwersja
    # ------------------------------------------------------------------

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        """Render → OCR per strona (ze strażnikiem i jednym ponowieniem) → złożenie wyniku.

        Serwer niedostępny / błąd HTTP → wynik z pustym Markdownem i komunikatem w `warnings`.
        Strony odrzucone → ostrzeżenie z numerem strony i `metadata["failed_pages"]`.
        Strony z niepotwierdzonym fragmentem → ostrzeżenie z numerem strony, treść w wyniku.
        """
        try:
            cfg = self.endpoint_config()
        except ValueError as exc:
            return self._error_result(pdf_path, str(exc))
        if not cfg.url:
            msg = f"{self.name}: brak adresu serwera — {self.server_hint}"
            logger.error(msg)
            return self._error_result(pdf_path, msg)
        if not self.is_available():
            msg = f"Serwer {self.name} pod {cfg.url} nie odpowiada — {self.server_hint}"
            logger.error(msg)
            return self._error_result(pdf_path, msg)
        try:
            return self._convert_pages(pdf_path, cfg, kwargs)
        except VLMEndpointServerError as exc:
            logger.error(str(exc))
            return self._error_result(pdf_path, str(exc))

    def _convert_pages(
        self, pdf_path: str, cfg: EndpointConfig, kwargs: dict[str, object]
    ) -> ConversionResult:
        output_dir = kwargs.pop("output_dir", None)
        if output_dir is not None:
            # Katalog wołającego (np. work/ Scan Pipeline) — nigdy go nie usuwamy.
            return self._convert_into(pdf_path, cfg, kwargs, Path(str(output_dir)), True)
        # Katalog własny silnika: usuwany po sukcesie, błędzie i anulowaniu.
        with tempfile.TemporaryDirectory(prefix="pdf2md_vlm_") as own_dir:
            return self._convert_into(pdf_path, cfg, kwargs, Path(own_dir), False)

    def _convert_into(
        self,
        pdf_path: str,
        cfg: EndpointConfig,
        kwargs: dict[str, object],
        work_dir: Path,
        keep_output: bool,
    ) -> ConversionResult:
        dpi = int(cast(Any, kwargs.pop("dpi", self.default_dpi)))
        batch_size = int(cast(Any, kwargs.pop("batch_size", 20)))
        should_cancel = cast("Callable[[], bool] | None", kwargs.pop("should_cancel", None))
        png_dir = work_dir / "png"
        ocr_json_dir = work_dir / "ocr_json"
        md_pages_dir = work_dir / "md_pages"
        for d in (png_dir, ocr_json_dir, md_pages_dir):
            d.mkdir(parents=True, exist_ok=True)

        page_markdowns: list[str] = []
        warnings: list[str] = []
        failed_pages: list[int] = []
        page_index = 0
        logger.info(f"{self.name}: model {cfg.model} (ustawienia {cfg.preset}) pod {cfg.url}")
        try:
            for batch_paths in iter_page_batches(
                pdf_path, dpi=dpi, batch_size=batch_size, work_dir=str(png_dir)
            ):
                for png in batch_paths:
                    if should_cancel is not None and should_cancel():
                        raise ConversionCancelled(
                            f"{self.name}: anulowano na stronie {page_index + 1}"
                        )
                    page_index += 1
                    logger.info(f"{self.name}: strona {page_index}…")
                    text, warning = self.ocr_page_guarded(png, page_index, cfg, should_cancel)
                    record: dict[str, object] = {"page": page_index}
                    if text is None:
                        failed_pages.append(page_index)
                        warnings.append(str(warning))
                        record["failed"] = True
                        record["warning"] = warning
                    else:
                        if warning is not None:
                            # brak potwierdzenia w obrazie — tylko ostrzeżenie, treść zostaje
                            warnings.append(warning)
                            record["warning"] = warning
                        page_markdowns.append(text)
                        record["markdown"] = text
                        (md_pages_dir / f"page_{page_index:04d}.md").write_text(
                            text, encoding="utf-8"
                        )
                    (ocr_json_dir / f"page_{page_index:04d}.json").write_text(
                        json.dumps(record, ensure_ascii=False), encoding="utf-8"
                    )
                for png in batch_paths:
                    with suppress(FileNotFoundError):
                        os.remove(png)
        finally:
            self.unload_model()

        if failed_pages:
            summary = (
                f"{self.name}: {len(failed_pages)} z {page_index} stron nieudanych "
                f"(strony: {format_page_numbers(failed_pages)}) — brak ich treści w wyniku"
            )
            warnings.append(summary)
        # Treść sprawdzana PRZED złożeniem: strony z samymi białymi znakami nie dokładają
        # separatora, więc same separatory nie udają niepustego wyniku (empty_output).
        return ConversionResult(
            markdown="\n\n---\n\n".join(t for t in page_markdowns if t.strip()),
            engine_used=self.name,
            pages=page_index,
            warnings=warnings,
            metadata={
                "source": str(pdf_path),
                "dpi": dpi,
                "work_dir": str(work_dir) if keep_output else "",
                "model": cfg.model,
                "preset": cfg.preset,
                "failed_pages": failed_pages,
            },
        )

    def _error_result(self, pdf_path: str, message: str) -> ConversionResult:
        return ConversionResult(
            markdown="",
            engine_used=self.name,
            pages=0,
            warnings=[message],
            metadata={"source": str(pdf_path), "error": message},
        )
