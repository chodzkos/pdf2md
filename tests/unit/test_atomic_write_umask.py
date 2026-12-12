"""Uprawnienia pliku wyniku (E02): nowy plik = 0666 ograniczone umask, istniejący — bez zmian.

Każdy przypadek działa w osobnym procesie, bo umask jest stanem całego procesu: ustawia go
proces potomny (test), a kod aplikacji nie może go ani czytać, ani zmieniać (`os.umask`).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uprawnienia POSIX i umask")

SCRIPT = r"""
import json
import os
import stat
import sys
from pathlib import Path

from pdf2md.core.staging import atomic_write_text
from pdf2md.exporters.markdown_exporter import MarkdownExporter

umask, target, writer = int(sys.argv[1], 8), Path(sys.argv[2]), sys.argv[3]
os.umask(umask)  # izolowane: dotyczy tylko tego procesu potomnego


def forbidden_umask(mask):
    raise AssertionError("kod aplikacji nie może wołać os.umask")


seen = {}
real_replace = os.replace


def spying_replace(src, dst):
    if Path(dst) == target:
        seen["tmp_mode"] = stat.S_IMODE(os.stat(src).st_mode)
        seen["tmp_dir_mode"] = stat.S_IMODE(os.stat(os.path.dirname(src)).st_mode)
        seen["tmp_dir_parent"] = os.path.dirname(os.path.dirname(os.path.abspath(src)))
    return real_replace(src, dst)


os.umask = forbidden_umask
os.replace = spying_replace
if writer == "exporter":
    MarkdownExporter().export("# nowy\n", target)
else:
    atomic_write_text(target, "# nowy\n")
print(
    json.dumps(
        {
            "mode": stat.S_IMODE(target.stat().st_mode),
            "content": target.read_text(encoding="utf-8"),
            "names": sorted(os.listdir(target.parent)),
            **seen,
        }
    )
)
"""


def _write(tmp_path: Path, umask: str, *, existing: int | None, writer: str) -> dict[str, Any]:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "wynik.md"
    if existing is not None:
        target.write_text("# stary\n", encoding="utf-8")
        target.chmod(existing)
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT, umask, str(target), writer],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert isinstance(report, dict)
    assert report["content"] == "# nowy\n"
    assert report["names"] == ["wynik.md"]  # żadnych plików/katalogów tymczasowych
    assert report["tmp_dir_parent"] == str(out_dir)  # ten sam katalog = ten sam system plików
    return report


@pytest.mark.parametrize("writer", ["atomic", "exporter"])
@pytest.mark.parametrize(
    ("umask", "expected"), [("022", 0o644), ("077", 0o600), ("027", 0o640), ("002", 0o664)]
)
def test_new_file_gets_0666_limited_by_umask(
    tmp_path: Path, umask: str, expected: int, writer: str
) -> None:
    report = _write(tmp_path, umask, existing=None, writer=writer)

    assert oct(report["mode"]) == oct(expected)
    assert report["tmp_dir_mode"] == 0o700  # plik tymczasowy powstaje w prywatnym katalogu


@pytest.mark.parametrize(
    ("umask", "existing"), [("077", 0o640), ("022", 0o600), ("077", 0o666), ("022", 0o400)]
)
def test_existing_file_mode_is_preserved(tmp_path: Path, umask: str, existing: int) -> None:
    report = _write(tmp_path, umask, existing=existing, writer="atomic")

    assert oct(report["mode"]) == oct(existing)


def test_publish_preserves_private_image_mode(tmp_path: Path) -> None:
    import stat

    image = tmp_path / "image_0.png"
    image.write_bytes(b"old")
    image.chmod(0o600)
    script = """
from pathlib import Path
from pdf2md.core.staging import StagedOutput
stage = StagedOutput(Path.cwd())
source = stage.path_for("image_0.png")
source.write_bytes(b"new")
assert source.stat().st_mode & 0o777 == 0o644
stage.commit()
"""
    subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, umask=0o022, check=True, timeout=30
    )
    assert image.read_bytes() == b"new"
    assert stat.S_IMODE(image.stat().st_mode) == 0o600


def test_replacing_private_result_never_exposes_wider_temp_file(tmp_path: Path) -> None:
    """Podmiana prywatnego wyniku (0600) przy umask 022: plik tymczasowy nie jest ani przez
    chwilę szerzej dostępny — ma tryb celu i leży w katalogu 0700."""
    report = _write(tmp_path, "022", existing=0o600, writer="atomic")

    assert report["mode"] == 0o600
    assert report["tmp_mode"] == 0o600
    assert report["tmp_dir_mode"] == 0o700
