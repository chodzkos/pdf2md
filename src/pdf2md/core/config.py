"""Konfiguracja aplikacji — źródłem prawdy jest ~/.config/pdf2md/config.toml.

Plik .env służy wyłącznie jako override DEWELOPERSKI i jest ładowany tylko w trybie dev
(`PDF2MD_DEV=1`) — produkcyjnie ignorowany, żeby cudzy .env w katalogu uruchomienia nie
nadpisał po cichu ustawień. Kolejność ładowania: config.toml → .env (tylko dev) → cache.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import tomllib
from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, ClassVar

from loguru import logger
from pydantic import Field, PrivateAttr, ValidationError, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from pdf2md.core.retired_engines import (
    LEGACY_CONFIG_SECTION,
    RETIRED_ENGINE_NAME,
    is_legacy_config_key,
)

_CONFIG_DIR = Path.home() / ".config" / "pdf2md"
_CONFIG_FILE = _CONFIG_DIR / "config.toml"
#: Czy w tym procesie ostrzeżono już o kluczach usuniętego silnika (ostrzeżenie jednorazowe).
_legacy_keys_warned = False

#: Wbudowane ustawienia modelu silnika `vlm-endpoint` i tryby czyszczenia. Kopia kluczy
#: z `engines.vlm_endpoint_engine.PRESETS` / `engines.vlm_cleanup.CLEAN_MODES` — config nie
#: importuje pakietu silników; zgodność pilnuje test.
VLM_ENDPOINT_PRESETS = ("paddleocr-vl", "deepseek-ocr", "chandra")
VLM_ENDPOINT_CLEANUP_MODES = ("none", "text", "html")
#: Konwencje współrzędnych ramek `<|det|>` (kopia `engines.page_image_check.DET_BOX_MODES`).
VLM_ENDPOINT_DET_BOX_MODES = ("off", "norm1000")

#: Silniki OCR Doclinga obsługiwane przez adapter (E11). `auto` = jeden język wybiera Docling,
#: kilka — adapter (silnik czytający cały zestaw); `tesseract_cli` = binarka `tesseract`,
#: `tesserocr` = wiązania Pythona.
DOCLING_OCR_ENGINES = ("auto", "rapidocr", "easyocr", "tesseract_cli", "tesserocr")
#: Pipeline Doclinga: `standard` (układ + OCR + tabele) albo eksperymentalny `vlm` (lokalny VLM).
DOCLING_PIPELINES = ("standard", "vlm")
#: Tryby Markera 2.x udostępniane przez adapter (E12): `no_ocr` (warstwa tekstu, CPU), `fast`
#: (Indra ONNX w procesie, CPU — domyślny), `balanced` (VLM Surya przez lokalny serwer inferencji).
MARKER_MODES = ("no_ocr", "fast", "balanced")

#: Stara nazwa klucza poziomu MinerU. Działa jako alias `mineru_tier` (z ostrzeżeniem) do
#: wydania 2.0 włącznie; zapis konfiguracji przenosi wartość pod nową nazwę.
MINERU_TIER_ALIAS = "mineru_backend"
#: Poziom MinerU: mała litera/cyfra na początku, potem litery, cyfry, `.`, `_`, `-`. Nazwy
#: poziomów sprawdza dopiero zainstalowane MinerU; tu tylko kształt (nigdy opcja CLI).
_MINERU_TIER_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
#: Ostrzeżenia o aliasie `mineru_backend` już wypisane w tym procesie (źródło, rodzaj).
_mineru_alias_warned: set[str] = set()

_DEFAULT_TOML = """\
# Konfiguracja pdf2md
# Edytuj ten plik lub używaj komendy: pdf2md config set <klucz> <wartość>

[llm]
enabled = false
provider = "none"
mode = "none"
anthropic_model = ""
openai_model = ""
gemini_model = ""
ollama_model = "qwen3:14b"
ollama_url = "http://localhost:11434"

[local_llm]
# Dostawca `local`: własny serwer zgodny z OpenAI (/v1/chat/completions), np. llama.cpp,
# llama-swap, vLLM. Pusty adres = dostawca wyłączony (żadnych połączeń).
# Przykład: local_llm_url = "http://localhost:8080/v1"
local_llm_url = ""
local_llm_model = ""
local_llm_timeout = 120.0

[conversion]
default_engine = "pymupdf4llm"
default_output_dir = ""
default_language = "pol+eng"
# Backend eksportu EPUB: pandoc (domyślny) albo calibre (ebook-convert)
epub_backend = "pandoc"

[marker]
# Tryb Markera 2.x: fast (domyślny, CPU, bez serwera), no_ocr (tylko warstwa tekstu)
# albo balanced (VLM Surya przez lokalny serwer inferencji uruchamiany przez Markera).
marker_mode = "fast"
marker_device = "cpu"
marker_workers = 1
# 0 = cały dokument (domyślnie); wartość dodatnia ogranicza liczbę stron (debug/test)
marker_max_pages = 0
marker_torch_device = ""
# Batche modeli Surya 0.17 z Markera 1.x — Marker 2.x ich nie używa (zostaw 0).
marker_recognition_batch_size = 0
marker_detector_batch_size = 0
marker_layout_batch_size = 0
marker_table_rec_batch_size = 0

[docling]
docling_device = "auto"
# Silnik OCR Doclinga: auto (silnik czytający cały zestaw języków), rapidocr, easyocr,
# tesseract_cli, tesserocr.
# Język OCR (--lang, np. pol+eng) jest przekładany na format wybranego silnika.
docling_ocr_engine = "auto"
# Pipeline: standard (domyślny) albo vlm (eksperymentalny, lokalny model VLM, bez usług zdalnych)
docling_pipeline = "standard"

[mineru]
# Poziom MinerU 4.x: basic (domyślny, CPU). Dla MinerU 3.x: basic = backend pipeline,
# inne wartości (np. vlm) są przekazywane jako backend (-b). Stara nazwa: mineru_backend.
mineru_tier = "basic"

[paddleocr_vl]
# Silnik-usługa: serwer OpenAI-compatible (vLLM). pdf2md jest tylko klientem HTTP.
paddleocr_vl_url = "http://localhost:8000/v1"
paddleocr_vl_model = "PaddlePaddle/PaddleOCR-VL-1.6"
paddleocr_vl_prompt = "OCR:"
paddleocr_vl_timeout = 120.0

[vlm_endpoint]
# Silnik `vlm-endpoint`: własny serwer VLM zgodny z OpenAI (vLLM, llama.cpp, llama-swap).
# Pusty adres = silnik wyłączony (żadnych połączeń). Przykład: "http://localhost:8080/v1"
vlm_endpoint_url = ""
# Ustawienia modelu: paddleocr-vl, deepseek-ocr, chandra
vlm_endpoint_preset = "paddleocr-vl"
# Puste / 0 = wartość z ustawień modelu
vlm_endpoint_model = ""
vlm_endpoint_prompt = ""
vlm_endpoint_max_tokens = 0
# Czyszczenie wyniku: "" (z ustawień), none, text, html
vlm_endpoint_cleanup = ""
vlm_endpoint_timeout = 120.0
# Współrzędne ramek <|det|>: "" (z ustawień modelu), off (nieznane), norm1000 (skala 0-1000)
vlm_endpoint_det_boxes = ""

