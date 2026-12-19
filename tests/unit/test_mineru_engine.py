"""Testy adaptera MinerU — z prawdziwie uruchamianą atrapą binarki (4.x i 3.x).

Atrapa to skrypt Pythona wołany przez małą nakładkę: na POSIX skrypt `sh`, na Windows plik
`.cmd`. `PATH` testu zawiera wyłącznie katalog atrapy, więc prawdziwe MinerU (jeśli jest
zainstalowane) nigdy nie zostanie znalezione ani uruchomione. Atrapa udaje dokument o
`FAKE_MINERU_PAGES` stronach; `mineru parse` z 4.x bez `--pages all` zwraca tylko 10 pierwszych,
tak jak prawdziwe narzędzie.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pdf2md.engines import mineru_engine
from pdf2md.engines.mineru_engine import MinerUEngine

_FAKE_MINERU = r"""
import json
import os
import sys
from pathlib import Path

prog, *args = sys.argv[1:]
version = os.environ["FAKE_MINERU_VERSION"]
total = int(os.environ.get("FAKE_MINERU_PAGES", "12"))
log = os.environ.get("FAKE_MINERU_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        entry = {
            "prog": prog,
            "args": args,
            "flashinfer": os.environ.get("VLLM_USE_FLASHINFER_SAMPLER"),
            "lang": os.environ.get("MINERU_LANG"),
        }
        handle.write(json.dumps(entry) + "\n")

if args == ["--version"]:
    probe = os.environ.get("FAKE_MINERU_PROBE_" + prog.upper().replace("-", "_"))
    if probe:
        spec = json.loads(probe)
        sys.stdout.write(spec.get("stdout", ""))
        sys.stderr.write(spec.get("stderr", ""))
        sys.exit(spec.get("code", 0))
    if os.environ.get("FAKE_MINERU_VERSION_GARBAGE"):
        print("cos zupelnie innego")
    elif os.environ.get("MINERU_LANG") == "zh" and version.startswith("4."):
        print(f"MinerU 版本: {version}\nPython 版本: 3.12.16")
    else:
        print(f"MinerU version: {version}\nPython version: 3.12.16" if version.startswith("4.") else f"mineru, version {version}")
    sys.exit(0)

if os.environ.get("FAKE_MINERU_FAIL"):
    sys.stderr.write("Traceback...\nfatal: something went wrong at the end\n")
    sys.exit(3)


def fail(message):
    sys.stderr.write(message + "\n")
    sys.exit(2)


def options(items, allowed):
    positional, found = [], {}
    index = 0
    while index < len(items):
        item = items[index]
        if item.startswith("-"):
            if item not in allowed:
                fail(f"Error: No such option: {item}")
            if index + 1 >= len(items):
                fail(f"Error: Option '{item}' requires an argument.")
            found[item] = items[index + 1]
            index += 2
        else:
            positional.append(item)
            index += 1
    return positional, found


def write(out, source, pages, method):
    if os.environ.get("FAKE_MINERU_NO_OUTPUT"):
        return
    stem = Path(source).stem
    target = Path(out) / stem / method
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{stem}_layout.json").write_text("{}", encoding="utf-8")
    body = "\n\n".join(f"Strona {number}" for number in pages)
    (target / f"{stem}.md").write_text(f"# {stem}\n\n{body}\n", encoding="utf-8")


major = int(version.split(".")[0])
if major >= 4:
    if args[:1] != ["parse"]:
        fail("Error: No such option: " + (args[0] if args else "(brak)"))
    positional, found = options(args[1:], {"-o", "--output", "--tier", "--pages"})
    if len(positional) != 1:
        fail("Error: Missing argument 'INPUT'.")
    out = found.get("-o") or found.get("--output")
    if not out:
        fail("Error: Missing option '-o'.")
    tier = found.get("--tier", "basic")
    if tier not in {"flash", "basic", "standard", "advanced"}:
        fail(f"Error: Invalid value for '--tier': '{tier}'")
    pages_opt = found.get("--pages")
    last = total if pages_opt == "all" or prog == "mineru-kit" else min(10, total)
    if not os.environ.get("FAKE_MINERU_NO_OUTPUT"):
        body = "\n\n".join(f"Strona {page}" for page in range(1, last + 1))
        (Path(out) / (Path(positional[0]).stem + ".md")).write_text(body, encoding="utf-8")
