"""E13 — `pdf2md ocr-pdf`: PDF z warstwą tekstu przez OCRmyPDF.

OCRmyPDF i Tesseract są tu atrapami (moduł w ``sys.modules``, sonda Tesseracta podmieniona),
więc testy nie potrzebują dodatku `ocr-pdf` ani programów systemowych. Prawdziwy przebieg
sprawdza ``tests/integration/test_ocr_pdf.py`` (zadanie CI „OCR-PDF”).
"""

from __future__ import annotations

import os
import shutil
import sys
import tomllib
import types
from pathlib import Path
from typing import Any

import pypdf
import pytest
import yaml
from click.testing import CliRunner

from pdf2md.cli.main import cli
from pdf2md.core import ocr_pdf
from pdf2md.core.ocr_pdf import OcrPdfError, run_ocr_pdf
from pdf2md.core.staging import STAGE_PREFIX

ROOT = Path(__file__).resolve().parents[2]
OLD_OUTPUT = b"%PDF-1.4 poprzedni wynik, ktory ma przetrwac blad\n"


def _write_pdf(path: Path, pages: int = 2) -> Path:
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


class FakeOcr:
    """Atrapa ``ocrmypdf.ocr``: zapisuje wywołania i tworzy (albo psuje) plik wyniku."""

    def __init__(
        self,
        *,
        raises: BaseException | None = None,
        pages: int | None = None,
        write: bool = True,
        returns: Any = 0,
    ) -> None:
        self.calls: list[tuple[Path, Path, dict[str, Any]]] = []
        self.raises = raises
        self.pages = pages
        self.write = write
        self.returns = returns

    def __call__(self, input_file: Any, output_file: Any, **kwargs: Any) -> Any:
        source, target = Path(input_file), Path(output_file)
        self.calls.append((source, target, kwargs))
        if self.write:
            if self.pages is None:
                shutil.copyfile(source, target)
            else:
                _write_pdf(target, self.pages)
        if self.raises is not None:
            # Jak prawdziwy program: wyjątek już po zapisaniu części wyniku.
            raise self.raises
        return self.returns


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeOcr) -> FakeOcr:
    module = types.ModuleType("ocrmypdf")
    module.ocr = fake  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ocrmypdf", module)
    return fake


def _tesseract(monkeypatch: pytest.MonkeyPatch, *languages: str, available: bool = True) -> None:
    monkeypatch.setattr(
        ocr_pdf,
        "check_tesseract",
        lambda: {"available": available, "version": "5.3.0", "languages": list(languages)},
    )


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> FakeOcr:
    """Środowisko kompletne: atrapa OCRmyPDF i Tesseract z `pol` i `eng`."""
    _tesseract(monkeypatch, "eng", "osd", "pol")
    return _install(monkeypatch, FakeOcr())


def _stage_leftovers(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.startswith(STAGE_PREFIX))


# ── Przebieg udany ──────────────────────────────────────────────────────────────


def test_writes_output_through_staging_and_keeps_input(ready: FakeOcr, tmp_path: Path) -> None:
    source = _write_pdf(tmp_path / "skan.pdf", pages=3)
    before = source.read_bytes()
    target = tmp_path / "wynik" / "skan-ocr.pdf"

    result = run_ocr_pdf(source, target)

    assert result.pages == 3
    assert result.output == target
    assert len(pypdf.PdfReader(target).pages) == 3
    assert source.read_bytes() == before
    ((called_source, staged, _),) = ready.calls
    assert called_source == source
    # OCRmyPDF pisze do pliku tymczasowego obok celu, nigdy wprost do celu.
    assert staged != target
    assert staged.parent.parent == target.parent
    assert staged.parent.name.startswith(STAGE_PREFIX)
    assert _stage_leftovers(target.parent) == []


def test_default_language_is_polish_and_english(ready: FakeOcr, tmp_path: Path) -> None:
    run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "b.pdf")

    assert ready.calls[0][2]["language"] == ["pol", "eng"]


def test_pages_with_text_are_skipped_not_rasterized(ready: FakeOcr, tmp_path: Path) -> None:
    """`skip_text`: strony z tekstem przechodzą bez OCR i bez ponownej rasteryzacji.

    `output_type="pdf"` wyłącza konwersję całego pliku do PDF/A, a brak `force_ocr`,
    `redo_ocr`, `deskew`, `clean_final` i `remove_background` — każdą zmianę obrazu stron.
    """
    run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "b.pdf", lang="pol")

    kwargs = ready.calls[0][2]
    assert kwargs["skip_text"] is True
    assert kwargs["output_type"] == "pdf"
    assert kwargs["language"] == ["pol"]
    assert kwargs["progress_bar"] is False
    forbidden = {"force_ocr", "redo_ocr", "deskew", "clean", "clean_final", "remove_background"}
    assert not forbidden & set(kwargs)


