"""E03 — profile skanu: lokalność i ścisłe nazwy (testy regresji na atrapach).

Bez sieci, GPU i prawdziwych modeli: silniki OCR i dostawcy LLM to atrapy podstawione do
rejestrów pod prawdziwymi nazwami. Dostawcy liczą KAŻDE wywołanie (także ``is_available``),
więc „żadnego kontaktu z chmurą" jest sprawdzane dosłownie. Gniazda sieciowe są zablokowane.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner, Result

from pdf2md.cli.main import cli
from pdf2md.core import config
from pdf2md.core.converter import Converter
from pdf2md.core.registry import engine_registry, llm_registry
from pdf2md.core.retired_engines import is_retired_engine
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine
from pdf2md.llm.base import LLMProvider, LLMResult
from pdf2md.scan import profiles
from pdf2md.scan.profiles import ProfileError, load_profile

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SCAN_PDF = FIXTURES / "test_scan.pdf"

PAGES = ["## Rozdział I\n\nTreść strony pierwszej.", "Dalszy ciąg treści strony drugiej."]


# ── atrapy ───────────────────────────────────────────────────────────────────


class FakeOCR(ConversionEngine):
    """Atrapa silnika OCR pod prawdziwą nazwą z katalogu; zapisuje ``md_pages``."""

    description = "atrapa OCR"
    supports_ocr = True
    supports_llm = False
    requires_gpu = False

    def __init__(self, name: str, *, available: bool = True) -> None:
        self.name = name
        self._available = available
        self.calls: list[dict[str, object]] = []

    def is_available(self) -> bool:
        return self._available

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append(dict(kwargs))
        md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
        md_pages.mkdir(parents=True, exist_ok=True)
        for index, text in enumerate(PAGES, 1):
            (md_pages / f"page_{index:04d}.md").write_text(text, encoding="utf-8")
        return ConversionResult(markdown="x", engine_used=self.name, pages=len(PAGES))


class CountingProvider(LLMProvider):
    """Atrapa dostawcy LLM: liczy każde dotknięcie (dostępność, korekta, post-processing)."""

    description = "atrapa LLM"
    default_model = "atrapa-model"

    def __init__(self, name: str, *, cloud: bool, available: bool = True) -> None:
        self.name = name
        self.requires_api_key = cloud
        self._available = available
        self.log: list[str] = []
        self.models: list[str] = []

    def bind_model(self, model: str | None) -> CountingProvider:
        bound = super().bind_model(model)
        # płytka kopia współdzieli liczniki z oryginałem z rejestru
        bound.log = self.log
        bound.models = self.models
        return bound

    def is_available(self) -> bool:
        self.log.append("is_available")
        return self._available

    def postprocess(
        self, markdown: str, mode: str = "whole_document", instructions: str = ""
    ) -> LLMResult:
        self.log.append("postprocess")
        return LLMResult(text=markdown, provider_used=self.name)

    def correct(self, text: str, *, system_prompt: str, temperature: float = 0.0) -> str:
        self.log.append("correct")
        self.models.append(self._resolve_model())
        return text + " [skorygowano]"

    @property
    def corrections(self) -> int:
        return self.log.count("correct")


class Providers:
    def __init__(self, *, ollama_available: bool = True) -> None:
        # Chmura PIERWSZA w rejestrze: „pierwszy dostępny" trafiłby właśnie w nią.
        self.claude = CountingProvider("Claude (Anthropic)", cloud=True)
        self.openai = CountingProvider("OpenAI (GPT)", cloud=True)
        self.gemini = CountingProvider("Gemini (Google)", cloud=True)
        self.ollama = CountingProvider("Ollama (lokalny)", cloud=False, available=ollama_available)

    @property
    def cloud(self) -> list[CountingProvider]:
        return [self.claude, self.openai, self.gemini]

    def all(self) -> list[LLMProvider]:
        return [self.claude, self.openai, self.gemini, self.ollama]

    def assert_no_cloud_contact(self) -> None:
        for provider in self.cloud:
            assert provider.log == [], f"dotknięto dostawcy chmurowego {provider.name}"


def _install_providers(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> Providers:
    import pdf2md.llm  # noqa: F401 — rejestracja prawdziwych dostawców PRZED podmianą listy

    providers = Providers(**kwargs)
    monkeypatch.setattr(llm_registry, "_providers", providers.all())
    return providers


def _install_engines(monkeypatch: pytest.MonkeyPatch, *engines: ConversionEngine) -> None:
    import pdf2md.engines  # noqa: F401 — rejestracja prawdziwych silników PRZED podmianą listy

    monkeypatch.setattr(engine_registry, "_engines", list(engines))


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Config i profile użytkownika w tmp, ustawione klucze API chmury, sieć zablokowana."""
    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr(profiles, "_USER_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(key, "sk-test-klucz-chmury-0000000000")

    def _no_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("test E03 próbował otworzyć połączenie sieciowe")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)