else:
    if prog != "mineru":
        fail(f"{prog}: command not found")
    positional, found = options(args, {"-p", "-o", "-b"})
    if positional or "-p" not in found or "-o" not in found:
        fail("Error: Missing option '-p' / '-o'.")
    backend = found.get("-b", "pipeline")
    write(found["-o"], found["-p"], range(1, total + 1), "auto" if backend == "pipeline" else "vlm")
"""


class _FakeSettings:
    def __init__(self, tier: str = "basic") -> None:
        self.mineru_tier = tier


class FakeMinerU:
    """Instalator atrapy w katalogu tymczasowym + odczyt dziennika wywołań."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bin_dir = root / "fake-bin"
        self.bin_dir.mkdir()
        self.script = root / "fake_mineru.py"
        self.script.write_text(_FAKE_MINERU, encoding="utf-8")
        self.log = root / "fake_mineru.log"
        self._monkeypatch = monkeypatch
        monkeypatch.setenv("PATH", str(self.bin_dir))
        monkeypatch.setenv("FAKE_MINERU_LOG", str(self.log))
        for name in (
            "FAKE_MINERU_FAIL",
            "FAKE_MINERU_NO_OUTPUT",
            "FAKE_MINERU_VERSION_GARBAGE",
            "FAKE_MINERU_PROBE_MINERU",
            "FAKE_MINERU_PROBE_MINERU_KIT",
            "VLLM_USE_FLASHINFER_SAMPLER",
            "MINERU_LANG",
        ):
            monkeypatch.delenv(name, raising=False)

    def probe(self, name: str, *, code: int = 0, stdout: str = "", stderr: str = "") -> None:
        """Ustala dokładny wynik `<name> --version` (kod wyjścia, stdout, stderr)."""
        spec = {"code": code, "stdout": stdout, "stderr": stderr}
        variable = "FAKE_MINERU_PROBE_" + name.upper().replace("-", "_")
        self._monkeypatch.setenv(variable, json.dumps(spec))

    def install(self, version: str, *, kit: bool, legacy: bool = True, pages: int = 12) -> None:
        self._monkeypatch.setenv("FAKE_MINERU_VERSION", version)
        self._monkeypatch.setenv("FAKE_MINERU_PAGES", str(pages))
        if legacy:
            self._launcher("mineru")
        if kit:
            self._launcher("mineru-kit")

    def flag(self, name: str) -> None:
        self._monkeypatch.setenv(name, "1")

    def _launcher(self, name: str) -> None:
        if os.name == "nt":
            path = self.bin_dir / f"{name}.cmd"
            path.write_text(
                f'@"{sys.executable}" "{self.script}" {name} %*\r\n@exit /b %errorlevel%\r\n',
                encoding="utf-8",
            )
        else:
            path = self.bin_dir / name
            path.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" "{self.script}" {name} "$@"\n',
                encoding="utf-8",
            )
            path.chmod(0o755)

    def path_of(self, name: str) -> str:
        found = mineru_engine.shutil.which(name)
        assert found is not None
        return found

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def runs(self) -> list[dict[str, Any]]:
        """Wywołania konwersji (bez sondy `--version`)."""
        return [call for call in self.calls() if call["args"] != ["--version"]]


@pytest.fixture()
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeMinerU:
    monkeypatch.setattr(MinerUEngine, "_page_count", lambda _self, _path: 12)
    return FakeMinerU(tmp_path, monkeypatch)


