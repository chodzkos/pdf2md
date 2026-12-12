"""Tryb `--json` w PRAWDZIWYM procesie (E02): deskryptor 1, procesy potomne, kodowanie stdout.

`CliRunner` podmienia `sys.stdout`, więc nie widzi zapisów omijających Pythona. Tu CLI działa
w osobnym interpreterze z atrapą silnika, która hałasuje na trzy sposoby: `print`,
`os.write(1, …)` i proces potomny dziedziczący stdout. Bez sieci, GPU i prawdziwych silników.
"""

from __future__ import annotations

import json
import os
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