[ui]
# Motyw GUI: auto (śledzi system), light, dark. Most do kitowego ThemeManager.
theme = "auto"

[mcp]
# Serwer MCP (`pdf2md mcp`): adres usługi `pdf2md serve` i jej token (PDF2MD_SERVE_TOKEN usługi).
pdf2md_api_url = "http://127.0.0.1:8642"
pdf2md_api_token = ""
# Limit czasu całego wywołania narzędzia, w sekundach (1-8).
mcp_timeout = 5.0
# Najwięcej znaków podglądu w job_result (0 = bez podglądu, najwyżej 20000).
mcp_preview_chars = 2000
# Katalog (ścieżka bezwzględna) na pobrane wyniki; pusty = systemowy katalog tymczasowy.
# Każde pobranie dostaje w nim własny prywatny podkatalog.
mcp_output_dir = ""

[api_keys]
# Klucze API — bezpieczniej trzymać w .env, tu tylko fallback
anthropic_api_key = ""
openai_api_key = ""
gemini_api_key = ""
# Opcjonalny klucz serwera `local` — osobny, nigdy nie jest brany z openai_api_key
local_llm_api_key = ""
"""


def _ensure_config_file(*, repair: bool = True) -> dict[str, Any]:
    """Tworzy plik config.toml z domyślnymi wartościami jeśli nie istnieje.

    Uszkodzony plik jest odtwarzany (z kopią `.broken-…`); z `repair=False` zostaje bez zmian,
    a błąd `tomllib.TOMLDecodeError` wraca do wywołującego.
    """
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not _CONFIG_FILE.exists():
        _CONFIG_FILE.write_text(_DEFAULT_TOML, encoding="utf-8")
    try:
        with open(_CONFIG_FILE, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError:
        if not repair:
            raise
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        broken_path = _CONFIG_FILE.with_name(f"{_CONFIG_FILE.name}.broken-{timestamp}")
        shutil.copy2(_CONFIG_FILE, broken_path)
        logger.warning(
            "Nieprawidłowy TOML w configu {}. Kopia uszkodzonego pliku: {}. "
            "Odtwarzam domyślną konfigurację.",
            _CONFIG_FILE,
            broken_path,
        )
        _CONFIG_FILE.write_text(_DEFAULT_TOML, encoding="utf-8")
        return tomllib.loads(_DEFAULT_TOML)


def _toml_str(value: str) -> str:
    """Zwraca string poprawnie zescapowany jako TOML basic string."""
    return json.dumps(value, ensure_ascii=False)


def _warn_legacy_keys_once(keys: set[str]) -> None:
    """Jedno ostrzeżenie na proces o ignorowanych kluczach usuniętego silnika — bez wartości."""
    global _legacy_keys_warned
    if not keys or _legacy_keys_warned:
        return
    _legacy_keys_warned = True
    logger.warning(
        "Config {} zawiera klucze usuniętego silnika {}: {}. Są ignorowane; plik nie jest "
        "zmieniany. Usuń je ręcznie albo zapisz konfigurację (`pdf2md config set …`).",
        _CONFIG_FILE,
        RETIRED_ENGINE_NAME,
        ", ".join(sorted(keys)),
    )


def mineru_tier_from_backend(value: str) -> str:
    """Wartość starego `mineru_backend` jako `mineru_tier`: `pipeline` → `basic`, reszta bez zmian.

    Inne backendy 3.x (np. `vlm`) zostają dosłownie — adapter przekaże je MinerU 3.x jako `-b`,
    a dla MinerU 4.x zgłosi czytelny błąd zamiast zgadywać poziom.
    """
    normalized = value.strip().lower()
    return "basic" if normalized == "pipeline" else normalized


def _warn_mineru_alias_once(origin: str, message: str, *args: object) -> None:
    key = f"{origin}|{message}"
    if key in _mineru_alias_warned:
        return
    _mineru_alias_warned.add(key)
    logger.warning(message, *args)


def resolve_mineru_alias(data: dict[str, Any], origin: str) -> dict[str, Any]:
    """Przenosi `mineru_backend` na `mineru_tier` w danych JEDNEGO źródła ustawień.

    W obrębie źródła wygrywa nowa nazwa (alias jest wtedy ignorowany z ostrzeżeniem); między
    źródłami obowiązuje zwykła kolejność (zmienna środowiskowa > `.env` > config.toml), bo
    alias zamienia się w `mineru_tier` jeszcze przed scaleniem źródeł.
    """
    if MINERU_TIER_ALIAS not in data:
        return data
    data = dict(data)
    raw = data.pop(MINERU_TIER_ALIAS)
    if raw is None or not str(raw).strip():
        return data
    if "mineru_tier" in data:
        _warn_mineru_alias_once(
            origin,
            "Klucz {} ({}) jest ignorowany, bo ustawiono też mineru_tier. Usuń starą nazwę.",
            MINERU_TIER_ALIAS,
            origin,
        )
        return data
    tier = mineru_tier_from_backend(str(raw))
    data["mineru_tier"] = tier
    _warn_mineru_alias_once(
        origin,
        "Klucz {} ({}) ma nową nazwę mineru_tier — używam mineru_tier = {}. Stara nazwa "
        "działa do wydania 2.0; zapis konfiguracji (`pdf2md config set …`) przeniesie wartość.",
        MINERU_TIER_ALIAS,
        origin,
        tier,
    )
    return data


#: Klucze usługi MCP, których wartość ze środowiska trafia do pola wewnętrznego (klucz → pole).
_ENV_OVERRIDES = {
    "pdf2md_api_url": "mcp_url_override",
    "pdf2md_api_token": "mcp_token_override",
}
#: Wewnętrzne pole Settings: pole → nazwa zmiennej, która je przesłania (wypełnia _AdaptedSource).
_ENV_SOURCES_FIELD = "env_sources"
#: Ustawienia używane wyłącznie przez `pdf2md mcp`: pole → jedyna nazwa zmiennej środowiskowej
#: (i wpisu `.env`), z której jest czytane. `MCP_TIMEOUT` itp. bez prefiksu są ignorowane.
MCP_ENV_VARS = {
    "pdf2md_api_url": "PDF2MD_API_URL",
    "pdf2md_api_token": "PDF2MD_API_TOKEN",
    "mcp_timeout": "PDF2MD_MCP_TIMEOUT",
    "mcp_preview_chars": "PDF2MD_MCP_PREVIEW_CHARS",
    "mcp_output_dir": "PDF2MD_MCP_OUTPUT_DIR",
}
#: Wewnętrzne pole Settings: pominięte błędne wartości ustawień MCP (wypełnia _AdaptedSource).
_MCP_ERRORS_FIELD = "mcp_errors"


class _AdaptedSource(PydanticBaseSettingsSource):
    """Opakowanie źródła ustawień: alias MinerU oraz ustawienia MCP ze środowiska.

    Alias `mineru_backend` staje się `mineru_tier`. `pdf2md_api_url` i `pdf2md_api_token` ze
    zmiennej środowiskowej albo z `.env` trafiają wyłącznie do wewnętrznych pól
    `mcp_url_override` i `mcp_token_override`, więc `pdf2md_api_url` i `pdf2md_api_token`
    zostają wartościami z config.toml i tylko one są zapisywane.

    Opakowanie jest też jedynym źródłem pola `env_sources` (pole → nazwa przesłaniającej je
    zmiennej): wartość podaną z zewnątrz usuwa z każdego źródła, a dla środowiska i `.env`
    wpisuje nazwy zmiennych, które faktycznie coś ustawiły.

    Ustawienia MCP są czytane ze środowiska tylko pod nazwami z `MCP_ENV_VARS`. Z `tolerant`
    błędna wartość takiego ustawienia jest pomijana w tym jednym źródle (obowiązuje kolejne
    źródło albo wartość domyślna) i trafia do pola `mcp_errors`.
    """

    def __init__(
        self, inner: PydanticBaseSettingsSource, origin: str, tolerant: bool = False
    ) -> None:
        super().__init__(inner.settings_cls)
        self._inner = inner
        self._origin = origin
        self._tolerant = tolerant

    def _mcp_origin(self, field: str) -> str:
        """Źródło ustawienia MCP do komunikatu: zmienna albo klucz i plik, bez wartości."""
        if isinstance(self._inner, DotEnvSettingsSource):
            return f"{MCP_ENV_VARS[field]} w pliku .env"
        if isinstance(self._inner, EnvSettingsSource):
            return f"zmienna środowiskowa {MCP_ENV_VARS[field]}"
        return f"{field} w pliku {_CONFIG_FILE}"

    def _set_current_state(self, state: dict[str, Any]) -> None:
        super()._set_current_state(state)
        self._inner._set_current_state(state)

    def _set_settings_sources_data(self, states: dict[str, dict[str, Any]]) -> None:
        super()._set_settings_sources_data(states)
        self._inner._set_settings_sources_data(states)

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return self._inner.get_field_value(field, field_name)

    def __call__(self) -> dict[str, Any]:
        raw = self._inner()
        data = dict(resolve_mineru_alias(raw, self._origin))
        data.pop(_ENV_SOURCES_FIELD, None)  # pole wewnętrzne, nigdy z zewnątrz
        data.pop(_MCP_ERRORS_FIELD, None)  # jw.
        for internal in _ENV_OVERRIDES.values():
            data.pop(internal, None)  # pole wewnętrzne, nie opcja konfiguracji
        # EnvSettingsSource to także `.env`.
        env = self._inner if isinstance(self._inner, EnvSettingsSource) else None
        if env is not None:
            for field, variable in MCP_ENV_VARS.items():
                data.pop(field, None)  # liczy się wyłącznie nazwa z MCP_ENV_VARS
                value = env.env_vars.get(variable.lower())  # nazwy małymi literami
                if value is not None:
                    data[field] = value
        if self._tolerant:
            errors: dict[str, str] = {}
            for field, reason in _invalid_mcp(data).items():
                del data[field]
                # Wyższe źródło już dostarczyło poprawną wartość (np. env przed TOML).
                if _ENV_OVERRIDES.get(field, field) not in self.current_state:
                    errors[self._mcp_origin(field)] = reason
            if errors:
                data[_MCP_ERRORS_FIELD] = errors
        if env is None:
            return data
        # W `.env` mogą być także zmienne innych aplikacji (extra="ignore").
        names = {
            name: MCP_ENV_VARS.get(name, name.upper()) for name in data.keys() & _public_fields()
        }
        if "mineru_tier" in data and "mineru_tier" not in raw:
            names["mineru_tier"] = MINERU_TIER_ALIAS.upper()  # wartość przyszła ze starej nazwy
        for public, internal in _ENV_OVERRIDES.items():
            if public in data:
                data[internal] = data.pop(public)
        if names:
            data[_ENV_SOURCES_FIELD] = names
        return data

    def __repr__(self) -> str:
        return f"_AdaptedSource({self._inner!r})"


def _source_origin(source: PydanticBaseSettingsSource) -> str:
    if isinstance(source, DotEnvSettingsSource):
        return ".env"
    if isinstance(source, EnvSettingsSource):
        return "zmienna środowiskowa MINERU_BACKEND"
    return "config.toml"


def _load_toml_flat(*, repair: bool = True, require_mcp_table: bool = False) -> dict[str, Any]:
    """Wczytuje TOML i spłaszcza sekcje do płaskiego słownika dla pydantic-settings.

    Klucze usuniętego silnika (jego sekcja i jego klucze w dowolnej sekcji) są pomijane
    z jednorazowym ostrzeżeniem; odczyt nigdy nie przepisuje pliku.

    Z `require_mcp_table` (start `pdf2md mcp` i zapis) obecny klucz `mcp`, który nie jest tabelą
    (np. `[[mcp]]`), zgłasza `ValidationError` bez wartości — spłaszczanie by go pominęło.
    """
    data = _ensure_config_file(repair=repair)
    if require_mcp_table and not isinstance(data.get("mcp", {}), dict):
        error = ValueError(
            "użyj sekcji [mcp] w config.toml zamiast tablicy lub pojedynczej wartości"
        )
        raise ValidationError.from_exception_data(
            "Settings",
            [{"type": "value_error", "loc": ("mcp",), "input": None, "ctx": {"error": error}}],
            hide_input=True,
        )
    flat: dict[str, Any] = {}
    legacy: set[str] = set()
    for section_name, section in data.items():
        if isinstance(section, dict):
            if section_name == LEGACY_CONFIG_SECTION:
                legacy.update(f"[{section_name}].{key}" for key in section)
                continue
            stale = {key for key in section if is_legacy_config_key(key)}
            if stale:
                legacy.update(f"[{section_name}].{key}" for key in stale)
                section = {key: value for key, value in section.items() if key not in stale}
            if section_name == "llm":
                section = {
                    ("llm_enabled" if key == "enabled" else key): value
                    for key, value in section.items()
                }
                section = {
                    ("llm_provider" if key == "provider" else key): value
                    for key, value in section.items()
                }
                section = {
                    ("llm_mode" if key == "mode" else key): value for key, value in section.items()
                }
            flat.update(section)
        elif is_legacy_config_key(section_name):
            # Klucz usuniętego silnika poza sekcją (na górze pliku) — pomijany, z ostrzeżeniem.
            legacy.add(section_name)
    _warn_legacy_keys_once(legacy)
    return flat


class Settings(BaseSettings):
    """Ustawienia aplikacji — wspólne dla CLI i GUI (żadnego osobnego QSettings)."""

    model_config = SettingsConfigDict(
        # .env ładowane tylko w trybie dev — ścieżkę wybiera _resolve_env_file() i podaje
        # jako _env_file przy tworzeniu Settings (produkcyjnie None → .env ignorowany). Bez niej,
        # także w `Settings(...)` wywołanym bezpośrednio, .env nie jest czytany.
        env_file=None,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    #: Czy błędna wartość ustawienia MCP jest pomijana (z wpisem w `mcp_errors`) zamiast
    #: `ValidationError`. `Settings(...)` waliduje ściśle; pomija tylko `get_settings()`. Zapis
    #: waliduje ściśle zmiany, a niezmienianą błędną wartość MCP z pliku zostawia w pliku.
    tolerate_invalid_mcp: ClassVar[bool] = False

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Ustawia priorytet: zmienne środowiskowe/.env nadpisują config.toml.

        Każde źródło jest opakowane tak, by alias `mineru_backend` zamienił się w `mineru_tier`
        przed scaleniem — dzięki temu kolejność źródeł działa także dla starej nazwy. To samo
        opakowanie oddziela adres i token usługi ze środowiska od wartości z config.toml.
        """
        return tuple(
            _AdaptedSource(source, _source_origin(source), cls.tolerate_invalid_mcp)
            for source in (env_settings, dotenv_settings, init_settings, file_secret_settings)
        )

    # Klucze API
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    gemini_api_key: str = ""

    # Modele (puste = fallback z providera)
    anthropic_model: str = ""
    openai_model: str = ""
    gemini_model: str = ""
    # Sugerowany model Ollamy — NIE oznacza, że jest pobrany; `doctor` sprawdza go na serwerze.
    ollama_model: str = "qwen3:14b"
    ollama_url: str = "http://localhost:11434"

    # Dostawca `local` (serwer zgodny z OpenAI). Pusty adres = wyłączony, bez połączeń.
    local_llm_url: str = ""
    local_llm_model: str = ""
    local_llm_api_key: str = ""  # opcjonalny, osobny od openai_api_key
    local_llm_timeout: float = 120.0

    # Konwersja
    default_engine: str = "pymupdf4llm"
    default_output_dir: str = ""
    default_language: str = "pol+eng"
    epub_backend: str = "pandoc"  # backend eksportu EPUB: pandoc, native albo calibre
    marker_mode: str = "fast"  # jeden z MARKER_MODES
    marker_device: str = "cpu"
    marker_workers: int = 1
    marker_max_pages: int = 0  # 0 = cały dokument; >0 ogranicza strony tylko na jawne żądanie
    marker_torch_device: str = ""  # "" = użyj marker_device / auto-detect
    # Batche modeli Surya 0.17 (Marker 1.x). Marker 2.x ich nie czyta — adapter ostrzega.
    marker_recognition_batch_size: int = 0
    marker_detector_batch_size: int = 0
    marker_layout_batch_size: int = 0
    marker_table_rec_batch_size: int = 0
    docling_device: str = "auto"
    docling_ocr_engine: str = "auto"  # jeden z DOCLING_OCR_ENGINES
    docling_pipeline: str = "standard"  # standard albo vlm (eksperymentalny)

    # MinerU: poziom 4.x (`basic` = CPU). Dla MinerU 3.x `basic` → backend `pipeline`.
    mineru_tier: str = "basic"
    #: Alias `mineru_tier` (przestarzały, do 2.0). Pole istnieje tylko po to, by źródła
    #: (np. zmienna MINERU_BACKEND) w ogóle je czytały; zawsze puste po walidacji, nie zapisywane.
    mineru_backend: str = Field(default="", exclude=True)

    # PaddleOCR-VL (silnik-usługa: serwer OpenAI-compatible)
    paddleocr_vl_url: str = "http://localhost:8000/v1"
    paddleocr_vl_model: str = "PaddlePaddle/PaddleOCR-VL-1.6"
    paddleocr_vl_prompt: str = "OCR:"
    paddleocr_vl_timeout: float = 120.0

    # VLM Endpoint (silnik `vlm-endpoint`). Pusty adres = wyłączony, bez połączeń.
    vlm_endpoint_url: str = ""
    vlm_endpoint_preset: str = "paddleocr-vl"
    vlm_endpoint_model: str = ""  # "" = z ustawień modelu
    vlm_endpoint_prompt: str = ""  # "" = z ustawień modelu
    vlm_endpoint_max_tokens: int = 0  # 0 = z ustawień modelu (domyślnie limit serwera)
    vlm_endpoint_cleanup: str = ""  # "" = z ustawień modelu; none / text / html
    vlm_endpoint_timeout: float = 120.0
    vlm_endpoint_det_boxes: str = ""  # "" = z ustawień modelu; off / norm1000

    # LLM
    llm_enabled: bool = False
    llm_provider: str = "none"
    llm_mode: str = "none"

    # GUI — most do kitowego ThemeManager (klucz "theme": auto/light/dark)
    theme: str = "auto"

    # Serwer MCP (`pdf2md mcp`, E17): klient API usługi `pdf2md serve`.
    # Wartość z config.toml albo ustawiona jawnie — tylko ona jest zapisywana do pliku.
    pdf2md_api_url: str = "http://127.0.0.1:8642"
    #: Adres z `PDF2MD_API_URL` (zmienna środowiskowa albo `.env`); None = nie ustawiono.
    #: Pole wewnętrzne: wypełnia je tylko opakowanie źródeł, nigdy nie jest zapisywane.
    mcp_url_override: str | None = Field(default=None, exclude=True, repr=False)
    # Sekret: nagłówek Authorization, nigdy adres; poza repr(), żeby nie trafił do logów.
    # Wartość z config.toml albo ustawiona jawnie — tylko ona jest zapisywana do pliku.
    pdf2md_api_token: str = Field(default="", repr=False)
    #: Token z `PDF2MD_API_TOKEN` (zmienna środowiskowa albo `.env`); None = nie ustawiono.
    #: Pole wewnętrzne: wypełnia je tylko opakowanie źródeł, nigdy nie jest zapisywane.
    mcp_token_override: str | None = Field(default=None, exclude=True, repr=False)
    mcp_timeout: float = 5.0  # limit całego wywołania narzędzia, w sekundach (1-8)
    mcp_preview_chars: int = 2000  # najwięcej znaków podglądu w job_result
    #: "" = systemowy katalog tymczasowy; każde pobranie dostaje własny prywatny podkatalog.
    mcp_output_dir: str = ""

    #: Pole → nazwa zmiennej środowiskowej (albo wpisu `.env` w trybie dev), która w chwili
    #: odczytu przesłaniała wartość z config.toml. Pole wewnętrzne: wypełnia je tylko opakowanie
    #: źródeł (NoDecode: zmienna ENV_SOURCES nie jest nawet parsowana), nigdy nie jest zapisywane.
    env_sources: Annotated[dict[str, str], NoDecode] = Field(
        default_factory=dict, exclude=True, repr=False
    )
    #: Błędne wartości ustawień MCP pominięte przy odczycie: źródło (zmienna albo klucz i plik)
    #: → powód, bez wartości. Pole wewnętrzne jak `env_sources`; wypełnia je `get_settings()`,
    #: a `pdf2md mcp` z niepustym słownikiem nie startuje.
    mcp_errors: Annotated[dict[str, str], NoDecode] = Field(
        default_factory=dict, exclude=True, repr=False
    )
    #: Wartości pól przesłoniętych przez środowisko, z chwili odczytu. Przechodzą przez
    #: `model_copy`, więc zapis odróżnia jawną zmianę od override także po zniknięciu zmiennej.
    _env_values: dict[str, Any] = PrivateAttr(default_factory=dict)

    def model_post_init(self, context: Any, /) -> None:
        # Adres i token usługi ze środowiska żyją w polach wewnętrznych — pola jawne są z pliku.
        self._env_values = {
            name: getattr(self, name) for name in self.env_sources if name not in _ENV_OVERRIDES
        }

    @property
    def effective_api_url(self) -> str:
        """Adres używany przez klienta: ze środowiska, inaczej z config.toml."""
        if self.mcp_url_override is not None:
            return self.mcp_url_override
        return self.pdf2md_api_url

    @property
    def effective_api_token(self) -> str:
        """Token używany przez klienta: ze środowiska (także pusty), inaczej z config.toml."""
        if self.mcp_token_override is not None:
            return self.mcp_token_override
        return self.pdf2md_api_token

    @field_validator("pdf2md_api_url", "mcp_url_override")
    @classmethod
    def validate_pdf2md_api_url(cls, value: str | None) -> str | None:
        """Adres usługi: samo http(s)://host[:port], opcjonalnie z końcówką /api.

        Bez danych logowania, parametrów i jakiejkolwiek innej ścieżki; zapisywane jest samo
        origin (klient sam dodaje ``/api/…``).
        """
        from urllib.parse import urlsplit

        if value is None:
            return None
        normalized = value.strip()
        message = "pdf2md_api_url musi mieć postać http(s)://host[:port] (opcjonalnie z /api)"
        if any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in normalized):
            raise ValueError(message)  # znaki, które parsery adresów traktują różnie
        try:
            parts = urlsplit(normalized)
            _ = parts.port  # niepoprawny port → ValueError
        except ValueError as exc:
            raise ValueError(message) from exc
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            raise ValueError(message)
        if parts.username is not None or parts.password is not None:
            raise ValueError(
                "pdf2md_api_url nie może zawierać danych logowania — token ustaw w pdf2md_api_token"
            )
        if parts.query or parts.fragment or "?" in normalized or "#" in normalized:
            raise ValueError("pdf2md_api_url nie może zawierać parametrów (?…) ani fragmentu (#…)")
        if parts.path not in {"", "/", "/api", "/api/"}:
            raise ValueError(
                "pdf2md_api_url nie może zawierać ścieżki innej niż /api — "
                "podaj sam adres http(s)://host[:port]"
            )
        # Bez parametrów i fragmentu ścieżka jest końcem adresu: zostaje samo origin.
        return normalized[: len(normalized) - len(parts.path)]

    @field_validator("pdf2md_api_token", "mcp_token_override")
    @classmethod
    def validate_pdf2md_api_token(cls, value: str | None) -> str | None:
        """Token jako jedna wartość nagłówka: drukowalne ASCII bez spacji w środku."""
        if value is None:
            return None
        normalized = value.strip()
        if not all(33 <= ord(char) <= 126 for char in normalized):
            raise ValueError("pdf2md_api_token może zawierać tylko drukowalne znaki ASCII")
        return normalized

    @field_validator("mcp_timeout")
    @classmethod
    def validate_mcp_timeout(cls, value: float) -> float:
        """Narzędzie MCP ma wracać w kilka sekund."""
        if not 1 <= value <= 8:
            raise ValueError("mcp_timeout musi być w zakresie 1-8 sekund")
        return value

    @field_validator("mcp_preview_chars")
    @classmethod
    def validate_mcp_preview_chars(cls, value: int) -> int:
        if not 0 <= value <= 20000:
            raise ValueError("mcp_preview_chars musi być w zakresie 0-20000")
        return value

    @field_validator("mcp_output_dir")
    @classmethod
    def validate_mcp_output_dir(cls, value: str) -> str:
        """Pusty albo ścieżka bezwzględna (katalog roboczy procesu MCP jest przypadkowy)."""
        normalized = value.strip()
        if "\0" in normalized:
            raise ValueError("mcp_output_dir nie może zawierać znaku NUL")
        try:
            absolute = Path(normalized).expanduser().is_absolute()
        except RuntimeError:  # nieznany katalog domowy po „~”
            absolute = False
        if normalized and not absolute:
            raise ValueError("mcp_output_dir musi być pusty albo być ścieżką bezwzględną")
        return normalized

    @field_validator("marker_mode")
    @classmethod
    def validate_marker_mode(cls, value: str) -> str:
        """Tryb Markera 2.x udostępniany przez adapter."""
        normalized = value.lower().strip()
        if normalized not in MARKER_MODES:
            raise ValueError(f"marker_mode musi mieć wartość: {', '.join(MARKER_MODES)}")
        return normalized

    @field_validator("marker_device")
    @classmethod
    def validate_marker_device(cls, value: str) -> str:
        """Dopuszcza tylko urządzenia wspierane przez adapter Marker."""
        normalized = value.lower().strip()
        if normalized not in {"auto", "cpu", "cuda"}:
            raise ValueError("marker_device musi mieć wartość: auto, cpu albo cuda")
        return normalized

    @field_validator("marker_workers")
    @classmethod
    def validate_marker_workers(cls, value: int) -> int:
        """Marker musi mieć co najmniej jednego workera."""
        if value < 1:
            raise ValueError("marker_workers musi być większe od 0")
        return value

    @field_validator("marker_max_pages")
    @classmethod
    def validate_marker_max_pages(cls, value: int) -> int:
        """0 oznacza brak limitu stron, wartości dodatnie ograniczają konwersję."""
        if value < 0:
            raise ValueError("marker_max_pages musi być większe lub równe 0")
        return value

    @field_validator("docling_device")
    @classmethod
    def validate_docling_device(cls, value: str) -> str:
        """Dopuszcza tylko urządzenia wspierane przez GUI i adapter Docling."""
        normalized = value.lower().strip()
        if normalized not in {"auto", "cpu", "cuda"}:
            raise ValueError("docling_device musi mieć wartość: auto, cpu albo cuda")
        return normalized

    @field_validator("docling_ocr_engine")
    @classmethod
    def validate_docling_ocr_engine(cls, value: str) -> str:
        """Silnik OCR Doclinga, dla którego adapter umie przełożyć język OCR."""
        normalized = value.lower().strip()
        if normalized not in DOCLING_OCR_ENGINES:
            hint = (
                " (dla Tesseracta wybierz tesseract_cli albo tesserocr)"
                if normalized == "tesseract"
                else ""
            )
            raise ValueError(
                f"docling_ocr_engine musi mieć wartość: {', '.join(DOCLING_OCR_ENGINES)}{hint}"
            )
        return normalized

    @field_validator("docling_pipeline")
    @classmethod
    def validate_docling_pipeline(cls, value: str) -> str:
        """Pipeline Doclinga: standard albo vlm (eksperymentalny)."""
        normalized = value.lower().strip()
        if normalized not in DOCLING_PIPELINES:
            raise ValueError(f"docling_pipeline musi mieć wartość: {', '.join(DOCLING_PIPELINES)}")
        return normalized

    @field_validator("epub_backend")
    @classmethod
    def validate_epub_backend(cls, value: str) -> str:
        """Dopuszcza tylko wspierane backendy eksportu EPUB."""
        normalized = value.lower().strip()
        if normalized not in {"pandoc", "native", "calibre"}:
            raise ValueError("epub_backend musi mieć wartość: pandoc, native albo calibre")
        return normalized

    @field_validator("local_llm_url")
    @classmethod
    def validate_local_llm_url(cls, value: str) -> str:
        """Pusty (dostawca wyłączony) albo adres http(s) z nazwą hosta."""
        from urllib.parse import urlsplit

        normalized = value.strip()
        if not normalized:
            return ""
        try:
            parts = urlsplit(normalized)
            _ = parts.port  # niepoprawny port → ValueError
        except ValueError as exc:
            raise ValueError(
                "local_llm_url musi być pusty albo mieć postać http(s)://host[:port]/v1"
            ) from exc
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            raise ValueError(
                "local_llm_url musi być pusty albo mieć postać http(s)://host[:port]/v1"
            )
        if parts.username is not None or parts.password is not None:
            # Dane logowania w adresie trafiłyby do komunikatów i dzienników — klucz osobno.
            raise ValueError(
                "local_llm_url nie może zawierać danych logowania — użyj local_llm_api_key"
            )
        if "?" in normalized or "#" in normalized:
            # Parametr (np. ?api_key=…) byłby pokazywany w `config show` i psułby ścieżki /v1/….
            raise ValueError(
                "local_llm_url nie może zawierać parametrów (?…) ani fragmentu (#…) — "
                "klucz ustaw w local_llm_api_key"
            )
        return normalized

    @field_validator("local_llm_timeout")
    @classmethod
    def validate_local_llm_timeout(cls, value: float) -> float:
        """Limit czasu odpowiedzi serwera `local` w sekundach."""
        if value <= 0:
            raise ValueError("local_llm_timeout musi być większe od 0")
        return value

    @field_validator("vlm_endpoint_url")
    @classmethod
    def validate_vlm_endpoint_url(cls, value: str) -> str:
        """Pusty (silnik wyłączony) albo http(s)://host[:port]/v1 bez danych logowania."""
        from urllib.parse import urlsplit

        normalized = value.strip()
        if not normalized:
            return ""
        message = "vlm_endpoint_url musi być pusty albo mieć postać http(s)://host[:port]/v1"
        try:
            parts = urlsplit(normalized)
            _ = parts.port
        except ValueError as exc:
            raise ValueError(message) from exc
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            raise ValueError(message)
        if parts.username is not None or parts.password is not None:
            raise ValueError("vlm_endpoint_url nie może zawierać danych logowania")
        if "?" in normalized or "#" in normalized:
            raise ValueError(
                "vlm_endpoint_url nie może zawierać parametrów (?…) ani fragmentu (#…)"
            )
        return normalized

    @field_validator("vlm_endpoint_preset")
    @classmethod
    def validate_vlm_endpoint_preset(cls, value: str) -> str:
        """Jedno z wbudowanych ustawień modelu silnika `vlm-endpoint`."""
        normalized = value.strip().lower()
        if normalized not in VLM_ENDPOINT_PRESETS:
            raise ValueError(
                f"vlm_endpoint_preset musi mieć wartość: {', '.join(VLM_ENDPOINT_PRESETS)}"
            )
        return normalized

    @field_validator("vlm_endpoint_cleanup")
    @classmethod
    def validate_vlm_endpoint_cleanup(cls, value: str) -> str:
        """Puste (z ustawień modelu) albo none / text / html."""
        normalized = value.strip().lower()
        if normalized and normalized not in VLM_ENDPOINT_CLEANUP_MODES:
            raise ValueError(
                "vlm_endpoint_cleanup musi być puste albo mieć wartość: "
                + ", ".join(VLM_ENDPOINT_CLEANUP_MODES)
            )
        return normalized

    @field_validator("vlm_endpoint_det_boxes")
    @classmethod
    def validate_vlm_endpoint_det_boxes(cls, value: str) -> str:
        """Puste (z ustawień modelu) albo off / norm1000 — skali nie zgadujemy z liczb."""
        normalized = value.strip().lower()
        if normalized and normalized not in VLM_ENDPOINT_DET_BOX_MODES:
            raise ValueError(
                "vlm_endpoint_det_boxes musi być puste albo mieć wartość: "
                + ", ".join(VLM_ENDPOINT_DET_BOX_MODES)
            )
        return normalized

    @field_validator("vlm_endpoint_max_tokens")
    @classmethod
    def validate_vlm_endpoint_max_tokens(cls, value: int) -> int:
        """0 = z ustawień modelu; wartości dodatnie to `max_tokens` wysyłane do serwera."""
        if value < 0:
            raise ValueError("vlm_endpoint_max_tokens musi być większe lub równe 0")
        return value

    @field_validator("vlm_endpoint_timeout")
    @classmethod
    def validate_vlm_endpoint_timeout(cls, value: float) -> float:
        """Limit czasu odpowiedzi serwera na stronę w sekundach."""
        if value <= 0:
            raise ValueError("vlm_endpoint_timeout musi być większe od 0")
        return value

    @field_validator("mineru_tier")
    @classmethod
    def validate_mineru_tier(cls, value: str) -> str:
        """Nazwa poziomu (np. `basic`) — małe litery, cyfry, `.`, `_`, `-`; nie opcja CLI."""
        normalized = value.strip().lower()
        if not _MINERU_TIER_RE.fullmatch(normalized):
            raise ValueError(
                "mineru_tier musi być nazwą poziomu MinerU, np. basic "
                "(małe litery, cyfry, '.', '_' lub '-'; bez spacji)"
            )
        return normalized

    @field_validator("theme")
    @classmethod
    def validate_theme(cls, value: str) -> str:
        """Motyw GUI zgodny z kitowym ThemeManager: auto, light albo dark."""
        normalized = value.lower().strip()
        if normalized not in {"auto", "light", "dark"}:
            raise ValueError("theme musi mieć wartość: auto, light albo dark")
        return normalized


