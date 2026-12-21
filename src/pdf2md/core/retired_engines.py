"""Silniki usunięte z pdf2md — kod migracyjny dla starych configów, profili i wywołań.

To jedyne miejsce w kodzie, które zna nazwy usuniętych silników. Stary identyfikator nie jest
aliasem innego silnika: pdf2md nigdy nie podstawia po cichu zamiennika. Użycie usuniętego
silnika (``default_engine``, ``--engine``, profil skanu) kończy się czytelnym błędem ze
wskazaniem zamiennika i sposobu naprawy, a stare klucze ``config.toml`` są ignorowane
z jednorazowym ostrzeżeniem (bez ich wartości i bez przepisywania pliku przy odczycie).

Usunięte silniki:

- ``olmocr`` (olmOCR) — E05;
- ``surya`` (samodzielny silnik Surya 0.17) — E12. Surya, której używa Marker 2.x (dodatek
  ``marker``), to zależność Markera, a nie ten silnik.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RetiredEngine:
    """Usunięty silnik: klucz, nazwa wyświetlana, zamiennik i zdanie o zamiennikach."""

    key: str
    name: str
    replacement_key: str
    replacements: str


#: Klucz katalogu usuniętego silnika olmOCR (tak był podawany w ``--engine`` i ``default_engine``).
RETIRED_ENGINE_KEY = "olmocr"
#: Nazwa wyświetlana usuniętego silnika olmOCR.
RETIRED_ENGINE_NAME = "olmOCR"
#: Zalecany zamiennik olmOCR do skanów (klucz katalogu) i zamiennik lokalny bez serwera.
REPLACEMENT_ENGINE_KEY = "paddleocr-vl"
LOCAL_REPLACEMENT_ENGINE_KEY = "marker"

#: Samodzielny silnik Surya 0.17 (usunięty w E12) i jego zamiennik lokalny.
SURYA_ENGINE_KEY = "surya"
SURYA_ENGINE_NAME = "Surya"
SURYA_REPLACEMENT_ENGINE_KEY = "marker"

RETIRED_ENGINES: tuple[RetiredEngine, ...] = (
    RetiredEngine(
        key=RETIRED_ENGINE_KEY,
        name=RETIRED_ENGINE_NAME,
        replacement_key=REPLACEMENT_ENGINE_KEY,
        replacements=(
            f"Zamiennik do skanów: '{REPLACEMENT_ENGINE_KEY}' (PaddleOCR-VL przez serwer vLLM) "
            f"albo '{LOCAL_REPLACEMENT_ENGINE_KEY}' (lokalnie, Marker 2.x z dodatku `marker`)."
        ),
    ),
    RetiredEngine(
        key=SURYA_ENGINE_KEY,
        name=f"{SURYA_ENGINE_NAME} 0.17",
        replacement_key=SURYA_REPLACEMENT_ENGINE_KEY,
        replacements=(
            f"Zamiennik lokalny: '{SURYA_REPLACEMENT_ENGINE_KEY}' (Marker 2.x, który sam korzysta "
            "z nowszej Surya; instalacja: `uv sync --extra marker`). Do skanów przez serwer: "
            f"'{REPLACEMENT_ENGINE_KEY}' albo 'vlm-endpoint'."
        ),
    ),
)

#: Sekcja ``config.toml`` usuniętego silnika olmOCR — wszystkie jej klucze są ignorowane.
LEGACY_CONFIG_SECTION = RETIRED_ENGINE_KEY
#: Klucze ``config.toml`` usuniętego silnika olmOCR (w dowolnej sekcji) — ignorowane.
#: Samodzielna Surya nie miała własnych kluczy konfiguracji.
LEGACY_CONFIG_KEYS = frozenset(
    {
        "olmocr_python",
        "olmocr_model",
        "olmocr_max_model_len",
        "olmocr_gpu_memory_utilization",
        "olmocr_server_url",
    }
)


def _normalize(name: str) -> str:
    return name.strip().lower().replace(" ", "").replace("-", "").replace("_", "")


def retired_engine(name: str) -> RetiredEngine | None:
    """Usunięty silnik wskazany nazwą (klucz albo nazwa wyświetlana, bez prefiksów) albo None."""
    wanted = _normalize(name)
    for engine in RETIRED_ENGINES:
        if wanted in {_normalize(engine.key), _normalize(engine.name)}:
            return engine
    return None


def is_retired_engine(name: str) -> bool:
    """Czy nazwa wskazuje usunięty silnik (klucz albo nazwa wyświetlana, bez prefiksów)."""
    return retired_engine(name) is not None


def retired_engine_name(name: str) -> str | None:
    """Nazwa wyświetlana usuniętego silnika albo None, gdy silnik nie jest usunięty."""
    engine = retired_engine(name)
    return engine.name if engine is not None else None


def retired_engine_replacement(name: str) -> str | None:
    """Klucz zalecanego zamiennika usuniętego silnika albo None."""
    engine = retired_engine(name)
    return engine.replacement_key if engine is not None else None


def retired_engine_notice(name: str) -> str | None:
    """Zdanie o usunięciu silnika z zamiennikiem albo None, gdy silnik nie jest usunięty."""
    engine = retired_engine(name)
    if engine is None:
        return None
    return (
        f"Silnik '{name}' ({engine.name}) został usunięty z pdf2md i nie jest "
        f"zastępowany automatycznie. {engine.replacements}"
    )


def retired_engine_cli_message(name: str) -> str | None:
    """Komunikat CLI dla usuniętego silnika: co się stało i jak to naprawić."""
    engine = retired_engine(name)
    notice = retired_engine_notice(name)
    if engine is None or notice is None:
        return None
    return (
        f"{notice} Podaj silnik jawnie (`--engine {engine.replacement_key}`) albo zmień "
        f"domyślny: `pdf2md config set default_engine {engine.replacement_key}`."
    )


def is_legacy_config_key(key: str) -> bool:
    """Czy klucz ``config.toml`` należał do usuniętego silnika."""
    return key.strip().replace("-", "_").lower() in LEGACY_CONFIG_KEYS
