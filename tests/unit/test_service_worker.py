"""E14: wykonawca kolejki — prawdziwy SQLite, atrapa wykonania zadań, bez silników i sieci."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pdf2md.core.engine_catalog import ENGINE_CATALOG, is_heavy_engine
from pdf2md.service import (
    GateDecision,
    Job,
    JobCancelled,
    JobContext,
    JobState,
    JobStore,
    LeaseRequiredError,
    Worker,
    WorkerAlreadyRunningError,
    WorkerLease,
)

_WAIT = 10.0  # górny limit oczekiwania w testach wątkowych; zwykle milisekundy


class FakeRunner:
    """Atrapa wykonania: zapisuje prawdziwy plik wyniku, notuje kolejność, pada na życzenie."""

    def __init__(self, out_dir: Path, fail_inputs: Sequence[str] = ()) -> None:
        self.out_dir = out_dir
        self.fail_inputs = set(fail_inputs)
        self.calls: list[str] = []

    def __call__(self, job: Job, ctx: JobContext) -> list[Path]:
        self.calls.append(job.id)
        if job.input_path.name in self.fail_inputs:
            raise RuntimeError(f"silnik padł na {job.input_path.name}")
        self.out_dir.mkdir(parents=True, exist_ok=True)
        out = self.out_dir / f"{job.id}.md"
        out.write_text(f"# {job.input_path.name}\n", encoding="utf-8")
        return [out]


class ScriptedGate:
    """Bramka z zaplanowanymi odpowiedziami; po ich wyczerpaniu powtarza ostatnią."""

    def __init__(self, *answers: GateDecision | Exception) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    def check(self, job: Job) -> GateDecision:
        self.asked.append(job.id)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _wait_until(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + _WAIT
    while not predicate():
        assert time.monotonic() < deadline, "warunek nie został spełniony w czasie"
        time.sleep(0.005)


# ── Definicja ukończenia: kolejność, błąd w środku, trwałość ──────────────────────────────


def test_trzy_zadania_w_kolejnosci_srodkowe_pada_stan_przetrwa_ponowne_otwarcie(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    jobs = [store.enqueue(tmp_path / name) for name in ("a.pdf", "b.pdf", "c.pdf")]
    runner = FakeRunner(tmp_path / "out", fail_inputs=["b.pdf"])

    with Worker(store, runner) as worker:
        finished = [worker.run_once() for _ in range(3)]
        assert worker.run_once() is None  # kolejka pusta

    assert runner.calls == [job.id for job in jobs]
    assert [job.id for job in finished if job] == [job.id for job in jobs]
    out_a, out_c = (tmp_path / "out" / f"{jobs[i].id}.md" for i in (0, 2))
    assert out_a.read_text(encoding="utf-8") == "# a.pdf\n"
    assert out_c.read_text(encoding="utf-8") == "# c.pdf\n"
    assert not (tmp_path / "out" / f"{jobs[1].id}.md").exists()

    reopened = JobStore(db).list()
    assert [job.id for job in reopened] == [job.id for job in jobs]
    assert [job.state for job in reopened] == [JobState.DONE, JobState.FAILED, JobState.DONE]
    assert reopened[0].output_paths == (out_a,)
    assert reopened[2].output_paths == (out_c,)
    assert reopened[1].output_paths == ()
    assert reopened[1].error is not None and "silnik padł na b.pdf" in reopened[1].error
    assert reopened[0].error is None and reopened[2].error is None
    assert [job.progress for job in reopened] == [1.0, 0.0, 1.0]
    assert all(job.started_at and job.finished_at for job in reopened)
    assert [job.input_path for job in reopened] == [
        tmp_path / name for name in ("a.pdf", "b.pdf", "c.pdf")
    ]


# ── Wyłączna własność wykonawcy ────────────────────────────────────────────────────────────


def test_rownoczesny_odczyt_pliku_blokady_nie_wyklucza_obu_wykonawcow(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    first, second = WorkerLease(db), WorkerLease(db)
    # Odtwórz etap SHARED drugiego startu, zanim SQLite spróbuje zająć zapis.
    with closing(sqlite3.connect(first.lock_path, timeout=0)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM sqlite_schema").fetchall()
        with first, pytest.raises(WorkerAlreadyRunningError):
            second.acquire()


def test_drugi_obiekt_wykonawcy_nie_startuje_i_nie_rusza_zadania_w_toku(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    job = store.enqueue("a.pdf")
    entered, release = threading.Event(), threading.Event()

    def blocking(_job: Job, _ctx: JobContext) -> list[Path]:
        entered.set()
        assert release.wait(_WAIT)
        return []

    first = Worker(store, blocking)
    first.start()
    thread = threading.Thread(target=first.run_once)
    thread.start()
    try:
        assert entered.wait(_WAIT)
        second = Worker(JobStore(db), FakeRunner(tmp_path / "out"))
        with pytest.raises(WorkerAlreadyRunningError):
            second.start()
        with pytest.raises(RuntimeError):
            second.run_once()  # bez startu wykonawca niczego nie wykonuje
        assert JobStore(db).get(job.id).state is JobState.RUNNING  # type: ignore[union-attr]
    finally:
        release.set()
        thread.join(_WAIT)
        first.close()
    assert JobStore(db).get(job.id).state is JobState.DONE  # type: ignore[union-attr]

    # Po zwolnieniu własności drugi wykonawca startuje normalnie.
    with Worker(JobStore(db), FakeRunner(tmp_path / "out")) as second:
        assert second.run_once() is None


_HOLDER = """
import sys, threading
from pdf2md.service import JobStore, Worker

