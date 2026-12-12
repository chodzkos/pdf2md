"""Maskowanie sekretów (E02): hasło PDF nie wycieka żadnym produktem konwersji.

Krótkie, fikcyjne hasło (poniżej dawnego progu 4 znaków) trafia do komunikatu wyjątku
silnika-atrapy. Sprawdzamy JSON, stderr (w tym dziennik loguru), plik logu i zapisaną
historię — w prawdziwym procesie CLI oraz przez API `Converter`. Bez sieci, GPU i modeli.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from loguru import logger

from pdf2md.core import history as conversion_history
from pdf2md.core.compare import compare_engines
from pdf2md.core.converter import Converter
from pdf2md.engines.base import ConversionEngine, ConversionResult

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TEXT_PDF = FIXTURES / "test_text_1page.pdf"

#: Fikcyjne hasło krótsze niż dawny próg maskowania (4 znaki).
SECRET = "Qz7"

DRIVER = r"""
import os
import sys

from loguru import logger

from pdf2md.cli import main as cli_main
from pdf2md.core.registry import engine_registry
from pdf2md.engines.base import ConversionEngine, ConversionResult

SECRET = os.environ["E02_SECRET"]


class LeakyEngine(ConversionEngine):
    name = "Leaky"
    description = "atrapa zdradzająca hasło w wyjątku"
    supports_ocr = False
    supports_llm = False

    def is_available(self):
        return True

    def convert(self, pdf_path, **kwargs):
        mode = os.environ.get("E02_MODE", "runtime")
        if mode == "warning":
            return ConversionResult(
                markdown="# ok\n",
                engine_used=self.name,
                pages=1,
                warnings=[f"ostrzeżenie silnika z hasłem {SECRET}"],
            )
        try:
            raise ValueError(f"przyczyna z hasłem {SECRET}")
        except ValueError as cause:
            logger.exception(f"Silnik loguje wyjątek z hasłem {SECRET}")
            if mode == "unexpected":
                raise KeyError(f"nieoczekiwany wyjątek z hasłem {SECRET}") from cause
            raise RuntimeError(f"złe hasło {SECRET} dla pliku") from cause


