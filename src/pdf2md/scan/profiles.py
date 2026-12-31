"""Profile pipeline'u skanowania — walidacja YAML (pydantic) i ładowanie wbudowanych/własnych.

Profile wbudowane (fast/balanced/premium) są dostarczane jako dane pakietu w
``pdf2md/scan/profiles/*.yaml``. Profile użytkownika żyją w ``~/.config/pdf2md/profiles/``.
"""

from __future__ import annotations

import importlib.resources
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from pdf2md.core.retired_engines import retired_engine_notice

_USER_PROFILES_DIR = Path.home() / ".config" / "pdf2md" / "profiles"

#: Pole bool albo wartość "auto" (np. dewarp/crop dobierane heurystycznie).
BoolOrAuto = bool | Literal["auto"]


class _Strict(BaseModel):
    """Bazowy model z zakazem nieznanych kluczy (łapie literówki w YAML)."""

    model_config = ConfigDict(extra="forbid")


class Preprocess(_Strict):
    deskew: bool = False
    denoise: bool = False
    dewarp: BoolOrAuto = False
    crop: BoolOrAuto = False


class Layout(_Strict):
    engine: str


class Ocr(_Strict):
    # warianty: pojedynczy silnik (engine) albo primary/secondary z porównaniem
    engine: str | None = None
    primary: str | None = None
    secondary: str | None = None
    compare_outputs: bool = False
    gpu: bool = True


class LlmCleanup(_Strict):
    enabled: bool = False
    provider: str = "ollama"
    model: str = ""
    chunk: str | None = None
    mode: str | None = None


class Postprocess(_Strict):
    remove_headers_footers: bool = False
    merge_paragraphs: bool = False
    fix_hyphenation: bool = False
    footnotes: bool = False
    toc_detection: bool = False


class Validation(_Strict):
    detect_low_confidence_pages: bool = False
    rerun_bad_pages: bool = False


class Output(_Strict):
    markdown: bool = True
    epub: bool = False
    epub_backend: str = "pandoc"
    quality_report: bool = False
    html_report: bool = False

    @field_validator("epub_backend")
    @classmethod
    def validate_epub_backend(cls, value: str) -> str:
        """Dopuszcza tylko wspierane backendy eksportu EPUB."""
        normalized = value.lower().strip()
        if normalized not in {"pandoc", "native", "calibre"}:
            raise ValueError("epub_backend musi mieć wartość: pandoc, native albo calibre")
        return normalized


