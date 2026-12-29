"""E15: komenda `pdf2md serve` — opcje, token ze środowiska, brak dodatku ``server``."""

from __future__ import annotations

import secrets
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from pdf2md.cli.main import cli
from pdf2md.core import config
from pdf2md.service import WorkerAlreadyRunningError


@pytest.fixture(autouse=True)
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "_CONFIG_FILE", tmp_path / "config" / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda **kwargs: None)
    monkeypatch.delenv("PDF2MD_SERVE_TOKEN", raising=False)


def _capture_serve(monkeypatch: pytest.MonkeyPatch, error: Exception | None = None) -> list[Any]:
    pytest.importorskip("fastapi")
    calls: list[Any] = []

    def fake_serve(data_dir: Path, **kwargs: Any) -> None:
        calls.append((data_dir, kwargs))
        if error is not None:
            raise error

    monkeypatch.setattr("pdf2md.server.app.serve", fake_serve)
    return calls


def test_serve_domyslnie_slucha_lokalnie_a_token_bierze_ze_srodowiska(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_serve(monkeypatch)
    token = secrets.token_urlsafe()
    monkeypatch.setenv("PDF2MD_SERVE_TOKEN", f" {token} ")
    args = ["serve", "--data-dir", str(tmp_path / "dane"), "--max-upload-mb", "3"]
    args += ["--gate-command", "/usr/bin/env true", "--retention-days", "14"]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    assert token not in result.output
    assert calls == [
        (
            tmp_path / "dane",
            {
                "host": "127.0.0.1",
                "port": 8642,
                "allowed_hosts": frozenset({"127.0.0.1:8642", "localhost:8642"}),
                "token": token,
                "max_upload_bytes": 3 * 1024 * 1024,
                "gate_command": ["/usr/bin/env", "true"],
                "retention": timedelta(days=14),
            },
        )
    ]


def test_serve_poza_adresem_lokalnym_wymaga_tokenu_i_listy_hostow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_serve(monkeypatch)
    base = ["serve", "--data-dir", str(tmp_path / "dane"), "--host", "0.0.0.0"]

    without_token = CliRunner().invoke(cli, [*base, "--allowed-host", "dom.example"])
    assert without_token.exit_code == 2 and "PDF2MD_SERVE_TOKEN" in without_token.output

    monkeypatch.setenv("PDF2MD_SERVE_TOKEN", secrets.token_urlsafe())
    without_hosts = CliRunner().invoke(cli, base)
    assert without_hosts.exit_code == 2 and "--allowed-host" in without_hosts.output
    assert CliRunner().invoke(cli, [*base, "--token", "x"]).exit_code == 2  # tylko ze środowiska
    assert calls == [] and not (tmp_path / "dane").exists()

    ok = CliRunner().invoke(cli, [*base, "--allowed-host", "dom.example"])
    assert ok.exit_code == 0 and calls[0][1]["allowed_hosts"] == frozenset({"dom.example"})


@pytest.mark.parametrize("host", ["*", "*.example.org", "", "http://dom.example", "dom.example/x"])
def test_serve_odrzuca_wzorzec_hosta_bledem_uzycia_przed_startem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    calls = _capture_serve(monkeypatch)
    args = ["serve", "--data-dir", str(tmp_path / "dane"), "--allowed-host", host]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 2 and isinstance(result.exception, SystemExit)
    assert "--allowed-host" in result.output and "Traceback" not in result.output
    assert calls == [] and not (tmp_path / "dane").exists()


def test_serve_zglasza_zajeta_baze_zadan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_serve(monkeypatch, WorkerAlreadyRunningError("Bazę zadań obsługuje inny proces."))

    result = CliRunner().invoke(cli, ["serve", "--data-dir", str(tmp_path)])

    assert result.exit_code == 1 and "inny proces" in result.output


def test_serve_bez_dodatku_server_podaje_polecenie_instalacji(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "fastapi", None)  # import fastapi → ImportError
    monkeypatch.delitem(sys.modules, "pdf2md.server.app", raising=False)

    result = CliRunner().invoke(cli, ["serve", "--data-dir", str(tmp_path / "dane")])

    assert result.exit_code == 1
    assert "uv sync --extra server" in result.output
    assert not (tmp_path / "dane").exists()
