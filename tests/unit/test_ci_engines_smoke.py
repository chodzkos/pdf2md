"""E12 — zadanie CI „Engines smoke”: engines-core bez Markera i Surya, konwersja silnikiem core.

Test czyta tylko plik workflow (bez sieci i bez uruchamiania CI).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def _smoke_runs() -> list[str]:
    workflow: dict[str, Any] = yaml.safe_load(_CI.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["engines-smoke-313"]["steps"]
    return [str(step["run"]) for step in steps if "run" in step]


def test_smoke_installs_engines_core_from_lock() -> None:
    assert any("uv sync --locked --extra engines-core" in run for run in _smoke_runs())


def test_smoke_asserts_marker_and_surya_are_not_installed() -> None:
    (check,) = [run for run in _smoke_runs() if "marker-pdf" in run and "surya-ocr" in run]
    assert "importlib.metadata" in check and "sys.exit" in check


def test_smoke_converts_with_an_engines_core_engine() -> None:
    converts = [run for run in _smoke_runs() if "pdf2md convert" in run]
    assert converts, "brak konwersji w zadaniu smoke"
    for run in converts:
        assert "--engine pymupdf4llm" in run
        assert "test -s" in run


def test_list_engines_json_matches_smoke_assertions(monkeypatch: Any) -> None:
    """Krok CI czyta `data.engines[*]`: bez `surya`, Marker niedostępny z hintem dodatku."""
    import json

    from click.testing import CliRunner

    from pdf2md.cli.main import cli
    from pdf2md.engines.marker_engine import MarkerEngine

    monkeypatch.setattr(MarkerEngine, "is_available", lambda self: False)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False, **_: None)

    result = CliRunner().invoke(cli, ["list-engines", "--json"])

    assert result.exit_code == 0, result.output
    rows = {row["key"]: row for row in json.loads(result.stdout)["data"]["engines"]}
    assert "surya" not in rows
    assert rows["marker"]["available"] is False
    assert rows["marker"]["hint"] == "uv sync --extra marker"
    assert rows["marker"]["scope"] == "Opc."


def test_smoke_no_longer_imports_or_runs_marker_or_surya() -> None:
    for run in _smoke_runs():
        assert "--engine marker" not in run
        assert "--engine surya" not in run
        assert "import marker" not in run
        assert "surya." not in run
