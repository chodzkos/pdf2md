"""E14: bramka zasobów — prawdziwe polecenie zewnętrzne (interpreter Pythona), bez powłoki."""

from __future__ import annotations

import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from pdf2md.service import (
    AlwaysAllowGate,
    CommandGate,
    GateDecision,
    Job,
    JobState,
    JobStore,
    Worker,
)
from pdf2md.service.gate import MAX_GATE_TIMEOUT_SECONDS


def _job(tmp_path: Path) -> Job:
    return JobStore(tmp_path / "jobs.sqlite3").enqueue("a.pdf", {"engine": "docling"})


def _py(code: str, *args: str) -> list[str]:
    return [sys.executable, "-X", "utf8", "-c", code, *args]


def test_brama_domyslna_zawsze_pozwala(tmp_path: Path) -> None:
    assert AlwaysAllowGate().check(_job(tmp_path)) == GateDecision(allowed=True)


def test_kod_wyjscia_zero_oznacza_zgode(tmp_path: Path) -> None:
    decision = CommandGate(_py("print('wolne')")).check(_job(tmp_path))
    assert decision == GateDecision(allowed=True)


def test_kod_niezerowy_oznacza_odmowe_z_powodem_z_wyjscia(tmp_path: Path) -> None:
    gate = CommandGate(_py("import sys; print('GPU zajęte przez ComfyUI'); sys.exit(3)"))
    decision = gate.check(_job(tmp_path))
    assert not decision.allowed
    assert decision.reason is not None
    assert "GPU zajęte przez ComfyUI" in decision.reason
    assert "3" in decision.reason


def test_odmowa_bez_wyjscia_ma_powod_z_kodem_a_stderr_tez_jest_czytany(tmp_path: Path) -> None:
    silent = CommandGate(_py("import sys; sys.exit(7)")).check(_job(tmp_path))
    assert not silent.allowed and silent.reason is not None and "7" in silent.reason

    stderr = CommandGate(
        _py("import sys; print('okno nocne', file=sys.stderr); sys.exit(1)")
    ).check(_job(tmp_path))
    assert stderr.reason is not None and "okno nocne" in stderr.reason


def test_dlugi_i_wielowierszowy_powod_jest_ograniczany(tmp_path: Path) -> None:
    gate = CommandGate(_py("import sys; print('x' * 5000); print('drugi'); sys.exit(1)"))
    reason = gate.check(_job(tmp_path)).reason
    assert reason is not None and len(reason) < 600 and "\n" not in reason


def test_przekroczenie_czasu_jest_odmowa_i_nie_wiesza_wykonawcy(tmp_path: Path) -> None:
    gate = CommandGate(_py("import time; time.sleep(60)"), timeout_seconds=0.5)
    started = time.monotonic()
    decision = gate.check(_job(tmp_path))
    assert time.monotonic() - started < 20
    assert not decision.allowed
    assert decision.reason is not None and "0.5" in decision.reason


def test_limit_czasu_konczy_tez_proces_potomny_bramki(tmp_path: Path) -> None:
    lock = tmp_path / "child.sqlite3"
    ready = tmp_path / "ready"
    finished = tmp_path / "finished"
    child = (
        "import pathlib, sqlite3, sys, time\n"
        "db = sqlite3.connect(sys.argv[1])\n"
        "db.execute('BEGIN IMMEDIATE')\n"
        "pathlib.Path(sys.argv[2]).touch()\n"
        "time.sleep(60)\n"
        "pathlib.Path(sys.argv[3]).touch()\n"
    )
    command = _py(
        "import subprocess, sys; subprocess.run(sys.argv[1:])",
        *_py(child, str(lock), str(ready), str(finished)),
    )
    # Zadanie i bramka powstają przed pomiarem — bezpiecznik obejmuje samo check().
    job = _job(tmp_path)
    gate = CommandGate(command, timeout_seconds=2)
    started = time.monotonic()
    decision = gate.check(job)
    assert time.monotonic() - started < 20
    assert not decision.allowed and decision.reason and "2 s" in decision.reason
    assert ready.exists()
    # Dowodem nie jest czas: potomek trzyma blokadę do końca życia, a znacznik tworzy
    # dopiero po sleep, jeszcze przed jej zwolnieniem. Blokada zdobyta bez znacznika
    # oznacza więc, że został zakończony, a nie doczekał naturalnego końca.
    with closing(sqlite3.connect(lock, timeout=1)) as db:
        db.execute("BEGIN IMMEDIATE")
        assert not finished.exists()


