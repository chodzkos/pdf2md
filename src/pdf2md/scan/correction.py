"""Korekta OCR per strona przez LLM z Fazy 1 (preferowany lokalny Ollama + Qwen3 14B).

KOLEJNOŚĆ I VRAM: faza korekty uruchamia się DOPIERO po tym, jak silnik VLM zwolnił VRAM
(``engine.unload_model()`` z Etapu 12). Pełną sekwencję (cały OCR → unload VLM → korekta)
wymusza ScanPipelineEngine (Etap 14). Tu dajemy:
- ``log_free_vram()`` jako guard przed startem korekty (ostrzega, gdy model wizyjny nie zniknął),
- ``release_ollama_model()`` do wyładowania modelu korekty po jej zakończeniu (Ollama domyślnie
  trzyma model 5 min w VRAM; ``keep_alive=0`` zwalnia go natychmiast).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from pdf2md.core.prompts import SCAN_CORRECTION_PROMPT
from pdf2md.llm.base import LLMProvider

#: Próg ostrzeżenia: jeśli wolne VRAM < tego ułamka całości, model wizyjny pewnie nie zniknął.
_LOW_VRAM_FRACTION = 0.4
#: Kod ostrzeżenia (prefiks komunikatu): LLM oddał pustą korektę strony z niepustym OCR.
EMPTY_CORRECTION_CODE = "llm_empty_correction"


def needs_correction(md: str) -> bool:
    """Czy strona trafi do LLM: puste strony (same białe znaki) są pomijane bez wywołania."""
    return bool(md.strip())


@dataclass
class CorrectionUsage:
    """Stan korekty JEDNEJ konwersji: dostawca, do którego faktycznie poszła strona.

    Ustawia go wyłącznie ``correct_page`` — tuż przed pierwszym ``provider.correct``. Plan
    (strony z tekstem, wskazany dostawca) niczego tu nie zmienia: błąd przed pierwszym
    wywołaniem zostawia ``provider is None``. Ten sam sygnał decyduje o zwolnieniu modelu.
    """

    provider: str | None = None

    @property
    def started(self) -> bool:
        return self.provider is not None


def correct_page(
    md: str,
    provider: LLMProvider,
    usage: CorrectionUsage | None = None,
    *,
    page: int | None = None,
    warnings: list[str] | None = None,
) -> str:
    """Koryguje OCR jednej strony konserwatywnie (SCAN_CORRECTION_PROMPT).

    Puste strony zwraca bez zmian (nie marnuje wywołania LLM). Korekta NIE parafrazuje
    ani nie streszcza — prompt wymusza poprawę wyłącznie oczywistych błędów OCR.
    ``usage`` (opcjonalne) dostaje nazwę dostawcy tuż przed pierwszym wywołaniem LLM.

    Pusta korekta (także same białe znaki) niepustej strony nie kasuje jej: zostaje tekst
    OCR, a ostrzeżenie z numerem strony źródła ``page`` idzie do dziennika i do ``warnings``.
    """
    if not needs_correction(md):
        return md
    if usage is not None and not usage.started:
        usage.provider = str(provider.name)
    corrected = provider.correct(md, system_prompt=SCAN_CORRECTION_PROMPT, temperature=0.0)
    if not corrected.strip():
        where = f"strona {page}" if page is not None else "strona o nieznanym numerze"
        message = (
            f"{EMPTY_CORRECTION_CODE}: {where}: dostawca LLM zwrócił pustą korektę — "
            "zachowano tekst OCR."
        )
        logger.warning(f"Korekta LLM: {message}")
        if warnings is not None:
            warnings.append(message)
        return md
    return corrected


def correct_pages_batch(
    md_dir: str,
    provider: LLMProvider,
    output_dir: str,
    usage: CorrectionUsage | None = None,
    *,
    page_numbers: list[int] | None = None,
    warnings: list[str] | None = None,
) -> list[str]:
    """Koryguje wszystkie strony ``*.md`` z ``md_dir`` i zapisuje do ``output_dir``.

    ``warnings`` (opcjonalne) zbiera ostrzeżenia o pustej korekcie. ``page_numbers`` to numery
    stron źródła kolejnych plików; bez nich — albo gdy ich liczba różni się od liczby plików —
    numerem jest pozycja na liście.

    Przed startem loguje wolne VRAM (guard). Model korekty jest wyładowywany dokładnie raz,
    gdy choć jedna strona trafiła do LLM — także po błędzie korekty albo zapisu strony (błąd
    idzie dalej nietknięty); same puste strony niczego nie ładują, więc nie ma czego zwalniać.
    ``usage`` (opcjonalne) to stan konwersji wołającego — zob. ``CorrectionUsage``.
    Zwraca listę ścieżek zapisanych plików w kolejności stron.
    """
    usage = usage if usage is not None else CorrectionUsage()
    src = Path(md_dir)
    dst = Path(output_dir)
    dst.mkdir(parents=True, exist_ok=True)

    log_free_vram("przed korektą LLM")

    written: list[str] = []
    try:
        md_files = sorted(src.glob("*.md"))
        if page_numbers is None or len(page_numbers) != len(md_files):
            page_numbers = list(range(1, len(md_files) + 1))
        for number, md_file in zip(page_numbers, md_files, strict=True):
            corrected = correct_page(
                md_file.read_text(encoding="utf-8"),
                provider,
                usage,
                page=number,
                warnings=warnings,
            )
            out_path = dst / md_file.name
            out_path.write_text(corrected, encoding="utf-8")
            written.append(str(out_path))
        logger.info(f"Korekta zakończona: {len(written)} stron → {dst}")
    finally:
        if usage.started:
            release_ollama_model(provider)
    return written


def log_free_vram(label: str = "") -> float | None:
    """Loguje wolne VRAM (GB) i ostrzega, jeśli wygląda na to, że VLM nie zwolnił pamięci.

    Zwraca wolne GB albo None, gdy CUDA/torch niedostępne. Nigdy nie rzuca.
    """
    try:
        import torch

        if not torch.cuda.is_available():
            return None
        free, total = torch.cuda.mem_get_info()
        free_gb = float(free) / 1024**3
        total_gb = float(total) / 1024**3
        logger.info(f"VRAM ({label}): wolne {free_gb:.1f} / {total_gb:.1f} GB")
        if total and free / total < _LOW_VRAM_FRACTION:
            logger.warning(
                "Mało wolnego VRAM przed korektą — czy silnik VLM wywołał unload_model()? "
                "Korekta i model wizyjny nie mogą być załadowane jednocześnie (OOM na 24 GB)."
            )
        return free_gb
    except Exception:
        return None


def release_ollama_model(provider: LLMProvider) -> bool:
    """Best-effort: wyładuj model Ollamy z VRAM (keep_alive=0). Zwraca True przy sukcesie.

    Działa tylko dla dostawcy Ollama (rozpoznanego po nazwie i metodzie ``_base_url``).
    Dla innych dostawców (chmura) to no-op. Nigdy nie rzuca. Zwalniany jest model, którego
    dostawca faktycznie używa (``_resolve_model()``), także związany przez ``bind_model``.
    """
    base_url_fn = getattr(provider, "_base_url", None)
    if not callable(base_url_fn) or "ollama" not in provider.name.lower():
        return False
    try:
        import json
        import urllib.request

        # Ten sam model, którym szła korekta: override per-uruchomienie (`llm_cleanup.model`,
        # `--llm-model`) → konfiguracja → fallback. Inaczej zwolniony zostałby inny model,
        # a faktycznie załadowany dalej zajmowałby VRAM.
        model = provider._resolve_model()
        payload = json.dumps({"model": model, "keep_alive": 0}).encode()
        req = urllib.request.Request(
            f"{base_url_fn()}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10):
            pass
        logger.debug(f"Ollama: wysłano keep_alive=0 dla modelu {model} (zwolnienie VRAM)")
        return True
    except Exception as exc:
        logger.debug(f"Ollama keep_alive=0 nie powiodło się (pomijam): {exc}")
        return False
