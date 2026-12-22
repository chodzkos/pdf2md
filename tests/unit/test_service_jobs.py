"""E14 (wycinek 1): model zadania i trwała kolejka FIFO w SQLite — prawdziwa baza, bez atrap."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from pdf2md.service import Job, JobState, JobStore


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
