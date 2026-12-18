"""PaddleOCR-VL — alias silnika `vlm-endpoint` z ustawieniami `paddleocr-vl`.

Zachowuje dotychczasowy klucz silnika (`paddleocr-vl`), nazwę („PaddleOCR-VL”) i klucze
konfiguracji `[paddleocr_vl]` (`paddleocr_vl_url`, `_model`, `_prompt`, `_timeout`) — stare
configi i wywołania `--engine paddleocr-vl` działają bez zmian. Różnica względem v1: każda
strona przechodzi przez strażnika i czyszczenie (zob. `vlm_endpoint_engine`).

pdf2md jest tylko klientem HTTP — nie importuje paddle/paddlepaddle ani nie trzyma modelu
w procesie. Cykl życia serwera zarządza użytkownik (zob. INSTALL.md 7.3).
"""

from __future__ import annotations

import urllib.request  # noqa: F401 — punkt podmiany w testach (urllib.request.urlopen)
from typing import Any

from pdf2md.core.config import get_settings
from pdf2md.engines.vlm_endpoint_engine import (
    PRESETS,
    EndpointConfig,
    VLMEndpointEngine,
    VLMEndpointServerError,
)

#: Zgodność wstecz: dawny wyjątek adaptera to teraz wspólny błąd serwera endpointu.
_PaddleOCRServerError = VLMEndpointServerError

_PRESET = PRESETS["paddleocr-vl"]


class PaddleOCRVLEngine(VLMEndpointEngine):
    """Alias `vlm-endpoint` z ustawieniami `paddleocr-vl` i starymi kluczami `paddleocr_vl_*`."""

    name = "PaddleOCR-VL"
    description = "Serwer pod paddleocr_vl_url odpowiada — wielojęzyczny parser dokumentów VLM"
    package_name = "paddleocr"
    # Zachowane z v1 (metadane katalogu/GUI); obliczenia i tak są po stronie serwera.
    requires_gpu = True
    server_hint = "uruchom go (INSTALL.md 7.3)"

    def _get_settings(self) -> Any:
        # Wywołanie przez nazwę modułu — testy podmieniają `paddleocr_vl_engine.get_settings`.
        return get_settings()

    def endpoint_config(self) -> EndpointConfig:
        """Stare klucze `paddleocr_vl_*`; domyślny adres jak w v1 (localhost:8000)."""
        s = self._get_settings()
        url = str(getattr(s, "paddleocr_vl_url", "") or "").strip().rstrip("/")
        return EndpointConfig(
            url=url or "http://localhost:8000/v1",
            model=str(getattr(s, "paddleocr_vl_model", "") or "") or _PRESET.model,
            prompt=str(getattr(s, "paddleocr_vl_prompt", "") or "") or _PRESET.prompt,
            cleanup=_PRESET.cleanup,
            max_tokens=_PRESET.max_tokens,
            timeout=float(getattr(s, "paddleocr_vl_timeout", 120.0) or 120.0),
            preset=_PRESET.key,
            det_boxes=_PRESET.det_boxes,  # konwencja ramek nieznana → bez sprawdzania obrazu
        )
