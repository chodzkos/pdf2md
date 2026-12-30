"""Bramka zasobów (E14): pytanie „czy wolno teraz zacząć ciężkie zadanie?”.

Wykonawca pyta bramkę tylko przed startem zadania silnikiem oznaczonym w katalogu silników
jako ciężki (``heavy`` w :mod:`pdf2md.core.engine_catalog`). Lekkie zadania jej nie widzą.

Implementacje:

- :class:`AlwaysAllowGate` — zawsze wolno (domyślna);
- :class:`CommandGate` — polecenie zewnętrzne operatora: kod wyjścia 0 = wolno, każdy inny,
  błąd uruchomienia albo przekroczenie czasu = zadanie czeka, a powód trafia do
  ``Job.wait_reason``.

Własną bramkę pisze się jako dowolny obiekt z metodą ``check(job) -> GateDecision``
(:class:`ResourceGate`). Metoda powinna wrócić szybko; wyjątek jest traktowany jak odmowa.
"""

from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pdf2md.service.jobs import Job
from pdf2md.utils.subprocess_flags import NO_WINDOW_FLAGS

__all__ = [
    "MAX_GATE_TIMEOUT_SECONDS",
    "AlwaysAllowGate",
    "CommandGate",
    "GateDecision",
    "ResourceGate",
]

#: Górna granica limitu czasu polecenia bramki — bramka nie może wstrzymać kolejki na długo.
MAX_GATE_TIMEOUT_SECONDS = 300.0
_MAX_REASON_CHARS = 300


@dataclass(frozen=True, slots=True)
class GateDecision:
    """Odpowiedź bramki. ``reason`` opisuje odmowę (widoczny w ``Job.wait_reason``)."""

    allowed: bool
    reason: str | None = None


class ResourceGate(Protocol):
    """Interfejs bramki zasobów."""

    def check(self, job: Job) -> GateDecision:
        """Czy ``job`` wolno teraz uruchomić."""
        ...


class AlwaysAllowGate:
    """Bramka domyślna: zawsze wolno."""

    def check(self, job: Job) -> GateDecision:
        return GateDecision(allowed=True)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        stripped = " ".join(line.split())
        if stripped:
            return stripped[:_MAX_REASON_CHARS]
    return ""


def _run_windows(argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
    # Potoki na Windows są czytane przez wątki. Potomek może je trzymać nawet po
    # zabiciu rodzica; z plikami czekamy tylko na proces, nigdy na EOF od potomka.
    with (
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
        subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, creationflags=NO_WINDOW_FLAGS
        ) as proc,
    ):
        try:
            code = proc.wait(timeout=timeout)
        except BaseException:
            # Najpierw drzewo, póki żyje rodzic. Nie szukaj taskkill w katalogu roboczym.
            root = os.environ.get("SYSTEMROOT")
            if root and Path(root).is_absolute() and proc.poll() is None:
                taskkill = Path(root) / "System32" / "taskkill.exe"
                with suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run(
                        [taskkill, "/F", "/T", "/PID", str(proc.pid)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=NO_WINDOW_FLAGS,
                        timeout=2,
                        check=False,
                    )
            proc.kill()  # także gdy taskkill jest niedostępny
            raise
        out.seek(0)
        err.seek(0)
        return code, out.read().decode("utf-8", "replace"), err.read().decode("utf-8", "replace")


def _run_command(argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
    if sys.platform == "win32":
        return _run_windows(argv, timeout)
    else:
        with subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        ) as proc:
            try:
                out, err = proc.communicate(timeout=timeout)
            except BaseException:
                # Grupa jest nasza; zabij ją przed zebraniem rodzica przez __exit__.
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                raise
            return proc.returncode, out, err


class CommandGate:
    """Bramka „polecenie zewnętrzne”: kod wyjścia 0 = wolno, inaczej zadanie czeka.

    ``argv`` podaje operator przy konfiguracji usługi jako listę argumentów (program
    i parametry). Polecenie jest uruchamiane bez powłoki, bez wejścia standardowego
    i z limitem czasu ``timeout_seconds`` (najwyżej :data:`MAX_GATE_TIMEOUT_SECONDS`), po
    którym proces jest zabijany. Dane zadania (ścieżka, opcje) nie trafiają ani do
    argumentów, ani do środowiska polecenia — zadanie nie ma wpływu na to, co jest
    uruchamiane. Powodem odmowy jest pierwszy niepusty wiersz wyjścia polecenia (stdout,
    potem stderr), skrócony do jednego krótkiego wiersza.
    """

    def __init__(self, argv: Sequence[str], *, timeout_seconds: float = 10.0) -> None:
        if isinstance(argv, str | bytes):
            raise TypeError(
                "Polecenie bramki musi być listą argumentów, nie napisem — "
                "pdf2md nie uruchamia go przez powłokę."
            )
        command = list(argv)
        if not command or not all(isinstance(part, str) for part in command):
            raise ValueError("Polecenie bramki musi być niepustą listą napisów.")
        if not command[0]:
            raise ValueError("Polecenie bramki: pusta nazwa programu.")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int | float)
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= MAX_GATE_TIMEOUT_SECONDS
        ):
            raise ValueError(
                "Limit czasu bramki musi być liczbą z przedziału "
                f"(0, {MAX_GATE_TIMEOUT_SECONDS:g}] sekund."
            )
        self.argv: tuple[str, ...] = tuple(command)
        self.timeout_seconds = float(timeout_seconds)

    def check(self, job: Job) -> GateDecision:
        program = self.argv[0]
        try:
            code, out, err = _run_command(self.argv, self.timeout_seconds)
        except subprocess.TimeoutExpired:
            return GateDecision(
                allowed=False,
                reason=(
                    f"Bramka zasobów: polecenie '{program}' nie odpowiedziało "
                    f"w {self.timeout_seconds:g} s."
                ),
            )
        except (OSError, ValueError) as exc:
            return GateDecision(
                allowed=False,
                reason=_first_line(f"Bramka zasobów: nie udało się uruchomić '{program}': {exc}"),
            )
        if code == 0:
            return GateDecision(allowed=True)
        detail = _first_line(out) or _first_line(err)
        reason = f"Bramka zasobów odmówiła (kod wyjścia {code})"
        return GateDecision(allowed=False, reason=f"{reason}: {detail}" if detail else f"{reason}.")