engine_registry.register(LeakyEngine())
code = cli_main.cli.main(sys.argv[1:], prog_name="pdf2md", standalone_mode=False)
sys.exit(code or 0)
"""

STANDALONE_DRIVER = DRIVER.replace(
    'code = cli_main.cli.main(sys.argv[1:], prog_name="pdf2md", standalone_mode=False)\n'
    "sys.exit(code or 0)",
    'cli_main.cli.main(sys.argv[1:], prog_name="pdf2md")',
)


def _run_cli(
    tmp_path: Path, *args: str, driver_source: str = DRIVER, **env_overrides: str
) -> subprocess.CompletedProcess[bytes]:
    driver = tmp_path / "driver.py"
    driver.write_text(driver_source, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.endswith("_API_KEY") and not key.startswith("PDF2MD_")
    }
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "PDF2MD_HISTORY_DB": str(tmp_path / "history.db"),
            "PYTHONIOENCODING": "utf-8",
            "E02_SECRET": SECRET,
        }
    )
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(driver), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )


def _pdf(tmp_path: Path) -> Path:
    assert SECRET not in str(tmp_path)  # ścieżka testu nie może sama zawierać „hasła"
    target = tmp_path / "tekst.pdf"
    target.write_bytes(TEXT_PDF.read_bytes())
    return target


def _history_rows(db: Path) -> list[tuple[str, str]]:
    with sqlite3.connect(db) as connection:
        rows = connection.execute("SELECT status, error_msg FROM conversions").fetchall()
    connection.close()
    return [(str(status), str(message)) for status, message in rows]


def _assert_no_secret_on_disk(tmp_path: Path) -> None:
    """Plik logu (`logs/pdf2md.log`) i wyniki nie zawierają hasła."""
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.suffix in {".log", ".md"}:
            assert SECRET not in path.read_text(encoding="utf-8", errors="replace"), path


@pytest.mark.parametrize("password_args", [("--password", SECRET), (f"--password={SECRET}",)])
@pytest.mark.parametrize("mode", ["runtime", "unexpected"])
def test_short_password_in_engine_exception_is_redacted_in_json_stderr_and_history(
    tmp_path: Path, password_args: tuple[str, ...], mode: str
) -> None:
    pdf = _pdf(tmp_path)

    proc = _run_cli(
        tmp_path, "convert", str(pdf), "--engine", "leaky", "--json", *password_args, E02_MODE=mode
    )

    assert proc.returncode == 1
    stdout = proc.stdout.decode("ascii")
    stderr = proc.stderr.decode("utf-8", "replace")
    payload = json.loads(stdout)
    # JSON
    assert SECRET not in stdout
    error = payload["data"]["files"][0]["error"]
    assert error["code"] == ("engine_error" if mode == "runtime" else "internal_error")
    assert "***" in error["message"]
    # stderr: komunikat błędu, dziennik loguru i ślad wyjątku (łącznie z przyczyną)
    assert SECRET not in stderr
    assert "***" in stderr
    assert "Silnik loguje wyjątek z hasłem ***" in stderr
    assert "przyczyna z hasłem ***" in stderr
    # historia
    rows = _history_rows(tmp_path / "history.db")
    assert [status for status, _ in rows] == ["error"]
    assert SECRET not in rows[0][1]
    assert "***" in rows[0][1]
    _assert_no_secret_on_disk(tmp_path)


def test_short_password_is_redacted_in_text_mode_too(tmp_path: Path) -> None:
    """Bez `--json`: panele Rich, końcowe `Error:` Clicka i historia też są zamaskowane."""
    pdf = _pdf(tmp_path)

    proc = _run_cli(
        tmp_path,
        "convert",
        str(pdf),
        "--engine",
        "leaky",
        "--password",
        SECRET,
        driver_source=STANDALONE_DRIVER,
    )

    assert proc.returncode == 1
    combined = proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")
    assert SECRET not in combined
    assert "***" in combined
    rows = _history_rows(tmp_path / "history.db")
    assert [status for status, _ in rows] == ["error"]
    assert SECRET not in rows[0][1]
    _assert_no_secret_on_disk(tmp_path)


def test_short_password_in_engine_warning_is_redacted_in_json(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)

    proc = _run_cli(
        tmp_path,
        "convert",
        str(pdf),
        "--engine",
        "leaky",
        "--json",
        "--password",
        SECRET,
        E02_MODE="warning",
    )

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    stdout = proc.stdout.decode("ascii")
    assert SECRET not in stdout
    assert json.loads(stdout)["data"]["files"][0]["warnings"] == [
        "ostrzeżenie silnika z hasłem ***"
    ]


# --- API (bez CLI) ---------------------------------------------------------------------


class _LeakyEngine(ConversionEngine):
    name = "LeakyApi"
    description = "atrapa"
    supports_ocr = False
    supports_llm = False

    def __init__(self, *, warn_only: bool = False) -> None:
        self._warn_only = warn_only

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        if self._warn_only:
            return ConversionResult(
                markdown="# ok\n", engine_used=self.name, pages=1, warnings=[f"uwaga {SECRET}"]
            )
        logger.error(f"silnik loguje hasło {SECRET}")
        try:
            raise ValueError(f"przyczyna {SECRET}")
        except ValueError as cause:
            raise RuntimeError(f"złe hasło {SECRET}") from cause


@pytest.fixture
def history_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "history.db"
    monkeypatch.setenv("PDF2MD_HISTORY_DB", str(db))
    return db


@pytest.fixture
def log_lines() -> list[str]:
    """Dziennik loguru skonfigurowany jak w aplikacji (`setup_logging`) + sink testowy."""
    from pdf2md.utils.logging import setup_logging

    lines: list[str] = []
    setup_logging(log_dir=None, to_file=False)
    logger.remove()
    sink_id = logger.add(lines.append, format="{message}\n{exception}", level="DEBUG")
    yield lines
    logger.remove(sink_id)
    logger.configure(patcher=None)


def test_converter_api_redacts_short_password_everywhere(
    tmp_path: Path, history_db: Path, log_lines: list[str]
) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")

    with pytest.raises(RuntimeError) as excinfo:
        Converter().convert(str(pdf), _LeakyEngine(), password=SECRET)

    assert str(excinfo.value) == "złe hasło ***"
    assert str(excinfo.value.__cause__) == "przyczyna ***"
    assert SECRET not in "".join(log_lines)
    assert "silnik loguje hasło ***" in "".join(log_lines)
    entry = conversion_history.list_recent(limit=1)[0]
    assert entry.status == "error"
    assert entry.error_msg == "złe hasło ***"
    assert history_db.is_file()


def test_converter_api_redacts_password_in_result_warnings(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")

    result = Converter().convert(
        str(pdf), _LeakyEngine(warn_only=True), password=SECRET, record_history=False
    )

    assert result.warnings == ["uwaga ***"]
    assert result.markdown == "# ok\n"  # treść dokumentu nie jest redagowana


def test_compare_engines_redacts_active_secrets_in_error(tmp_path: Path) -> None:
    from pdf2md.core.redaction import secret_scope

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")

    with secret_scope([SECRET]):
        results = compare_engines(pdf, [_LeakyEngine()], tmp_path / "out")

    assert results[0].status == "error"
    assert results[0].error == "złe hasło ***"


def test_redact_text_has_no_length_threshold() -> None:
    from pdf2md.core.redaction import active_secrets, redact_text, secret_scope

    assert redact_text("hasło a1 i a1b", ["a1"]) == "hasło *** i ***b"
    assert redact_text("pin 7", ["7"]) == "pin ***"
    assert redact_text("abcd abc", ["abc", "abcd"]) == "*** ***"  # dłuższy sekret najpierw
    assert redact_text("bez zmian", ["", None]) == "bez zmian"  # type: ignore[list-item]
    assert active_secrets() == ()
    with secret_scope(["x"]):
        with secret_scope(["yz", ""]):
            assert set(active_secrets()) == {"x", "yz"}
            assert redact_text("x yz") == "*** ***"
        assert active_secrets() == ("x",)
    assert active_secrets() == ()


def test_cli_json_redaction_has_no_length_threshold() -> None:
    from pdf2md.cli.json_output import redact

    document = {"error": {"code": "x", "message": "hasło ab!"}, "data": {"warnings": ["ab"]}}

    assert redact(document, ["ab"]) == {
        "error": {"code": "x", "message": "hasło ***!"},
        "data": {"warnings": ["***"]},
    }


def test_core_redaction_does_not_import_cli() -> None:
    code = (
        "import sys; import pdf2md.core.redaction, pdf2md.core.converter, pdf2md.core.compare; "
        "leaked = sorted(m for m in sys.modules if m.startswith('pdf2md.cli')); "
        "assert not leaked, leaked"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