def _profile(name: str = "balanced", **overrides: object) -> dict[str, object]:
    data = load_profile(name).model_dump()
    # EPUB wyłączony: `ebooklib` to osobny dodatek, a te testy mają działać także bez niego.
    data["output"] = {**data["output"], "epub": False}
    data.update(overrides)
    return data


def _local_setup(
    monkeypatch: pytest.MonkeyPatch, *, ollama_available: bool = True
) -> tuple[FakeOCR, Providers]:
    paddle = FakeOCR("PaddleOCR-VL")
    _install_engines(monkeypatch, paddle, FakeOCR("Marker", available=False))
    return paddle, _install_providers(monkeypatch, ollama_available=ollama_available)


def _convert(tmp_path: Path, **kwargs: object) -> ConversionResult:
    return ScanPipelineEngine().convert(
        str(tmp_path / "ksiazka.pdf"), output_dir=str(tmp_path / "out"), **kwargs
    )


def _warning_text(result: ConversionResult) -> str:
    return "\n".join(result.warnings)


# ── dostępność pipeline'u ────────────────────────────────────────────────────


def test_pipeline_available_without_fallback_when_other_ocr_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DoD E03: brak silnika zapasowego (do E12 Surya, teraz Marker) + inny OCR → dostępny."""
    _install_engines(
        monkeypatch,
        FakeOCR("Marker", available=False),
        FakeOCR("PaddleOCR-VL"),
        ScanPipelineEngine(),
    )
    engine = ScanPipelineEngine()

    assert engine.is_available() is True
    assert engine.is_available_for(_profile("balanced")) is True


def test_fallback_engine_is_marker_even_outside_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E12: zapasowym silnikiem jest Marker (dodatek `marker`), nie usunięta Surya 0.17."""
    from pdf2md.engines.marker_engine import MarkerEngine

    _install_engines(monkeypatch)  # pusty rejestr

    assert profiles.FALLBACK_OCR_ENGINE == "marker"
    assert not is_retired_engine(profiles.FALLBACK_OCR_ENGINE)
    assert isinstance(ScanPipelineEngine()._default_ocr_engine(), MarkerEngine)
    assert ScanPipelineEngine()._candidate_ocr_keys({}) == ["marker"]


def test_pipeline_unavailable_when_no_ocr_engine_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_engines(
        monkeypatch,
        FakeOCR("Marker", available=False),
        FakeOCR("PaddleOCR-VL", available=False),
        ScanPipelineEngine(),
    )
    engine = ScanPipelineEngine()

    assert engine.is_available() is False
    assert engine.is_available_for(_profile("balanced")) is False


def test_pipeline_availability_ignores_itself_and_non_ocr_engines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sam pipeline ani silnik bez OCR (PyMuPDF4LLM) nie czynią pipeline'u dostępnym."""
    text_only = FakeOCR("PyMuPDF4LLM")
    _install_engines(
        monkeypatch, text_only, FakeOCR("Marker", available=False), ScanPipelineEngine()
    )

    assert ScanPipelineEngine().is_available() is False