def runner(job, ctx):
    print("RUNNING", flush=True)
    threading.Event().wait()      # „żywy" wykonawca w trakcie zadania

worker = Worker(JobStore(sys.argv[1]), runner)
worker.start()
worker.run_once()
"""


def test_drugi_proces_nie_przejmuje_zywego_wykonawcy_a_po_jego_smierci_tak(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    running = store.enqueue("a.pdf")
    queued = store.enqueue("b.pdf")
    holder = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(_HOLDER), str(db)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        line = holder.stdout.readline()
        assert line.strip() == "RUNNING", holder.stderr.read() if holder.stderr else ""
        assert store.get(running.id).state is JobState.RUNNING  # type: ignore[union-attr]

        runner = FakeRunner(tmp_path / "out")
        worker = Worker(store, runner)
        for _ in range(3):  # wielokrotna próba nie zmienia stanu cudzego zadania
            with pytest.raises(WorkerAlreadyRunningError):
                worker.start()
        assert store.get(running.id).state is JobState.RUNNING  # type: ignore[union-attr]
        assert runner.calls == []
    finally:
        holder.kill()  # śmierć procesu bez sprzątania — blokadę zwalnia system
        holder.wait(_WAIT)
        for stream in (holder.stdout, holder.stderr):
            if stream is not None:
                stream.close()

    with Worker(store, runner) as worker:
        recovered = store.get(running.id)
        assert recovered is not None and recovered.state is JobState.INTERRUPTED
        done = worker.run_once()
    assert done is not None and done.id == queued.id and done.state is JobState.DONE
    assert runner.calls == [queued.id]  # przerwane zadanie nie jest wykonywane ponownie


def test_wlasnosc_jest_osobna_dla_kazdej_bazy_i_nie_blokuje_zapisow(tmp_path: Path) -> None:
    lease_a = WorkerLease(tmp_path / "a.sqlite3")
    lease_b = WorkerLease(tmp_path / "b.sqlite3")
    lease_a.acquire()
    try:
        lease_b.acquire()  # inna baza — inna własność
        lease_b.release()
        (tmp_path / "sub").mkdir()
        other = WorkerLease(tmp_path / "sub" / ".." / "a.sqlite3")  # ta sama baza, inny zapis
        with pytest.raises(WorkerAlreadyRunningError):
            other.acquire()
        assert not other.held
        # Blokada żyje w osobnym pliku: zapisy do bazy zadań działają bez czekania.
        store = JobStore(tmp_path / "a.sqlite3")
        assert store.enqueue("x.pdf").state is JobState.QUEUED
    finally:
        lease_a.release()
    assert not lease_a.held
    lease_a.release()  # powtórne zwolnienie jest bezpieczne
    with WorkerLease(tmp_path / "a.sqlite3") as again:
        assert again.held


def test_operacje_wykonawcy_wymagaja_trzymanej_wlasnosci_tej_bazy(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue("a.pdf")
    not_held = WorkerLease(store.db_path)
    with pytest.raises(LeaseRequiredError):
        store.recover_interrupted(not_held)
    with pytest.raises(LeaseRequiredError):
        store.claim(not_held, job.id)
    with WorkerLease(tmp_path / "inna.sqlite3") as foreign:
        with pytest.raises(LeaseRequiredError):
            store.claim(foreign, job.id)
        with pytest.raises(LeaseRequiredError):
            store.finish(foreign, job.id, JobState.DONE)
    assert store.get(job.id) == job


# ── Wznowienie po restarcie ────────────────────────────────────────────────────────────────


def _leave_running(store: JobStore, job_id: str) -> None:
    """Symuluje wykonawcę, który zniknął w trakcie zadania (własność zwolniona, stan został)."""
    with WorkerLease(store.db_path) as lease:
        assert store.claim(lease, job_id) is not None


def test_w_toku_staje_sie_przerwane_tylko_przy_starcie_wykonawcy_nie_przy_odczycie(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    crashed = store.enqueue("a.pdf")
    waiting = store.enqueue("b.pdf")
    _leave_running(store, crashed.id)

    # Czytelnicy (nowe obiekty JobStore, lista, odczyt) niczego nie „naprawiają".
    for _ in range(3):
        reader = JobStore(db)
        assert reader.get(crashed.id).state is JobState.RUNNING  # type: ignore[union-attr]
        assert [job.state for job in reader.list()] == [JobState.RUNNING, JobState.QUEUED]

    runner = FakeRunner(tmp_path / "out")
    worker = Worker(store, runner)
    assert [job.id for job in worker.start()] == [crashed.id]
    try:
        after = JobStore(db).get(crashed.id)
        assert after is not None
        assert after.state is JobState.INTERRUPTED
        assert after.error is not None and "restart" in after.error.lower()
        assert after.finished_at is not None
        assert JobStore(db).get(waiting.id).state is JobState.QUEUED  # type: ignore[union-attr]
        assert worker.run_once().id == waiting.id  # type: ignore[union-attr]
        assert worker.start() == []  # powtórny start tego samego obiektu nic nie zmienia
    finally:
        worker.close()
    assert runner.calls == [waiting.id]


def test_blad_finish_po_rollback_sqlite_jest_widoczny_i_restart_odblokowuje_kolejke(
    tmp_path: Path,
) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    first = store.enqueue("a.pdf")
    second = store.enqueue("b.pdf")
    runner = FakeRunner(tmp_path / "out")
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute(
            "CREATE TRIGGER stop_finish BEFORE UPDATE ON jobs WHEN NEW.state = 'done' "
            "BEGIN SELECT RAISE(ROLLBACK, 'awaria zapisu wyniku'); END"
        )
        with (
            Worker(store, runner) as worker,
            pytest.raises(sqlite3.IntegrityError, match="awaria zapisu wyniku"),
        ):
            worker.run_once()
        conn.execute("DROP TRIGGER stop_finish")

    assert [job.state for job in store.list()] == [JobState.RUNNING, JobState.QUEUED]
    with Worker(store, runner) as replacement:
        assert store.get(first.id).state is JobState.INTERRUPTED  # type: ignore[union-attr]
        assert replacement.run_once().id == second.id  # type: ignore[union-attr]
    assert runner.calls == [first.id, second.id]


def test_przerwanie_wykonania_przez_systemexit_zostawia_stan_przerwane(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue("a.pdf")

    def dying(_job: Job, _ctx: JobContext) -> list[Path]:
        raise SystemExit(3)

    with Worker(store, dying) as worker, pytest.raises(SystemExit):
        worker.run_once()
    assert store.get(job.id).state is JobState.INTERRUPTED  # type: ignore[union-attr]


# ── Anulowanie ─────────────────────────────────────────────────────────────────────────────


def test_anulowanie_oczekujacego_zadania_jest_natychmiastowe_i_nie_jest_wykonywane(
    tmp_path: Path,
) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    first, second = store.enqueue("a.pdf"), store.enqueue("b.pdf")
    runner = FakeRunner(tmp_path / "out")

    cancelled = store.cancel(first.id)
    assert cancelled is not None
    assert (cancelled.id, cancelled.state) == (first.id, JobState.CANCELLED)
    assert cancelled.finished_at is not None
    assert store.cancel("nie-ma") is None

    with Worker(store, runner) as worker:
        assert worker.run_once().id == second.id  # type: ignore[union-attr]
        assert worker.run_once() is None
    assert runner.calls == [second.id]

    # Anulowanie zadania zakończonego niczego nie zmienia.
    done = store.get(second.id)
    assert done is not None and done.state is JobState.DONE
    assert store.cancel(second.id) == done
    assert store.cancel(first.id) == cancelled


def test_anulowanie_zadania_w_toku_jest_kooperatywne(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    job = store.enqueue("a.pdf")
    entered = threading.Event()
    partial = tmp_path / "czesciowy.md"

    def cooperative(_job: Job, ctx: JobContext) -> list[Path]:
        partial.write_text("pół", encoding="utf-8")
        entered.set()
        deadline = time.monotonic() + _WAIT
        while time.monotonic() < deadline:
            if ctx.should_cancel():
                raise JobCancelled("przerwano na granicy strony")
            time.sleep(0.005)
        raise AssertionError("anulowanie nie dotarło do wykonania")

    with Worker(store, cooperative) as worker:
        thread = threading.Thread(target=worker.run_once)
        thread.start()
        assert entered.wait(_WAIT)
        requested = JobStore(db).cancel(job.id)  # inny obiekt/czytelnik, np. API
        assert requested is not None
        assert requested.state is JobState.RUNNING and requested.cancel_requested
        thread.join(_WAIT)
        assert not thread.is_alive()

    final = JobStore(db).get(job.id)
    assert final is not None
    assert final.state is JobState.CANCELLED
    assert final.cancel_requested and final.output_paths == () and final.finished_at
    assert partial.exists()  # kolejka nie usuwa plików


def test_spoznione_anulowanie_przegrywa_z_ukonczeniem_i_wynik_zostaje(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    job = store.enqueue("a.pdf")
    inner = FakeRunner(tmp_path / "out")

    def ignores_cancel(running: Job, ctx: JobContext) -> list[Path]:
        requested = JobStore(db).cancel(running.id)  # prośba w trakcie, wykonanie jej nie widzi
        assert requested is not None and requested.state is JobState.RUNNING
        assert ctx.should_cancel()
        return inner(running, ctx)

    with Worker(store, ignores_cancel) as worker:
        finished = worker.run_once()

    assert finished is not None and finished.state is JobState.DONE
    reopened = JobStore(db).get(job.id)
    assert reopened == finished
    assert reopened is not None and reopened.cancel_requested
    assert reopened.output_paths == (tmp_path / "out" / f"{job.id}.md",)
    assert reopened.output_paths[0].exists()
    # Kolejna prośba po ukończeniu już niczego nie zmienia.
    assert JobStore(db).cancel(job.id) == reopened


def test_anulowanie_miedzy_zgoda_bramki_a_startem_nie_uruchamia_zadania(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue("a.pdf", {"engine": "docling"})
    runner = FakeRunner(tmp_path / "out")

    class CancellingGate:
        def check(self, asked: Job) -> GateDecision:
            store.cancel(asked.id)  # wyścig: anulowanie tuż po pytaniu bramki
            return GateDecision(allowed=True)

    with Worker(store, runner, gate=CancellingGate()) as worker:
        assert worker.run_once() is None
    assert runner.calls == []
    assert store.get(job.id).state is JobState.CANCELLED  # type: ignore[union-attr]


# ── Postęp ─────────────────────────────────────────────────────────────────────────────────


def test_postep_jest_widoczny_dla_odswiezonego_czytelnika_w_trakcie(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    job = store.enqueue("a.pdf")
    reader = JobStore(db)
    seen: list[tuple[JobState, float]] = []

    def stepping(_job: Job, ctx: JobContext) -> list[Path]:
        for value in (0.25, 0.5, 7.0, -1.0):
            ctx.report_progress(value)
            current = reader.get(job.id)
            assert current is not None
            seen.append((current.state, current.progress))
        with pytest.raises(ValueError):
            ctx.report_progress(float("nan"))
        ctx.report_progress(0.75)
        return []

    with Worker(store, stepping) as worker:
        worker.run_once()

    assert seen == [
        (JobState.RUNNING, 0.25),
        (JobState.RUNNING, 0.5),
        (JobState.RUNNING, 1.0),
        (JobState.RUNNING, 0.0),
    ]
    assert reader.get(job.id).progress == 1.0  # type: ignore[union-attr]


# ── Czyszczenie ────────────────────────────────────────────────────────────────────────────


def test_czyszczenie_usuwa_tylko_zakonczone_przed_granica_i_nigdy_plikow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    runner = FakeRunner(tmp_path / "out", fail_inputs=["zly.pdf"])
    clock = {"now": datetime(2026, 1, 1, tzinfo=UTC)}
    monkeypatch.setattr("pdf2md.service.jobs._now", lambda: clock["now"].isoformat())

    old_done = store.enqueue(tmp_path / "stary.pdf")
    old_failed = store.enqueue(tmp_path / "zly.pdf")
    old_cancelled = store.enqueue("anulowany.pdf")
    late_finisher = store.enqueue("dlugi.pdf")  # utworzone dawno, zakończone niedawno
    still_running = store.enqueue("trwa.pdf")
    waiting = store.enqueue("kolejka.pdf")
    (tmp_path / "stary.pdf").write_bytes(b"wejscie uzytkownika")
    with Worker(store, runner) as worker:
        store.cancel(old_cancelled.id)
        worker.run_once()
        worker.run_once()
        clock["now"] = datetime(2026, 1, 10, 12, 0, 0, 5, tzinfo=UTC)
        fresh_done = worker.run_once()
        assert fresh_done is not None and fresh_done.id == late_finisher.id
    with WorkerLease(db) as lease:
        assert store.claim(lease, still_running.id) is not None
    clock["now"] = datetime(2026, 3, 1, tzinfo=UTC)

    with pytest.raises(ValueError, match="stref"):
        store.purge_finished(datetime(2026, 1, 5))  # czas bez strefy jest niejednoznaczny
    removed = store.purge_finished(datetime(2026, 1, 5, tzinfo=UTC))

    assert removed == 3
    assert [job.id for job in JobStore(db).list()] == [
        late_finisher.id,
        still_running.id,
        waiting.id,
    ]
    assert {old_done.id, old_failed.id} == set(runner.calls[:2])
    # Wiersze znikają, pliki — wejście użytkownika i wynik — zostają.
    assert (tmp_path / "stary.pdf").read_bytes() == b"wejscie uzytkownika"
    assert (tmp_path / "out" / f"{old_done.id}.md").exists()
    # Granica dotyczy czasu zakończenia; zadania w toku i oczekujące nigdy nie są usuwane.
    assert store.purge_finished(datetime(2030, 1, 1, tzinfo=UTC)) == 1
    assert [job.id for job in store.list()] == [still_running.id, waiting.id]


# ── Migracja bazy z pierwszego wycinka ─────────────────────────────────────────────────────

_FIRST_SLICE_SCHEMA = """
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