def test_existing_output_is_replaced_only_after_success(ready: FakeOcr, tmp_path: Path) -> None:
    source = _write_pdf(tmp_path / "a.pdf")
    target = tmp_path / "b.pdf"
    target.write_bytes(OLD_OUTPUT)

    run_ocr_pdf(source, target)

    assert target.read_bytes() == source.read_bytes()


# ── Wejście nigdy nie jest nadpisywane ──────────────────────────────────────────


def _assert_refused(source: Path, target: Path, fake: FakeOcr) -> None:
    before = source.read_bytes()
    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(source, target)
    assert caught.value.code == "same_file"
    assert caught.value.usage is True
    assert "nie zostało zmienione" in caught.value.message
    assert fake.calls == []
    assert source.read_bytes() == before
    assert _stage_leftovers(source.parent) == []


def test_refuses_output_equal_to_input(ready: FakeOcr, tmp_path: Path) -> None:
    source = _write_pdf(tmp_path / "a.pdf")

    _assert_refused(source, source, ready)


def test_refuses_output_given_as_other_spelling_of_input(ready: FakeOcr, tmp_path: Path) -> None:
    source = _write_pdf(tmp_path / "a.pdf")
    (tmp_path / "sub").mkdir()

    _assert_refused(source, tmp_path / "sub" / ".." / "a.pdf", ready)


def test_refuses_output_that_is_symlink_to_input(ready: FakeOcr, tmp_path: Path) -> None:
    source = _write_pdf(tmp_path / "a.pdf")
    alias = tmp_path / "alias.pdf"
    try:
        alias.symlink_to(source)
    except OSError:
        pytest.skip("system plików bez dowiązań symbolicznych")

    _assert_refused(source, alias, ready)
    assert alias.is_symlink()


def test_refuses_input_given_through_symlinked_directory(ready: FakeOcr, tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    source = _write_pdf(real / "a.pdf")
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("system plików bez dowiązań symbolicznych")

    _assert_refused(link / "a.pdf", source, ready)


def test_refuses_output_that_is_hardlink_of_input(ready: FakeOcr, tmp_path: Path) -> None:
    source = _write_pdf(tmp_path / "a.pdf")
    twin = tmp_path / "twin.pdf"
    try:
        os.link(source, twin)
    except OSError:
        pytest.skip("system plików bez twardych dowiązań")

    _assert_refused(source, twin, ready)
    assert os.path.samefile(source, twin)


# ── Błąd zostawia poprzedni wynik bajt w bajt ───────────────────────────────────


class MissingDependencyError(Exception):
    """Nazwa jak w ``ocrmypdf.exceptions`` — adapter rozpoznaje wyjątki po nazwie klasy."""


class EncryptedPdfError(Exception):
    pass


class DigitalSignatureError(Exception):
    pass


@pytest.mark.parametrize(
    ("fake", "code", "fragment"),
    [
        (FakeOcr(raises=RuntimeError("bum")), "ocr_failed", "OCRmyPDF nie utworzył"),
        (
            FakeOcr(raises=MissingDependencyError("gs not found")),
            "missing_program",
            "Brakuje programu",
        ),
        (FakeOcr(raises=EncryptedPdfError("x")), "encrypted_pdf", "zaszyfrowany"),
        (FakeOcr(raises=DigitalSignatureError("x")), "signed_pdf", "podpis"),
        (FakeOcr(pages=5), "page_count_mismatch", "liczbę stron"),
        (FakeOcr(write=False), "output_write_failed", "Nie udało się zapisać"),
        (FakeOcr(returns=2), "ocr_failed", "kodem 2"),
    ],
    ids=["wyjatek", "brak-programu", "szyfrowany", "podpis", "strony", "brak-pliku", "kod"],
)
def test_failure_keeps_previous_output_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake: FakeOcr, code: str, fragment: str
) -> None:
    _tesseract(monkeypatch, "pol", "eng")
    fake.calls.clear()
    _install(monkeypatch, fake)
    source = _write_pdf(tmp_path / "a.pdf")
    before = source.read_bytes()
    target = tmp_path / "b.pdf"
    target.write_bytes(OLD_OUTPUT)

    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(source, target)

    assert caught.value.code == code
    assert fragment in caught.value.message
    assert target.read_bytes() == OLD_OUTPUT
    assert source.read_bytes() == before
    assert len(fake.calls) == 1
    assert _stage_leftovers(tmp_path) == []


def test_failure_without_previous_output_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _tesseract(monkeypatch, "pol", "eng")
    _install(monkeypatch, FakeOcr(raises=RuntimeError("bum")))
    source = _write_pdf(tmp_path / "a.pdf")

    with pytest.raises(OcrPdfError):
        run_ocr_pdf(source, tmp_path / "b.pdf")

    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.pdf"]