_settings_cache: Settings | None = None

#: Pola ustawień z kluczami API — jedyna lista sekretów do maskowania w komunikatach.
API_KEY_FIELDS = tuple(name for name in Settings.model_fields if name.endswith("_api_key"))
# Pola, których wartości nie mogą trafić do komunikatów: klucze API i token usługi.
_SECRET_FIELDS = (*API_KEY_FIELDS, "pdf2md_api_token")


def api_key_values(settings: Settings) -> list[str]:
    """Niepuste klucze API i tokeny usługi (z pliku i ze środowiska) z wczytanych ustawień."""
    values = [getattr(settings, name) for name in _SECRET_FIELDS]
    return [value for value in (*values, settings.effective_api_token) if value]


def _dev_mode() -> bool:
    return os.environ.get("PDF2MD_DEV", "").strip().lower() in {"1", "true", "yes", "on"}


def peek_api_keys() -> list[str]:
    """Klucze API i token usługi do maskowania komunikatów — bez wczytywania i walidacji ustawień.

    Tylko odczyt: nic nie tworzy, nie naprawia, nie loguje i nigdy nie zgłasza błędu
    (zepsuty config nie może przesłonić właściwego komunikatu). Bez cache zbiera wartości
    ze wszystkich źródeł naraz: zmienne środowiskowe, `.env` (tylko tryb dev), config.toml.
    """
    if _settings_cache is not None:
        return api_key_values(_settings_cache)
    # `env_vars` to surowe zmienne (nazwy małymi literami) — bez parsowania innych ustawień.
    sources: list[Mapping[str, object]] = [EnvSettingsSource(Settings).env_vars]
    if _dev_mode():
        # model_config wskazuje `.env`; plik jest czytany już przy tworzeniu źródła.
        with suppress(OSError, UnicodeError):
            sources.append(DotEnvSettingsSource(Settings).env_vars)
    # ValueError obejmuje TOMLDecodeError i UnicodeError.
    with suppress(OSError, ValueError), open(_CONFIG_FILE, "rb") as f:
        sources.extend(section for section in tomllib.load(f).values() if isinstance(section, dict))
    return [
        value
        for source in sources
        for name in _SECRET_FIELDS
        if isinstance(value := source.get(name), str) and value
    ]