class ConversionPreset(_Strict):
    """Ustawienia zwykłego `pdf2md convert` zapisane w profilu YAML."""

    engine: str | None = None
    lang: str | None = None
    llm: str | None = None
    llm_model: str | None = None
    llm_mode: str | None = None

    @field_validator("llm")
    @classmethod
    def validate_llm(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.lower().strip()
        if normalized not in {"none", "ollama", "local", "claude", "openai", "gemini"}:
            raise ValueError(
                "llm musi mieć wartość: none, ollama, local, claude, openai albo gemini"
            )
        return normalized

    @field_validator("llm_mode")
    @classmethod
    def validate_llm_mode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.lower().strip()
        if normalized not in {"none", "whole_document", "by_page", "by_chunk", "by_heading"}:
            raise ValueError(
                "llm_mode musi mieć wartość: none, whole_document, by_page, by_chunk albo by_heading"
            )
        return normalized


class Profile(_Strict):
    """Pełna konfiguracja profilu: scan pipeline oraz opcjonalnie zwykły convert."""

    name: str
    dpi: int = 400
    conversion: ConversionPreset = ConversionPreset()
    preprocess: Preprocess = Preprocess()
    layout: Layout | None = None
    ocr: Ocr = Ocr()
    llm_cleanup: LlmCleanup = LlmCleanup()
    postprocess: Postprocess | None = None
    validation: Validation | None = None
    output: Output = Output()


class ProfileError(Exception):
    """Profil nie istnieje albo jego YAML jest niepoprawny."""


#: Klucz katalogu silnika zapasowego pipeline'u skanu: Marker 2.x (dodatek `marker`; domyślny
#: tryb `fast` działa lokalnie na CPU, bez serwera). Do E12 był nim usunięty silnik Surya 0.17.
FALLBACK_OCR_ENGINE = "marker"

#: Stare nazwy silników OCR w profilach → klucz katalogu. Działają z ostrzeżeniem do wydania
#: 2.0 włącznie.
OCR_ENGINE_ALIASES: dict[str, str] = {"paddleocr": "paddleocr-vl"}

#: Klucz katalogu samego pipeline'u — nie może być własnym silnikiem OCR.
_SCAN_PIPELINE_KEY = "scan-pipeline"

#: Jedyny zaimplementowany sposób korekty: strona po stronie, konserwatywnie.
_SUPPORTED_CLEANUP_CHUNKS = (None, "page")
_SUPPORTED_CLEANUP_MODES = (None, "conservative")


def scan_ocr_engine_keys() -> list[str]:
    """Klucze katalogu silników, które profil skanu może wskazać jako silnik OCR."""
    from pdf2md.core.engine_catalog import ENGINE_CATALOG

    return [
        str(item["key"])
        for item in ENGINE_CATALOG
        if item.get("ocr") and item["key"] != _SCAN_PIPELINE_KEY
    ]


def ocr_engine_alias_target(name: str) -> str | None:
    """Klucz katalogu, na który wskazuje przestarzały alias, albo None (to nie alias)."""
    return OCR_ENGINE_ALIASES.get(name.strip().lower())


def resolve_ocr_engine_key(name: str) -> str:
    """Zamienia nazwę silnika OCR z profilu na klucz katalogu.

    Dopasowanie jest ścisłe: dokładny klucz katalogu albo zadeklarowany alias — nigdy prefiks
    ani nazwa wyświetlana. Nieznana nazwa → ``ProfileError`` z listą poprawnych kluczy; usunięty
    silnik → ``ProfileError`` ze wskazaniem zamiennika (bez cichej podmiany).
    """
    wanted = name.strip().lower()
    valid = scan_ocr_engine_keys()
    if wanted in valid:
        return wanted
    if wanted in OCR_ENGINE_ALIASES:
        return OCR_ENGINE_ALIASES[wanted]
    notice = retired_engine_notice(name)
    if notice is not None:
        raise ProfileError(f"{notice} Zmień silnik OCR w profilu skanu.")
    raise ProfileError(
        f"Nieznany silnik OCR w profilu skanu: '{name}'. Poprawne klucze: {', '.join(valid)}."
    )


def resolve_llm_provider_key(name: str) -> str:
    """Zamienia nazwę dostawcy LLM (profil/flaga) na klucz dostawcy.

    Dopasowanie jest ścisłe: dokładna nazwa z ``PROVIDER_ALIASES`` — nigdy podciąg ani
    prefiks. Nieznana nazwa → ``ProfileError`` z listą poprawnych nazw.
    """
    from pdf2md.llm._metadata import PROVIDER_ALIASES

    wanted = name.strip().lower()
    if wanted in PROVIDER_ALIASES:
        return PROVIDER_ALIASES[wanted]
    raise ProfileError(
        f"Nieznany dostawca LLM korekty skanu: '{name}'. "
        f"Poprawne nazwy: none, {', '.join(sorted(PROVIDER_ALIASES))}."
    )


def _section(profile: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = profile.get(key)
    return value if isinstance(value, Mapping) else {}


def profile_ocr_engine_names(profile: Mapping[str, object]) -> list[str]:
    """Nazwy silników OCR wskazane w profilu, w kolejności prób (główny, potem zapasowy)."""
    ocr = _section(profile, "ocr")
    names: list[str] = []
    for value in (ocr.get("engine") or ocr.get("primary"), ocr.get("secondary")):
        if value and str(value) not in names:
            names.append(str(value))
    return names


def validate_scan_profile(profile: Mapping[str, object]) -> None:
    """Sprawdza nazwy silników OCR i dostawcy korekty w profilu skanu.

    Rzuca ``ProfileError`` (z listą poprawnych nazw), zanim pipeline cokolwiek uruchomi.
    Dostawca jest sprawdzany tylko przy włączonej korekcie (``llm_cleanup.enabled``).
    """
    # Przy wyborze silnika engine ma pierwszeństwo, ale nie zwalnia to z walidacji primary.
    ocr = _section(profile, "ocr")
    for field in ("engine", "primary", "secondary"):
        name = ocr.get(field)
        if name is not None:
            resolve_ocr_engine_key(str(name))
    cleanup = _section(profile, "llm_cleanup")
    if cleanup.get("enabled"):
        resolve_llm_provider_key(str(cleanup.get("provider") or "ollama"))


def unsupported_profile_settings(profile: Mapping[str, object]) -> list[str]:
    """Ustawione w profilu sekcje/pola, których Scan Pipeline jeszcze nie obsługuje.

    Zwraca tylko to, co profil faktycznie ustawia, a czego pipeline nie respektuje:

    - ``postprocess`` / ``validation`` / ``layout`` — sekcja PODANA w profilu, niezależnie od
      wartości. Pipeline zawsze wykonuje własne składanie i ocenę jakości, więc także jawne
      ``false`` (np. ``postprocess: {fix_hyphenation: false}``) jest ignorowane. Sekcja
      niepodana ma w modelu wartość ``None`` (``model_dump()`` jej nie wypełnia), więc
      wartości domyślne nie udają ustawień;
    - ``preprocess`` — tylko włączone kroki: pipeline nie robi preprocessingu, więc ``false``
      (jawne albo domyślne) zgadza się z jego działaniem.

    Lista jest opisana w ``docs/SCAN_PROFILES.md``.
    """
    found: list[str] = []
    if any(_section(profile, "preprocess").values()):
        found.append("preprocess")
    if profile.get("layout"):
        found.append("layout")
    for section in ("postprocess", "validation"):
        if isinstance(profile.get(section), Mapping):
            found.append(section)
    ocr = _section(profile, "ocr")
    if ocr.get("compare_outputs"):
        found.append("ocr.compare_outputs")
    if ocr.get("gpu") is False:
        found.append("ocr.gpu")
    cleanup = _section(profile, "llm_cleanup")
    if cleanup.get("enabled"):
        if cleanup.get("chunk") not in _SUPPORTED_CLEANUP_CHUNKS:
            found.append("llm_cleanup.chunk")
        if cleanup.get("mode") not in _SUPPORTED_CLEANUP_MODES:
            found.append("llm_cleanup.mode")
    output = _section(profile, "output")
    if output.get("markdown") is False:
        found.append("output.markdown")
    return found


def _builtin_dir() -> Path:
    """Katalog z wbudowanymi profilami (dane pakietu)."""
    return Path(str(importlib.resources.files("pdf2md.scan") / "profiles"))


def _builtin_names() -> list[str]:
    builtin = _builtin_dir()
    if not builtin.is_dir():
        return []
    return sorted(p.stem for p in builtin.glob("*.yaml"))


def list_profiles() -> list[str]:
    """Zwraca nazwy dostępnych profili: wbudowane + użytkownika (posortowane, bez duplikatów)."""
    names = set(_builtin_names())
    if _USER_PROFILES_DIR.is_dir():
        names.update(p.stem for p in _USER_PROFILES_DIR.glob("*.yaml"))
    return sorted(names)


def _parse_profile_file(path: Path) -> Profile:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ProfileError(f"Niepoprawny YAML profilu {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProfileError(f"Profil {path} musi być mapą kluczy YAML, jest: {type(data).__name__}")
    try:
        return Profile(**data)
    except Exception as exc:
        raise ProfileError(f"Profil {path} nie przeszedł walidacji: {exc}") from exc


def load_profile(name_or_path: str) -> Profile:
    """Ładuje profil po nazwie (wbudowany/użytkownika) albo ze ścieżki do pliku YAML."""
    candidate = Path(name_or_path)
    if candidate.suffix in {".yaml", ".yml"} and candidate.is_file():
        return _parse_profile_file(candidate)

    user_path = _USER_PROFILES_DIR / f"{name_or_path}.yaml"
    if user_path.is_file():
        return _parse_profile_file(user_path)

    builtin_path = _builtin_dir() / f"{name_or_path}.yaml"
    if builtin_path.is_file():
        return _parse_profile_file(builtin_path)

    available = ", ".join(list_profiles()) or "(brak)"
    raise ProfileError(f"Nieznany profil '{name_or_path}'. Dostępne: {available}")


def save_custom_profile(profile: Profile, name: str) -> str:
    """Zapisuje profil użytkownika do ~/.config/pdf2md/profiles/{name}.yaml. Zwraca ścieżkę."""
    _USER_PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    path = _USER_PROFILES_DIR / f"{name}.yaml"
    data = profile.model_dump(exclude_none=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return str(path)
