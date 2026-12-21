"""Model zadania i trwała kolejka FIFO w SQLite (E14, wycinek 1).

Sposób użycia::

    from pdf2md.service import JobStore

    store = JobStore("/var/lib/pdf2md/jobs.sqlite3")   # ścieżka bazy zawsze podawana jawnie
    job = store.enqueue("/dane/raport.pdf", {"engine": "docling"})
    store.get(job.id)    # -> Job albo None
    store.list()         # -> wszystkie zadania w kolejności dodania (FIFO)

Moduł korzysta wyłącznie z biblioteki standardowej; nie importuje Qt, Click ani silników.
Sam import niczego nie tworzy na dysku — baza powstaje dopiero w ``JobStore(...)``.
Wykonawca, anulowanie, wznowienie po restarcie i bramka zasobów to kolejne wycinki E14.
"""

from __future__ import annotations

import builtins
import json
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

__all__ = ["Job", "JobState", "JobStore"]


class JobState(StrEnum):
    """Stan zadania. Wartości tekstowe są zapisywane w bazie i nie mogą się zmieniać."""

    QUEUED = "queued"  # czeka w kolejce
    RUNNING = "running"  # w toku
    DONE = "done"  # zakończone powodzeniem
    FAILED = "failed"  # zakończone błędem (opis w ``Job.error``)
    CANCELLED = "cancelled"  # anulowane
    INTERRUPTED = "interrupted"  # było w toku podczas restartu usługi


@dataclass(frozen=True, slots=True)
class Job:
    """Niezmienny obraz zadania odczytany z kolejki.

    ``id`` jest losowy i stały przez całe życie zadania — dwa zadania o identycznym wejściu
    i opcjach mają różne identyfikatory. ``options`` to słownik serializowalny do JSON.
    ``progress`` mieści się w przedziale od 0.0 do 1.0. ``created_at`` to czas UTC w ISO 8601
    (informacyjny; o kolejności decyduje numer wstawienia w bazie, nie czas).
    """

    id: str
    input_path: Path
    options: dict[str, Any]
    state: JobState
    progress: float
    output_paths: tuple[Path, ...]
    error: str | None
    created_at: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    id           TEXT    NOT NULL UNIQUE,
    input_path   TEXT    NOT NULL,
    options      TEXT    NOT NULL,
    state        TEXT    NOT NULL,
    progress     REAL    NOT NULL,
    output_paths TEXT    NOT NULL,
    error        TEXT,
    created_at   TEXT    NOT NULL
)
"""
_COLUMNS = "id, input_path, options, state, progress, output_paths, error, created_at"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _job_from_row(row: tuple[Any, ...]) -> Job:
    job_id, input_path, options, state, progress, output_paths, error, created_at = row
    return Job(
        id=job_id,
        input_path=Path(input_path),
        options=json.loads(options),
        state=JobState(state),
        progress=progress,
        output_paths=tuple(Path(p) for p in json.loads(output_paths)),
        error=error,
        created_at=created_at,
    )


class JobStore:
    """Trwała kolejka zadań w jednym pliku SQLite.

    ``db_path`` jest wymagany — nie ma lokalizacji domyślnej. Brakujące katalogi nadrzędne
    i schemat są tworzone w konstruktorze. Każda operacja otwiera własne krótkie połączenie,
    więc obiektu można używać z wielu wątków, a zatwierdzone zadania przetrwają restart.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:  # transakcja: commit albo rollback
                yield conn
        finally:
            conn.close()

    def enqueue(self, input_path: str | Path, options: Mapping[str, Any] | None = None) -> Job:
        """Dodaje zadanie na koniec kolejki i zwraca je w stanie ``QUEUED``.

        Zgłasza ``ValueError``, gdy ``options`` nie da się zapisać jako JSON
        (wtedy nic nie trafia do bazy).
        """
        try:
            options_json = json.dumps(dict(options or {}), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Opcje zadania muszą być serializowalne do JSON: {exc}") from exc
        row = (
            uuid.uuid4().hex,
            str(input_path),
            options_json,
            JobState.QUEUED.value,
            0.0,
            "[]",
            None,
            _now(),
        )
        with self._connect() as conn:
            conn.execute(f"INSERT INTO jobs ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
        return _job_from_row(row)

    def get(self, job_id: str) -> Job | None:
        """Zwraca zadanie o podanym identyfikatorze albo ``None``, gdy takiego nie ma."""
        with self._connect() as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job_from_row(row) if row else None

    def list(self) -> builtins.list[Job]:
        """Zwraca wszystkie zadania w kolejności dodania (najstarsze pierwsze)."""
        with self._connect() as conn:
            rows = conn.execute(f"SELECT {_COLUMNS} FROM jobs ORDER BY seq").fetchall()
        return [_job_from_row(row) for row in rows]