def test_baza_z_pierwszego_wycinka_jest_migrowana_bez_utraty_zadan(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute(_FIRST_SLICE_SCHEMA)
    rows = [
        ("id-stare-1", "/dane/a.pdf", '{"engine": "docling"}', "queued", 0.0, "[]", None),
        ("id-stare-2", "/dane/b.pdf", "{}", "done", 1.0, '["/wyniki/b.md"]', None),
        ("id-stare-3", "/dane/c.pdf", "{}", "running", 0.5, "[]", None),
    ]
    conn.executemany(
        "INSERT INTO jobs (id, input_path, options, state, progress, output_paths, error,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00+00:00')",
        rows,
    )
    conn.commit()
    conn.close()

    store = JobStore(db)
    JobStore(db)  # migracja jest idempotentna
    jobs = store.list()
    assert [job.id for job in jobs] == ["id-stare-1", "id-stare-2", "id-stare-3"]
    assert [job.state for job in jobs] == [JobState.QUEUED, JobState.DONE, JobState.RUNNING]
    assert jobs[0].options == {"engine": "docling"}
    assert jobs[1].output_paths == (Path("/wyniki/b.md"),)
    assert all(not job.cancel_requested and job.wait_reason is None for job in jobs)
    # Zakończone zadanie sprzed migracji dostaje czas zakończenia = czas utworzenia.
    assert jobs[1].finished_at == "2026-01-01T00:00:00+00:00"
    assert jobs[0].finished_at is None and jobs[2].finished_at is None

    runner = FakeRunner(tmp_path / "out")
    new = store.enqueue("d.pdf")
    with Worker(store, runner) as worker:
        while worker.run_once() is not None:
            pass
    assert runner.calls == ["id-stare-1", new.id]
    assert [job.state for job in JobStore(db).list()] == [
        JobState.DONE,
        JobState.DONE,
        JobState.INTERRUPTED,
        JobState.DONE,
    ]
    assert store.purge_finished(datetime(2026, 1, 2, tzinfo=UTC)) == 1  # id-stare-2


# ── Bramka zasobów ─────────────────────────────────────────────────────────────────────────


def test_katalog_oznacza_kazdy_silnik_jako_ciezki_albo_lekki() -> None:
    assert all(isinstance(item.get("heavy"), bool) for item in ENGINE_CATALOG)
    assert not is_heavy_engine("pymupdf4llm")
    assert not is_heavy_engine("PyMuPDF4LLM")
    assert is_heavy_engine("docling")
    assert is_heavy_engine("scan-pipeline")
    assert is_heavy_engine("Scan Pipeline (premium)")
    assert is_heavy_engine("vlm_endpoint")
    assert is_heavy_engine("nie-ma-takiego")  # nieznany = ciężki (ostrożnie)


def test_bramka_odmawia_zadanie_czeka_z_tym_samym_id_i_rusza_po_zgodzie(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    heavy = store.enqueue("ciezki.pdf", {"engine": "docling"})
    gate = ScriptedGate(
        GateDecision(allowed=False, reason="GPU zajęte: kolejka ComfyUI"),
        GateDecision(allowed=True),
    )
    clock = FakeClock()
    runner = FakeRunner(tmp_path / "out")

    worker = Worker(store, runner, gate=gate, gate_retry_seconds=30.0, clock=clock)
    worker.start()
    try:
        assert worker.run_once() is None
        waiting = JobStore(db).get(heavy.id)  # trwały powód, widoczny dla czytelnika
        assert waiting is not None
        assert waiting.state is JobState.QUEUED
        assert waiting.wait_reason == "GPU zajęte: kolejka ComfyUI"
        assert runner.calls == []

        # Bez gorącej pętli: przed upływem odstępu bramka nie jest pytana ponownie.
        for _ in range(50):
            assert worker.run_once() is None
        clock.now += 29.9
        assert worker.run_once() is None
        assert gate.asked == [heavy.id]

        clock.now += 0.2
        done = worker.run_once()
    finally:
        worker.close()

    assert gate.asked == [heavy.id, heavy.id]
    assert done is not None and done.id == heavy.id and done.state is JobState.DONE
    assert runner.calls == [heavy.id]
    final = JobStore(db).get(heavy.id)
    assert final is not None and final.wait_reason is None
    assert [job.id for job in JobStore(db).list()] == [heavy.id]


def test_powod_czekania_przetrwa_restart_wykonawcy(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    heavy = JobStore(db).enqueue("ciezki.pdf", {"engine": "marker"})
    with Worker(
        JobStore(db),
        FakeRunner(tmp_path / "out"),
        gate=ScriptedGate(GateDecision(False, "okno nocne")),
    ) as worker:
        assert worker.run_once() is None

    after_restart = JobStore(db).get(heavy.id)
    assert after_restart is not None
    assert (after_restart.state, after_restart.wait_reason) == (JobState.QUEUED, "okno nocne")
    runner = FakeRunner(tmp_path / "out")
    with Worker(JobStore(db), runner) as worker:  # domyślna bramka: zawsze wolno
        assert worker.run_once().id == heavy.id  # type: ignore[union-attr]
    assert runner.calls == [heavy.id]


def test_lekkie_zadania_nie_pytaja_bramki_i_nie_czekaja_za_ciezkim(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    heavy_1 = store.enqueue("1.pdf", {"engine": "docling"})
    light = store.enqueue("2.pdf", {"engine": "pymupdf4llm"})
    heavy_2 = store.enqueue("3.pdf", {"engine": "mineru"})
    gate = ScriptedGate(GateDecision(False, "zajęte"))
    runner = FakeRunner(tmp_path / "out")

    with Worker(store, runner, gate=gate) as worker:
        assert worker.run_once().id == light.id  # type: ignore[union-attr]
        assert worker.run_once() is None

    # Jedno pytanie na przebieg: drugie ciężkie zadanie nie wyprzedza pierwszego i nie pyta.
    assert gate.asked == [heavy_1.id]
    assert runner.calls == [light.id]
    states = {job.id: (job.state, job.wait_reason) for job in store.list()}
    assert states[heavy_1.id] == (JobState.QUEUED, "zajęte")
    assert states[heavy_2.id] == (JobState.QUEUED, None)
    assert states[light.id] == (JobState.DONE, None)


def test_blad_bramki_i_brak_powodu_sa_odmowa_z_opisem(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue("a.pdf")  # brak silnika w opcjach = nieznany = ciężki
    clock = FakeClock()
    gate = ScriptedGate(RuntimeError("bramka wybuchła"), GateDecision(False), GateDecision(True))
    runner = FakeRunner(tmp_path / "out")

    with Worker(store, runner, gate=gate, gate_retry_seconds=1.0, clock=clock) as worker:
        assert worker.run_once() is None
        reason = store.get(job.id).wait_reason  # type: ignore[union-attr]
        assert reason is not None and "bramka wybuchła" in reason
        clock.now += 2
        assert worker.run_once() is None
        assert store.get(job.id).wait_reason  # type: ignore[union-attr]
        clock.now += 2
        assert worker.run_once().state is JobState.DONE  # type: ignore[union-attr]
    assert runner.calls == [job.id]


def test_silnik_zadania_bez_opcji_pochodzi_od_engine_of(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue("a.pdf")
    gate = ScriptedGate(GateDecision(False, "nie"))
    runner = FakeRunner(tmp_path / "out")

    with Worker(store, runner, gate=gate, engine_of=lambda _job: "pymupdf4llm") as worker:
        assert worker.run_once().id == job.id  # type: ignore[union-attr]
    assert gate.asked == []


def test_nieprawidlowe_parametry_wykonawcy_sa_odrzucane(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    runner = FakeRunner(tmp_path / "out")
    with pytest.raises(ValueError):
        Worker(store, runner, gate_retry_seconds=0)
    with pytest.raises(ValueError):
        Worker(store, runner, poll_seconds=0)
    with pytest.raises(ValueError):
        Worker(store, runner, retention=timedelta(0))


# ── Pętla pracy, zatrzymanie, współbieżność ────────────────────────────────────────────────


def test_petla_run_wykonuje_zadania_dodawane_wspolbieznie_i_konczy_po_stop(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    runner = FakeRunner(tmp_path / "out")
    worker = Worker(store, runner, poll_seconds=0.01)
    worker.start()
    loop = threading.Thread(target=worker.run)
    loop.start()
    try:
        ids: list[list[str]] = [[] for _ in range(4)]

        def producer(bucket: list[str]) -> None:
            own = JobStore(db)  # każdy „klient" ma własny obiekt kolejki
            for i in range(10):
                bucket.append(own.enqueue(f"{i}.pdf").id)

        producers = [threading.Thread(target=producer, args=(bucket,)) for bucket in ids]
        for thread in producers:
            thread.start()
        for thread in producers:
            thread.join(_WAIT)
        _wait_until(lambda: all(job.state is JobState.DONE for job in JobStore(db).list()))
    finally:
        worker.stop()
        loop.join(_WAIT)
        worker.close()
    assert not loop.is_alive()

    all_jobs = JobStore(db).list()
    assert len(all_jobs) == 40
    assert sorted(runner.calls) == sorted(job_id for bucket in ids for job_id in bucket)
    assert len(set(runner.calls)) == 40  # każde zadanie dokładnie raz
    assert runner.calls == [job.id for job in all_jobs]  # wykonanie w kolejności wstawienia

    # Po stop() pętla nie startuje ponownie i nie wykonuje nowych zadań.
    late = store.enqueue("pozne.pdf")
    with Worker(store, runner) as stopped:
        stopped.stop()
        stopped.run()
    assert store.get(late.id).state is JobState.QUEUED  # type: ignore[union-attr]


def test_stop_budzi_petle_czekajaca_na_zadania(tmp_path: Path) -> None:
    worker = Worker(JobStore(tmp_path / "jobs.sqlite3"), FakeRunner(tmp_path), poll_seconds=60.0)
    with worker:
        loop = threading.Thread(target=worker.run)
        loop.start()
        time.sleep(0.05)
        started = time.monotonic()
        worker.stop()
        loop.join(_WAIT)
        assert not loop.is_alive()
        assert time.monotonic() - started < 5.0


def test_stop_w_trakcie_pytania_bramki_nie_uruchamia_zadania(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    job = store.enqueue(tmp_path / "a.pdf", {"engine": "docling"})
    asked, answer = threading.Event(), threading.Event()

    class SlowGate:
        def check(self, _job: Job) -> GateDecision:
            asked.set()
            assert answer.wait(_WAIT)
            return GateDecision(allowed=True)

    runner = FakeRunner(tmp_path / "out")
    worker = Worker(store, runner, gate=SlowGate(), poll_seconds=60.0)
    worker.start()
    loop = threading.Thread(target=worker.run)
    loop.start()
    try:
        assert asked.wait(_WAIT)  # pętla czeka na odpowiedź bramki, zadanie jeszcze w kolejce
        worker.stop()  # nie blokuje, choć bramka wciąż nie odpowiedziała
        answer.set()  # bramka pozwala — ale już po stop()
        loop.join(_WAIT)
    finally:
        answer.set()
        worker.close()
    assert not loop.is_alive()

    assert runner.calls == []
    waiting = JobStore(db).get(job.id)
    assert waiting is not None and waiting.state is JobState.QUEUED
    assert waiting.started_at is None and waiting.error is None and waiting.output_paths == ()

    replacement_runner = FakeRunner(tmp_path / "out")
    with Worker(JobStore(db), replacement_runner) as replacement:
        finished = replacement.run_once()
        assert replacement.run_once() is None
    assert finished is not None and finished.id == job.id and finished.state is JobState.DONE
    assert replacement_runner.calls == [job.id] and runner.calls == []


def test_stop_w_trakcie_zadania_pozwala_je_dokonczyc_i_nie_bierze_nastepnego(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    first, second = store.enqueue(tmp_path / "a.pdf"), store.enqueue(tmp_path / "b.pdf")
    entered, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def blocking(job: Job, _ctx: JobContext) -> list[Path]:
        calls.append(job.id)
        entered.set()
        assert release.wait(_WAIT)
        return []

    worker = Worker(store, blocking, poll_seconds=60.0)
    worker.start()
    loop = threading.Thread(target=worker.run)
    loop.start()
    try:
        assert entered.wait(_WAIT)
        worker.stop()
        release.set()
        loop.join(_WAIT)
    finally:
        release.set()
        worker.close()
    assert not loop.is_alive()
    assert calls == [first.id]
    assert [job.state for job in JobStore(db).list()] == [JobState.DONE, JobState.QUEUED]
    assert second.id not in calls


def test_run_once_we_wlasnej_petli_dziala_takze_po_stop(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue(tmp_path / "a.pdf", {"engine": "docling"})
    runner = FakeRunner(tmp_path / "out")
    gate = ScriptedGate(GateDecision(allowed=True))
    with Worker(store, runner, gate=gate) as worker:
        worker.stop()
        finished = worker.run_once()  # o własnej pętli decyduje wywołujący, nie stop()
    assert finished is not None and finished.id == job.id and finished.state is JobState.DONE
    assert runner.calls == [job.id] and gate.asked == [job.id]


def test_petla_z_retencja_czysci_stare_zakonczone_zadania(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    monkeypatch.setattr("pdf2md.service.jobs._now", lambda: "2020-01-01T00:00:00+00:00")
    old = store.enqueue("stare.pdf")
    store.cancel(old.id)
    monkeypatch.undo()
    recent = store.enqueue("nowe.pdf")
    store.cancel(recent.id)
    queued = store.enqueue("czeka.pdf")

    worker = Worker(
        store, FakeRunner(tmp_path / "out"), retention=timedelta(days=7), poll_seconds=0.01
    )
    with worker:
        loop = threading.Thread(target=worker.run)
        loop.start()
        _wait_until(lambda: store.get(queued.id).state is JobState.DONE)  # type: ignore[union-attr]
        worker.stop()
        loop.join(_WAIT)
    assert [job.id for job in store.list()] == [recent.id, queued.id]


def test_wyscig_anulowania_z_wykonawca_kazde_zadanie_konczy_w_jednym_stanie(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    jobs = [store.enqueue(f"{i}.pdf") for i in range(60)]
    runner = FakeRunner(tmp_path / "out")
    worker = Worker(store, runner, poll_seconds=0.01)
    worker.start()
    loop = threading.Thread(target=worker.run)
    loop.start()
    try:
        canceller = JobStore(db)
        for job in reversed(jobs):
            canceller.cancel(job.id)
        terminal = {JobState.DONE, JobState.CANCELLED}
        _wait_until(lambda: all(job.state in terminal for job in JobStore(db).list()))
    finally:
        worker.stop()
        loop.join(_WAIT)
        worker.close()

    final = {job.id: job for job in JobStore(db).list()}
    executed = set(runner.calls)
    assert len(runner.calls) == len(executed)
    for job_id, job in final.items():
        # Anulowane w kolejce nigdy nie ruszyło; wykonane ma wynik — nigdy jedno i drugie.
        if job.state is JobState.CANCELLED:
            assert job_id not in executed and job.output_paths == ()
        else:
            assert job_id in executed and job.output_paths[0].exists()


# ── Tożsamość bazy nie zależy od bieżącego katalogu ───────────────────────────────────────


def test_wzgledna_sciezka_bazy_wskazuje_te_sama_baze_po_zmianie_katalogu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_a, dir_b = tmp_path / "A", tmp_path / "B"
    dir_a.mkdir()
    dir_b.mkdir()
    job_a = JobStore(dir_a / "jobs.db").enqueue(tmp_path / "a.pdf")
    job_b = JobStore(dir_b / "jobs.db").enqueue(tmp_path / "b.pdf")
    runner = FakeRunner(tmp_path / "out")

    monkeypatch.chdir(dir_a)
    store = JobStore("jobs.db")
    worker = Worker(store, runner)
    worker.start()
    try:
        monkeypatch.chdir(dir_b)
        finished = worker.run_once()
    finally:
        worker.close()

    assert runner.calls == [job_a.id]
    assert finished is not None and finished.id == job_a.id
    (in_a,) = JobStore(dir_a / "jobs.db").list()
    (in_b,) = JobStore(dir_b / "jobs.db").list()
    assert (in_a.id, in_a.state) == (job_a.id, JobState.DONE)
    assert (in_b.id, in_b.state, in_b.started_at) == (job_b.id, JobState.QUEUED, None)


def test_ostrzezenia_wykonania_trafiaja_do_zadania_razem_ze_stanem_done(tmp_path: Path) -> None:
    """#183: wykonanie zgłasza ostrzeżenia przez ``JobContext`` — protokół runnera bez zmian."""
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    jobs = [store.enqueue(name) for name in ("dobre.pdf", "blad.pdf", "anulowane.pdf", "ciche.pdf")]
    seen: list[tuple[str, ...]] = []

    def runner(job: Job, ctx: JobContext) -> list[Path]:
        name = job.input_path.name
        if name != "ciche.pdf":
            ctx.add_warnings([f"ostrzeżenie 1: {name}"])
            ctx.add_warnings(iter([f"ostrzeżenie 2: {name}", f"ostrzeżenie 1: {name}"]))
        if name == "dobre.pdf":
            running = store.get(job.id)
            assert running is not None
            seen.append(running.warnings)
        if name == "blad.pdf":
            raise RuntimeError("silnik padł")
        if name == "anulowane.pdf":
            raise JobCancelled("anulowano")
        return []

    with Worker(store, runner) as worker:
        finished = [worker.run_once() for _ in jobs]

    assert [job.state for job in finished if job is not None] == [
        JobState.DONE,
        JobState.FAILED,
        JobState.CANCELLED,
        JobState.DONE,
    ]
    assert seen == [()]  # w trakcie zadania nic nie jest jeszcze zapisane
    expected = [("ostrzeżenie 1: dobre.pdf", "ostrzeżenie 2: dobre.pdf"), (), (), ()]
    assert [job.warnings for job in finished if job is not None] == expected
    assert [job.warnings for job in JobStore(db).list()] == expected