@pytest.fixture()
def use_tier(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    def apply(tier: str) -> None:
        monkeypatch.setattr(mineru_engine, "get_settings", lambda: _FakeSettings(tier))

    apply("basic")
    return apply


@pytest.fixture()
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "docs" / "artykul.pdf"
    path.parent.mkdir()
    path.write_bytes(b"%PDF-1.4\n")
    return path


# --- dostępność ---------------------------------------------------------------------------


def test_is_available_with_mineru_4_kit_only(fake: FakeMinerU) -> None:
    """MinerU 4.x bywa widoczne tylko jako `mineru-kit` — to też jest instalacja."""
    fake.install("4.4.6", kit=True, legacy=False)

    assert MinerUEngine().is_available() is True
    assert fake.calls() == []  # sprawdzenie dostępności nie uruchamia binarki


def test_is_available_with_legacy_cli(fake: FakeMinerU) -> None:
    fake.install("3.1.0", kit=False)

    assert MinerUEngine().is_available() is True


def test_not_available_without_any_cli(fake: FakeMinerU) -> None:
    assert MinerUEngine().is_available() is False


def test_convert_without_cli_mentions_install(fake: FakeMinerU, use_tier: Any) -> None:
    with pytest.raises(RuntimeError, match=r"uv tool install mineru"):
        MinerUEngine().convert("missing.pdf")


# --- MinerU 4.x ---------------------------------------------------------------------------


def test_mineru_4_parses_whole_document_with_kit(
    fake: FakeMinerU, use_tier: Any, pdf: Path, tmp_path: Path
) -> None:
    """4.x: `mineru-kit parse IN -o OUT --tier basic --pages all`; wynik ma ostatnią stronę."""
    fake.install("4.4.6", kit=True)
    output_dir = tmp_path / "out"

    result = MinerUEngine().convert(str(pdf), output_dir=str(output_dir))

    runs = fake.runs()
    assert len(runs) == 1
    assert runs[0]["prog"] == "mineru-kit"
    args = runs[0]["args"]
    run_dir = Path(args[3])
    assert args == ["parse", str(pdf), "-o", str(run_dir), "--tier", "basic", "--pages", "all"]
    assert run_dir.parent == output_dir  # świeży podkatalog przebiegu w katalogu wywołującego
    assert "--language" not in args and "-l" not in args
    assert "Strona 12" in result.markdown  # ostatnia strona, nie domyślne 10 pierwszych
    assert "Strona 1\n" in result.markdown
    assert result.engine_used == "MinerU"
    assert result.pages == 12
    assert result.metadata["mineru_version"] == "4.4.6"
    assert result.metadata["mineru_cli"] == "mineru-kit"
    assert result.metadata["mineru_tier"] == "basic"
    assert result.metadata["mineru_output_dir"] == str(run_dir)
    assert runs[0]["flashinfer"] is None


def test_mineru_4_passes_configured_tier(fake: FakeMinerU, use_tier: Any, pdf: Path) -> None:
    fake.install("4.4.6", kit=True)
    use_tier("advanced")

    MinerUEngine().convert(str(pdf))

    args = fake.runs()[0]["args"]
    assert args[args.index("--tier") + 1] == "advanced"


def test_mineru_4_rejects_legacy_backend_name_before_running(
    fake: FakeMinerU, use_tier: Any, pdf: Path
) -> None:
    """Nazwa backendu 3.x (np. `vlm`) nie jest poziomem 4.x — czytelny błąd, bez uruchamiania."""
    fake.install("4.4.6", kit=True)
    use_tier("vlm")

    with pytest.raises(RuntimeError, match=r"mineru_tier.*vlm.*4\.4\.6"):
        MinerUEngine().convert(str(pdf))
    assert fake.runs() == []


def test_mineru_4_without_kit_is_reported(fake: FakeMinerU, use_tier: Any, pdf: Path) -> None:
    """4.x bez `mineru-kit` → błąd z podpowiedzią; stara składnia nie jest zgadywana."""
    fake.install("4.4.6", kit=False)

    with pytest.raises(RuntimeError, match="mineru-kit"):
        MinerUEngine().convert(str(pdf))
    assert fake.runs() == []


def test_unknown_version_with_kit_uses_kit(fake: FakeMinerU, use_tier: Any, pdf: Path) -> None:
    """Nieczytelne `--version`, ale jest `mineru-kit` → składnia 4.x (kit istnieje tylko w 4.x)."""
    fake.install("4.4.6", kit=True)
    fake.flag("FAKE_MINERU_VERSION_GARBAGE")

    result = MinerUEngine().convert(str(pdf))

    assert fake.runs()[0]["prog"] == "mineru-kit"
    assert "Strona 12" in result.markdown
    assert result.metadata["mineru_version"] == ""


# --- sonda `--version`: kod wyjścia i etykieta MinerU --------------------------------------


@pytest.mark.parametrize(
    ("code", "diagnostic"),
    [
        pytest.param(2, "Python 3.12.16", id="audit"),
        pytest.param(2, "mineru, version 3.1.0", id="failed-labelled-probe"),
        pytest.param(0, "Python 3.12.16\nmineru-vl-utils 0.1.22", id="dependencies-only"),
        pytest.param(0, "MinerU version:\n3.12.16 (Python)", id="unrelated-next-line"),
    ],
)
def test_invalid_mineru_probe_falls_back_to_kit(
    fake: FakeMinerU, use_tier: Any, pdf: Path, tmp_path: Path, code: int, diagnostic: str
) -> None:
    fake.install("4.4.6", kit=True)
    fake.probe("mineru", code=code, stderr=diagnostic)
    fake.probe("mineru-kit", stdout="Python 3.12.16\nMinerU version: 4.4.6\n")
    output_dir = tmp_path / "out"

    result = MinerUEngine().convert(str(pdf), output_dir=str(output_dir))

    first, second, run = fake.calls()
    assert (first["prog"], first["args"]) == ("mineru", ["--version"])
    assert (second["prog"], second["args"]) == ("mineru-kit", ["--version"])
    run_dir = Path(run["args"][3])
    assert result.metadata["mineru_output_dir"] == str(run_dir)
    assert run_dir.parent == output_dir
    assert run["prog"] == "mineru-kit"
    assert run["args"] == [
        "parse",
        str(pdf),
        "-o",
        str(run_dir),
        "--tier",
        "basic",
        "--pages",
        "all",
    ]
    expected = "\n\n".join(f"Strona {page}" for page in range(1, 13))
    assert (run_dir / "artykul.md").read_text(encoding="utf-8") == result.markdown == expected
    assert result.metadata["mineru_version"] == "4.4.6"


@pytest.mark.parametrize(
    "message",
    [
        "mineru, version 3.1.0\n",  # click: `%(prog)s, version %(version)s`
        "MinerU, version 3.1.0\n",
        "mineru.exe, version 3.1.0\n",
        "mineru version 3.1.0\n",
        "MinerU 3.1.0\n",
        "Python 3.12.16\nmineru, version 3.1.0\n",
    ],
)
def test_mineru_3_labelled_version_forms_select_legacy_syntax(
    fake: FakeMinerU, use_tier: Any, pdf: Path, message: str
) -> None:
    fake.install("3.1.0", kit=False)
    fake.probe("mineru", stdout=message)

    result = MinerUEngine().convert(str(pdf))

    run = fake.runs()[0]
    assert run["prog"] == "mineru"
    assert run["args"][0] == "-p" and run["args"][-2:] == ["-b", "pipeline"]
    assert result.metadata["mineru_version"] == "3.1.0"
    assert "Strona 12" in result.markdown


@pytest.mark.parametrize("kit", [True, False], ids=["kit-and-mineru", "mineru-only"])
def test_version_probe_pins_english_without_touching_parent_or_conversion(
    fake: FakeMinerU,
    use_tier: Any,
    pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    kit: bool,
) -> None:
    """`MINERU_LANG=zh` u rodzica: sonda `--version` dostaje `en` (kopia env), konwersja — `zh`."""
    fake.install("4.4.6", kit=kit)
    monkeypatch.setenv("MINERU_LANG", "zh")

    if kit:
        result = MinerUEngine().convert(str(pdf))
        assert result.metadata["mineru_version"] == "4.4.6"
        assert result.metadata["mineru_cli"] == "mineru-kit"
        probe, run = fake.calls()
        assert (probe["prog"], probe["args"], probe["lang"]) == ("mineru", ["--version"], "en")
        assert run["prog"] == "mineru-kit"
        assert run["lang"] == "zh"
    else:
        missing_kit = r"MinerU 4\.4\.6 nie udostępnia polecenia mineru-kit"
        with pytest.raises(RuntimeError, match=missing_kit):
            MinerUEngine().convert(str(pdf))
        assert fake.runs() == []
        assert [call["lang"] for call in fake.calls()] == ["en"]
    assert os.environ["MINERU_LANG"] == "zh"


# --- MinerU 3.x (stara składnia) ------------------------------------------------------------


def test_mineru_3_basic_maps_to_pipeline_backend(
    fake: FakeMinerU, use_tier: Any, pdf: Path, tmp_path: Path
) -> None:
    fake.install("3.1.0", kit=False)
    output_dir = tmp_path / "out"

    result = MinerUEngine().convert(str(pdf), output_dir=str(output_dir))

    runs = fake.runs()
    assert len(runs) == 1
    assert runs[0]["prog"] == "mineru"
    args = runs[0]["args"]
    run_dir = Path(args[3])
    assert args == ["-p", str(pdf), "-o", str(run_dir), "-b", "pipeline"]
    assert run_dir.parent == output_dir
    assert runs[0]["flashinfer"] is None
    assert "Strona 12" in result.markdown
    assert result.metadata["mineru_version"] == "3.1.0"
    assert result.metadata["mineru_cli"] == "mineru"


def test_mineru_3_vlm_backend_sets_flashinfer_env(
    fake: FakeMinerU, use_tier: Any, pdf: Path
) -> None:
    fake.install("3.1.0", kit=False)
    use_tier("vlm")

    MinerUEngine().convert(str(pdf))

    run = fake.runs()[0]
    assert run["args"][-2:] == ["-b", "vlm"]
    assert run["flashinfer"] == "0"


def test_mineru_3_rejects_tier_only_known_to_4(fake: FakeMinerU, use_tier: Any, pdf: Path) -> None:
    fake.install("3.1.0", kit=False)
    use_tier("advanced")

    with pytest.raises(RuntimeError, match=r"mineru_tier.*advanced.*3\.1\.0"):
        MinerUEngine().convert(str(pdf))
    assert fake.runs() == []


# --- błędy i stare wyniki -------------------------------------------------------------------


def test_failure_reports_stderr_tail(fake: FakeMinerU, use_tier: Any, pdf: Path) -> None:
    fake.install("4.4.6", kit=True)
    fake.flag("FAKE_MINERU_FAIL")

    with pytest.raises(RuntimeError, match="something went wrong at the end"):
        MinerUEngine().convert(str(pdf))


@pytest.mark.parametrize(("version", "kit"), [("4.4.6", True), ("3.1.0", False)])
def test_stale_markdown_in_reused_output_dir_is_never_picked(
    fake: FakeMinerU, use_tier: Any, pdf: Path, tmp_path: Path, version: str, kit: bool
) -> None:
    """Stary/obcy Markdown w katalogu wywołującego (nowszy niż wynik) nie trafia do wyniku."""
    fake.install(version, kit=kit)
    output_dir = tmp_path / "out"
    stale = output_dir / "artykul" / "auto" / "artykul.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("STARY WYNIK", encoding="utf-8")
    foreign = output_dir / "notatki.md"
    foreign.write_text("OBCY PLIK", encoding="utf-8")
    future = time.time() + 3600
    for path in (stale, foreign):
        os.utime(path, (future, future))

    result = MinerUEngine().convert(str(pdf), output_dir=str(output_dir))

    assert "STARY WYNIK" not in result.markdown
    assert "OBCY PLIK" not in result.markdown
    assert "Strona 12" in result.markdown
    assert stale.read_text(encoding="utf-8") == "STARY WYNIK"  # cudze pliki nietknięte
    assert foreign.read_text(encoding="utf-8") == "OBCY PLIK"


def test_missing_output_is_an_error_even_with_stale_markdown(
    fake: FakeMinerU, use_tier: Any, pdf: Path, tmp_path: Path
) -> None:
    fake.install("4.4.6", kit=True)
    fake.flag("FAKE_MINERU_NO_OUTPUT")
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    (output_dir / "artykul.md").write_text("STARY WYNIK", encoding="utf-8")

    with pytest.raises(RuntimeError, match="nie wygenerował pliku Markdown"):
        MinerUEngine().convert(str(pdf), output_dir=str(output_dir))


def test_two_consecutive_runs_use_separate_run_dirs(
    fake: FakeMinerU, use_tier: Any, pdf: Path, tmp_path: Path
) -> None:
    fake.install("4.4.6", kit=True)
    output_dir = tmp_path / "out"

    first = MinerUEngine().convert(str(pdf), output_dir=str(output_dir))
    second = MinerUEngine().convert(str(pdf), output_dir=str(output_dir))

    assert first.metadata["mineru_output_dir"] != second.metadata["mineru_output_dir"]
    assert Path(str(first.metadata["mineru_output_dir"])).is_dir()


def test_temporary_work_dir_is_removed_without_output_dir(
    fake: FakeMinerU, use_tier: Any, pdf: Path
) -> None:
    fake.install("4.4.6", kit=True)

    result = MinerUEngine().convert(str(pdf))

    run_dir = Path(fake.runs()[0]["args"][3])
    assert not run_dir.exists()
    assert result.metadata["mineru_output_dir"] == ""
