"""Testy adaptera LiteParse (`lit`, OCRia-nano) — z prawdziwie uruchamianą atrapą binarki.

Atrapa to skrypt Pythona wołany przez małą nakładkę: na POSIX skrypt `sh`, na Windows plik
`lit.cmd`. `PATH` testu zawiera wyłącznie katalog atrapy, więc prawdziwe `lit` (LiteParse albo
LLVM) nigdy nie zostanie znalezione ani uruchomione. Atrapa udaje dokument o `FAKE_LIT_PAGES`
stronach; bez `--max-pages` zwraca najwyżej 1000 stron, tak jak prawdziwe `lit parse`.
Atrapa odmawia `lit models pull` — adapter nigdy niczego nie pobiera.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

from pdf2md.engines import liteparse_engine
from pdf2md.engines.liteparse_engine import LiteParseEngine

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

_FAKE_LIT = r"""
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log = os.environ.get("FAKE_LIT_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"args": args}) + "\n")


def fail(message, code=2):
    sys.stderr.write(message + "\n")
    sys.exit(code)


flavour = os.environ.get("FAKE_LIT_FLAVOUR", "liteparse")
if flavour == "llvm":
    # LLVM lit: `--version` wygląda podobnie, ale nie ma podkomend `models` ani `parse`.
    if args == ["--version"]:
        print("lit 18.1.8")
        sys.exit(0)
    fail(f"lit: error: input path '{args[0] if args else ''}' does not exist")

if args == ["--version"]:
    spec = os.environ.get("FAKE_LIT_VERSION")
    if spec:
        spec = json.loads(spec)
        sys.stdout.write(spec.get("stdout", ""))
        sys.stderr.write(spec.get("stderr", ""))
        sys.exit(spec.get("code", 0))
    print("2.26.0")
    sys.exit(0)

if args[:2] == ["models", "list"]:
    spec = os.environ.get("FAKE_LIT_MODELS")
    if spec:
        spec = json.loads(spec)
        sys.stdout.write(spec.get("stdout", ""))
        sys.stderr.write(spec.get("stderr", ""))
        sys.exit(spec.get("code", 0))
    print("ocria-nano@1.5.2  110.8 MB  /home/user/.cache/liteparse/models/ocria-nano")
    sys.exit(0)

if args[:1] == ["models"]:
    fail("fake lit: model downloads are forbidden in tests", 9)

if args[:1] != ["parse"]:
    fail(f"error: unknown command '{args[0] if args else ''}'")

positional, found = [], {}
allowed = {"--format", "--ocr-backend", "--image-mode", "--max-pages", "--target-pages", "-o"}
index = 1
while index < len(args):
    item = args[index]
    if item.startswith("-"):
        if item not in allowed:
            fail(f"error: unknown option '{item}'")
        if index + 1 >= len(args):
            fail(f"error: option '{item}' argument missing")
        found[item] = args[index + 1]
        index += 2
    else:
        positional.append(item)
        index += 1
if len(positional) != 1:
    fail("error: missing required argument 'file'")
if not Path(positional[0]).is_file():
    fail(f"error: file not found: {positional[0]}")
if found.get("--ocr-backend", "ocria-nano") != "ocria-nano":
    fail("error: unknown OCR backend")
out = found.get("-o")
if out is not None and Path(out).exists():
    fail(f"fake lit: output already exists: {out}", 7)

if os.environ.get("FAKE_LIT_FAIL"):
    sys.stderr.write("Error: OCR failed\nfatal: something went wrong at the end\n")
    sys.exit(3)

total = int(os.environ.get("FAKE_LIT_PAGES", "3"))
last = min(total, int(found.get("--max-pages", "1000")))
texts = os.environ.get("FAKE_LIT_PAGE_TEXTS")
texts = json.loads(texts) if texts else [f"Strona {page}" for page in range(1, total + 1)]
image_links = "" if found.get("--image-mode") == "off" else "\n\n![](images/page_1.png)"
# Format `lit parse --format markdown`: teksty stron złączone separatorem "\n\n-----\n\n",
# bez końcowego znaku nowej linii (dwie puste strony → dokładnie "\n\n-----\n\n").
body = "\n\n-----\n\n".join(texts[:last]) + image_links
if "--target-pages" in found:  # jedna strona, numeracja od 1
    target = int(found["--target-pages"])
    if str(target) == os.environ.get("FAKE_LIT_FAIL_TARGET"):
        fail("Error: page OCR failed", 4)
    body = texts[target - 1] + image_links
if found.get("--format", "text") != "markdown":
    body = "plain text\n"
if os.environ.get("FAKE_LIT_NO_OUTPUT"):
    sys.exit(0)
if out is None:
    sys.stdout.write(body)
else:
    Path(out).write_text(body, encoding="utf-8")
"""


class FakeLit:
    """Instalator atrapy `lit` w katalogu tymczasowym + odczyt dziennika wywołań."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bin_dir = root / "fake-bin"
        self.bin_dir.mkdir()
        self.script = root / "fake_lit.py"
        self.script.write_text(_FAKE_LIT, encoding="utf-8")
        self.log = root / "fake_lit.log"
        self._monkeypatch = monkeypatch
        monkeypatch.setenv("PATH", str(self.bin_dir))
        monkeypatch.setenv("FAKE_LIT_LOG", str(self.log))
        for name in (
            "FAKE_LIT_FLAVOUR",
            "FAKE_LIT_VERSION",
            "FAKE_LIT_MODELS",
            "FAKE_LIT_FAIL",
            "FAKE_LIT_NO_OUTPUT",
            "FAKE_LIT_PAGES",
            "FAKE_LIT_PAGE_TEXTS",
            "FAKE_LIT_FAIL_TARGET",
        ):
            monkeypatch.delenv(name, raising=False)

    def install(
        self, *, pages: int = 3, flavour: str = "liteparse", texts: list[str] | None = None
    ) -> None:
        """`texts` — teksty kolejnych stron (domyślnie `Strona N` dla `pages` stron)."""
        self._monkeypatch.setenv("FAKE_LIT_PAGES", str(pages if texts is None else len(texts)))
        if texts is not None:
            self._monkeypatch.setenv("FAKE_LIT_PAGE_TEXTS", json.dumps(texts))
        self._monkeypatch.setenv("FAKE_LIT_FLAVOUR", flavour)
        if os.name == "nt":
            path = self.bin_dir / "lit.cmd"
            path.write_text(
                f'@"{sys.executable}" "{self.script}" %*\r\n@exit /b %errorlevel%\r\n',
                encoding="utf-8",
            )
        else:
            path = self.bin_dir / "lit"
            path.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" "{self.script}" "$@"\n', encoding="utf-8"
            )
            path.chmod(0o755)

    def version(self, *, code: int = 0, stdout: str = "", stderr: str = "") -> None:
        spec = {"code": code, "stdout": stdout, "stderr": stderr}
        self._monkeypatch.setenv("FAKE_LIT_VERSION", json.dumps(spec))

    def models(self, *, code: int = 0, stdout: str = "", stderr: str = "") -> None:
        spec = {"code": code, "stdout": stdout, "stderr": stderr}
        self._monkeypatch.setenv("FAKE_LIT_MODELS", json.dumps(spec))

    def flag(self, name: str) -> None:
        self._monkeypatch.setenv(name, "1")

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["args"] for line in lines]

    def runs(self) -> list[list[str]]:
        """Wywołania `lit parse` (bez sond)."""
        return [call for call in self.calls() if call[:1] == ["parse"]]