def test_interrupt_keeps_previous_output_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _tesseract(monkeypatch, "pol", "eng")
    _install(monkeypatch, FakeOcr(raises=KeyboardInterrupt()))
    target = tmp_path / "b.pdf"
    target.write_bytes(OLD_OUTPUT)

    with pytest.raises(KeyboardInterrupt):
        run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), target)

    assert target.read_bytes() == OLD_OUTPUT
    assert _stage_leftovers(tmp_path) == []


# ── Środowisko i argumenty: czytelne komunikaty po polsku ───────────────────────


def test_missing_extra_names_install_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _tesseract(monkeypatch, "pol", "eng")
    monkeypatch.setitem(sys.modules, "ocrmypdf", None)  # import → ImportError

    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "b.pdf")

    assert caught.value.code == "ocr_pdf_not_installed"
    assert caught.value.usage is False
    assert "uv sync --extra ocr-pdf" in caught.value.message
    assert not (tmp_path / "b.pdf").exists()


def test_missing_tesseract_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = _install(monkeypatch, FakeOcr())
    _tesseract(monkeypatch, available=False)

    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "b.pdf")

    assert caught.value.code == "tesseract_missing"
    assert "Nie znaleziono programu Tesseract" in caught.value.message
    assert "tesseract-ocr-pol" in caught.value.message
    assert fake.calls == []


def test_missing_polish_language_pack_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _install(monkeypatch, FakeOcr())
    _tesseract(monkeypatch, "eng", "osd")

    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "b.pdf")

    assert caught.value.code == "language_missing"
    assert "Brak danych języka Tesseracta: pol" in caught.value.message
    assert "tesseract-ocr-pol" in caught.value.message
    assert "eng" not in caught.value.message.split("Zainstalowane:")[0]
    assert fake.calls == []


@pytest.mark.parametrize("lang", ["", "+", "pol+", "pol eng", "pol;rm", "-pol", "../pol"])
def test_invalid_language_is_usage_error(ready: FakeOcr, tmp_path: Path, lang: str) -> None:
    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "b.pdf", lang=lang)

    assert caught.value.code == "invalid_language"
    assert caught.value.usage is True
    assert ready.calls == []


def test_duplicate_languages_are_passed_once(ready: FakeOcr, tmp_path: Path) -> None:
    run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "b.pdf", lang="pol+eng+pol")

    assert ready.calls[0][2]["language"] == ["pol", "eng"]


def test_missing_input_is_usage_error(ready: FakeOcr, tmp_path: Path) -> None:
    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(tmp_path / "brak.pdf", tmp_path / "b.pdf")

    assert caught.value.code == "file_not_found"
    assert caught.value.usage is True


def test_input_that_is_not_a_pdf_is_rejected(ready: FakeOcr, tmp_path: Path) -> None:
    source = tmp_path / "a.pdf"
    source.write_bytes(b"to nie jest PDF")

    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(source, tmp_path / "b.pdf")

    assert caught.value.code == "invalid_input"
    assert ready.calls == []
    assert not (tmp_path / "b.pdf").exists()


def test_encrypted_input_is_rejected_before_ocr(ready: FakeOcr, tmp_path: Path) -> None:
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("haslo")
    source = tmp_path / "a.pdf"
    with source.open("wb") as handle:
        writer.write(handle)

    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(source, tmp_path / "b.pdf")

    assert caught.value.code == "encrypted_pdf"
    assert ready.calls == []


def test_output_directory_is_rejected(ready: FakeOcr, tmp_path: Path) -> None:
    (tmp_path / "katalog").mkdir()

    with pytest.raises(OcrPdfError) as caught:
        run_ocr_pdf(_write_pdf(tmp_path / "a.pdf"), tmp_path / "katalog")

    assert caught.value.code == "output_is_directory"
    assert caught.value.usage is True
    assert ready.calls == []


# ── CLI ─────────────────────────────────────────────────────────────────────────


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False, **_: None)
    return tmp_path


def test_cli_creates_output_and_reports_pages(ready: FakeOcr, cli_env: Path) -> None:
    source = _write_pdf(cli_env / "a.pdf", pages=2)
    target = cli_env / "b.pdf"

    result = CliRunner().invoke(cli, ["ocr-pdf", str(source), "-o", str(target)])

    assert result.exit_code == 0, result.output
    assert "Zapisano" in result.output and "2" in result.output
    assert target.is_file()
    assert ready.calls[0][2]["language"] == ["pol", "eng"]


