"""E14: wykonanie zadania prawdziwym ``Converter`` z atrapą silnika — bez modeli i sieci."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from pypdf import PdfReader

from pdf2md.engines.base import ConversionCancelled, ConversionEngine, ConversionResult
from pdf2md.service import ConversionRunner, Job, JobState, JobStore, Worker


class FakeEngine(ConversionEngine):
    description = "atrapa"
    supports_llm = False

    def __init__(
        self,
        name: str = "PyMuPDF4LLM",
        *,
        markdown: str = "# Wynik\n",
        supports_ocr: bool = False,
        accepts_should_cancel: bool = False,
        available: bool = True,
        error: Exception | None = None,
    ) -> None:
        self.name = name
        self.markdown = markdown
        self.supports_ocr = supports_ocr
        self.accepts_should_cancel = accepts_should_cancel
        self.available = available
        self.error = error
        self.calls: list[tuple[str, dict[str, object]]] = []

    def is_available(self) -> bool:
        return self.available

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append((pdf_path, dict(kwargs)))
        if self.error is not None:
            raise self.error
        return ConversionResult(markdown=self.markdown, engine_used=self.name, pages=1)


def _pdf(tmp_path: Path, name: str = "raport.pdf") -> Path:
    path = tmp_path / name
    path.write_bytes(b"%PDF-1.4 atrapa")
    return path


def _run(
    tmp_path: Path, engines: list[FakeEngine], options: dict[str, object], **runner_kwargs: object
) -> tuple[Job, ConversionRunner]:
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue(_pdf(tmp_path), options)
    runner = ConversionRunner(
        tmp_path / "wyniki",
        engines=lambda: list(engines),
        **runner_kwargs,  # type: ignore[arg-type]
    )
    with Worker(store, runner, engine_of=runner.engine_key) as worker:
        finished = worker.run_once()
    assert finished is not None and finished.id == job.id
    assert JobStore(tmp_path / "jobs.sqlite3").get(job.id) == finished
    return finished, runner


def test_konwersja_zapisuje_wynik_w_katalogu_zadania(tmp_path: Path) -> None:
    engine = FakeEngine(markdown="# Zażółć gęślą jaźń\n")
    job, _ = _run(tmp_path, [engine], {"engine": "pymupdf4llm"})

    expected = tmp_path / "wyniki" / job.id / "raport.md"
    assert job.state is JobState.DONE and job.error is None and job.progress == 1.0
    assert job.output_paths == (expected,)
    assert expected.read_text(encoding="utf-8") == "# Zażółć gęślą jaźń\n"
    assert engine.calls == [(str(tmp_path / "raport.pdf"), {})]
    assert (tmp_path / "raport.pdf").read_bytes() == b"%PDF-1.4 atrapa"  # wejście nietknięte


def test_ostrzezenia_silnika_trafiaja_do_zakonczonego_zadania(tmp_path: Path) -> None:
    class Warned(FakeEngine):
        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            result = super().convert(pdf_path, **kwargs)
            result.warnings.extend(["kod: strony: 2", "drugie ostrzeżenie"])
            return result

    job, _ = _run(tmp_path, [Warned()], {"engine": "pymupdf4llm"})  # _run czyta bazę ponownie

    assert job.state is JobState.DONE and job.error is None
    assert job.warnings == ("kod: strony: 2", "drugie ostrzeżenie")
    assert job.output_paths == (tmp_path / "wyniki" / job.id / "raport.md",)


def test_zadanie_bez_ostrzezen_silnika_ma_pusta_liste(tmp_path: Path) -> None:
    job, _ = _run(tmp_path, [FakeEngine()], {"engine": "pymupdf4llm"})

    assert job.state is JobState.DONE and job.warnings == ()


def test_pliki_towarzyszace_z_katalogu_zadania_trafiaja_do_wynikow(tmp_path: Path) -> None:
    class WithImages(FakeEngine):
        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            out = Path(str(kwargs["output_path"]))
            (out.parent / "images").mkdir()
            (out.parent / "images" / "p1.png").write_bytes(b"png")
            return super().convert(pdf_path, **kwargs)

    engine = WithImages("Docling", supports_ocr=True)
    job, _ = _run(tmp_path, [engine], {"engine": "docling", "lang": "pol"})
    root = tmp_path / "wyniki" / job.id
    assert job.output_paths == (root / "raport.md", root / "images" / "p1.png")


def test_domyslny_silnik_i_jezyk_pochodza_od_operatora_a_jezyk_tylko_dla_ocr(
    tmp_path: Path,
) -> None:
    light = FakeEngine("PyMuPDF4LLM")
    ocr = FakeEngine("Docling", supports_ocr=True)
    job, runner = _run(tmp_path, [light, ocr], {}, default_engine="docling", default_lang="pol")

    assert job.state is JobState.DONE
    assert light.calls == []
    assert ocr.calls[0][1]["lang"] == "pol"
    assert runner.engine_key(job) == "docling"

    job2, _ = _run(tmp_path, [light, ocr], {"engine": "Docling", "lang": "eng"})
    assert job2.state is JobState.DONE and ocr.calls[1][1]["lang"] == "eng"


@pytest.mark.parametrize(
    ("options", "fragment"),
    [
        ({"engine": "pymupdf4llm", "command": ["rm", "-rf", "/"]}, "command"),
        ({"engine": "pymupdf4llm", "llm": "openai"}, "llm"),
        ({"engine": "pymupdf4llm", "output_path": "/etc/passwd"}, "output_path"),
        ({"engine": "pymupdf4llm", "password": "sekret"}, "password"),
        ({"engine": 7}, "engine"),
        ({"engine": "pymupdf4llm", "lang": ["pol"]}, "lang"),
        ({"engine": "pymupdf4llm", "allow_empty": "tak"}, "allow_empty"),
    ],
)
def test_nieznane_i_bledne_opcje_koncza_zadanie_bledem_bez_wywolania_silnika(
    tmp_path: Path, options: dict[str, object], fragment: str
) -> None:
    engine = FakeEngine()
    job, _ = _run(tmp_path, [engine], options)

    assert job.state is JobState.FAILED
    assert job.error is not None and fragment in job.error
    assert "sekret" not in job.error
    assert engine.calls == []
    assert job.output_paths == ()
    assert not (tmp_path / "wyniki" / job.id).exists()


def test_validate_options_pozwala_odrzucic_zadanie_przed_dodaniem(tmp_path: Path) -> None:
    runner = ConversionRunner(tmp_path / "wyniki", engines=lambda: [FakeEngine()])
    runner.validate_options({"engine": "pymupdf4llm", "lang": "pol+eng", "allow_empty": True})
    runner.validate_options({})
    with pytest.raises(ValueError, match="shell"):
        runner.validate_options({"shell": "true"})


def test_silnik_nieznany_usuniety_niedozwolony_i_niedostepny(tmp_path: Path) -> None:
    engine = FakeEngine()
    unknown, _ = _run(tmp_path, [engine], {"engine": "nie-ma"})
    assert unknown.state is JobState.FAILED and "nie-ma" in (unknown.error or "")

    retired, _ = _run(tmp_path, [engine], {"engine": "olmocr"})
    assert retired.state is JobState.FAILED and "usunięty" in (retired.error or "")

    scan = FakeEngine("Scan Pipeline (premium)", supports_ocr=True)
    blocked, _ = _run(tmp_path, [engine, scan], {"engine": "scan-pipeline"})
    assert blocked.state is JobState.FAILED and "scan-pipeline" in (blocked.error or "")
    assert scan.calls == []

    docling = FakeEngine("Docling", supports_ocr=True)
    narrowed, _ = _run(
        tmp_path, [engine, docling], {"engine": "docling"}, allowed_engines=["pymupdf4llm"]
    )
    assert narrowed.state is JobState.FAILED and docling.calls == []

    missing, _ = _run(tmp_path, [FakeEngine(available=False)], {"engine": "pymupdf4llm"})
    assert missing.state is JobState.FAILED and "dostępny" in (missing.error or "")
    assert engine.calls == []


def test_brak_pliku_pusty_wynik_i_blad_silnika_sa_bledami_zadania(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    runner = ConversionRunner(
        tmp_path / "wyniki",
        engines=lambda: [
            FakeEngine("PyMuPDF4LLM", markdown="   "),
            FakeEngine("Docling", error=RuntimeError("model padł")),
        ],
    )
    gone = store.enqueue(tmp_path / "nie-ma.pdf", {"engine": "pymupdf4llm"})
    empty = store.enqueue(_pdf(tmp_path), {"engine": "pymupdf4llm"})
    allowed = store.enqueue(_pdf(tmp_path), {"engine": "pymupdf4llm", "allow_empty": True})
    broken = store.enqueue(_pdf(tmp_path), {"engine": "docling"})
    with Worker(store, runner, engine_of=runner.engine_key) as worker:
        while worker.run_once() is not None:
            pass

    state = {job.id: job for job in store.list()}
    assert state[gone.id].state is JobState.FAILED
    assert "nie istnieje" in (state[gone.id].error or "")
    assert state[empty.id].state is JobState.FAILED
    assert "empty_output" in (state[empty.id].error or "")
    assert not (tmp_path / "wyniki" / empty.id).exists()
    assert state[allowed.id].state is JobState.DONE
    assert state[allowed.id].output_paths == (tmp_path / "wyniki" / allowed.id / "raport.md",)
    assert state[broken.id].state is JobState.FAILED
    assert "model padł" in (state[broken.id].error or "")


def test_anulowanie_trafia_do_silnika_ktory_je_obsluguje_i_konczy_jako_anulowane(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"

    class Cancellable(FakeEngine):
        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            should_cancel = cast("Callable[[], bool]", kwargs["should_cancel"])
            assert not should_cancel()
            for job in JobStore(db).list():
                JobStore(db).cancel(job.id)  # prośba z zewnątrz w trakcie konwersji
            if should_cancel():
                raise ConversionCancelled("anulowano po stronie 1")
            return super().convert(pdf_path, **kwargs)

    engine = Cancellable("VLM Endpoint", supports_ocr=True, accepts_should_cancel=True)
    job, _ = _run(tmp_path, [engine], {"engine": "vlm-endpoint", "lang": "pol"})
    assert job.state is JobState.CANCELLED and job.output_paths == ()
    assert not (tmp_path / "wyniki" / job.id).exists()

    plain = FakeEngine("PyMuPDF4LLM")
    _run(tmp_path, [plain], {"engine": "pymupdf4llm"})
    assert "should_cancel" not in plain.calls[0][1]


def test_wykonanie_nie_uzywa_llm_ani_historii_uzytkownika(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.core import converter as converter_module

    seen: dict[str, object] = {}
    original = converter_module.Converter.convert

    def spy(self: object, pdf_path: str, engine: object, **kwargs: object) -> ConversionResult:
        seen.update(kwargs)
        return original(self, pdf_path, engine, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(converter_module.Converter, "convert", spy)
    job, _ = _run(tmp_path, [FakeEngine()], {"engine": "pymupdf4llm"})

    assert job.state is JobState.DONE
    assert seen.get("llm") is None and seen.get("password") is None
    assert seen["record_history"] is False


def test_katalog_wynikow_nie_wychodzi_poza_katalog_zadania(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.sqlite3")
    weird = tmp_path / "..pdf"
    weird.write_bytes(b"%PDF-1.4")
    job = store.enqueue(weird, {"engine": "pymupdf4llm"})
    runner = ConversionRunner(tmp_path / "wyniki", engines=lambda: [FakeEngine()])
    with Worker(store, runner, engine_of=runner.engine_key) as worker:
        done = worker.run_once()
    assert done is not None and done.state is JobState.DONE
    root = (tmp_path / "wyniki" / job.id).resolve()
    assert all(path.resolve().parent == root for path in done.output_paths)


def test_import_uslugi_nie_laduje_silnikow_gui_ani_cli(tmp_path: Path) -> None:
    code = (
        "import sys, os\n"
        "import pdf2md.service\n"
        "from pdf2md.service import ConversionRunner, Worker, CommandGate\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in "
        "{'PySide6', 'click', 'rich', 'chodzkos_gui_kit', 'pymupdf', 'docling', 'marker'} "
        "or m.startswith(('pdf2md.gui', 'pdf2md.cli', 'pdf2md.engines', 'pdf2md.llm'))]\n"
        "assert not bad, bad\n"
        "assert os.listdir('.') == [], os.listdir('.')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr


def test_modul_wykonania_nie_importuje_gui_ani_cli_takze_po_konwersji(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)
    code = (
        "import sys\n"
        "from pdf2md.service import ConversionRunner, JobStore, Worker\n"
        "store = JobStore(sys.argv[1])\n"
        "job = store.enqueue(sys.argv[2], {'engine': 'nie-ma-takiego'})\n"
        "runner = ConversionRunner(sys.argv[3])\n"
        "with Worker(store, runner, engine_of=runner.engine_key) as worker:\n"
        "    done = worker.run_once()\n"
        "assert done.state.value == 'failed', done\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in {'PySide6', 'click', "
        "'chodzkos_gui_kit'} or m.startswith(('pdf2md.gui', 'pdf2md.cli'))]\n"
        "assert not bad, bad\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "j.sqlite3"), str(pdf), str(tmp_path / "o")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


# ── Katalog roboczy klienta, operatora i wykonawcy ─────────────────────────────────────────


class ReadingEngine(FakeEngine):
    """Atrapa, która bierze treść z faktycznie otwartego pliku wejściowego."""

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        self.calls.append((pdf_path, dict(kwargs)))
        text = PdfReader(pdf_path).pages[0].extract_text()
        return ConversionResult(markdown=text, engine_used=self.name, pages=1)


def _copy_pdf(directory: Path, fixture: str) -> None:
    directory.mkdir()
    source = Path(__file__).resolve().parents[1] / "fixtures" / fixture
    (directory / "raport.pdf").write_bytes(source.read_bytes())


def test_sciezki_wzgledne_znacza_katalog_klienta_i_operatora_nie_wykonawcy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_dir, operator_dir, worker_dir = (
        tmp_path / name for name in ("klient", "operator", "wykonawca")
    )
    operator_dir.mkdir()
    _copy_pdf(client_dir, "test_text_1page.pdf")
    _copy_pdf(worker_dir, "test_text.pdf")  # ta sama nazwa, inna treść pierwszej strony
    db = tmp_path / "jobs.sqlite3"
    engine = ReadingEngine()

    monkeypatch.chdir(client_dir)
    job = JobStore(db).enqueue("raport.pdf", {"engine": "pymupdf4llm"})

    monkeypatch.chdir(operator_dir)
    runner = ConversionRunner("wyniki", engines=lambda: [engine])

    monkeypatch.chdir(worker_dir)
    with Worker(JobStore(db), runner, engine_of=runner.engine_key) as worker:
        finished = worker.run_once()
    assert finished is not None and finished.id == job.id

    monkeypatch.chdir(client_dir)  # klient czyta wynik u siebie, wyłącznie przez dane z bazy
    stored = JobStore(db).get(job.id)
    assert stored is not None and stored.state is JobState.DONE and stored.error is None
    markdown = stored.output_paths[0]
    assert markdown.is_absolute() and markdown.is_file()
    content = markdown.read_text(encoding="utf-8")
    assert "Gillan z opactwa Norstead" in content
    assert "Rok Jednorożca" not in content
    assert stored.output_paths == (operator_dir / "wyniki" / job.id / "raport.md",)
    assert stored.input_path == client_dir / "raport.pdf"
    assert engine.calls == [(str(client_dir / "raport.pdf"), {})]
    assert not (worker_dir / "wyniki").exists() and not (client_dir / "wyniki").exists()


def test_stara_sciezka_wzgledna_z_bazy_nie_jest_dopasowywana_do_katalogu_wykonawcy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    worker_dir = tmp_path / "wykonawca"
    _copy_pdf(worker_dir, "test_text.pdf")
    db = tmp_path / "jobs.sqlite3"
    store = JobStore(db)
    job = store.enqueue(tmp_path / "raport.pdf", {"engine": "pymupdf4llm"})
    conn = sqlite3.connect(db)  # wiersz sprzed kotwiczenia: nie wiadomo, czyj to był katalog
    conn.execute("UPDATE jobs SET input_path = 'raport.pdf' WHERE id = ?", (job.id,))
    conn.commit()
    conn.close()
    engine = ReadingEngine()
    runner = ConversionRunner(tmp_path / "wyniki", engines=lambda: [engine])

    monkeypatch.chdir(worker_dir)
    with Worker(store, runner, engine_of=runner.engine_key) as worker:
        finished = worker.run_once()

    assert finished is not None and finished.state is JobState.FAILED
    assert finished.error is not None and "względna" in finished.error
    assert finished.input_path == Path("raport.pdf")  # odczyt niczego nie dopisuje
    assert finished.output_paths == () and engine.calls == []
    assert not (tmp_path / "wyniki" / job.id).exists()
