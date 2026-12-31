"""Model zadania i trwała kolejka FIFO w SQLite (E14).

Sposób użycia (strona klienta — np. API HTTP, skrypt)::

    from pdf2md.service import JobStore

    store = JobStore("/var/lib/pdf2md/jobs.sqlite3")   # ścieżka bazy zawsze podawana jawnie
    job = store.enqueue("/dane/raport.pdf", {"engine": "docling"})
    store.get(job.id)       # -> Job albo None; każdy odczyt widzi bieżący stan z bazy
    store.list()            # -> wszystkie zadania w kolejności dodania (FIFO)
    store.cancel(job.id)    # -> anulowanie: natychmiastowe w kolejce, kooperatywne w toku

Zadania wykonuje :class:`pdf2md.service.Worker` (jeden na bazę). Przejścia stanów::

    QUEUED ──► RUNNING ──► DONE | FAILED | CANCELLED
       │           └─────► INTERRUPTED   (wykonawca zniknął; ustawiane przy starcie następnego)
       └─────► CANCELLED                 (anulowane przed startem)

Każde przejście to jedna transakcja ``BEGIN IMMEDIATE`` z warunkiem na stan wyjściowy, więc
wyścig (np. anulowanie kontra start albo ukończenie) ma zawsze jednego zwycięzcę. Operacje
zmieniające stan zadania w imieniu wykonawcy wymagają trzymanej własności bazy
(:class:`pdf2md.service.WorkerLease`); odczyt, dodawanie, anulowanie i czyszczenie — nie.
Otwarcie ``JobStore`` niczego w zadaniach nie zmienia (poza dodaniem brakujących kolumn
i indeksu stanu do bazy z wcześniejszej wersji).

Moduł korzysta wyłącznie z biblioteki standardowej; nie importuje Qt, Click ani silników.
Sam import niczego nie tworzy na dysku — baza powstaje dopiero w ``JobStore(...)``.
"""

from __future__ import annotations

import builtins
import json
import math
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pdf2md.service.lease import LeaseRequiredError, WorkerLease

__all__ = ["MAX_LIST_LIMIT", "TERMINAL_STATES", "Job", "JobState", "JobStore"]


class JobState(StrEnum):
    """Stan zadania. Wartości tekstowe są zapisywane w bazie i nie mogą się zmieniać."""

    QUEUED = "queued"  # czeka w kolejce
    RUNNING = "running"  # w toku
    DONE = "done"  # zakończone powodzeniem
    FAILED = "failed"  # zakończone błędem (opis w ``Job.error``)
    CANCELLED = "cancelled"  # anulowane
    INTERRUPTED = "interrupted"  # było w toku, gdy wykonawca zniknął (restart usługi)


#: Stany końcowe — zadanie już się nie zmieni; tylko takie wiersze usuwa czyszczenie.
TERMINAL_STATES: frozenset[JobState] = frozenset(
    {JobState.DONE, JobState.FAILED, JobState.CANCELLED, JobState.INTERRUPTED}
)
_TERMINAL_SQL = ", ".join(f"'{state.value}'" for state in sorted(TERMINAL_STATES))

#: Największy ``limit`` w :meth:`JobStore.list` — górna granica liczby całkowitej w SQLite.
MAX_LIST_LIMIT = 2**63 - 1

_MAX_TEXT_CHARS = 4000  # górna długość opisu błędu / powodu czekania w bazie

_INTERRUPTED_ERROR = (
    "Zadanie przerwane: wykonawca zakończył pracę w trakcie zadania (restart usługi). "
    "Wynik może być niepełny; dodaj zadanie ponownie."
)