def _resolve_env_file() -> str | None:
    """Ścieżka pliku `.env` do załadowania albo None.

    `.env` to override DEWELOPERSKI. Produkcyjnie jest ignorowany, żeby cudzy `.env` w katalogu
    uruchomienia nie nadpisał po cichu ustawień (np. kluczy API, providera LLM). Ładujemy go
    tylko w trybie dev (`PDF2MD_DEV=1`), logując pełną ścieżkę; gdy `.env` istnieje, a trybu dev
    nie ma — logujemy, że został pominięty.
    """
    env_path = Path(".env").resolve()
    if not env_path.is_file():
        return None
    if _dev_mode():
        logger.info("Tryb dev (PDF2MD_DEV=1): ładuję override z {}", env_path)
        return str(env_path)
    logger.info(
        "Pomijam {} — produkcyjnie .env jest ignorowany (ustaw PDF2MD_DEV=1, aby załadować "
        "override deweloperski).",
        env_path,
    )
    return None


class _EffectiveSettings(Settings):
    """Ustawienia skuteczne: błędna wartość ustawienia MCP nie zatrzymuje innych komend."""

    tolerate_invalid_mcp: ClassVar[bool] = True


class DotEnvEncodingError(UnicodeError):
    """Aktywny plik `.env` nie jest poprawnym UTF-8. Niesie ścieżkę pliku, nigdy zawartość."""

    def __init__(self, env_file: str) -> None:
        super().__init__(f"Plik {env_file} nie jest zakodowany w UTF-8")
        self.env_file = env_file