def test_brak_programu_jest_odmowa_a_nie_wyjatkiem(tmp_path: Path) -> None:
    decision = CommandGate([str(tmp_path / "nie-ma-takiego-programu")]).check(_job(tmp_path))
    assert not decision.allowed
    assert decision.reason is not None and "nie-ma-takiego-programu" in decision.reason


def test_polecenie_jest_lista_argumentow_bez_powloki(tmp_path: Path) -> None:
    marker = tmp_path / "wstrzykniete"
    payload = f"; touch {marker} $(touch {marker}) `touch {marker}` && touch {marker}"
    gate = CommandGate(_py("import sys; print(sys.argv[1]); sys.exit(1)", payload))
    decision = gate.check(_job(tmp_path))
    assert decision.reason is not None and "touch" in decision.reason  # argument dosłowny
    assert not marker.exists()


@pytest.mark.parametrize("argv", ["sh -c true", [], [""], ["ok", 3], b"x", [b"x"]])
def test_argv_musi_byc_niepusta_lista_napisow(argv: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        CommandGate(argv)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "timeout", [0, -1, float("nan"), float("inf"), MAX_GATE_TIMEOUT_SECONDS + 1, True]
)
def test_limit_czasu_musi_byc_dodatni_i_ograniczony(timeout: float) -> None:
    with pytest.raises(ValueError):
        CommandGate([sys.executable], timeout_seconds=timeout)


def test_dane_zadania_nie_trafiaja_do_polecenia(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue("tajny-plik.pdf", {"engine": "docling", "command": "rm -rf /"})
    code = (
        "import os, sys\n"
        "blob = ' '.join(sys.argv) + ' '.join(f'{k}={v}' for k, v in os.environ.items())\n"
        "print('wyciek' if ('tajny-plik' in blob or 'rm -rf' in blob) else 'czysto')\n"
        "sys.exit(1)\n"
    )
    reason = CommandGate(_py(code)).check(job).reason
    assert reason is not None and "czysto" in reason


def test_wykonawca_z_poleceniem_odmowa_czeka_zgoda_rusza(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    flag = tmp_path / "gpu-wolne"
    job = store.enqueue("a.pdf", {"engine": "docling"})
    light = store.enqueue("b.pdf", {"engine": "pymupdf4llm"})
    code = (
        "import os, sys\n"
        "if os.path.exists(sys.argv[1]): sys.exit(0)\n"
        "print('czekam na GPU'); sys.exit(1)\n"
    )
    now = [0.0]
    calls: list[str] = []

    def runner(running: Job, _ctx: object) -> list[Path]:
        calls.append(running.id)
        return []

    gate = CommandGate(_py(code, str(flag)), timeout_seconds=30)
    with Worker(store, runner, gate=gate, gate_retry_seconds=5, clock=lambda: now[0]) as worker:
        assert worker.run_once().id == light.id  # type: ignore[union-attr]
        waiting = JobStore(db).get(job.id)
        assert waiting is not None and waiting.state is JobState.QUEUED
        assert waiting.wait_reason is not None and "czekam na GPU" in waiting.wait_reason

        flag.touch()
        assert worker.run_once() is None  # jeszcze przed odstępem ponowienia
        now[0] += 5
        done = worker.run_once()
    assert done is not None and done.id == job.id and done.state is JobState.DONE
    assert calls == [light.id, job.id]
