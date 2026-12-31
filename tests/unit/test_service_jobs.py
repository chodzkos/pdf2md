"""E14 (wycinek 1): model zadania i trwała kolejka FIFO w SQLite — prawdziwa baza, bez atrap."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import closing, nullcontext
from pathlib import Path

import pytest

from pdf2md.service import Job, JobState, JobStore, WorkerLease


def test_enqueue_zwraca_zadanie_w_stanie_oczekujacym(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue(tmp_path / "a.pdf", {"engine": "docling", "pages": [1, 2]})

    assert isinstance(job, Job)
    assert job.state is JobState.QUEUED
    assert job.input_path == tmp_path / "a.pdf"
    assert job.options == {"engine": "docling", "pages": [1, 2]}
    assert job.progress == 0.0
    assert job.output_paths == ()
    assert job.error is None
    assert job.created_at
    assert store.get(job.id) == job


def test_identyczne_wejscia_dostaja_rozne_identyfikatory(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    jobs = [store.enqueue("a.pdf", {"engine": "x"}) for _ in range(20)]

    assert len({job.id for job in jobs}) == 20
    assert all(store.get(job.id) == job for job in jobs)


def test_lista_w_kolejnosci_wstawiania_takze_przy_remisie_czasu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Zamrożony zegar: wszystkie zadania mają ten sam znacznik czasu, a identyfikatory są losowe,
    # więc kolejność może wynikać wyłącznie z numeru wstawienia w bazie.
    monkeypatch.setattr("pdf2md.service.jobs._now", lambda: "2026-01-01T00:00:00+00:00")
    store = JobStore(tmp_path / "jobs.sqlite3")
    jobs = [store.enqueue(f"{i}.pdf") for i in range(30)]

    assert len({job.created_at for job in jobs}) == 1
    assert [job.id for job in store.list()] == [job.id for job in jobs]


def test_lista_z_limitem_zwraca_najnowsze_w_kolejnosci_dodania(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    ids = [store.enqueue(f"{i}.pdf").id for i in range(12)]
    for job_id in ids[:5]:
        store.cancel(job_id)

    def listed(state: JobState | None = None, **kwargs: int) -> list[str]:
        return [job.id for job in store.list(state, **kwargs)]

    assert listed() == ids and listed(limit=100) == ids  # bez limitu: pełna lista
    assert listed(limit=3) == ids[-3:]
    assert listed(limit=1) == ids[-1:]
    # Limit działa po filtrze stanu: najnowsze z pasujących, nie pasujące z najnowszych.
    assert listed(JobState.CANCELLED, limit=2) == ids[3:5]
    assert listed(JobState.QUEUED, limit=4) == ids[-4:]
    assert listed(JobState.DONE, limit=4) == []
    assert listed(limit=2**63 - 1) == ids  # największa wartość, jaką przyjmuje SQLite


@pytest.mark.parametrize("limit", [0, -1, 2**63, True, 1.5, "3"])
def test_lista_odrzuca_limit_spoza_zakresu(tmp_path: Path, limit: object) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    store.enqueue("a.pdf")
    with pytest.raises(ValueError, match="limit"):
        store.list(limit=limit)  # type: ignore[arg-type]


def test_limit_i_liczniki_ograniczaja_wiersze_juz_w_bazie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    ids = [store.enqueue(f"{i}.pdf").id for i in range(40)]
    for job_id in ids[:35]:
        store.cancel(job_id)
    fetched: list[object] = []  # każdy wiersz, który SQLite oddał Pythonowi

    def counting(_cursor: sqlite3.Cursor, row: tuple[object, ...]) -> tuple[object, ...]:
        fetched.append(row)
        return row

    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = counting
        monkeypatch.setattr(store, "_read", lambda: nullcontext(conn))
        assert [job.id for job in store.list(limit=3)] == ids[-3:]
        assert len(fetched) == 3
        fetched.clear()
        assert [job.id for job in store.list(JobState.CANCELLED, limit=2)] == ids[33:35]
        assert len(fetched) == 2
        fetched.clear()
        assert store.active_counts() == (5, 0)
        assert len(fetched) == 1


def test_baza_sprzed_indeksu_stanu_dostaje_go_przy_otwarciu(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    ids = [JobStore(db).enqueue(f"{i}.pdf").id for i in range(3)]

    def has_index() -> bool:
        with closing(sqlite3.connect(db)) as conn:
            names = conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
            return ("jobs_state",) in names.fetchall()

    assert has_index()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DROP INDEX jobs_state")
        conn.commit()
    assert not has_index()
    assert [job.id for job in JobStore(db).list()] == ids and has_index()


def test_zadania_przetrwaja_ponowne_otwarcie_bazy(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "jobs.sqlite3"
    first = JobStore(db)
    before = [first.enqueue("a.pdf", {"lang": "pl"}), first.enqueue("b.pdf")]
    del first

    reopened = JobStore(db)
    assert reopened.list() == before
    after = reopened.enqueue("c.pdf")
    assert JobStore(db).list() == [*before, after]


def test_get_nieznanego_identyfikatora_zwraca_none(tmp_path: Path) -> None:
    assert JobStore(tmp_path / "jobs.sqlite3").get("nie-ma") is None


def test_nieserializowalne_opcje_sa_odrzucane_bez_zapisu(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    with pytest.raises(ValueError, match="JSON"):
        store.enqueue("a.pdf", {"bad": object()})
    assert store.list() == []


def test_opcje_sa_kopia_niezalezna_od_argumentu(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    options = {"pages": [1]}
    job = store.enqueue("a.pdf", options)
    options["pages"].append(2)

    assert job.options == {"pages": [1]}
    assert store.get(job.id) == job


def test_import_bez_qt_click_i_bez_skutkow_w_systemie_plikow(tmp_path: Path) -> None:
    code = (
        "import sys, os\n"
        "import pdf2md.service\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in "
        "{'PySide6', 'click', 'rich', 'chodzkos_gui_kit'} "
        "or m.startswith(('pdf2md.gui', 'pdf2md.cli'))]\n"
        "assert not bad, bad\n"
        "assert os.listdir('.') == [], os.listdir('.')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr


def test_enqueue_kotwiczy_sciezke_wzgledna_w_katalogu_klienta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_dir, other_dir = tmp_path / "klient", tmp_path / "inny"
    client_dir.mkdir()
    other_dir.mkdir()
    db = tmp_path / "jobs.sqlite3"

    monkeypatch.chdir(client_dir)
    job = JobStore(db).enqueue("raport.pdf")
    monkeypatch.chdir(other_dir)

    expected = client_dir / "raport.pdf"
    assert job.input_path == expected
    assert JobStore(db).get(job.id) == job  # w bazie leży ścieżka bezwzględna, nie „raport.pdf”
    assert JobStore(db).list()[0].input_path == expected


# ── ostrzeżenia konwersji (#183) ──────────────────────────────────────────────────────────


def test_ostrzezenia_sa_zapisywane_ze_stanem_done_i_zostaja_po_ponownym_otwarciu(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    quiet, warned = store.enqueue("a.pdf"), store.enqueue("b.pdf")
    pages = ", ".join(map(str, range(1, 5001)))
    texts = (f"image_pages_without_text: strony: {pages}", "drugie ostrzeżenie — zażółć")
    assert quiet.warnings == () and store.get(warned.id) == warned

    with WorkerLease(store.db_path) as lease:
        for job, warnings in ((quiet, ()), (warned, list(texts))):
            assert store.claim(lease, job.id) is not None
            done = store.finish(lease, job.id, JobState.DONE, warnings=warnings)
            assert done.state is JobState.DONE and done.warnings == tuple(warnings)

    reopened = JobStore(db)
    assert [job.warnings for job in reopened.list()] == [(), texts]
    assert reopened.get(warned.id) == store.get(warned.id)


def test_baza_sprzed_ostrzezen_dostaje_kolumne_a_stare_zadania_pusta_liste(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    queued, done = store.enqueue("a.pdf", {"engine": "docling"}), store.enqueue("b.pdf")
    with WorkerLease(store.db_path) as lease:
        store.cancel(queued.id)
        assert store.claim(lease, done.id) is not None
        store.finish(lease, done.id, JobState.DONE, output_paths=[tmp_path / "b.md"])
    before = store.list()
    with closing(sqlite3.connect(db)) as conn:  # schemat sprzed #183
        conn.execute("ALTER TABLE jobs DROP COLUMN warnings")
        conn.commit()
        old_rows = conn.execute("SELECT * FROM jobs ORDER BY seq").fetchall()

    migrated = JobStore(db)

    with closing(sqlite3.connect(db)) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
        rows = conn.execute("SELECT * FROM jobs ORDER BY seq").fetchall()
    assert columns[-1] == "warnings"
    assert [row[:-1] for row in rows] == old_rows  # stare dane bez zmian
    assert migrated.list() == before and [job.warnings for job in before] == [(), ()]
    assert [job.output_paths for job in migrated.list()] == [(), (tmp_path / "b.md",)]
    # Po migracji baza przyjmuje nowe zadania i ostrzeżenia.
    fresh = migrated.enqueue("c.pdf")
    with WorkerLease(migrated.db_path) as lease:
        assert migrated.claim(lease, fresh.id) is not None
        migrated.finish(lease, fresh.id, JobState.DONE, warnings=["nowe"])
    assert [job.warnings for job in JobStore(db).list()] == [(), (), ("nowe",)]
