"""Silniki usunięte z pdf2md — kod migracyjny dla starych configów, profili i wywołań.

To jedyne miejsce w kodzie, które zna nazwę usuniętego silnika. Stary identyfikator nie jest
aliasem innego silnika: pdf2md nigdy nie podstawia po cichu zamiennika. Użycie usuniętego
silnika (``default_engine``, ``--engine``, profil skanu) kończy się czytelnym błędem ze
wskazaniem zamiennika i sposobu naprawy, a stare klucze ``config.toml`` są ignorowane
z jednorazowym ostrzeżeniem (bez ich wartości i bez przepisywania pliku przy odczycie).
"""

from __future__ import annotations

#: Klucz katalogu usuniętego silnika (tak był podawany w ``--engine`` i ``default_engine``).
RETIRED_ENGINE_KEY = "olmocr"
#: Nazwa wyświetlana usuniętego silnika.
RETIRED_ENGINE_NAME = "olmOCR"
#: Zalecany zamiennik do skanów (klucz katalogu) i zamiennik lokalny bez serwera.
REPLACEMENT_ENGINE_KEY = "paddleocr-vl"
LOCAL_REPLACEMENT_ENGINE_KEY = "surya"

#: Sekcja ``config.toml`` usuniętego silnika — wszystkie jej klucze są ignorowane.
LEGACY_CONFIG_SECTION = RETIRED_ENGINE_KEY
#: Klucze ``config.toml`` usuniętego silnika (w dowolnej sekcji) — ignorowane.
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


def is_retired_engine(name: str) -> bool:
    """Czy nazwa wskazuje usunięty silnik (klucz albo nazwa wyświetlana, bez prefiksów)."""
    return _normalize(name) == _normalize(RETIRED_ENGINE_KEY)


def retired_engine_notice(name: str) -> str | None:
    """Zdanie o usunięciu silnika z zamiennikiem albo None, gdy silnik nie jest usunięty."""
    if not is_retired_engine(name):
        return None
    return (
        f"Silnik '{name}' ({RETIRED_ENGINE_NAME}) został usunięty z pdf2md i nie jest "
        f"zastępowany automatycznie. Zamiennik do skanów: '{REPLACEMENT_ENGINE_KEY}' "
        f"(PaddleOCR-VL przez serwer vLLM) albo '{LOCAL_REPLACEMENT_ENGINE_KEY}' (lokalnie)."
    )


def retired_engine_cli_message(name: str) -> str | None:
    """Komunikat CLI dla usuniętego silnika: co się stało i jak to naprawić."""
    notice = retired_engine_notice(name)
    if notice is None:
        return None
    return (
        f"{notice} Podaj silnik jawnie (`--engine {REPLACEMENT_ENGINE_KEY}`) albo zmień "
        f"domyślny: `pdf2md config set default_engine {REPLACEMENT_ENGINE_KEY}`."
    )


def is_legacy_config_key(key: str) -> bool:
    """Czy klucz ``config.toml`` należał do usuniętego silnika."""
    return key.strip().replace("-", "_").lower() in LEGACY_CONFIG_KEYS