def _load_settings(*, repair: bool) -> Settings:
    # Poza try: UnicodeDecodeError z config.toml ma zostać błędem config.toml.
    # Bez naprawy czyta tylko `pdf2md mcp` — i tylko on wymaga tabeli [mcp].
    toml_values = _load_toml_flat(repair=repair, require_mcp_table=not repair)
    env_file = _resolve_env_file()
    try:
        # _env_file to udokumentowany kwarg pydantic-settings (override ścieżki .env), którego
        # wygenerowany przez plugin __init__ nie widzi w sygnaturze → type: ignore[call-arg].
        return _EffectiveSettings(**toml_values, _env_file=env_file)  # type: ignore[call-arg]
    except UnicodeDecodeError:
        if repair or env_file is None:
            raise
        # Tylko `pdf2md mcp`: bez łańcucha wyjątków, bo oryginał niesie bajty pliku.
        raise DotEnvEncodingError(env_file) from None


def get_settings() -> Settings:
    """Zwraca singleton ustawień (TOML → .env override tylko w trybie dev → cache).

    Błędne wartości ustawień używanych tylko przez `pdf2md mcp` są pomijane i opisane
    w `mcp_errors` — zgłasza je dopiero sam serwer MCP.
    """
    global _settings_cache
    if _settings_cache is None:
        _settings_cache = _load_settings(repair=True)
    return _settings_cache


