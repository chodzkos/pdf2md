"""Klucz `mineru_tier`, alias `mineru_backend` i wpis katalogu MinerU (E09)."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner
from loguru import logger

from pdf2md.core import config
from pdf2md.core.config import Settings, get_settings, save_settings
from pdf2md.core.engine_catalog import catalog_entry


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr(config, "_mineru_alias_warned", set(), raising=False)
    for var in ("MINERU_BACKEND", "MINERU_TIER", "PDF2MD_DEV"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return config_dir / "config.toml"


@pytest.fixture()
def warnings_log() -> Iterator[list[str]]:
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    yield messages
    logger.remove(sink_id)


def _alias_warnings(messages: list[str]) -> list[str]:
    return [m for m in messages if "mineru_backend" in m]


def test_default_tier_is_basic_and_default_file_has_no_backend(cfg: Path) -> None:
    settings = get_settings()

    assert settings.mineru_tier == "basic"
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["mineru"] == {"mineru_tier": "basic"}


def test_old_backend_pipeline_maps_to_basic_with_warning(
    cfg: Path, warnings_log: list[str]
) -> None:
    cfg.write_text('[mineru]\nmineru_backend = "pipeline"\n', encoding="utf-8")

    assert get_settings().mineru_tier == "basic"
    found = _alias_warnings(warnings_log)
    assert len(found) == 1
    assert "mineru_tier" in found[0]
    assert cfg.read_text(encoding="utf-8") == '[mineru]\nmineru_backend = "pipeline"\n'


def test_old_backend_vlm_is_kept_for_mineru_3(cfg: Path, warnings_log: list[str]) -> None:
    cfg.write_text('[mineru]\nmineru_backend = "vlm"\n', encoding="utf-8")

    assert get_settings().mineru_tier == "vlm"
    assert len(_alias_warnings(warnings_log)) == 1


def test_alias_warning_is_emitted_once_per_process(cfg: Path, warnings_log: list[str]) -> None:
    cfg.write_text('[mineru]\nmineru_backend = "pipeline"\n', encoding="utf-8")

    get_settings()
    config._settings_cache = None
    get_settings()

    assert len(_alias_warnings(warnings_log)) == 1


def test_new_key_wins_over_alias_in_same_file(cfg: Path, warnings_log: list[str]) -> None:
    cfg.write_text('[mineru]\nmineru_backend = "vlm"\nmineru_tier = "advanced"\n', encoding="utf-8")

    assert get_settings().mineru_tier == "advanced"
    found = _alias_warnings(warnings_log)
    assert len(found) == 1
    assert "ignor" in found[0]


def test_env_alias_beats_file_tier(
    cfg: Path, warnings_log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zmienna środowiskowa nadpisuje plik — także pod starą nazwą (z ostrzeżeniem)."""
    cfg.write_text('[mineru]\nmineru_tier = "basic"\n', encoding="utf-8")
    monkeypatch.setenv("MINERU_BACKEND", "vlm")

    assert get_settings().mineru_tier == "vlm"
    assert len(_alias_warnings(warnings_log)) == 1


def test_env_tier_beats_env_alias(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINERU_BACKEND", "vlm")
    monkeypatch.setenv("MINERU_TIER", "standard")

    assert get_settings().mineru_tier == "standard"


def test_save_migrates_alias_to_new_key(cfg: Path) -> None:
    cfg.write_text('[mineru]\nmineru_backend = "pipeline"\n', encoding="utf-8")

    save_settings(get_settings())

    data = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert data["mineru"] == {"mineru_tier": "basic"}


def test_alias_is_hidden_from_dump() -> None:
    assert "mineru_backend" not in Settings().model_dump()


@pytest.mark.parametrize("value", ["", "a b", "basic;rm", "--pages"])
def test_invalid_tier_rejected(value: str) -> None:
    with pytest.raises(ValueError, match="mineru_tier"):
        Settings(mineru_tier=value)


def test_tier_is_normalized() -> None:
    assert Settings(mineru_tier=" Basic ").mineru_tier == "basic"


def test_config_set_alias_writes_new_key(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdf2md.cli.main import cli

    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False, **_: None)

    result = CliRunner().invoke(cli, ["config", "set", "mineru.mineru_backend", "pipeline"])

    assert result.exit_code == 0, result.output
    assert "mineru_tier = basic" in result.output
    data = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert data["mineru"] == {"mineru_tier": "basic"}
    assert "mineru_backend ma nową nazwę mineru_tier" in result.output


def test_config_set_tier(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdf2md.cli.main import cli

    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False, **_: None)

    result = CliRunner().invoke(cli, ["config", "set", "mineru_tier", "standard"])

    assert result.exit_code == 0, result.output
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["mineru"]["mineru_tier"] == "standard"


# --- katalog silników ---------------------------------------------------------------------


def test_catalog_mineru_license_is_not_agpl() -> None:
    entry = catalog_entry("mineru")
    assert entry is not None
    license_text = str(entry["license"])
    assert "AGPL" not in license_text
    assert "MinerU" in license_text and "Apache-2.0" in license_text


def test_catalog_mineru_basic_runs_on_windows_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poziom `basic` działa na CPU — także pod natywnym Windows (bez flagi „tylko Linux”)."""
    from pdf2md.cli.main import _engine_feasibility, _engine_status
    from pdf2md.detection.hardware import HardwareInfo

    entry = catalog_entry("mineru")
    assert entry is not None
    assert not entry.get("linux_only_local")
    monkeypatch.setattr("pdf2md.cli.main.platform.system", lambda: "Windows")
    monkeypatch.setattr("pdf2md.cli.main._engine_available", lambda _item: False)
    hw = HardwareInfo(
        state="no_gpu", name="", vram_gb=None, arch="", driver_cuda="", compute_cap=""
    )

    assert _engine_feasibility(entry, hw) == "✅ CPU"
    assert _engine_status(entry) == "not_installed"
