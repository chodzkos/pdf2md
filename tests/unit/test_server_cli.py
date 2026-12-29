"""E15: komenda `pdf2md serve` — opcje, token ze środowiska, brak dodatku ``server``."""

from __future__ import annotations

import http.client
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from pdf2md.cli import main as cli_main
from pdf2md.cli.main import cli
from pdf2md.core import config
from pdf2md.service import JobState, JobStore, WorkerAlreadyRunningError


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


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            r"C:\narzedzia\bramka.exe --tryb szybki",
            [r"C:\narzedzia\bramka.exe", "--tryb", "szybki"],
        ),
        (
            r'"C:\Program Files\pdf2md\bramka.exe" --plik "D:\moje dane\stan.txt" \\serwer\udzial',
            [
                r"C:\Program Files\pdf2md\bramka.exe",
                "--plik",
                r"D:\moje dane\stan.txt",
                r"\\serwer\udzial",
            ],
        ),
        ("bramka.exe  'jeden argument' #x", ["bramka.exe", "jeden argument", "#x"]),
    ],
    ids=["backslashe", "cudzyslowy-ze-spacjami", "apostrofy"],
)
def test_polecenie_bramki_w_windows_zachowuje_backslashe(
    monkeypatch: pytest.MonkeyPatch, command: str, expected: list[str]
) -> None:
    monkeypatch.setattr(cli_main, "_WINDOWS", True)
    assert cli_main._split_gate_command(command) == expected


def test_polecenie_bramki_w_posix_dzieli_jak_powloka(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_main, "_WINDOWS", False)
    command = r"""/usr/bin/env  bramka\ zasobow 'a b' "c \"d" #x"""
    assert cli_main._split_gate_command(command) == [
        "/usr/bin/env",
        "bramka zasobow",
        "a b",
        'c "d',
        "#x",
    ]


def test_serve_przekazuje_polecenie_bramki_wedlug_systemu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture_serve(monkeypatch)
    # Tylko stała modułu CLI, nie os.name; raising=False: bez poprawki test ma paść na
    # utraconych backslashach, a nie na braku stałej.
    monkeypatch.setattr(cli_main, "_WINDOWS", True, raising=False)
    args = ["serve", "--data-dir", str(tmp_path / "dane")]
    args += ["--gate-command", r'"C:\Program Files\bramka.exe" C:\stan\gpu.txt']

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    assert calls[0][1]["gate_command"] == [r"C:\Program Files\bramka.exe", r"C:\stan\gpu.txt"]


@pytest.mark.parametrize(
    "command",
    ["", " \t ", '""', '"/usr/bin/env true'],
    ids=["pusty", "biale-znaki", "pusta-nazwa-programu", "niedomkniety-cudzyslow"],
)
def test_serve_odrzuca_bledne_polecenie_bramki_bledem_uzycia_przed_startem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    calls = _capture_serve(monkeypatch)
    args = ["serve", "--data-dir", str(tmp_path / "dane"), "--gate-command", command]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 2 and isinstance(result.exception, SystemExit)
    assert "--gate-command" in result.output and "Traceback" not in result.output
    assert calls == [] and not (tmp_path / "dane").exists()


# Proces potomny: prawdziwe CLI, uvicorn i Worker; podmienione jest tylko wykonanie konwersji
# (bez silników i modeli), sterowane plikami-znacznikami w katalogu ``marks``.
_SERVE_SCRIPT = """
import sys
import time
from pathlib import Path

from pdf2md.server import results

marks = Path(sys.argv[1])


def run(self, job, ctx):
    (marks / ("started-" + job.id)).touch()
    deadline = time.monotonic() + 60
    while not (marks / "release").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    output = self.job_dir(job.id) / "document.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("wynik po SIGTERM", encoding="utf-8")
    return [output]


results.ResultRunner.__call__ = run

from pdf2md.cli.main import cli

cli(["serve", "--data-dir", sys.argv[2], "--port", sys.argv[3]])
"""


def _wait(condition: Callable[[], bool], process: subprocess.Popen[bytes], what: str) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert process.poll() is None, f"serwer zakończył pracę ({process.returncode}): {what}"
        assert time.monotonic() < deadline, f"przekroczony czas: {what}"
        time.sleep(0.02)


def _health_status(port: int) -> int | None:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", "/api/health")
        return connection.getresponse().status
    except OSError:
        return None
    finally:
        connection.close()


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM do procesu potomnego tylko w POSIX")
def test_sigterm_konczy_biezace_zadanie_i_nie_pobiera_kolejnego(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    data, marks, home = tmp_path / "dane", tmp_path / "znaczniki", tmp_path / "dom"
    for directory in (data, marks, home):
        directory.mkdir()
    store = JobStore(data / "jobs.sqlite3")
    first, second = store.enqueue(tmp_path / "a.pdf"), store.enqueue(tmp_path / "b.pdf")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:  # wolny port, bez stałych
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config")}
    env.pop("PDF2MD_SERVE_TOKEN", None)
    # cwd=tmp_path izoluje logs/; pakiet musi dać się zaimportować także spoza katalogu repo.
    source = str(Path(__file__).resolve().parents[2] / "src")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [source, env.get("PYTHONPATH", "")]))
    command = [sys.executable, "-c", _SERVE_SCRIPT, str(marks), str(data), str(port)]

    with (tmp_path / "serve.log").open("wb") as log:
        process = subprocess.Popen(
            command, env=env, cwd=tmp_path, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            _wait((marks / f"started-{first.id}").exists, process, "start pierwszego zadania")
            _wait(lambda: _health_status(port) == 200, process, "nasłuch")

            process.send_signal(signal.SIGTERM)
            # 503 = serwer przyjął sygnał i już nie pobierze kolejnego zadania; proces żyje,
            # bo czeka na zadanie w toku.
            _wait(lambda: _health_status(port) == 503, process, "przyjęcie SIGTERM")
            (marks / "release").touch()
            assert process.wait(timeout=30) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=30)

    done, waiting = store.get(first.id), store.get(second.id)
    assert done is not None and done.state is JobState.DONE
    assert done.output_paths[0].read_text(encoding="utf-8") == "wynik po SIGTERM"
    assert waiting is not None and waiting.state is JobState.QUEUED
    assert waiting.started_at is None and not (marks / f"started-{second.id}").exists()