def load_mcp_settings() -> Settings:
    """Ustawienia dla `pdf2md mcp`: czytane od nowa i bez naprawiania config.toml.

    Uszkodzony plik zgłasza `tomllib.TOMLDecodeError` i zostaje bez zmian (inne komendy go
    odtwarzają). Aktywny `.env` (tryb dev) w kodowaniu innym niż UTF-8 zgłasza
    `DotEnvEncodingError`. Cache jest pomijany, bo mógł powstać przed uszkodzeniem pliku; po udanym
    odczycie trzyma te same ustawienia. O starcie decyduje wywołujący na podstawie `mcp_errors`.
    """
    global _settings_cache
    _settings_cache = None
    _settings_cache = _load_settings(repair=False)
    return _settings_cache


class _FileSettings(Settings):
    """Ustawienia z samego config.toml i wartości domyślnych — bez środowiska i `.env`."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (_AdaptedSource(init_settings, _source_origin(init_settings)),)


def _public_fields() -> set[str]:
    """Pola zapisywane do config.toml (bez pól wewnętrznych)."""
    return {name for name, field in Settings.model_fields.items() if not field.exclude}


def update_settings(changes: Mapping[str, Any]) -> Settings:
    """Zmienia w config.toml tylko wskazane pola; reszta zostaje taka, jak w pliku.

    Podstawą jest zawartość pliku (i wartości domyślne), nigdy ustawienia skuteczne: zmienne
    środowiskowe i `.env` nie trafiają do pliku. Walidowana jest dopiero całość po nałożeniu
    zmian, więc zmiana może naprawić nieprawidłową wartość w pliku; `ValidationError` zostawia
    plik bez zmian. Zwraca zapisane ustawienia; `get_settings()` wczyta je od nowa, z
    pierwszeństwem środowiska.

    Wyjątek: błędna wartość ustawienia MCP w pliku, której `changes` nie zmienia, nie blokuje
    zapisu innych pól i wraca do pliku bez zmian (w zwracanych ustawieniach ma wartość
    domyślną). Zgłasza ją dopiero `pdf2md mcp`; jawna zmiana takiego pola jest walidowana.
    """
    global _settings_cache
    unknown = set(changes) - _public_fields()
    if unknown:
        raise KeyError(f"Nieznane pola konfiguracji: {', '.join(sorted(unknown))}")
    stored = _load_toml_flat(require_mcp_table=True)  # zła struktura [mcp]: błąd, plik zostaje
    if "mineru_tier" in changes:
        stored.pop(MINERU_TIER_ALIAS, None)  # jawna wartość zastępuje starą nazwę z pliku
    kept = {name: stored.pop(name) for name in _invalid_mcp(stored) if name not in changes}
    updated = _FileSettings(**(stored | dict(changes)))
    _write_settings(updated, kept)
    _settings_cache = None
    return updated


def _invalid_mcp(data: Mapping[str, Any]) -> dict[str, str]:
    """Sprawdza same pola MCP z jednego źródła, bez nakładania środowiska."""
    values = {name: data[name] for name in MCP_ENV_VARS if name in data}
    if values:
        try:
            _FileSettings(**values)
        except ValidationError as exc:
            return {str(err["loc"][0]): err["msg"] for err in exc.errors(include_input=False)}
    return {}


def _toml_value(value: Any) -> str:
    """Dowolna wartość odczytana z TOML (albo pola ustawień) jako literał TOML."""
    if isinstance(value, str):
        return _toml_str(value).replace("\x7f", "\\u007f")  # JSON nie escapuje DEL, TOML wymaga
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int | float):
        return str(value)  # także inf / nan
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        pairs = (f"{_toml_value(key)} = {_toml_value(item)}" for key, item in value.items())
        return "{" + ", ".join(pairs) + "}"
    return str(value.isoformat())  # data / czas


def save_settings(settings: Settings) -> None:
    """Zapisuje `settings` do config.toml, bez wartości przesłoniętych przez środowisko.

    Pole, które przy odczycie `settings` miało wartość ze zmiennej środowiskowej albo `.env`
    i nadal ją ma, zostaje w pliku bez zmian — także gdy zmienna zdążyła zniknąć albo
    `settings` jest kopią (`model_copy`). Zmienione jawnie jest zapisywane jak każde inne.
    Jawny zapis pojedynczych pól: `update_settings`.

    Domyślna wartość pola MCP pominiętego przy odczycie nie zastępuje wartości z pliku.
    Jawna zmiana, także przez `model_copy(update=…)`, dodaje pole do `model_fields_set`.
    """
    env_values = settings._env_values
    omitted = MCP_ENV_VARS.keys() - settings.model_fields_set
    update_settings(
        {
            name: getattr(settings, name)
            for name in _public_fields() - omitted
            if name not in env_values or getattr(settings, name) != env_values[name]
        }
    )


def _write_settings(settings: Settings, raw: Mapping[str, Any] | None = None) -> None:
    """Zapisuje ustawienia atomowo do ~/.config/pdf2md/config.toml.

    `raw`: ustawienia MCP zapisywane oryginalną wartością z pliku zamiast pola `settings`.
    """
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    mcp = {name: getattr(settings, name) for name in MCP_ENV_VARS} | dict(raw or {})
    lines = [
        "# Konfiguracja pdf2md\n",
        "\n[llm]\n",
        f"enabled = {str(settings.llm_enabled).lower()}\n",
        f"provider = {_toml_str(settings.llm_provider)}\n",
        f"mode = {_toml_str(settings.llm_mode)}\n",
        f"anthropic_model = {_toml_str(settings.anthropic_model)}\n",
        f"openai_model = {_toml_str(settings.openai_model)}\n",
        f"gemini_model = {_toml_str(settings.gemini_model)}\n",
        f"ollama_model = {_toml_str(settings.ollama_model)}\n",
        f"ollama_url = {_toml_str(settings.ollama_url)}\n",
        "\n[local_llm]\n",
        f"local_llm_url = {_toml_str(settings.local_llm_url)}\n",
        f"local_llm_model = {_toml_str(settings.local_llm_model)}\n",
        f"local_llm_timeout = {settings.local_llm_timeout}\n",
        "\n[conversion]\n",
        f"default_engine = {_toml_str(settings.default_engine)}\n",
        f"default_output_dir = {_toml_str(settings.default_output_dir)}\n",
        f"default_language = {_toml_str(settings.default_language)}\n",
        f"epub_backend = {_toml_str(settings.epub_backend)}\n",
        "\n[marker]\n",
        f"marker_mode = {_toml_str(settings.marker_mode)}\n",
        f"marker_device = {_toml_str(settings.marker_device)}\n",
        f"marker_workers = {settings.marker_workers}\n",
        f"marker_max_pages = {settings.marker_max_pages}\n",
        f"marker_torch_device = {_toml_str(settings.marker_torch_device)}\n",
        f"marker_recognition_batch_size = {settings.marker_recognition_batch_size}\n",
        f"marker_detector_batch_size = {settings.marker_detector_batch_size}\n",
        f"marker_layout_batch_size = {settings.marker_layout_batch_size}\n",
        f"marker_table_rec_batch_size = {settings.marker_table_rec_batch_size}\n",
        "\n[docling]\n",
        f"docling_device = {_toml_str(settings.docling_device)}\n",
        f"docling_ocr_engine = {_toml_str(settings.docling_ocr_engine)}\n",
        f"docling_pipeline = {_toml_str(settings.docling_pipeline)}\n",
        "\n[mineru]\n",
        f"mineru_tier = {_toml_str(settings.mineru_tier)}\n",
        "\n[paddleocr_vl]\n",
        f"paddleocr_vl_url = {_toml_str(settings.paddleocr_vl_url)}\n",
        f"paddleocr_vl_model = {_toml_str(settings.paddleocr_vl_model)}\n",
        f"paddleocr_vl_prompt = {_toml_str(settings.paddleocr_vl_prompt)}\n",
        f"paddleocr_vl_timeout = {settings.paddleocr_vl_timeout}\n",
        "\n[vlm_endpoint]\n",
        f"vlm_endpoint_url = {_toml_str(settings.vlm_endpoint_url)}\n",
        f"vlm_endpoint_preset = {_toml_str(settings.vlm_endpoint_preset)}\n",
        f"vlm_endpoint_model = {_toml_str(settings.vlm_endpoint_model)}\n",
        f"vlm_endpoint_prompt = {_toml_str(settings.vlm_endpoint_prompt)}\n",
        f"vlm_endpoint_max_tokens = {settings.vlm_endpoint_max_tokens}\n",
        f"vlm_endpoint_cleanup = {_toml_str(settings.vlm_endpoint_cleanup)}\n",
        f"vlm_endpoint_timeout = {settings.vlm_endpoint_timeout}\n",
        f"vlm_endpoint_det_boxes = {_toml_str(settings.vlm_endpoint_det_boxes)}\n",
        "\n[ui]\n",
        f"theme = {_toml_str(settings.theme)}\n",
        "\n[mcp]\n",
        *(f"{name} = {_toml_value(value)}\n" for name, value in mcp.items()),  # kolejność pól
        "\n[api_keys]\n",
        f"anthropic_api_key = {_toml_str(settings.anthropic_api_key)}\n",
        f"openai_api_key = {_toml_str(settings.openai_api_key)}\n",
        f"gemini_api_key = {_toml_str(settings.gemini_api_key)}\n",
        f"local_llm_api_key = {_toml_str(settings.local_llm_api_key)}\n",
    ]
    content = "".join(lines)
    try:
        tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        raise RuntimeError(
            "Wygenerowana konfiguracja TOML jest niepoprawna; zapis przerwany"
        ) from exc

    fd, tmp_path = tempfile.mkstemp(
        prefix=f"{_CONFIG_FILE.name}.",
        suffix=".tmp",
        dir=_CONFIG_DIR,
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(content)
        os.replace(tmp_path, _CONFIG_FILE)
    except Exception:
        with suppress(FileNotFoundError):
            os.unlink(tmp_path)
        raise