@dataclass(frozen=True, slots=True)
class Job:
    """Niezmienny obraz zadania odczytany z kolejki.

    ``id`` jest losowy i stały przez całe życie zadania — dwa zadania o identycznym wejściu
    i opcjach mają różne identyfikatory. ``options`` to słownik serializowalny do JSON.
    ``progress`` mieści się w przedziale od 0.0 do 1.0. Czasy to UTC w ISO 8601
    (informacyjne; o kolejności decyduje numer wstawienia w bazie, nie czas).

    ``cancel_requested`` — poproszono o anulowanie zadania w toku (stan zmieni się, gdy
    wykonanie zauważy prośbę; jeśli zdąży się skończyć, zostaje ``DONE``).
    ``wait_reason`` — dlaczego zadanie nadal czeka w kolejce (odmowa bramki zasobów).
    ``is_upload`` — plik wejściowy przyjęła usługa (API HTTP) i to ona go usuwa; dla zadań
    dodanych inaczej (wartość domyślna) plik wejściowy należy do dodającego.
    ``warnings`` — ostrzeżenia konwersji zapisane razem ze stanem ``DONE`` (np. strony
    nieodczytane bez OCR); surowy tekst silnika, dla klienta usługi filtruje go API.
    """

    id: str
    input_path: Path
    options: dict[str, Any]
    state: JobState
    progress: float
    output_paths: tuple[Path, ...]
    error: str | None
    created_at: str
    cancel_requested: bool = False
    wait_reason: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    is_upload: bool = False
    warnings: tuple[str, ...] = ()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    seq              INTEGER PRIMARY KEY AUTOINCREMENT,
    id               TEXT    NOT NULL UNIQUE,
    input_path       TEXT    NOT NULL,
    options          TEXT    NOT NULL,
    state            TEXT    NOT NULL,
    progress         REAL    NOT NULL,
    output_paths     TEXT    NOT NULL,
    error            TEXT,
    created_at       TEXT    NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    wait_reason      TEXT,
    started_at       TEXT,
    finished_at      TEXT,
    is_upload        INTEGER NOT NULL DEFAULT 0,
    warnings         TEXT    NOT NULL DEFAULT '[]'
)
"""
#: Indeks stanu: liczenie i filtrowanie zadań w kolejce i w toku bez czytania całej historii.
_STATE_INDEX = "CREATE INDEX IF NOT EXISTS jobs_state ON jobs (state)"
#: Kolumny dodane po pierwszym wycinku E14 — dokładane do istniejącej bazy przy otwarciu.
_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
    ("wait_reason", "TEXT"),
    ("started_at", "TEXT"),
    ("finished_at", "TEXT"),
    ("is_upload", "INTEGER NOT NULL DEFAULT 0"),
    ("warnings", "TEXT NOT NULL DEFAULT '[]'"),
)
_COLUMNS = (
    "id, input_path, options, state, progress, output_paths, error, created_at, "
    "cancel_requested, wait_reason, started_at, finished_at, is_upload, warnings"
)
_BUSY_TIMEOUT_SECONDS = 30.0


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _job_from_row(row: tuple[Any, ...]) -> Job:
    (
        job_id,
        input_path,
        options,
        state,
        progress,
        output_paths,
        error,
        created_at,
        cancel_requested,
        wait_reason,
        started_at,
        finished_at,
        is_upload,
        warnings,
    ) = row
    return Job(
        id=job_id,
        input_path=Path(input_path),
        options=json.loads(options),
        state=JobState(state),
        progress=progress,
        output_paths=tuple(Path(p) for p in json.loads(output_paths)),
        error=error,
        created_at=created_at,
        cancel_requested=bool(cancel_requested),
        wait_reason=wait_reason,
        started_at=started_at,
        finished_at=finished_at,
        is_upload=bool(is_upload),
        warnings=tuple(json.loads(warnings)),
    )


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= _MAX_TEXT_CHARS else text[: _MAX_TEXT_CHARS - 1] + "…"


class JobStore:
    """Trwała kolejka zadań w jednym pliku SQLite.

    ``db_path`` jest wymagany — nie ma lokalizacji domyślnej. Brakujące katalogi nadrzędne
    i schemat są tworzone w konstruktorze. Każda operacja otwiera własne krótkie połączenie,
    więc obiektu można używać z wielu wątków i procesów, każdy odczyt zwraca bieżący stan,
    a zatwierdzone zadania przetrwają restart.
    """

    def __init__(self, db_path: str | Path) -> None:
        # Jedna kanoniczna ścieżka ustalana raz: połączenia, dzierżawa i jej weryfikacja
        # wskazują tę samą bazę także po zmianie bieżącego katalogu procesu.
        self._db_path = Path(db_path).resolve()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._write() as conn:
            conn.execute(_SCHEMA)
            conn.execute(_STATE_INDEX)
            existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
            for name, definition in _ADDED_COLUMNS:
                if name not in existing:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
            if "finished_at" not in existing:
                # Baza sprzed tej kolumny: zakończone zadania dostają czas utworzenia,
                # żeby czyszczenie po dacie zakończenia mogło je kiedyś usunąć.
                conn.execute(
                    "UPDATE jobs SET finished_at = created_at "
                    f"WHERE finished_at IS NULL AND state IN ({_TERMINAL_SQL})"
                )

    @property
    def db_path(self) -> Path:
        """Kanoniczna, bezwzględna ścieżka pliku bazy (tylko do odczytu)."""
        return self._db_path

    # ── połączenia ────────────────────────────────────────────────────────────────────────

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=_BUSY_TIMEOUT_SECONDS)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Jedna transakcja zapisu: blokada zapisu od początku, commit albo rollback."""
        conn = sqlite3.connect(self.db_path, timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:  # SQLite mógł już wycofać zapis, np. przy pełnym dysku.
                    conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    @staticmethod
    def _fetch(conn: sqlite3.Connection, job_id: str) -> Job | None:
        row = conn.execute(f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job_from_row(row) if row else None

    def _require(self, lease: WorkerLease) -> None:
        if not isinstance(lease, WorkerLease) or not lease.held or lease.db_path != self.db_path:
            raise LeaseRequiredError(
                "Ta operacja jest zarezerwowana dla wykonawcy trzymającego własność bazy "
                f"zadań {self.db_path} (WorkerLease)."
            )

    # ── strona klienta ────────────────────────────────────────────────────────────────────

    def enqueue(
        self,
        input_path: str | Path,
        options: Mapping[str, Any] | None = None,
        *,
        is_upload: bool = False,
        before_insert: Callable[[], None] | None = None,
    ) -> Job:
        """Dodaje zadanie na koniec kolejki i zwraca je w stanie ``QUEUED``.

        Ścieżka względna jest od razu zamieniana na bezwzględną względem katalogu roboczego
        procesu, który dodaje zadanie — wykonawca może działać w innym katalogu. Dowiązania
        i ``..`` zostają bez zmian; istnienie pliku nie jest sprawdzane.

        ``is_upload=True`` podaje wyłącznie usługa, która sama przyjęła plik wejściowy
        i usunie go po zadaniu (``Job.is_upload``). Domyślnie plik należy do dodającego.

        ``before_insert`` to szybki warunek wołany po uzyskaniu blokady zapisu, tuż przed
        wstawieniem wiersza (czekanie na SQLite mogło potrwać). Jego wyjątek wycofuje
        transakcję i wraca do wywołującego — zadanie nie powstaje. Nie może czekać ani
        sięgać do tej bazy: trzyma blokadę zapisu.

        Zgłasza ``ValueError``, gdy ``options`` nie da się zapisać jako JSON
        (wtedy nic nie trafia do bazy).
        """
        try:
            options_json = json.dumps(dict(options or {}), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Opcje zadania muszą być serializowalne do JSON: {exc}") from exc
        row = (
            uuid.uuid4().hex,
            str(Path(input_path).absolute()),
            options_json,
            JobState.QUEUED.value,
            0.0,
            "[]",
            None,
            _now(),
            0,
            None,
            None,
            None,
            int(bool(is_upload)),
            "[]",
        )
        with self._write() as conn:
            if before_insert is not None:
                before_insert()
            conn.execute(
                f"INSERT INTO jobs ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
        return _job_from_row(row)

    def active_counts(self) -> tuple[int, int]:
        """Zwraca liczby zadań ``(QUEUED, RUNNING)`` jednym zapytaniem, bez tworzenia obiektów Job.

        Zapytanie czyta tylko wpisy indeksu stanu dla tych dwóch stanów, nie całą historię.
        """
        active = (JobState.QUEUED.value, JobState.RUNNING.value)
        with self._read() as conn:
            queued, running = conn.execute(
                "SELECT COUNT(CASE WHEN state = ? THEN 1 END), "
                "COUNT(CASE WHEN state = ? THEN 1 END) FROM jobs WHERE state IN (?, ?)",
                (*active, *active),
            ).fetchone()
        return int(queued), int(running)

    def get(self, job_id: str) -> Job | None:
        """Zwraca zadanie o podanym identyfikatorze albo ``None``, gdy takiego nie ma."""
        with self._read() as conn:
            return self._fetch(conn, job_id)

    def list(
        self, state: JobState | None = None, *, limit: int | None = None
    ) -> builtins.list[Job]:
        """Zwraca zadania w kolejności dodania (najstarsze pierwsze), opcjonalnie w jednym stanie.

        ``limit`` (od 1 do ``MAX_LIST_LIMIT``) zostawia tylko tyle najnowszych zadań — po
        filtrze stanu, nadal w kolejności dodania. Bez niego wracają wszystkie. Wartość
        spoza zakresu albo niebędąca liczbą całkowitą zgłasza ``ValueError``.
        """
        query = f"SELECT {_COLUMNS} FROM jobs"
        params: tuple[str | int, ...] = ()
        if state is not None:
            query += " WHERE state = ?"
            params = (JobState(state).value,)
        if limit is None:
            query += " ORDER BY seq"
        else:
            if type(limit) is not int or not 1 <= limit <= MAX_LIST_LIMIT:
                raise ValueError(
                    f"limit musi być liczbą całkowitą od 1 do {MAX_LIST_LIMIT} (jest {limit!r})."
                )
            query += " ORDER BY seq DESC LIMIT ?"
            params = (*params, limit)
        with self._read() as conn:
            rows = conn.execute(query, params).fetchall()
        if limit is not None:
            rows.reverse()
        return [_job_from_row(row) for row in rows]

    def cancel(self, job_id: str) -> Job | None:
        """Anuluje zadanie i zwraca jego stan po operacji (``None`` — nie ma takiego zadania).

        - ``QUEUED`` → od razu ``CANCELLED``; zadanie nigdy nie zostanie uruchomione.
        - ``RUNNING`` → ustawia ``cancel_requested``; stan zmieni się na ``CANCELLED``, gdy
          wykonanie zauważy prośbę (anulowanie kooperatywne, na granicy strony albo etapu).
          Jeśli wykonanie skończy się wcześniej, zadanie zostaje ``DONE`` z wynikami —
          prośba przyszła za późno, a gotowych plików nie ukrywamy.
        - stan końcowy → bez zmian.
        """
        with self._write() as conn:
            conn.execute(
                "UPDATE jobs SET state = ?, finished_at = ?, wait_reason = NULL "
                "WHERE id = ? AND state = ?",
                (JobState.CANCELLED.value, _now(), job_id, JobState.QUEUED.value),
            )
            conn.execute(
                "UPDATE jobs SET cancel_requested = 1 WHERE id = ? AND state = ?",
                (job_id, JobState.RUNNING.value),
            )
            return self._fetch(conn, job_id)

    def purge_finished(self, finished_before: datetime) -> int:
        """Usuwa z bazy zadania zakończone przed ``finished_before``; zwraca ich liczbę.

        Liczy się czas zakończenia (``finished_at``), nie utworzenia. Zadania oczekujące
        i w toku nigdy nie są usuwane. Usuwane są wyłącznie wiersze bazy — plików wejściowych
        ani wyników ta metoda nie dotyka (za katalogi wyników odpowiada ten, kto je tworzy).
        ``finished_before`` musi mieć strefę czasową.
        """
        if finished_before.tzinfo is None or finished_before.utcoffset() is None:
            raise ValueError(
                "Granica czyszczenia musi mieć informację o strefie czasowej (np. UTC)."
            )
        with self._write() as conn:
            rows = conn.execute(
                "SELECT seq, finished_at FROM jobs "
                f"WHERE state IN ({_TERMINAL_SQL}) AND finished_at IS NOT NULL"
            ).fetchall()
            expired: builtins.list[tuple[int]] = []
            for seq, finished_at in rows:
                try:
                    finished = datetime.fromisoformat(finished_at)
                except (TypeError, ValueError):
                    continue  # nieczytelny czas: zostaw wiersz, nie zgaduj
                if finished.tzinfo is None:
                    finished = finished.replace(tzinfo=UTC)
                if finished < finished_before:
                    expired.append((seq,))
            conn.executemany(
                f"DELETE FROM jobs WHERE seq = ? AND state IN ({_TERMINAL_SQL})", expired
            )
        return len(expired)

    # ── strona wykonawcy (wymaga własności bazy) ──────────────────────────────────────────

    def recover_interrupted(self, lease: WorkerLease) -> builtins.list[Job]:
        """Zamienia zadania ``RUNNING`` na ``INTERRUPTED`` i zwraca je.

        Wołane przez wykonawcę raz, zaraz po zajęciu własności: skoro własność jest nasza,
        żaden wykonawca nie żyje, więc każde zadanie „w toku” jest pozostałością po poprzednim.
        """
        self._require(lease)
        with self._write() as conn:
            ids = [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM jobs WHERE state = ? ORDER BY seq", (JobState.RUNNING.value,)
                )
            ]
            conn.execute(
                "UPDATE jobs SET state = ?, error = ?, finished_at = ? WHERE state = ?",
                (JobState.INTERRUPTED.value, _INTERRUPTED_ERROR, _now(), JobState.RUNNING.value),
            )
            jobs = [self._fetch(conn, job_id) for job_id in ids]
        return [job for job in jobs if job is not None]

    def claim(
        self, lease: WorkerLease, job_id: str, *, should_stop: Callable[[], bool] | None = None
    ) -> Job | None:
        """``QUEUED`` → ``RUNNING``; ``None``, gdy zadanie nie czeka już w kolejce.

        Nie przejmuje zadania, jeśli inne zadanie jest w toku albo ``should_stop`` (pytane
        po uzyskaniu blokady zapisu) zwraca prawdę — pętla wykonawcy została zatrzymana.
        """
        self._require(lease)
        with self._write() as conn:
            # Po uzyskaniu blokady zapisu: czekanie na SQLite też mogło potrwać.
            if should_stop is not None and should_stop():
                return None
            cursor = conn.execute(
                "UPDATE jobs SET state = ?, started_at = ?, wait_reason = NULL, progress = 0.0 "
                "WHERE id = ? AND state = ? "
                "AND NOT EXISTS (SELECT 1 FROM jobs WHERE state = ?)",
                (
                    JobState.RUNNING.value,
                    _now(),
                    job_id,
                    JobState.QUEUED.value,
                    JobState.RUNNING.value,
                ),
            )
            return self._fetch(conn, job_id) if cursor.rowcount == 1 else None

    def set_wait_reason(self, lease: WorkerLease, job_id: str, reason: str) -> None:
        """Zapisuje, dlaczego zadanie nadal czeka (tylko gdy wciąż jest ``QUEUED``)."""
        self._require(lease)
        with self._write() as conn:
            conn.execute(
                "UPDATE jobs SET wait_reason = ? WHERE id = ? AND state = ?",
                (_clip(reason), job_id, JobState.QUEUED.value),
            )

    def set_progress(self, lease: WorkerLease, job_id: str, progress: float) -> None:
        """Zapisuje postęp zadania w toku; wartość jest przycinana do przedziału 0.0-1.0."""
        self._require(lease)
        value = float(progress)
        if math.isnan(value):
            raise ValueError("Postęp zadania nie może być NaN.")
        with self._write() as conn:
            conn.execute(
                "UPDATE jobs SET progress = ? WHERE id = ? AND state = ?",
                (min(1.0, max(0.0, value)), job_id, JobState.RUNNING.value),
            )

    def finish(
        self,
        lease: WorkerLease,
        job_id: str,
        state: JobState,
        *,
        output_paths: Iterable[str | Path] = (),
        error: str | None = None,
        warnings: Iterable[str] = (),
    ) -> Job:
        """``RUNNING`` → stan końcowy, razem ze ścieżkami wyników albo opisem błędu.

        ``DONE`` ustawia postęp na 1.0. ``warnings`` to ostrzeżenia konwersji zapisywane
        w tej samej transakcji. Zgłasza ``ValueError`` dla stanu niekońcowego
        i ``RuntimeError``, gdy zadanie nie jest w toku.
        """
        self._require(lease)
        state = JobState(state)
        if state not in TERMINAL_STATES:
            raise ValueError(f"Stan '{state.value}' nie jest stanem końcowym.")
        paths_json = json.dumps([str(path) for path in output_paths], ensure_ascii=False)
        warnings_json = json.dumps(list(warnings))
        with self._write() as conn:
            cursor = conn.execute(
                "UPDATE jobs SET state = ?, output_paths = ?, error = ?, warnings = ?, "
                "finished_at = ?, progress = CASE WHEN ? THEN 1.0 ELSE progress END "
                "WHERE id = ? AND state = ?",
                (
                    state.value,
                    paths_json,
                    _clip(error),
                    warnings_json,
                    _now(),
                    state is JobState.DONE,
                    job_id,
                    JobState.RUNNING.value,
                ),
            )
            job = self._fetch(conn, job_id)
            if cursor.rowcount != 1 or job is None:
                raise RuntimeError(f"Zadanie {job_id} nie jest w toku — nie można go zakończyć.")
        return job