def test_availability_for_profile_needs_profile_engine_or_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dla profilu liczy się silnik z profilu albo zapasowy — nie dowolny inny."""
    _install_engines(monkeypatch, FakeOCR("Docling"), FakeOCR("Marker", available=False))
    engine = ScanPipelineEngine()

    assert engine.is_available_for(_profile("balanced")) is False  # paddleocr-vl + marker: brak
    assert engine.is_available_for(_profile("balanced", ocr={"engine": "docling"})) is True

    _install_engines(monkeypatch, FakeOCR("Marker"))
    assert engine.is_available_for(_profile("balanced")) is True  # zapasowy


# ── wybór silnika OCR: wyłącznie klucz katalogu ──────────────────────────────


def test_profile_engine_is_used_by_catalog_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paddle, _ = _local_setup(monkeypatch)

    result = _convert(tmp_path, profile=_profile("balanced"))

    assert len(paddle.calls) == 1
    assert paddle.calls[0]["dpi"] == 400
    assert result.pages == 2


@pytest.mark.parametrize(
    "bad_name", ["paddle", "sur", "paddleocr_vl", "olm", "tesseract", "Surya OCR"]
)
def test_unknown_or_prefix_engine_name_is_error_with_valid_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_name: str
) -> None:
    """DoD: nieznana nazwa silnika → błąd z listą poprawnych; prefiks nie jest dopasowaniem."""
    paddle, _ = _local_setup(monkeypatch)

    with pytest.raises(ProfileError) as excinfo:
        _convert(tmp_path, profile=_profile("balanced", ocr={"engine": bad_name}))

    message = str(excinfo.value)
    assert bad_name in message
    for valid in ("paddleocr-vl", "vlm-endpoint", "marker", "docling", "mineru"):
        assert valid in message
    assert "scan-pipeline" not in message
    assert "'surya'" not in message and ", surya" not in message  # usunięta (E12)
    assert paddle.calls == []
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


def test_unknown_secondary_engine_is_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _local_setup(monkeypatch)

    with pytest.raises(ProfileError, match="nie-ma"):
        _convert(
            tmp_path,
            profile=_profile("balanced", ocr={"primary": "paddleocr-vl", "secondary": "nie-ma"}),
        )


def test_paddleocr_alias_maps_to_paddleocr_vl_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paddle, _ = _local_setup(monkeypatch)

    result = _convert(tmp_path, profile=_profile("balanced", ocr={"engine": "paddleocr"}))

    assert len(paddle.calls) == 1
    warnings = _warning_text(result)
    assert "paddleocr" in warnings and "paddleocr-vl" in warnings and "alias" in warnings.lower()


def test_unavailable_profile_engine_falls_back_to_marker_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paddle = FakeOCR("PaddleOCR-VL", available=False)
    marker = FakeOCR("Marker")
    _install_engines(monkeypatch, paddle, marker)
    _install_providers(monkeypatch)

    result = _convert(tmp_path, profile=_profile("balanced"))

    assert paddle.calls == []
    assert len(marker.calls) == 1
    assert "paddleocr-vl" in _warning_text(result) and "marker" in _warning_text(result)


@pytest.mark.parametrize(
    "ocr",
    [
        {"primary": "paddleocr-vl", "secondary": "docling"},
        {"engine": "paddleocr-vl", "primary": "marker", "secondary": "docling"},
    ],
)
def test_secondary_engine_is_tried_before_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ocr: dict[str, str]
) -> None:
    docling = FakeOCR("Docling")
    marker = FakeOCR("Marker")
    _install_engines(monkeypatch, FakeOCR("PaddleOCR-VL", available=False), docling, marker)
    _install_providers(monkeypatch)

    _convert(tmp_path, profile=_profile("balanced", ocr=ocr))

    assert len(docling.calls) == 1
    assert marker.calls == []


def test_no_ocr_engine_available_is_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_engines(
        monkeypatch, FakeOCR("PaddleOCR-VL", available=False), FakeOCR("Marker", available=False)
    )
    _install_providers(monkeypatch)

    with pytest.raises(RuntimeError, match=r"paddleocr-vl.*marker"):
        _convert(tmp_path, profile=_profile("balanced"))


# ── korekta LLM sterowana przez llm_cleanup; chmura tylko wprost ─────────────


def test_local_profile_with_cloud_keys_never_touches_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DoD: ustawiony klucz API chmury + profil lokalny → żadne wywołanie chmury."""
    _, providers = _local_setup(monkeypatch)

    result = _convert(tmp_path, profile=_profile("balanced"))

    providers.assert_no_cloud_contact()
    assert providers.ollama.corrections == len(PAGES)
    assert "[skorygowano]" in result.markdown


