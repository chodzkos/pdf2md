"""Tryb `--json` w PRAWDZIWYM procesie (E02): deskryptor 1, procesy potomne, kodowanie stdout.

`CliRunner` podmienia `sys.stdout`, więc nie widzi zapisów omijających Pythona. Tu CLI działa
w osobnym interpreterze z atrapą silnika, która hałasuje na trzy sposoby: `print`,
`os.write(1, …)` i proces potomny dziedziczący stdout. Bez sieci, GPU i prawdziwych silników.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TEXT_PDF = FIXTURES / "test_text_1page.pdf"

#: Skrypt uruchamiany w izolowanym interpreterze: rejestruje atrapę i woła prawdziwe `cli`.
DRIVER = r"""
import os
import subprocess
import sys

from pdf2md.cli import main as cli_main
from pdf2md.core.registry import engine_registry
from pdf2md.engines.base import ConversionEngine, ConversionResult

cli_main.setup_logging = lambda verbose=False: None  # bez pliku logs/ w katalogu roboczym


def c_stdio_write(first, second):
    # Prawdziwe buforowane stdio biblioteki C (tak piszą natywne silniki): printf/fputs
    # na `stdout` z libc/CRT. Dane zostają w buforze C — nikt tu nie woła fflush.
    import ctypes

    if sys.platform == "win32":
        crt = ctypes.CDLL("ucrtbase")
        crt.__acrt_iob_func.restype = ctypes.c_void_p
        crt.fputs.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        crt.fputs(first, crt.__acrt_iob_func(1))
        crt.fputs(second, crt.__acrt_iob_func(1))
        return
    libc = ctypes.CDLL(None)
    libc.printf(first)
    symbol = "__stdoutp" if sys.platform == "darwin" else "stdout"
    libc.fputs.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
    libc.fputs(second, ctypes.c_void_p.in_dll(libc, symbol))


class NoisyEngine(ConversionEngine):
    name = "Noisy"
    description = "atrapa hałasująca na stdout"
    supports_ocr = False
    supports_llm = False

    def is_available(self):
        return True

    def convert(self, pdf_path, **kwargs):
        print("SZUM-PRINT zażółć gęślą jaźń ✓")
        sys.stdout.flush()
        os.write(1, b"SZUM-FD1\n")
        if os.environ.get("E02_CSTDIO") == "1":
            c_stdio_write(b"SZUM-C-PRINTF\n", b"SZUM-C-FPUTS\n")  # celowo BEZ fflush
        if os.environ.get("E02_CHILD") == "1":
            subprocess.run(
                [sys.executable, "-c", "print('SZUM-POTOMNY', flush=True)"], check=True
            )
        mode = os.environ.get("E02_MODE", "ok")
        if mode == "interrupt":
            raise KeyboardInterrupt
        if mode == "boom":
            raise RuntimeError("silnik padł — zażółć ✓")
        return ConversionResult(markdown="# Tytuł zażółć ✓\n", engine_used=self.name, pages=1)


engine_registry.register(NoisyEngine())
if os.environ.get("E02_PRE") == "1":
    # Zbuforowane PRZED komendą; bez LF, żeby nie zadziałało buforowanie wierszowe.
    c_stdio_write(b"PRZED-C-PRINTF;", b"PRZED-C-FPUTS;")
code = cli_main.cli.main(sys.argv[1:], prog_name="pdf2md", standalone_mode=False)
if os.environ.get("E02_AFTER") == "1":
    # Po komendzie deskryptor 1 i sys.stdout muszą znów wskazywać prawdziwy stdout.
    os.write(1, b"PO-FD1\n")
    print("PO-PRINT")