def test_cli_passes_lang(ready: FakeOcr, cli_env: Path) -> None:
    source = _write_pdf(cli_env / "a.pdf")

    result = CliRunner().invoke(
        cli, ["ocr-pdf", str(source), "--output", str(cli_env / "b.pdf"), "--lang", "eng"]
    )

    assert result.exit_code == 0, result.output
    assert ready.calls[0][2]["language"] == ["eng"]


def test_cli_requires_output(ready: FakeOcr, cli_env: Path) -> None:
    result = CliRunner().invoke(cli, ["ocr-pdf", str(_write_pdf(cli_env / "a.pdf"))])

    assert result.exit_code == 2
    assert ready.calls == []


def test_cli_same_file_is_usage_error_without_traceback(ready: FakeOcr, cli_env: Path) -> None:
    source = _write_pdf(cli_env / "a.pdf")
    before = source.read_bytes()

    result = CliRunner().invoke(cli, ["ocr-pdf", str(source), "-o", str(source)])

    assert result.exit_code == 2
    assert "Error:" in result.output and "ten sam plik" in result.output
    assert "Traceback" not in result.output
    assert source.read_bytes() == before


def test_cli_environment_error_exits_one(monkeypatch: pytest.MonkeyPatch, cli_env: Path) -> None:
    _tesseract(monkeypatch, "eng")
    _install(monkeypatch, FakeOcr())

    result = CliRunner().invoke(
        cli, ["ocr-pdf", str(_write_pdf(cli_env / "a.pdf")), "-o", str(cli_env / "b.pdf")]
    )

    assert result.exit_code == 1
    assert "Brak danych języka Tesseracta: pol" in result.output
    assert not (cli_env / "b.pdf").exists()


def test_cli_help_is_listed() -> None:
    result = CliRunner().invoke(cli, ["--help"])

    assert "ocr-pdf" in result.output


# ── doctor ──────────────────────────────────────────────────────────────────────


def _doctor(monkeypatch: pytest.MonkeyPatch, languages: list[str], version: str | None) -> str:
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False, **_: None)
    monkeypatch.setattr("pdf2md.cli.main.ocrmypdf_version", lambda: version)
    monkeypatch.setattr(
        "pdf2md.cli.main.check_all",
        lambda: {
            "system": {"os": "Linux", "platform": "Linux-test", "python": "3.12"},
            "gpu": {},
            "tesseract": {"available": bool(languages), "version": "5.3.0", "languages": languages},
            "poppler": False,
            "pandoc": False,
            "calibre": False,
            "ollama": {"available": False, "models": []},
        },
    )
    result = CliRunner().invoke(cli, ["doctor", "--plain"])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_doctor_reports_polish_pack_and_ocrmypdf(monkeypatch: pytest.MonkeyPatch) -> None:
    output = _doctor(monkeypatch, ["eng", "pol"], "17.13.0")

    assert "Tesseract — język polski (pol) │ ✅ tak" in output
    assert "OCRmyPDF (ocr-pdf) │ ✅ 17.13.0" in output


def test_doctor_reports_missing_polish_pack_and_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    output = _doctor(monkeypatch, ["eng"], None)

    assert "Tesseract — język polski (pol) │ ❌ brak" in output
    assert "tesseract-ocr-pol" in output
    assert "uv sync --extra ocr-pdf" in output


# ── Deklaracja dodatku i zadanie CI ─────────────────────────────────────────────


def test_extra_ocr_pdf_declares_ocrmypdf_only() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    (requirement,) = project["optional-dependencies"]["ocr-pdf"]
    assert requirement.startswith("ocrmypdf")
    assert not any("ocrmypdf" in dep for dep in project["dependencies"])


def test_ci_job_runs_real_acceptance_test_without_skipping() -> None:
    """Osobne zadanie na Ubuntu: `apt` instaluje programy i języki, a pominięcie testu to błąd."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    job = workflow["jobs"]["ocr-pdf"]
    assert job["runs-on"] == "ubuntu-latest"
    steps = job["steps"]
    runs = [str(step.get("run", "")) for step in steps]

    (apt,) = [run for run in runs if "apt-get install" in run]
    for package in ("tesseract-ocr", "tesseract-ocr-pol", "tesseract-ocr-eng", "ghostscript"):
        assert package in apt.split()
    assert any("uv sync --locked --extra ocr-pdf" in run for run in runs)

    (acceptance,) = [s for s in steps if "tests/integration/test_ocr_pdf.py" in str(s.get("run"))]
    assert acceptance["env"]["PDF2MD_EXPECT_OCR_PDF"] == "1"
    assert "-m integration" in acceptance["run"]
    # Instalacja programów przed testem, a test na zablokowanych zależnościach.
    assert runs.index(apt) < steps.index(acceptance)
    assert "--no-sync" in acceptance["run"]