def test_local_provider_unavailable_means_no_correction_and_no_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dostawca lokalny niedostępny → brak korekty z ostrzeżeniem, nigdy inny dostawca."""
    _, providers = _local_setup(monkeypatch, ollama_available=False)

    result = _convert(tmp_path, profile=_profile("balanced"))

    providers.assert_no_cloud_contact()
    assert providers.ollama.corrections == 0
    assert "[skorygowano]" not in result.markdown
    assert "Treść strony pierwszej." in result.markdown
    warnings = _warning_text(result)
    assert "ollama" in warnings.lower() and "korekt" in warnings.lower()


def test_llm_cleanup_disabled_means_no_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, providers = _local_setup(monkeypatch)
    cleanup = {"enabled": False, "provider": "claude", "model": "x"}

    result = _convert(tmp_path, profile=_profile("balanced", llm_cleanup=cleanup))

    providers.assert_no_cloud_contact()
    assert providers.ollama.log == []
    assert "[skorygowano]" not in result.markdown


def test_no_profile_means_no_llm_at_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bez profilu i bez flagi nie jest brany „pierwszy dostępny" dostawca."""
    _install_engines(monkeypatch, FakeOCR("Marker"))
    providers = _install_providers(monkeypatch)

    result = _convert(tmp_path)

    providers.assert_no_cloud_contact()
    assert providers.ollama.log == []
    assert "[skorygowano]" not in result.markdown


def test_cloud_provider_used_only_when_profile_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, providers = _local_setup(monkeypatch)
    cleanup = {"enabled": True, "provider": "claude", "model": ""}

    _convert(tmp_path, profile=_profile("balanced", llm_cleanup=cleanup))

    assert providers.claude.corrections == len(PAGES)
    assert providers.ollama.log == []
    assert providers.openai.log == [] and providers.gemini.log == []


def test_explicit_flag_overrides_profile_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, providers = _local_setup(monkeypatch)

    _convert(tmp_path, profile=_profile("balanced"), llm_provider="openai")

    assert providers.openai.corrections == len(PAGES)
    assert providers.ollama.log == []
    assert providers.claude.log == [] and providers.gemini.log == []


def test_explicit_none_disables_profile_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, providers = _local_setup(monkeypatch)

    result = _convert(tmp_path, profile=_profile("balanced"), llm_provider="none")

    providers.assert_no_cloud_contact()
    assert providers.ollama.log == []
    assert "[skorygowano]" not in result.markdown


def test_explicit_cloud_flag_unavailable_never_switches_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, providers = _local_setup(monkeypatch)
    providers.claude._available = False

    result = _convert(tmp_path, profile=_profile("balanced"), llm_provider="claude")

    assert providers.claude.corrections == 0
    assert providers.ollama.log == []
    assert providers.openai.log == [] and providers.gemini.log == []
    assert "[skorygowano]" not in result.markdown
    assert "korekt" in _warning_text(result).lower()


def test_profile_model_is_bound_to_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, providers = _local_setup(monkeypatch)
    cleanup = {"enabled": True, "provider": "ollama", "model": "bielik:11b"}

    _convert(tmp_path, profile=_profile("balanced", llm_cleanup=cleanup))

    assert providers.ollama.models == ["bielik:11b"] * len(PAGES)
    assert providers.ollama.model_override is None  # singleton z rejestru nietknięty


def test_explicit_model_flag_overrides_profile_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, providers = _local_setup(monkeypatch)

    _convert(tmp_path, profile=_profile("balanced"), llm_model="inny:7b")

    assert providers.ollama.models == ["inny:7b"] * len(PAGES)