sys.exit(code or 0)
"""

#: Wyjście procesu potomnego jest przechwytywane także na Windows (SetStdHandle).
CAN_REDIRECT_CHILD = True


def _run_cli(
    tmp_path: Path, *args: str, encoding: str = "utf-8", **env_overrides: str
) -> subprocess.CompletedProcess[bytes]:
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER, encoding="utf-8")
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
            "PYTHONIOENCODING": encoding,
            "E02_CHILD": "1" if CAN_REDIRECT_CHILD else "0",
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


@pytest.mark.parametrize(
    "args",
    [
        ("list-profiles", "--json", "--version"),
        ("list-profiles", "--json", "--help=true"),
        ("--version=true", "list-profiles", "--json"),
        ("list-profiles", "--json", "--unknown", "--help"),
    ],
)
def test_json_for_click_usage_error(tmp_path: Path, args: tuple[str, ...]) -> None:

    exe = shutil.which("pdf2md", path=str(Path(sys.executable).parent))
    assert exe is not None
    invalid = subprocess.run([exe, *args], cwd=tmp_path, capture_output=True, timeout=30)
    assert invalid.returncode == 2
    doc = _document(invalid.stdout)
    assert doc["command"] == "list-profiles"
    assert doc["exit_code"] == 2
    assert doc["error"]["code"] == "usage_error"


def test_click_prints_version_and_help_as_text(tmp_path: Path) -> None:
    from pdf2md import __version__

    exe = shutil.which("pdf2md", path=str(Path(sys.executable).parent))
    assert exe is not None
    help_result = subprocess.run(
        [exe, "list-profiles", "--json", "--help"], cwd=tmp_path, capture_output=True, timeout=30
    )
    assert help_result.returncode == 0
    assert (
        help_result.stdout.splitlines()[0]
        == f"Usage: {Path(exe).name} list-profiles [OPTIONS]".encode()
    )
    assert b"--json" in help_result.stdout
    assert b"schema_version" not in help_result.stdout

    valid = subprocess.run([exe, "--version"], cwd=tmp_path, capture_output=True, timeout=30)
    assert valid.returncode == 0
    assert valid.stdout.decode().strip() == f"pdf2md, version {__version__}"


def _pdf(tmp_path: Path, name: str = "tekst.pdf") -> Path:
    target = tmp_path / name
    target.write_bytes(TEXT_PDF.read_bytes())
    return target


def _document(stdout: bytes) -> dict[str, Any]:
    """Cały stdout to dokładnie jeden dokument JSON w czystym ASCII."""
    text = stdout.decode("ascii")  # nie-ASCII na stdout = błąd kontraktu
    payload = json.loads(text)
    assert isinstance(payload, dict)
    return payload


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252", "ascii"])
def test_json_stdout_survives_fd_writes_child_process_and_narrow_encodings(
    tmp_path: Path, encoding: str
) -> None:
    pdf = _pdf(tmp_path)

    proc = _run_cli(
        tmp_path, "convert", str(pdf), "--engine", "noisy", "--verbose", "--json", encoding=encoding
    )

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    payload = _document(proc.stdout)
    assert payload["ok"] is True
    assert payload["command"] == "convert"
    assert payload["data"]["files"][0]["status"] == "ok"
    assert payload["data"]["files"][0]["output"] == str(tmp_path / "tekst.md")
    assert (tmp_path / "tekst.md").read_text(encoding="utf-8") == "# Tytuł zażółć ✓\n"
    # Hałas nie zginął — trafił na stderr.
    assert b"SZUM-PRINT" in proc.stderr
    assert b"SZUM-FD1" in proc.stderr
    if CAN_REDIRECT_CHILD:
        assert b"SZUM-POTOMNY" in proc.stderr


@pytest.mark.parametrize("encoding", ["cp1252", "ascii"])
def test_json_error_with_non_ascii_message_on_narrow_stdout(tmp_path: Path, encoding: str) -> None:
    pdf = _pdf(tmp_path, "zażółć.pdf")

    proc = _run_cli(
        tmp_path,
        "convert",
        str(pdf),
        "--engine",
        "noisy",
        "--json",
        encoding=encoding,
        E02_MODE="boom",
    )

    assert proc.returncode == 1
    payload = _document(proc.stdout)
    entry = payload["data"]["files"][0]
    assert entry["input"] == str(pdf)  # ścieżka z polskimi znakami wraca bez strat
    assert entry["error"] == {"code": "engine_error", "message": "silnik padł — zażółć ✓"}
    assert b"SZUM-FD1" in proc.stderr
    assert b"Traceback" not in proc.stderr  # brak UnicodeEncodeError na wąskim kodowaniu


def test_usage_error_in_real_process_is_single_json_document(tmp_path: Path) -> None:
    proc = _run_cli(tmp_path, "convert", "--json", encoding="cp1252")

    assert proc.returncode == 2
    payload = _document(proc.stdout)
    assert payload["error"]["code"] == "usage_error"
    assert b"Missing argument" in proc.stderr


def test_interrupt_in_real_process_emits_json_and_restores_stdout(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)

    proc = _run_cli(
        tmp_path,
        "convert",
        str(pdf),
        "--engine",
        "noisy",
        "--json",
        E02_MODE="interrupt",
        E02_AFTER="1",
    )

    assert proc.returncode == 1
    text = proc.stdout.decode("ascii")
    document, _, after = text.partition("PO-FD1")
    payload = json.loads(document)
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert payload["error"]["code"] == "interrupted"
    assert payload["data"] is None
    # Po przerwaniu deskryptor 1 i sys.stdout są przywrócone (finally).
    assert "PO-FD1" in text
    assert "PO-PRINT" in after
    assert b"Aborted!" in proc.stderr
    assert b"SZUM-FD1" in proc.stderr
    assert not (tmp_path / "tekst.md").exists()


def test_stdout_restored_after_successful_command(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)

    proc = _run_cli(tmp_path, "convert", str(pdf), "--engine", "noisy", "--json", E02_AFTER="1")

    assert proc.returncode == 0
    text = proc.stdout.decode("ascii")
    document, _, after = text.partition("PO-FD1")
    assert json.loads(document)["ok"] is True
    assert "PO-FD1" in text
    assert "PO-PRINT" in after
    assert "SZUM" not in text


def test_text_mode_in_real_process_keeps_stdout_untouched(tmp_path: Path) -> None:
    """Bez `--json` nic nie jest przekierowywane: hałas silnika zostaje na stdout."""
    pdf = _pdf(tmp_path)

    proc = _run_cli(tmp_path, "convert", str(pdf), "--engine", "noisy")

    assert proc.returncode == 0
    assert b"SZUM-FD1" in proc.stdout
    assert b"SZUM-PRINT" in proc.stdout
    assert b"schema_version" not in proc.stdout


@pytest.mark.parametrize("mode", ["ok", "boom", "interrupt"])
def test_buffered_c_stdio_noise_goes_to_stderr_not_after_json(tmp_path: Path, mode: str) -> None:
    """Bufor stdio C (printf/fputs bez fflush) musi zostać opróżniony, póki deskryptor 1
    prowadzi na stderr — inaczej biblioteka C wypluje go na stdout ZA dokumentem JSON."""
    pdf = _pdf(tmp_path)

    proc = _run_cli(
        tmp_path,
        "convert",
        str(pdf),
        "--engine",
        "noisy",
        "--json",
        E02_CSTDIO="1",
        E02_MODE=mode,
    )

    assert proc.returncode == (0 if mode == "ok" else 1)
    payload = _document(proc.stdout)  # json.loads CAŁEGO stdout
    assert payload["command"] == "convert"
    assert b"SZUM" not in proc.stdout
    assert b"SZUM-C-PRINTF" in proc.stderr
    assert b"SZUM-C-FPUTS" in proc.stderr


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="CRT Windows nie musi buforować stdout sprzed komendy — brak gwarancji",
)
def test_c_stdio_buffered_before_command_does_not_pollute_json_stdout(tmp_path: Path) -> None:
    """Dane, które biblioteka C zbuforowała PRZED komendą, nie mogą wyjść na stdout obok
    dokumentu JSON: zostają w buforze do przywrócenia deskryptora i trafiają na stderr."""
    pdf = _pdf(tmp_path)

    proc = _run_cli(tmp_path, "convert", str(pdf), "--engine", "noisy", "--json", E02_PRE="1")

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    payload = _document(proc.stdout)  # json.loads CAŁEGO stdout
    assert payload["ok"] is True
    assert b"PRZED-C" not in proc.stdout
    assert b"PRZED-C-PRINTF;PRZED-C-FPUTS;" in proc.stderr


@pytest.mark.parametrize("value", ["--help", "--version", "--"])
def test_option_value_resembling_flag_does_not_disable_json_mode(
    tmp_path: Path, value: str
) -> None:
    """`--llm-model WARTOŚĆ`: wartość opcji nie jest flagą — także gdy wygląda jak `--help`,
    `--version` albo separator `--`. Tryb maszynowy zostaje, hałas silnika idzie na stderr."""
    pdf = _pdf(tmp_path)

    proc = _run_cli(
        tmp_path, "convert", str(pdf), "--engine", "noisy", "--llm-model", value, "--json"
    )

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    payload = _document(proc.stdout)  # json.loads CAŁEGO stdout
    assert payload["command"] == "convert"
    assert payload["ok"] is True
    assert payload["data"]["files"][0]["status"] == "ok"
    assert b"SZUM" not in proc.stdout
    assert b"SZUM-FD1" in proc.stderr
