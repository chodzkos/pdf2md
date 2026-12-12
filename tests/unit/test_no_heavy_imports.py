"""Regresja: moduły silników i helpery NIE importują ciężkich third-party na starcie.

Sprawdzane w izolowanym subprocess (świeży interpreter), bo w głównym procesie inne testy
mogły już zaimportować cv2/pymupdf/surya itd. To łapie ponowne dodanie top-level importu
ciężkiej zależności w przyszłości.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

# Ciężkie third-party, które NIE mogą trafić do sys.modules przy zwykłym imporcie pakietu.
_FORBIDDEN = ["cv2", "pymupdf", "fitz", "surya", "marker", "docling"]


def _heavy_after_import(import_stmt: str) -> set[str]:
    """W świeżym subprocess wykonuje import_stmt i zwraca, które ciężkie moduły wczytał."""
    code = (
        f"{import_stmt}\n"
        "import sys, json\n"
        f"forbidden = {_FORBIDDEN!r}\n"
        "print(json.dumps([m for m in forbidden if m in sys.modules]))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(json.loads(result.stdout.strip().splitlines()[-1]))


def test_importing_engines_pulls_no_heavy_libs() -> None:
    """`import pdf2md.engines` (cały rejestr silników) nie ciągnie cv2/pymupdf/surya/...."""
    assert _heavy_after_import("import pdf2md.engines") == set()


def test_importing_preprocessing_pulls_no_heavy_libs() -> None:
    """`import pdf2md.scan.preprocessing` działa bez wczytania cv2/pymupdf."""
    assert _heavy_after_import("import pdf2md.scan.preprocessing") == set()


def test_importing_vlm_base_pulls_no_heavy_libs() -> None:
    """Baza VLM importowalna bez torch/cv2/surya na starcie."""
    assert _heavy_after_import("import pdf2md.engines.vlm_base") == set()


# ── E01: instalacja bez Qt (dodatek ``gui``) ─────────────────────────────────

# Moduły dodatku ``gui``. Poza pakietem ``pdf2md.gui`` nikt nie może ich importować.
_GUI_EXTRA_ROOTS = ("PySide6", "shiboken6", "chodzkos_gui_kit")

# Finder na początku sys.meta_path udaje brak dodatku ``gui``: każdy import PySide6/
# shiboken6/chodzkos_gui_kit (także podmodułów) kończy się ModuleNotFoundError,
# nawet jeśli pakiety są w środowisku (lokalnie i w CI testów GUI są).
_BLOCK_GUI_EXTRA = f"""
import importlib.abc, sys
_ROOTS = {_GUI_EXTRA_ROOTS!r}
class _BlockGuiExtra(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in _ROOTS:
            raise ModuleNotFoundError(f"zablokowane w teście: {{name}}", name=name)
        return None
sys.meta_path.insert(0, _BlockGuiExtra())
"""


def _run_without_gui_extra(code: str) -> subprocess.CompletedProcess[str]:
    """Uruchamia ``code`` w świeżym interpreterze z zablokowanym dodatkiem ``gui``."""
    return subprocess.run(
        [sys.executable, "-c", _BLOCK_GUI_EXTRA + code],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_main_imports_with_pyside6_blocked() -> None:
    """`import pdf2md.cli.main` (+ rejestry silników i LLM) działa bez PySide6/gui-kit."""
    code = (
        "import json\n"
        "import pdf2md.cli.main, pdf2md.engines, pdf2md.llm\n"
        f"roots = {_GUI_EXTRA_ROOTS!r}\n"
        "print(json.dumps(sorted(m for m in sys.modules if m.split('.')[0] in roots)))\n"
    )
    result = _run_without_gui_extra(code)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


def test_cli_help_runs_with_pyside6_blocked() -> None:
    """`pdf2md --help` przez Click działa bez dodatku ``gui``."""
    code = (
        "from click.testing import CliRunner\n"
        "from pdf2md.cli.main import cli\n"
        "r = CliRunner().invoke(cli, ['--help'])\n"
        "assert r.exit_code == 0, r.output\n"
        "print('OK')\n"
    )
    result = _run_without_gui_extra(code)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "OK"


def test_block_gui_extra_is_effective() -> None:
    """Kontrola samego strażnika: przy blokadzie import PySide6 naprawdę się nie udaje."""
    result = _run_without_gui_extra("import PySide6\n")
    assert result.returncode != 0
    assert "ModuleNotFoundError" in result.stderr


def test_no_module_outside_gui_imports_qt_or_gui_kit() -> None:
    """Statycznie: żaden moduł ``src/pdf2md`` poza ``pdf2md/gui`` nie importuje Qt ani gui-kit.

    Łapie też importy lokalne (wewnątrz funkcji) i pod ``TYPE_CHECKING`` — tych nie
    wykryje test importu, a ścieżka wykonania mogłaby po nie sięgnąć bez dodatku.
    """
    pkg_root = Path(__file__).resolve().parents[2] / "src" / "pdf2md"
    gui_root = pkg_root / "gui"
    offenders: list[str] = []
    for module in sorted(pkg_root.rglob("*.py")):
        if gui_root in module.parents:
            continue
        tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in _GUI_EXTRA_ROOTS or name.startswith("pdf2md.gui"):
                    offenders.append(f"{module.relative_to(pkg_root)}:{node.lineno} {name}")
    assert not offenders, "Import Qt/gui-kit/pdf2md.gui poza pdf2md.gui:\n" + "\n".join(offenders)