@pytest.mark.parametrize("bad_name", ["claud", "olla", "Claude (Anthropic)", "gpt-4", "chmura"])
def test_unknown_or_prefix_provider_name_is_error_with_valid_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_name: str
) -> None:
    paddle, providers = _local_setup(monkeypatch)
    cleanup = {"enabled": True, "provider": bad_name, "model": ""}

    with pytest.raises(ProfileError) as excinfo:
        _convert(tmp_path, profile=_profile("balanced", llm_cleanup=cleanup))

    message = str(excinfo.value)
    assert bad_name in message
    for valid in ("ollama", "anthropic", "claude", "openai", "gemini"):
        assert valid in message
    providers.assert_no_cloud_contact()
    assert providers.ollama.log == []
    assert paddle.calls == []


def test_explicit_provider_object_is_used_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Obiekt dostawcy przekazany wprost (API) ma pierwszeństwo przed profilem."""
    _, providers = _local_setup(monkeypatch)
    own = CountingProvider("Własny", cloud=False)

    _convert(tmp_path, profile=_profile("balanced"), llm_provider=own)

    assert own.corrections == len(PAGES)
    assert providers.ollama.log == []
    providers.assert_no_cloud_contact()


# ── sekcje profilu nieobsługiwane przez silnik ───────────────────────────────


def test_unsupported_profile_sections_are_reported_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_setup(monkeypatch)

    result = _convert(tmp_path, profile=_profile("premium"))

    line = next(w for w in result.warnings if w.startswith("unsupported_profile_settings:"))
    for section in ("preprocess", "layout", "postprocess", "validation", "ocr.compare_outputs"):
        assert section in line
    assert "llm_cleanup.chunk" in line  # premium: page_then_chapter — nieobsługiwane


def test_supported_only_profile_has_no_unsupported_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_setup(monkeypatch)
    minimal = {
        "name": "minimalny",
        "dpi": 300,
        "ocr": {"engine": "paddleocr-vl"},
        "llm_cleanup": {"enabled": True, "provider": "ollama", "model": "", "chunk": "page"},
        "output": {"markdown": True, "epub": False},
    }

    result = _convert(tmp_path, profile=minimal)

    assert not any(w.startswith("unsupported_profile_settings:") for w in result.warnings)


def test_unsupported_profile_settings_helper() -> None:
    assert profiles.unsupported_profile_settings({}) == []
    found = profiles.unsupported_profile_settings(_profile("balanced"))
    assert "preprocess" in found and "layout" in found and "postprocess" in found
    assert "validation" not in found  # balanced nie ustawia walidacji


# ── profile wbudowane: tylko lokalnie ────────────────────────────────────────


def _builtin_profile_names() -> list[str]:
    return sorted(p.stem for p in profiles._builtin_dir().glob("*.yaml"))


@pytest.mark.parametrize("name", _builtin_profile_names())
def test_builtin_profiles_point_only_at_local_engines_and_providers(name: str) -> None:
    import pdf2md.llm  # noqa: F401
    from pdf2md.llm import PROVIDER_ALIASES

    profile = load_profile(name)
    cloud_keys = {"anthropic", "openai", "gemini"}

    assert PROVIDER_ALIASES[profile.llm_cleanup.provider] not in cloud_keys
    if profile.conversion.llm not in (None, "none"):
        assert PROVIDER_ALIASES[profile.conversion.llm] not in cloud_keys

    valid_keys = set(profiles.scan_ocr_engine_keys())
    names = [profile.ocr.engine, profile.ocr.primary, profile.ocr.secondary]
    if profile.layout is not None:
        names.append(profile.layout.engine)
    for engine_name in filter(None, names):
        assert engine_name in valid_keys, f"{name}: {engine_name} nie jest kluczem katalogu"
        assert not is_retired_engine(engine_name)


def test_builtin_profile_set_is_complete() -> None:
    assert {"fast", "balanced", "premium", "skan-pl", "artykul-naukowy"} <= set(
        _builtin_profile_names()
    )


# ── CLI: profil i jawne flagi docierają do silnika nienadpisane ──────────────


def _run(*args: str) -> Result:
    return CliRunner().invoke(cli, list(args))


def _cli_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ollama_available: bool = True
) -> tuple[Path, FakeOCR, Providers]:
    paddle = FakeOCR("PaddleOCR-VL")
    _install_engines(monkeypatch, paddle, FakeOCR("Marker", available=False), ScanPipelineEngine())
    providers = _install_providers(monkeypatch, ollama_available=ollama_available)
    pdf = tmp_path / "skan.pdf"
    pdf.write_bytes(SCAN_PDF.read_bytes())
    monkeypatch.chdir(tmp_path)
    return pdf, paddle, providers


def _write_user_profile(tmp_path: Path, name: str, **overrides: object) -> None:
    data = _profile("balanced", **overrides)
    data["name"] = name
    user_dir = tmp_path / "profiles"
    user_dir.mkdir(exist_ok=True)
    (user_dir / f"{name}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def test_cli_scan_local_profile_never_touches_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, paddle, providers = _cli_setup(tmp_path, monkeypatch)

    result = _run("scan", str(pdf), "-o", str(tmp_path / "out"))

    assert result.exit_code == 0, result.output
    assert paddle.calls[0]["dpi"] == 400  # domyślny profil balanced
    providers.assert_no_cloud_contact()
    assert providers.ollama.corrections == len(PAGES)
    assert providers.ollama.models == ["qwen3:14b"] * len(PAGES)


def test_cli_scan_local_provider_down_never_touches_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch, ollama_available=False)

    result = _run("scan", str(pdf), "--profile", "fast", "-o", str(tmp_path / "out"))

    assert result.exit_code == 0, result.output
    providers.assert_no_cloud_contact()
    assert providers.ollama.corrections == 0
    assert "[skorygowano]" not in (tmp_path / "out" / "book.md").read_text(encoding="utf-8")


def test_cli_scan_selected_profile_is_not_replaced_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, paddle, providers = _cli_setup(tmp_path, monkeypatch)
    cleanup = {"enabled": True, "provider": "ollama", "model": "bielik:11b"}
    _write_user_profile(tmp_path, "moj", dpi=250, llm_cleanup=cleanup)

    result = _run("scan", str(pdf), "--profile", "moj", "-o", str(tmp_path / "out"))

    assert result.exit_code == 0, result.output
    assert paddle.calls[0]["dpi"] == 250
    assert providers.ollama.models == ["bielik:11b"] * len(PAGES)
    providers.assert_no_cloud_contact()


def test_cli_scan_explicit_llm_flags_win_over_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)

    result = _run(
        "scan", str(pdf), "-o", str(tmp_path / "out"), "--llm", "claude", "--llm-model", "m-1"
    )

    assert result.exit_code == 0, result.output
    assert providers.claude.corrections == len(PAGES)
    assert providers.claude.models == ["m-1"] * len(PAGES)
    assert providers.ollama.log == []


def test_cli_scan_llm_none_flag_disables_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)

    result = _run("scan", str(pdf), "-o", str(tmp_path / "out"), "--llm", "none")

    assert result.exit_code == 0, result.output
    assert providers.ollama.log == []
    providers.assert_no_cloud_contact()


def test_cli_scan_unknown_engine_in_profile_is_usage_error_with_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, paddle, _ = _cli_setup(tmp_path, monkeypatch)
    _write_user_profile(tmp_path, "zly", ocr={"engine": "paddle"})

    result = _run("scan", str(pdf), "--profile", "zly", "-o", str(tmp_path / "out"))

    assert result.exit_code == 2
    assert "paddle" in result.output and "paddleocr-vl" in result.output
    assert "marker" in result.output
    assert paddle.calls == []


@pytest.mark.parametrize("field", ["engine", "primary", "secondary"])
def test_cli_scan_rejects_invalid_ocr_field_before_overwriting_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    pdf, paddle, _ = _cli_setup(tmp_path, monkeypatch)
    ocr = {"engine": "paddleocr-vl", "primary": "marker", "secondary": "docling"}
    ocr[field] = "literowka"
    _write_user_profile(tmp_path, "zly", ocr=ocr)
    book = tmp_path / "out" / "book.md"
    book.parent.mkdir()
    previous = b"# Poprzedni wynik\r\n"
    book.write_bytes(previous)

    result = _run("scan", str(pdf), "--profile", "zly", "-o", str(book.parent), "--json")

    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"]["code"] == "invalid_profile"
    assert paddle.calls == []
    assert book.read_bytes() == previous


def test_cli_scan_reports_unavailable_when_no_profile_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, paddle, _ = _cli_setup(tmp_path, monkeypatch)
    _write_user_profile(tmp_path, "tylko-docling", ocr={"engine": "docling"})

    result = _run("scan", str(pdf), "--profile", "tylko-docling", "--json")

    assert result.exit_code == 1
    assert '"engine_unavailable"' in result.stdout
    assert paddle.calls == []


def test_cli_convert_scan_pipeline_passes_profile_and_stays_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, paddle, providers = _cli_setup(tmp_path, monkeypatch)
    cleanup = {"enabled": True, "provider": "ollama", "model": "bielik:11b"}
    _write_user_profile(tmp_path, "moj", dpi=250, llm_cleanup=cleanup)

    result = _run(
        "convert", str(pdf), "-e", "scan-pipeline", "-p", "moj", "-o", str(tmp_path / "wynik.md")
    )

    assert result.exit_code == 0, result.output
    assert paddle.calls[0]["dpi"] == 250  # profil dotarł do silnika
    assert providers.ollama.models == ["bielik:11b"] * len(PAGES)
    assert "postprocess" not in providers.ollama.log  # bez drugiego, generycznego przebiegu
    providers.assert_no_cloud_contact()


def test_cli_convert_scan_pipeline_without_profile_uses_no_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)
    _install_engines(monkeypatch, FakeOCR("Marker"), ScanPipelineEngine())

    result = _run("convert", str(pdf), "-e", "scan-pipeline", "-o", str(tmp_path / "wynik.md"))

    assert result.exit_code == 0, result.output
    providers.assert_no_cloud_contact()
    assert providers.ollama.log == []


def test_cli_convert_scan_pipeline_explicit_llm_flag_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, _, providers = _cli_setup(tmp_path, monkeypatch)

    result = _run(
        "convert",
        str(pdf),
        "-e",
        "scan-pipeline",
        "-p",
        "balanced",
        "--llm",
        "none",
        "-o",
        str(tmp_path / "wynik.md"),
    )

    assert result.exit_code == 0, result.output
    assert providers.ollama.log == []
    providers.assert_no_cloud_contact()

    result = _run(
        "convert",
        str(pdf),
        "-e",
        "scan-pipeline",
        "-p",
        "balanced",
        "--llm",
        "gemini",
        "--llm-model",
        "g-1",
        "-o",
        str(tmp_path / "wynik.md"),
    )

    assert result.exit_code == 0, result.output
    assert providers.gemini.corrections == len(PAGES)
    assert providers.gemini.models == ["g-1"] * len(PAGES)
    assert "postprocess" not in providers.gemini.log
    assert providers.ollama.log == []
    assert providers.claude.log == [] and providers.openai.log == []


def test_cli_convert_scan_pipeline_unknown_engine_is_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, paddle, _ = _cli_setup(tmp_path, monkeypatch)
    _write_user_profile(tmp_path, "zly", ocr={"engine": "sur"})

    result = _run("convert", str(pdf), "-e", "scan-pipeline", "-p", "zly")

    assert result.exit_code == 2
    assert "paddleocr-vl" in result.output
    assert paddle.calls == []


# ── Converter (ścieżka GUI/API) → prawdziwy pipeline ─────────────────────────


def test_converter_path_respects_profile_and_stays_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paddle, providers = _local_setup(monkeypatch)
    pdf = tmp_path / "ksiazka.pdf"
    pdf.write_bytes(SCAN_PDF.read_bytes())

    result = Converter().convert(
        str(pdf),
        ScanPipelineEngine(),
        llm=None,
        engine_kwargs={
            "lang": "pol+eng",
            "profile": _profile("fast"),
            "output_dir": str(tmp_path / "out"),
        },
        record_history=False,
    )

    assert paddle.calls[0]["dpi"] == 300
    assert "[skorygowano]" in result.markdown
    providers.assert_no_cloud_contact()
    assert providers.ollama.corrections == len(PAGES)