@pytest.fixture()
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeLit:
    return FakeLit(tmp_path, monkeypatch)


@pytest.fixture()
def pdf(tmp_path: Path) -> Path:
    """Prawdziwy 3-stronicowy PDF z fixture'ów, skopiowany pod inną nazwą."""
    path = tmp_path / "docs" / "raport.pdf"
    path.parent.mkdir()
    path.write_bytes((FIXTURES / "test_text_3pages.pdf").read_bytes())
    return path


def _option(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def _no_downloads(fake: FakeLit) -> None:
    assert not [call for call in fake.calls() if call[:2] == ["models", "pull"]]
    assert all(call[:1] != ["models"] or call == ["models", "list"] for call in fake.calls())


# --- dostępność ---------------------------------------------------------------------------


def test_available_with_liteparse_and_installed_ocria_nano(fake: FakeLit) -> None:
    fake.install()
    assert LiteParseEngine().is_available() is True
    assert ["--version"] in fake.calls()
    assert ["models", "list"] in fake.calls()
    _no_downloads(fake)


def test_not_available_without_lit(fake: FakeLit) -> None:
    assert LiteParseEngine().is_available() is False
    assert fake.calls() == []


def test_not_available_without_downloaded_model_package(fake: FakeLit) -> None:
    fake.install()
    fake.models(stdout="No model packages installed (try `lit models pull ocria-nano`).\n")
    assert LiteParseEngine().is_available() is False
    _no_downloads(fake)


@pytest.mark.parametrize(
    "listing",
    [
        "ocria-nano-large@2.0.0  400.1 MB  /models/ocria-nano-large\n",
        "ocria-nano@1.5.2  40.0 MB  /models/ocria-nano  (incomplete: pull again)\n",
        "ocria-nano@1.5.2  40.0 MB  /models/ocria-nano  (incomplete: pull again)  \n",
        "other-ocr@1.0.0  10.0 MB  /models/other-ocr\n",
        "  # ocria-nano@1.5.2 (not installed)\n",
        "ocria-nano@1.5.2  0.0 MB  /models/ocria-nano  (incomplete: pull again)\n",
        "ocria-nano  110.8 MB  /models/ocria-nano\n",
    ],
)
def test_not_available_without_exact_ocria_nano_record(fake: FakeLit, listing: str) -> None:
    fake.install()
    fake.models(stdout=listing)
    assert LiteParseEngine().is_available() is False


def test_failed_model_listing_is_not_available(fake: FakeLit) -> None:
    fake.install()
    fake.models(code=1, stdout="ocria-nano@1.5.2  110.8 MB  /models/ocria-nano\n")
    assert LiteParseEngine().is_available() is False


def test_llvm_lit_is_not_mistaken_for_liteparse(fake: FakeLit, pdf: Path) -> None:
    fake.install(flavour="llvm")
    engine = LiteParseEngine()
    assert engine.is_available() is False
    with pytest.raises(RuntimeError, match="LiteParse"):
        engine.convert(str(pdf))
    assert fake.runs() == []


@pytest.mark.parametrize(
    ("code", "stdout"),
    [
        (1, "2.26.0\n"),
        (0, "cos zupelnie innego\n"),
        (0, "LLVM lit 18.1.8\n"),
        (0, ""),
    ],
)
def test_bad_version_probe_is_not_available(fake: FakeLit, code: int, stdout: str) -> None:
    fake.install()
    fake.version(code=code, stdout=stdout)
    assert LiteParseEngine().is_available() is False


@pytest.mark.parametrize("output", ["2.26.0\n", "lit 2.26.0\n", "liteparse v2.26.0\n"])
def test_version_forms_are_recognised(fake: FakeLit, pdf: Path, output: str) -> None:
    fake.install()
    fake.version(stdout=output)
    result = LiteParseEngine().convert(str(pdf))
    assert result.metadata["liteparse_version"] == "2.26.0"


# --- konwersja ----------------------------------------------------------------------------


def test_converts_whole_pdf_with_ocria_nano_markdown(fake: FakeLit, pdf: Path) -> None:
    fake.install(pages=3)
    result = LiteParseEngine().convert(str(pdf), lang="pol+eng")

    assert result.engine_used == "LiteParse"
    assert result.pages == 3
    assert result.markdown == "Strona 1\n\n-----\n\nStrona 2\n\n-----\n\nStrona 3"
    assert result.page_markdowns == ["Strona 1", "Strona 2", "Strona 3"]
    assert "![" not in result.markdown
    assert result.metadata["liteparse_version"] == "2.26.0"
    assert result.metadata["ocria_nano_version"] == "1.5.2"
    assert result.metadata["ocr_backend"] == "ocria-nano"

    [argv] = fake.runs()
    assert argv[1] == str(pdf)
    assert _option(argv, "--format") == "markdown"
    assert _option(argv, "--ocr-backend") == "ocria-nano"
    assert _option(argv, "--image-mode") == "off"
    assert _option(argv, "--max-pages") == "3"
    out = Path(_option(argv, "-o"))
    assert out.suffix == ".md"
    assert out.parent != pdf.parent
    _no_downloads(fake)


def test_requests_more_than_default_page_limit(
    fake: FakeLit, pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.install(pages=1200)
    monkeypatch.setattr(LiteParseEngine, "_page_count", lambda _self, _path: 1200)
    result = LiteParseEngine().convert(str(pdf))

    [argv] = fake.runs()
    assert _option(argv, "--max-pages") == "1200"
    assert result.pages == 1200
    assert "Strona 1200" in result.markdown


def test_failure_reports_stderr_tail(fake: FakeLit, pdf: Path) -> None:
    fake.install()
    fake.flag("FAKE_LIT_FAIL")
    with pytest.raises(RuntimeError, match=r"(?s)code 3.*something went wrong at the end"):
        LiteParseEngine().convert(str(pdf))


def test_missing_model_package_fails_before_parse_with_hint(fake: FakeLit, pdf: Path) -> None:
    fake.install()
    fake.models(stdout="No model packages installed (try `lit models pull ocria-nano`).\n")
    with pytest.raises(RuntimeError, match="lit models pull ocria-nano"):
        LiteParseEngine().convert(str(pdf))
    assert fake.runs() == []
    _no_downloads(fake)


def test_convert_without_lit_mentions_install(fake: FakeLit, pdf: Path) -> None:
    with pytest.raises(RuntimeError, match="liteparse"):
        LiteParseEngine().convert(str(pdf))


def test_stale_markdown_is_never_used_when_lit_writes_nothing(
    fake: FakeLit, pdf: Path, tmp_path: Path
) -> None:
    fake.install()
    fake.flag("FAKE_LIT_NO_OUTPUT")
    (pdf.parent / "raport.md").write_text("STARY WYNIK", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "raport.md").write_text("STARY WYNIK", encoding="utf-8")

    with pytest.raises(RuntimeError, match="nie zapisał"):
        LiteParseEngine().convert(str(pdf), output_dir=str(out_dir))


def test_runs_use_fresh_output_and_clean_up(fake: FakeLit, pdf: Path) -> None:
    fake.install()
    engine = LiteParseEngine()
    engine.convert(str(pdf))
    engine.convert(str(pdf))

    first, second = (Path(_option(argv, "-o")) for argv in fake.runs())
    assert first != second
    assert not first.exists() and not first.parent.exists()
    assert not second.exists() and not second.parent.exists()


def test_ignores_scan_pipeline_kwargs(fake: FakeLit, pdf: Path, tmp_path: Path) -> None:
    fake.install()
    result = LiteParseEngine().convert(
        str(pdf), output_dir=str(tmp_path / "work"), dpi=300, batch_size=20, should_cancel=None
    )
    assert result.pages == 3
    [argv] = fake.runs()
    assert "--dpi" not in argv


# --- granice stron -------------------------------------------------------------------------


def test_blank_pages_give_truly_empty_markdown(fake: FakeLit, two_page_pdf: Path) -> None:
    fake.install(texts=["", ""])  # lit zapisuje dokładnie "\n\n-----\n\n"
    result = LiteParseEngine().convert(str(two_page_pdf))

    assert result.markdown == ""
    assert result.is_empty
    assert result.page_markdowns == ["", ""]
    assert result.pages == 2


def test_page_list_keeps_blank_positions_and_in_page_rules(fake: FakeLit, pdf: Path) -> None:
    texts = ["Pierwsza\n\n---\n\nnadal pierwsza", "", "Trzecia\n-----\nnadal trzecia"]
    fake.install(texts=texts)
    result = LiteParseEngine().convert(str(pdf))

    assert result.page_markdowns == texts
    assert result.markdown == "\n\n-----\n\n".join(texts)  # Markdown lit bez zmian
    assert result.warnings == []


def test_ambiguous_separators_reparse_each_page(fake: FakeLit, pdf: Path) -> None:
    """Separator `-----` w treści strony: każda strona osobno przez `--target-pages N`."""
    texts = ["Pierwsza\n\n-----\n\nnadal pierwsza", "", "Trzecia"]
    fake.install(texts=texts)
    result = LiteParseEngine().convert(str(pdf))

    assert result.page_markdowns == texts
    assert result.markdown == "\n\n-----\n\n".join(texts)
    whole, *per_page = fake.runs()
    assert _option(whole, "--max-pages") == "3"
    assert [_option(argv, "--target-pages") for argv in per_page] == ["1", "2", "3"]
    outputs = [Path(_option(argv, "-o")) for argv in fake.runs()]
    assert len(set(outputs)) == 4
    assert not any(out.parent.exists() for out in outputs)


def test_ambiguous_separators_page_error_aborts(
    fake: FakeLit, pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.install(texts=["Pierwsza\n\n-----\n\nnadal pierwsza", "Druga", "Trzecia"])
    monkeypatch.setenv("FAKE_LIT_FAIL_TARGET", "2")

    with pytest.raises(RuntimeError, match="page OCR failed"):
        LiteParseEngine().convert(str(pdf))
    assert [_option(argv, "--target-pages") for argv in fake.runs()[1:]] == ["1", "2"]


def test_single_page_with_exact_rule_is_one_page(fake: FakeLit, tmp_path: Path) -> None:
    from pypdf import PdfWriter

    one_page = tmp_path / "jedna.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with one_page.open("wb") as stream:
        writer.write(stream)
    fake.install(texts=["Góra\n\n-----\n\ndół"])
    result = LiteParseEngine().convert(str(one_page))

    assert result.page_markdowns == ["Góra\n\n-----\n\ndół"]
    assert result.markdown == "Góra\n\n-----\n\ndół"
    assert len(fake.runs()) == 1


# --- CLI: convert --json i scan --json z atrapą `lit` ------------------------------------

#: Trzy różne strony o różnej długości; trzecia ma własną linię poziomą `---`.
SCAN_TEXTS = [
    "Pierwsza strona.",
    "Druga strona jest dłuższa: zawiera całe zdanie o czymś ważnym.",
    "Trzecia strona.\n\n---\n\nTekst pod linią poziomą.",
]
_REPORT_ROW_RE = re.compile(r"<tr[^>]*><td>(\d+)</td><td>(\d+)</td>")


@pytest.fixture()
def two_page_pdf(tmp_path: Path) -> Path:
    """Prawdziwy 2-stronicowy PDF z pustymi stronami (A4)."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=595, height=842)
    path = tmp_path / "docs" / "puste.pdf"
    path.parent.mkdir(exist_ok=True)
    with path.open("wb") as stream:
        writer.write(stream)
    return path


@pytest.fixture()
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izolowany config i profile; w rejestrze tylko LiteParse i Scan Pipeline."""
    import pdf2md.engines  # noqa: F401 — rejestracja silników PRZED podmianą listy
    from pdf2md.core import config
    from pdf2md.core.registry import engine_registry
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine
    from pdf2md.scan import profiles

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr(profiles, "_USER_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    monkeypatch.setattr(engine_registry, "_engines", [LiteParseEngine(), ScanPipelineEngine()])
    profile = tmp_path / "liteparse.yaml"
    profile.write_text(
        "name: liteparse-test\nocr: {engine: liteparse}\nllm_cleanup: {enabled: false}\n"
        "output: {markdown: true, epub: false, quality_report: true}\n",
        encoding="utf-8",
    )
    return profile


def _cli(*args: str) -> tuple[int, dict[str, object]]:
    from click.testing import CliRunner

    from pdf2md.cli.main import cli

    result = CliRunner().invoke(cli, [*args, "--json"])
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == result.exit_code
    return result.exit_code, payload


def _file_entry(payload: dict[str, object], command: str) -> dict[str, object]:
    data = payload["data"]
    assert isinstance(data, dict)
    if command == "convert":
        (entry,) = data["files"]
    else:
        entry = data["file"]
    assert isinstance(entry, dict)
    return entry


@pytest.mark.parametrize("existing", [False, True], ids=["nowy-cel", "istniejacy-cel"])
def test_cli_convert_blank_pages_is_empty_output(
    fake: FakeLit, cli_env: Path, two_page_pdf: Path, tmp_path: Path, existing: bool
) -> None:
    fake.install(texts=["", ""])
    out = tmp_path / "wynik" / "puste.md"
    previous = b"# poprzedni dobry wynik\n"
    if existing:
        out.parent.mkdir()
        out.write_bytes(previous)

    code, payload = _cli("convert", str(two_page_pdf), "--engine", "liteparse", "-o", str(out))

    assert code == 1
    entry = _file_entry(payload, "convert")
    assert entry["status"] == "error"
    assert entry["error"]["code"] == "empty_output"  # type: ignore[index]
    if existing:
        assert out.read_bytes() == previous
    else:
        assert not out.exists()
    assert len(fake.runs()) == 1


def test_cli_convert_blank_pages_allow_empty_writes_empty_file(
    fake: FakeLit, cli_env: Path, two_page_pdf: Path, tmp_path: Path
) -> None:
    fake.install(texts=["", ""])
    out = tmp_path / "wynik" / "puste.md"

    code, payload = _cli(
        "convert", str(two_page_pdf), "--engine", "liteparse", "-o", str(out), "--allow-empty"
    )

    assert code == 0
    entry = _file_entry(payload, "convert")
    assert entry["status"] == "ok"
    assert entry["chars"] == 0
    assert out.read_bytes() == b""


@pytest.mark.parametrize("existing", [False, True], ids=["nowy-cel", "istniejacy-cel"])
def test_cli_scan_blank_pages_is_empty_output(
    fake: FakeLit, cli_env: Path, two_page_pdf: Path, tmp_path: Path, existing: bool
) -> None:
    fake.install(texts=["", ""])
    out_dir = tmp_path / "skan"
    seeded = {out_dir / "book.md": b"# poprzednia ksiazka\n", out_dir / "report.html": b"<p>"}
    if existing:
        out_dir.mkdir()
        for path, content in seeded.items():
            path.write_bytes(content)

    code, payload = _cli("scan", str(two_page_pdf), "--profile", str(cli_env), "-o", str(out_dir))

    assert code == 1
    entry = _file_entry(payload, "scan")
    assert entry["status"] == "error"
    assert entry["error"]["code"] == "empty_output"  # type: ignore[index]
    if existing:
        for path, content in seeded.items():
            assert path.read_bytes() == content
        assert sorted(p.name for p in out_dir.iterdir()) == ["book.md", "report.html"]
    else:
        assert not (out_dir / "book.md").exists()
        assert not (out_dir / "report.html").exists()


def test_cli_scan_blank_pages_allow_empty_writes_empty_book(
    fake: FakeLit, cli_env: Path, two_page_pdf: Path, tmp_path: Path
) -> None:
    fake.install(texts=["", ""])
    out_dir = tmp_path / "skan"

    code, payload = _cli(
        "scan", str(two_page_pdf), "--profile", str(cli_env), "-o", str(out_dir), "--allow-empty"
    )

    assert code == 0
    entry = _file_entry(payload, "scan")
    assert entry["status"] == "ok"
    assert entry["pages"] == 2
    assert (out_dir / "book.md").read_bytes() == b""


def test_cli_scan_report_has_one_row_per_page(
    fake: FakeLit, cli_env: Path, pdf: Path, tmp_path: Path
) -> None:
    fake.install(texts=SCAN_TEXTS)
    out_dir = tmp_path / "skan"

    code, payload = _cli("scan", str(pdf), "--profile", str(cli_env), "-o", str(out_dir))

    assert code == 0
    entry = _file_entry(payload, "scan")
    assert entry["status"] == "ok"
    assert entry["pages"] == 3
    report = (out_dir / "report.html").read_text(encoding="utf-8")
    rows = [(int(page), int(chars)) for page, chars in _REPORT_ROW_RE.findall(report)]
    assert rows == [(1, 16), (2, 62), (3, 46)]
    assert [chars for _, chars in rows] == [len(text) for text in SCAN_TEXTS]
    book = (out_dir / "book.md").read_text(encoding="utf-8")
    assert "-----" not in book  # separator stron lit nie trafia do książki
    assert "Tekst pod linią poziomą." in book


# --- rejestracja, katalog, wybór ---------------------------------------------------------


def test_engine_flags() -> None:
    engine = LiteParseEngine()
    assert engine.name == "LiteParse"
    assert engine.supports_ocr is True
    assert engine.supports_llm is False
    assert engine.requires_gpu is False


def test_registered_after_existing_engines_and_before_meta_pipeline() -> None:
    import pdf2md.engines  # noqa: F401
    from pdf2md.core.registry import engine_registry

    names = [engine.name for engine in engine_registry.get_all()]
    assert "LiteParse" in names
    # GUI wybiera pierwszy dostępny silnik — LiteParse nie może wyprzedzić dotychczasowych.
    for earlier in ("PyMuPDF4LLM", "Marker", "Docling", "MinerU", "VLM Endpoint", "PaddleOCR-VL"):
        assert names.index(earlier) < names.index("LiteParse")
    assert "Surya" not in names  # samodzielna Surya 0.17 usunięta (E12)
    assert names.index("LiteParse") < names.index("Scan Pipeline (premium)")


def test_catalog_entry_with_licenses() -> None:
    from pdf2md.core.engine_catalog import catalog_entry

    entry = catalog_entry("liteparse")
    assert entry is not None
    assert entry["key"] == "liteparse"
    assert entry["name"] == "LiteParse"
    assert entry["ocr"] is True
    assert entry.get("gpu", False) is False
    assert entry["min_vram_gb"] == 0
    assert entry["package"] == ""
    license_text = str(entry["license"])
    assert "Apache-2.0" in license_text
    assert "OCRia-nano" in license_text
    assert "lit models pull ocria-nano" in str(entry["hint"])


def test_cli_finds_engine_by_key() -> None:
    from pdf2md.cli.main import _find_engine, _startup

    _startup()
    engine = _find_engine("liteparse")
    assert isinstance(engine, LiteParseEngine)


def test_scan_pipeline_never_falls_back_to_liteparse() -> None:
    from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine
    from pdf2md.scan.profiles import scan_ocr_engine_keys

    pipeline = ScanPipelineEngine()
    # Jawny wybór w profilu jest możliwy, ale zapasowo pipeline bierze tylko Suryę.
    assert "liteparse" in scan_ocr_engine_keys()
    assert "liteparse" not in pipeline._candidate_ocr_keys({})


def test_bench_default_engine_is_not_liteparse() -> None:
    from pdf2md.cli.main import BENCH_DEFAULT_ENGINE

    assert BENCH_DEFAULT_ENGINE != "liteparse"


def test_module_has_no_python_dependency_on_liteparse() -> None:
    source = Path(liteparse_engine.__file__).read_text(encoding="utf-8")
    assert "import liteparse" not in source
    assert "from liteparse" not in source
