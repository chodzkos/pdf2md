"""Wykonawca kolejki zadań (E14): jeden na bazę, bez interfejsu — do użycia z dowolnego procesu.

Typowe uruchomienie usługi::

    from datetime import timedelta
    from pdf2md.service import CommandGate, ConversionRunner, JobStore, Worker

    store = JobStore("/var/lib/pdf2md/jobs.sqlite3")
    runner = ConversionRunner("/var/lib/pdf2md/wyniki")
    worker = Worker(
        store,
        runner,
        engine_of=runner.engine_key,                       # który silnik ma zadanie bez opcji
        gate=CommandGate(["/usr/local/bin/gpu-wolne"]),    # opcjonalnie; domyślnie zawsze wolno
        retention=timedelta(days=14),                      # opcjonalnie; domyślnie bez czyszczenia
    )
    with worker:        # start(): zajęcie własności bazy, potem „w toku” → „przerwane”
        worker.run()    # do worker.stop() z innego wątku; przykład z SIGTERM: docs/SERVICE.md

Cykl życia:

- ``start()`` zajmuje wyłączną własność bazy (:class:`~pdf2md.service.WorkerLease`) i dopiero
  potem oznacza zadania pozostawione „w toku” jako ``INTERRUPTED``. Gdy inny wykonawca żyje,
  ``start()`` zgłasza ``WorkerAlreadyRunningError`` i niczego nie zmienia.
- ``run_once()`` wykonuje najwyżej jedno zadanie (do testów i własnych pętli); ``run()`` to
  gotowa pętla: wykonuje zadania po kolei, a gdy nie ma nic do zrobienia, czeka
  ``poll_seconds`` — bez aktywnego kręcenia się.
- ``stop()`` (z innego wątku, nie z obsługi sygnału) kończy pętlę po bieżącym zadaniu;
  czekanie na zadania przerywa od razu. Zadanie, które jeszcze nie ruszyło — także takie,
  dla którego pętla właśnie czeka na odpowiedź bramki — zostaje w kolejce.
  ``close()`` zwalnia własność.

Kolejność: zadania ruszają w kolejności dodania. Wyjątek — bramka zasobów: ciężkie zadanie,
któremu bramka odmówiła, czeka z powodem w ``Job.wait_reason`` i nie wstrzymuje lekkich zadań
za nim; kolejne ciężkie zadania go nie wyprzedzają. Bramka jest pytana ponownie najwcześniej
po ``gate_retry_seconds``.

Wykonanie zadania to dowolna funkcja ``runner(job, ctx) -> ścieżki wyników``
(:class:`JobRunner`). Zwrócenie wyniku = ``DONE``, wyjątek = ``FAILED`` z opisem,
:class:`JobCancelled` = ``CANCELLED``. Ostrzeżenia konwersji wykonanie zgłasza przez
``ctx.add_warnings(...)``; trafiają do ``Job.warnings`` razem ze stanem ``DONE``.
Prawdziwą konwersję realizuje
:class:`pdf2md.service.ConversionRunner`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Protocol

from pdf2md.core.engine_catalog import is_heavy_engine
from pdf2md.service.gate import AlwaysAllowGate, GateDecision, ResourceGate
from pdf2md.service.jobs import Job, JobState, JobStore
from pdf2md.service.lease import WorkerLease

__all__ = ["JobCancelled", "JobContext", "JobRunner", "Worker"]

_DEFAULT_WAIT_REASON = "Bramka zasobów odmówiła startu zadania."
_STOPPED_ERROR = "Zadanie przerwane: wykonawca został zatrzymany w trakcie zadania."
_CLEANUP_INTERVAL_SECONDS = 3600.0


class JobCancelled(Exception):  # noqa: N818 — sygnał sterujący (anulowanie), nie błąd
    """Wykonanie zadania zauważyło prośbę o anulowanie i przerwało pracę."""


class JobContext:
    """Łącznik wykonania zadania z kolejką: anulowanie, postęp i ostrzeżenia konwersji."""

    def __init__(self, store: JobStore, lease: WorkerLease, job_id: str) -> None:
        self._store = store
        self._lease = lease
        self.job_id = job_id
        self._warnings: dict[str, None] = {}

    @property
    def warnings(self) -> tuple[str, ...]:
        """Ostrzeżenia zgłoszone dotąd przez wykonanie, w kolejności zgłoszenia."""
        return tuple(self._warnings)

    def add_warnings(self, warnings: Iterable[str]) -> None:
        """Dopisuje ostrzeżenia konwersji (bez powtórzeń).

        Wykonawca zapisuje je w zadaniu razem ze stanem ``DONE``; przy błędzie albo
        anulowaniu przepadają.
        """
        for text in warnings:
            self._warnings[text] = None

    def should_cancel(self) -> bool:
        """Czy poproszono o anulowanie tego zadania (odczyt z bazy przy każdym wywołaniu)."""
        job = self._store.get(self.job_id)
        return job is None or job.cancel_requested

    def raise_if_cancelled(self) -> None:
        """Zgłasza :class:`JobCancelled`, gdy poproszono o anulowanie."""
        if self.should_cancel():
            raise JobCancelled(f"Zadanie {self.job_id} anulowane.")

    def report_progress(self, progress: float) -> None:
        """Zapisuje postęp (0.0-1.0), od razu widoczny dla czytających kolejkę."""
        self._store.set_progress(self._lease, self.job_id, progress)


class JobRunner(Protocol):
    """Wykonanie jednego zadania: zwraca ścieżki plików wyniku."""

    def __call__(self, job: Job, ctx: JobContext, /) -> Iterable[str | Path]: ...


def _engine_from_options(job: Job) -> str | None:
    engine = job.options.get("engine")
    return engine if isinstance(engine, str) and engine else None


def _either(first: Callable[[], bool], second: Callable[[], bool]) -> Callable[[], bool]:
    return lambda: first() or second()


def _describe(exc: BaseException) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__


class Worker:
    """Jedyny wykonawca zadań dla bazy ``store`` — opis w dokumentacji modułu.

    Args:
        store: Kolejka zadań.
        runner: Wykonanie jednego zadania (:class:`JobRunner`).
        gate: Bramka zasobów pytana przed ciężkim zadaniem; domyślnie zawsze wolno.
        engine_of: Zwraca nazwę silnika zadania (do oceny „ciężki/lekki” według katalogu
            silników). Domyślnie opcja ``engine`` zadania. ``None`` albo nazwa spoza katalogu
            oznacza zadanie ciężkie.
        gate_retry_seconds: Najkrótszy odstęp między pytaniami bramki po odmowie.
        poll_seconds: Ile pętla ``run()`` czeka, gdy nie ma nic do zrobienia.
        retention: Jeśli podane, pętla ``run()`` usuwa z bazy zadania zakończone dawniej
            niż ten okres (przy starcie pętli i potem co godzinę). Same wiersze — bez plików.
        clock: Zegar monotoniczny (do testów).
    """

    def __init__(
        self,
        store: JobStore,
        runner: JobRunner,
        *,
        gate: ResourceGate | None = None,
        engine_of: Callable[[Job], str | None] | None = None,
        gate_retry_seconds: float = 30.0,
        poll_seconds: float = 1.0,
        retention: timedelta | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not gate_retry_seconds > 0:
            raise ValueError("gate_retry_seconds musi być większe od zera.")
        if not poll_seconds > 0:
            raise ValueError("poll_seconds musi być większe od zera.")
        if retention is not None and retention <= timedelta(0):
            raise ValueError("retention musi być dodatnim okresem.")
        self.store = store
        self._runner = runner
        self._gate: ResourceGate = gate if gate is not None else AlwaysAllowGate()
        self._engine_of = engine_of if engine_of is not None else _engine_from_options
        self._gate_retry_seconds = float(gate_retry_seconds)
        self._poll_seconds = float(poll_seconds)
        self._retention = retention
        self._clock = clock
        self._lease = WorkerLease(store.db_path)
        self._run_lock = threading.Lock()  # jedno zadanie naraz, także przy kilku wątkach
        self._stop = threading.Event()
        self._gate_retry_at: float | None = None
        self._next_cleanup_at: float | None = None

    # ── cykl życia ────────────────────────────────────────────────────────────────────────

    @property
    def started(self) -> bool:
        """Czy wykonawca trzyma własność bazy."""
        return self._lease.held

    def start(self) -> list[Job]:
        """Zajmuje własność bazy i oznacza porzucone zadania „w toku” jako przerwane.

        Zwraca zadania oznaczone jako ``INTERRUPTED``. Zgłasza ``WorkerAlreadyRunningError``,
        gdy inny wykonawca żyje — wtedy baza zadań pozostaje nietknięta. Ponowne wywołanie
        na uruchomionym wykonawcy nic nie robi.
        """
        with self._run_lock:
            if self._lease.held:
                return []
            self._lease.acquire()
            try:
                return self.store.recover_interrupted(self._lease)
            except BaseException:
                self._lease.release()
                raise

    def close(self) -> None:
        """Zatrzymuje pętlę, czeka na koniec bieżącego zadania i zwalnia własność bazy."""
        self._stop.set()
        with self._run_lock:
            self._lease.release()

    def stop(self) -> None:
        """Prosi pętlę ``run()`` o zakończenie po bieżącym zadaniu (bezpieczne z innego wątku)."""
        self._stop.set()

    def __enter__(self) -> Worker:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # ── praca ─────────────────────────────────────────────────────────────────────────────

    def run(self, should_stop: Callable[[], bool] | None = None) -> None:
        """Pętla wykonawcy: wykonuje zadania do wywołania :meth:`stop`.

        Wymaga wcześniejszego :meth:`start`. ``stop()`` jest trwałe — po nim pętla tego
        obiektu już nie ruszy (utwórz nowego wykonawcę). Błędy zadań trafiają do stanu
        zadania; błąd samej kolejki (np. baza niedostępna) przerywa pętlę wyjątkiem.

        ``should_stop`` to opcjonalny dodatkowy warunek zatrzymania, sprawdzany razem ze
        ``stop()`` — także tuż przed pobraniem zadania. Dla flagi ustawianej tam, gdzie nie
        wolno brać blokad (obsługa sygnału): gdy zwróci prawdę, kolejne zadanie nie ruszy.
        Czekania na zadania nie przerywa — do tego służy ``stop()``.
        """
        stopped = (
            self._stop.is_set if should_stop is None else _either(self._stop.is_set, should_stop)
        )
        while not stopped():
            self._cleanup_if_due()
            if self._run_one(stopped) is None:
                self._stop.wait(self._poll_seconds)

    def run_once(self) -> Job | None:
        """Wykonuje najwyżej jedno zadanie; zwraca je w stanie końcowym albo ``None``.

        ``None`` znaczy, że teraz nie ma nic do uruchomienia: kolejka jest pusta albo
        ciężkie zadania czekają na zgodę bramki. Wywołane bezpośrednio nie sprawdza
        ``stop()`` — o własnej pętli decyduje wywołujący. Po błędzie zapisu stanu końcowego
        zamknij wykonawcę i utwórz nowego: zadanie pozostawione „w toku” blokuje kolejne
        do ponownego zajęcia własności bazy.
        """
        return self._run_one(None)

    def _run_one(self, stopped: Callable[[], bool] | None) -> Job | None:
        """``stopped`` — warunek zatrzymania pętli; ``None`` znaczy „nie sprawdzaj”."""
        with self._run_lock:
            if not self._lease.held:
                raise RuntimeError("Wykonawca nie jest uruchomiony — wywołaj start().")
            job = self._claim_next(stopped)
            return self._execute(job) if job is not None else None

    def _is_heavy(self, job: Job) -> bool:
        try:
            engine = self._engine_of(job)
        except Exception:
            return True  # nie wiadomo, jaki silnik — ostrożnie pytamy bramkę
        return engine is None or is_heavy_engine(engine)

    def _ask_gate(self, job: Job) -> GateDecision:
        try:
            decision = self._gate.check(job)
        except Exception as exc:
            return GateDecision(allowed=False, reason=f"Błąd bramki zasobów: {_describe(exc)}")
        if decision.allowed:
            return decision
        return GateDecision(allowed=False, reason=decision.reason or _DEFAULT_WAIT_REASON)

    def _claim_next(self, stopped: Callable[[], bool] | None) -> Job | None:
        heavy_blocked = self._gate_retry_at is not None and self._clock() < self._gate_retry_at
        for job in self.store.list(JobState.QUEUED):
            if stopped is not None and stopped():
                return None
            if self._is_heavy(job):
                if heavy_blocked:
                    continue
                decision = self._ask_gate(job)
                if not decision.allowed:
                    self.store.set_wait_reason(
                        self._lease, job.id, decision.reason or _DEFAULT_WAIT_REASON
                    )
                    self._gate_retry_at = self._clock() + self._gate_retry_seconds
                    heavy_blocked = True
                    continue
            claimed = self.store.claim(self._lease, job.id, should_stop=stopped)
            if claimed is not None:  # None: anulowane między odczytem a startem
                return claimed
        return None

    def _execute(self, job: Job) -> Job:
        ctx = JobContext(self.store, self._lease, job.id)
        try:
            outputs = tuple(Path(path) for path in self._runner(job, ctx))
        except JobCancelled:
            return self.store.finish(self._lease, job.id, JobState.CANCELLED)
        except Exception as exc:
            return self.store.finish(self._lease, job.id, JobState.FAILED, error=_describe(exc))
        except BaseException:
            # Zatrzymanie procesu (Ctrl+C, SystemExit) w trakcie zadania: nie zostawiamy „w toku”.
            self.store.finish(self._lease, job.id, JobState.INTERRUPTED, error=_STOPPED_ERROR)
            raise
        return self.store.finish(
            self._lease, job.id, JobState.DONE, output_paths=outputs, warnings=ctx.warnings
        )

    def _cleanup_if_due(self) -> None:
        if self._retention is None:
            return
        now = self._clock()
        if self._next_cleanup_at is not None and now < self._next_cleanup_at:
            return
        self._next_cleanup_at = now + _CLEANUP_INTERVAL_SECONDS
        self.store.purge_finished(datetime.now(UTC) - self._retention)
