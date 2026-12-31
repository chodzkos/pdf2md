"""#158: zapis konfiguracji nie utrwala wartości ze środowiska ani z `.env`.

Wszystkie klucze i adresy są sztuczne; testy sprawdzają rzeczywistą zawartość config.toml.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from pdf2md.cli.main import cli
from pdf2md.core import config
from pdf2md.core.config import get_settings, save_settings

ENV_KEY = "TEST-srodowisko-0000"
FILE_KEY = "TEST-plik-1111"
NEW_KEY = "TEST-zmiana-2222"

_ENV_VARS_TO_CLEAR = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "LOCAL_LLM_URL",
    "LOCAL_LLM_API_KEY",
    "DEFAULT_ENGINE",
    "THEME",
    "PDF2MD_DEV",
    "PDF2MD_API_URL",
    "PDF2MD_API_TOKEN",
)


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """config.toml w tmp ze starym kluczem w pliku; czyste środowisko, CLI bez pliku logu."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_file = config_dir / "config.toml"
    config_file.write_text(
        f'[conversion]\ndefault_engine = "pymupdf4llm"\n'
        f'[api_keys]\nopenai_api_key = "{FILE_KEY}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda **kwargs: None)
    for var in _ENV_VARS_TO_CLEAR:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return config_file


def _config_cli(*args: str) -> Result:
    config._settings_cache = None
    return CliRunner().invoke(cli, ["config", *args])


def _toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _effective() -> config.Settings:
    config._settings_cache = None
    return get_settings()


def test_config_set_does_not_persist_env_api_key(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`config set theme light` przy OPENAI_API_KEY w środowisku zostawia w pliku stary klucz."""
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)

    result = _config_cli("set", "theme", "light")

    assert result.exit_code == 0, result.output
    assert ENV_KEY not in result.output
    saved = _toml(cfg)
    assert saved["ui"]["theme"] == "light"
    assert saved["api_keys"]["openai_api_key"] == FILE_KEY
    for path in cfg.parent.iterdir():  # także żadnego pliku tymczasowego z kluczem
        assert ENV_KEY not in path.read_text(encoding="utf-8")

    # Odczyt: środowisko nadal ma pierwszeństwo, a `config show` maskuje klucz.
    assert _effective().openai_api_key == ENV_KEY
    shown = _config_cli("show")
    assert shown.exit_code == 0, shown.output
    assert ENV_KEY not in shown.output and FILE_KEY not in shown.output
    assert "TEST...0000" in shown.output


@pytest.mark.parametrize("dev", [False, True])
def test_config_set_does_not_persist_dotenv_values(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dev: bool
) -> None:
    """`.env` w katalogu roboczym nie trafia do config.toml — ani bez trybu dev, ani w nim."""
    if dev:
        monkeypatch.setenv("PDF2MD_DEV", "1")
    (tmp_path / ".env").write_text(
        f"UNRELATED=1\nLOCAL_LLM_URL=http://localhost:9999/v1\nGEMINI_API_KEY={ENV_KEY}\n",
        encoding="utf-8",
    )

    result = _config_cli("set", "theme", "light")

    assert result.exit_code == 0, result.output
    saved = _toml(cfg)
    assert saved["ui"]["theme"] == "light"
    assert saved["local_llm"]["local_llm_url"] == ""
    assert saved["api_keys"]["gemini_api_key"] == ""
    assert saved["api_keys"]["openai_api_key"] == FILE_KEY
    assert ENV_KEY not in cfg.read_text(encoding="utf-8")

    # `.env` działa wyłącznie w trybie dev i tylko na odczycie.
    effective = _effective()
    assert effective.gemini_api_key == (ENV_KEY if dev else "")
    assert effective.local_llm_url == ("http://localhost:9999/v1" if dev else "")


@pytest.mark.parametrize("override", ["docling", "marker"])
def test_config_set_saves_given_value_and_warns_when_env_overrides(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, override: str
) -> None:
    """`DEFAULT_ENGINE=docling … config set default_engine marker` zapisuje marker i ostrzega."""
    monkeypatch.setenv("DEFAULT_ENGINE", override)

    result = _config_cli("set", "default_engine", "marker")

    assert result.exit_code == 0, result.output
    assert "Zapisano: default_engine = marker" in result.output
    assert _toml(cfg)["conversion"]["default_engine"] == "marker"
    assert "DEFAULT_ENGINE" in result.stderr
    assert _effective().default_engine == override  # odczyt: środowisko przed plikiem

    monkeypatch.delenv("DEFAULT_ENGINE")
    quiet = _config_cli("set", "default_engine", "docling")
    assert quiet.exit_code == 0, quiet.output
    assert "DEFAULT_ENGINE" not in quiet.output
    assert _toml(cfg)["conversion"]["default_engine"] == "docling"


def test_config_set_secret_warns_without_revealing_values(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)

    result = _config_cli("set", "openai_api_key", NEW_KEY)

    assert result.exit_code == 0, result.output
    assert "OPENAI_API_KEY" in result.output
    for fragment in (ENV_KEY, NEW_KEY, "TEST", "0000", "2222"):
        assert fragment not in result.output
    assert _toml(cfg)["api_keys"]["openai_api_key"] == NEW_KEY
    assert _effective().openai_api_key == ENV_KEY


def test_config_set_invalid_value_leaves_file_untouched(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("THEME", "light")  # poprawna zmienna nie może ukryć błędu argumentu
    before = cfg.read_bytes()

    result = _config_cli("set", "theme", "rozowy")

    assert result.exit_code != 0
    assert "theme" in result.output
    assert cfg.read_bytes() == before


def test_save_after_env_disappears_does_not_leak_cached_key(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    settings = get_settings()
    assert settings.openai_api_key == ENV_KEY
    monkeypatch.delenv("OPENAI_API_KEY")

    save_settings(settings.model_copy(update={"theme": "dark"}))

    saved = _toml(cfg)
    assert saved["ui"]["theme"] == "dark"
    assert saved["api_keys"]["openai_api_key"] == FILE_KEY


def test_save_settings_of_effective_settings_keeps_file_values(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stary wzorzec `save_settings(get_settings())` po zmianie motywu nie utrwala środowiska."""
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    monkeypatch.setenv("DEFAULT_ENGINE", "docling")

    settings = get_settings()
    settings.theme = "dark"
    save_settings(settings)

    saved = _toml(cfg)
    assert saved["ui"]["theme"] == "dark"
    assert saved["api_keys"]["openai_api_key"] == FILE_KEY
    assert saved["conversion"]["default_engine"] == "pymupdf4llm"
    # Cache po zapisie: nadal wartości skuteczne (środowisko przed plikiem).
    assert get_settings().theme == "dark"
    assert get_settings().openai_api_key == ENV_KEY
    assert get_settings().default_engine == "docling"
    assert get_settings() is get_settings()


def test_theme_bridge_does_not_persist_env_api_key(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zapis motywu przez most GUI zostawia w pliku stary klucz, a nie ten ze środowiska."""
    from pdf2md.gui.theme_bridge import SettingsMapping

    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)

    SettingsMapping()["theme"] = "dark"

    saved = _toml(cfg)
    assert saved["ui"]["theme"] == "dark"
    assert saved["api_keys"]["openai_api_key"] == FILE_KEY
    assert ENV_KEY not in cfg.read_text(encoding="utf-8")
    assert SettingsMapping()["theme"] == "dark"
    assert get_settings().openai_api_key == ENV_KEY
