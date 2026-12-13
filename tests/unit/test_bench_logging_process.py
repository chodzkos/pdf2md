"""`pdf2md bench .` w PRAWDZIWYM procesie z prawdziwą konfiguracją logowania (E04).

Korpus bywa prywatnym katalogiem właściciela, więc `bench` nie może w nim niczego utworzyć ani
dopisać — także pliku logu `logs/pdf2md.log`, który CLI zakłada w katalogu roboczym już przy
starcie. Tu CLI działa w osobnym interpreterze z katalogiem korpusu jako bieżącym, a loguru
jest skonfigurowane przez prawdziwe `setup_logging` (bez atrapy loggera). Silnik to atrapa
logująca na każdym poziomie — bez sieci, GPU i prawdziwych modeli.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("rapidfuzz")

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TEXT_PDF = FIXTURES / "test_text_1page.pdf"
PANGRAM = "Zażółć gęślą jaźń"

#: Rejestruje atrapę i woła prawdziwe `cli` — `setup_logging` NIE jest podmieniane.
DRIVER = r"""
import sys

from loguru import logger

from pdf2md.cli import main as cli_main
from pdf2md.core.registry import engine_registry
from pdf2md.engines.base import ConversionEngine, ConversionResult


class LoggingEngine(ConversionEngine):
    name = "Gadatliwy"
    description = "atrapa logująca"
    supports_ocr = False
    supports_llm = False

    def is_available(self):
        logger.debug("DEBUG-DOSTEPNOSC")
        return True

    def convert(self, pdf_path, **kwargs):
        logger.debug("DEBUG-SILNIKA")
        logger.info("INFO-SILNIKA")
        logger.warning("WARN-SILNIKA")
        return ConversionResult(markdown="Zażółć gęślą jaźń", engine_used=self.name, pages=1)


engine_registry.register(LoggingEngine())
code = cli_main.cli.main(sys.argv[1:], prog_name="pdf2md", standalone_mode=False)
sys.exit(code or 0)
"""


def _snapshot(root: Path) -> dict[str, bytes | None]:
    """Wszystkie względne nazwy pod ``root`` (katalogi → None) i bajty plików."""
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


def _run_cli(tmp_path: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    driver = tmp_path / "driver.py"  # poza korpusem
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
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return subprocess.run(
        [sys.executable, str(driver), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize(
    "extra",
    [("--json",), ("--json", "--verbose"), ("--verbose",), ()],
    ids=["json", "json-verbose", "text-verbose", "text"],
)
def test_bench_cwd_corpus_untouched_by_real_logging(tmp_path: Path, extra: tuple[str, ...]) -> None:
    corpus = tmp_path / "korpus"
    corpus.mkdir()
    (corpus / "a.pdf").write_bytes(TEXT_PDF.read_bytes())
    (corpus / "a.txt").write_text(PANGRAM, encoding="utf-8")
    # Nie twórz logs/ w czystym korpusie ani nie dopisuj do istniejącego logu.
    if "--verbose" in extra:
        (corpus / "logs").mkdir()
        (corpus / "logs" / "pdf2md.log").write_bytes(b"stary wpis\n")
    before = _snapshot(corpus)

    proc = _run_cli(tmp_path, corpus, "bench", ".", "-e", "gadatliwy", *extra)

    stderr = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, stderr
    assert _snapshot(corpus) == before
    # Logowanie nadal działa — na stderr; --verbose włącza poziom DEBUG.
    assert "INFO-SILNIKA" in stderr and "WARN-SILNIKA" in stderr
    assert ("DEBUG-SILNIKA" in stderr) is ("--verbose" in extra)
    stdout = proc.stdout.decode("utf-8")
    assert "SILNIKA" not in stdout
    if "--json" in extra:
        payload = json.loads(stdout)  # cały stdout = jeden dokument JSON
        assert (payload["command"], payload["ok"], payload["exit_code"]) == ("bench", True, 0)
        assert payload["data"]["engines"][0]["cer"] == 0.0


def test_other_commands_keep_cwd_log_file(tmp_path: Path) -> None:
    workdir = tmp_path / "praca"
    workdir.mkdir()

    proc = _run_cli(tmp_path, workdir, "list-profiles", "--json")

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    json.loads(proc.stdout.decode("utf-8"))
    assert (workdir / "logs" / "pdf2md.log").is_file()
