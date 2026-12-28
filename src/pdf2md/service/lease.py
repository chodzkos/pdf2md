"""Wyłączna własność wykonawcy dla jednej bazy zadań (E14).

Jedna baza zadań ma najwyżej jednego żywego wykonawcę — także gdy obiektów ``Worker`` jest
kilka, w jednym procesie albo w różnych. Własność to blokada pliku trzymana przez system
operacyjny, a nie wpis w bazie, więc:

- znika sama, gdy proces wykonawcy ginie (także po ``kill -9`` albo awarii zasilania) — nie ma
  „osieroconej” własności ani zgadywania po numerze procesu czy czasie;
- drugi wykonawca dostaje odmowę od razu (:class:`WorkerAlreadyRunningError`) i niczego nie
  zmienia w bazie zadań — żywe zadanie „w toku” pozostaje nietknięte.

Mechanizm: osobna, pusta baza SQLite obok bazy zadań (``<baza>.worker-lock``) z otwartą
transakcją ``BEGIN IMMEDIATE`` na dedykowanym połączeniu. SQLite realizuje to blokadą pliku
właściwą dla systemu (POSIX i Windows) i poprawnie rozróżnia połączenia w obrębie jednego
procesu. Plik blokady jest oddzielny od bazy zadań, więc trzymana transakcja nie blokuje
żadnych odczytów ani zapisów zadań. Pliku blokady nie usuwamy — jest pusty, a kasowanie go
otwierałoby wyścig między dwoma startującymi wykonawcami.

Ograniczenie: blokady plików nie są wiarygodne na części sieciowych systemów plików (NFS,
SMB). Bazę zadań trzymaj na dysku lokalnym.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from types import TracebackType

__all__ = ["LeaseRequiredError", "WorkerAlreadyRunningError", "WorkerLease"]

_LOCK_SUFFIX = ".worker-lock"


class WorkerAlreadyRunningError(RuntimeError):
    """Inny żywy wykonawca (obiekt albo proces) trzyma już własność tej bazy zadań."""


class LeaseRequiredError(RuntimeError):
    """Operacja wykonawcy na kolejce bez trzymanej własności właśnie tej bazy zadań."""


class WorkerLease:
    """Własność wykonawcy dla bazy ``db_path``; do użycia także jako menedżer kontekstu.

    ``acquire()`` nie czeka: przy zajętej własności od razu zgłasza
    :class:`WorkerAlreadyRunningError`. ``release()`` można wołać wielokrotnie i z innego
    wątku niż ``acquire()``. Dwa zapisy ścieżki tej samej bazy (względny, z ``..``, przez
    dowiązanie symboliczne) dają tę samą własność.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.lock_path = self.db_path.with_name(self.db_path.name + _LOCK_SUFFIX)
        self._conn: sqlite3.Connection | None = None
        self._guard = threading.Lock()

    @property
    def held(self) -> bool:
        """Czy ten obiekt trzyma teraz własność."""
        return self._conn is not None

    def acquire(self) -> None:
        """Zajmuje własność albo zgłasza :class:`WorkerAlreadyRunningError`."""
        with self._guard:
            if self._conn is not None:
                return
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            # timeout=0: bez czekania; isolation_level=None: transakcją sterujemy sami.
            conn = sqlite3.connect(
                self.lock_path, timeout=0, isolation_level=None, check_same_thread=False
            )
            try:
                # Wystarczy jeden piszący. EXCLUSIVE kolidował też z krótką blokadą
                # odczytu drugiego startu i obie próby mogły skończyć się odmową.
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                conn.close()
                if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                    raise WorkerAlreadyRunningError(
                        f"Inny wykonawca obsługuje już bazę zadań {self.db_path} "
                        f"(blokada: {self.lock_path.name})."
                    ) from exc
                raise
            except BaseException:
                conn.close()
                raise
            self._conn = conn

    def release(self) -> None:
        """Zwalnia własność; bez skutku, gdy nie jest trzymana."""
        with self._guard:
            conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.execute("ROLLBACK")
            finally:
                conn.close()

    def __enter__(self) -> WorkerLease:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
