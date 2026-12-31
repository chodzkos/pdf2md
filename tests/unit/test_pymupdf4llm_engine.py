"""Testy adaptera PyMuPDF4LLM (E06) bez importowania realnego silnika.

Wersje pakietów podaje atrapa ``importlib.metadata.version``, a ``pymupdf`` zastępuje
atrapa modułu — żaden test nie ładuje PyMuPDF, RapidOCR ani modeli.
"""

from __future__ import annotations

import importlib.metadata
import json
import re
import sys
import tomllib
from pathlib import Path

import pytest
from click.testing import CliRunner

from pdf2md.engines import pymupdf4llm_engine
from pdf2md.engines.pymupdf4llm_engine import OCR_LITE_MIN, PyMuPDF4LLMEngine

_ROOT = Path(__file__).resolve().parents[2]

#: Środowisko z PyMuPDF 2.2 bez RapidOCR (onnxruntime jest zależnością PyMuPDF 2.2).
BASE_22 = {"pymupdf": "2.2", "pymupdf4llm": "2.2", "onnxruntime": "1.25.0"}
#: To samo z dodatkiem ``ocr-lite``.
OCR_LITE_22 = {**BASE_22, "rapidocr": "3.9.0"}


def _installed(monkeypatch: pytest.MonkeyPatch, versions: dict[str, str]) -> None:
    def fake_version(package: str) -> str:
        try:
            return versions[package.lower()]
        except KeyError:
            raise importlib.metadata.PackageNotFoundError(package) from None

    monkeypatch.setattr(importlib.metadata, "version", fake_version)


#: Atrapa ``OCRMode.SELECT_KEEP_OLD`` — wartość rozpoznawalna w asercjach.
KEEP_OLD = "OCRMode.SELECT_KEEP_OLD"


def _rapidocr_exec_ocr(page: object = None, **kwargs: object) -> None:
    """Atrapa ``pymupdf4llm.ocr.rapidocr_api.exec_ocr``; strona-atrapa zapisuje wywołanie."""
    if isinstance(page, _FakePage):
        page.events.append(("ocr", kwargs))


class _FakePage:
    """Strona-atrapa: ``scan`` to wynik reguły skanu ze stopką, ``hidden`` — widoczność tekstu
    (``None`` = strona bez tekstu)."""

    def __init__(self, number: int, *, scan: bool, hidden: bool | None) -> None:
        self.number = number
        self.scan = scan
        self.hidden = hidden
        self.events: list[tuple[str, object]] = []

    def get_text(self, kind: str, *, flags: int | None = None) -> dict[str, object] | str:
        if kind == "text":  # zwykły tekst strony: ostrzeżenie o stronach z obrazem (#169)
            return "" if self.hidden is None else "1"
        # flags=0 (bez TEXT_PRESERVE_IMAGES): PyMuPDF nie oddaje bloków obrazów ani ich bajtów.
        assert (kind, flags) == ("dict", 0)
        if self.hidden is None:
            return {"blocks": []}
        spans = [{"text": "1", "hidden": self.hidden}, {"text": "  ", "hidden": False}]
        return {"blocks": [{"type": 0, "lines": [{"spans": spans}]}]}

    def get_image_info(self) -> list[dict[str, object]]:
        return []  # strona-atrapa nie ma obrazów

    def remove_rotation(self) -> None:
        self.events.append(("remove_rotation", None))


class _FakeDoc:
    def __init__(self, captured: dict[str, object]) -> None:
        self._captured = captured
        self.page_count = 4

    def to_markdown(self, **kwargs: object) -> str:
        self._captured["to_markdown"] = kwargs
        self._captured["stdout"] = sys.stdout
        return "# markdown"

    def close(self) -> None:
        self._captured["closed"] = True


class _BrokenDoc(_FakeDoc):
    def to_markdown(self, **kwargs: object) -> str:
        raise ValueError("uszkodzony PDF")


class _PagedDoc(_FakeDoc):
    """PDF-atrapa ze stronami; ``to_markdown`` oddaje wykonawcy OCR każdą wybraną stronę."""

    is_pdf = True

    def __init__(self, captured: dict[str, object], pages: list[_FakePage]) -> None:
        super().__init__(captured)
        self.pages = pages
        self.page_count = len(pages)

    def load_page(self, number: int) -> _FakePage:
        return self.pages[number]

    def to_markdown(self, **kwargs: object) -> str:
        ocr_function = kwargs.get("ocr_function")
        selected = kwargs.get("pages")
        for page in self.pages:
            chosen = selected is None or selected in (page.number, [page.number])
            if callable(ocr_function) and chosen:
                ocr_function(page, dpi=150, language="eng", keep_ocr_text=False)
        return super().to_markdown(**kwargs)


def _fake_pymupdf(
    monkeypatch: pytest.MonkeyPatch,
    captured: dict[str, object],
    *,
    fail: bool = False,
    pages: list[_FakePage] | None = None,
) -> None:
    class FakePymupdf:
        @staticmethod
        def open(path: str) -> _FakeDoc:
            captured["opened"] = path
            if pages is not None:
                return _PagedDoc(captured, pages)
            return _BrokenDoc(captured) if fail else _FakeDoc(captured)

    class FakeOcrPackage:
        class OCRMode:
            SELECT_KEEP_OLD = KEEP_OLD

    class FakeRapidocrApi:
        exec_ocr = staticmethod(_rapidocr_exec_ocr)

    class FakeAnalyzePage:
        @staticmethod
        def is_ocr_span(span: dict[str, object]) -> bool:
            return bool(span["hidden"])

    modules = {
        "pymupdf": FakePymupdf,
        "pymupdf4llm.ocr": FakeOcrPackage,
        "pymupdf4llm.ocr.rapidocr_api": FakeRapidocrApi,
        "pymupdf4llm.ocr.analyze_page": FakeAnalyzePage,
    }
    # Reguła skanu z samą stopką (pdf_type) ma własne testy; tu odpowiada za nią atrapa strony.
    monkeypatch.setattr(
        pymupdf4llm_engine,
        "is_scan_page_with_only_footer_or_page_number",
        lambda page: page.scan,
        raising=False,
    )

    def fake_import_module(name: str) -> object:
        imported = captured.setdefault("imported", [])
        assert isinstance(imported, list)
        imported.append(name)
        if name not in modules:
            raise AssertionError(f"adapter nie powinien importować {name!r}")
        return modules[name]

    monkeypatch.setattr(pymupdf4llm_engine.importlib, "import_module", fake_import_module)


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "doc.pdf"
    path.write_bytes(b"%PDF-1.7\n")
    return path


# ── dostępność ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("version", ["2.2", "2.2.1", "2.3", "3.0"])
def test_is_available_with_pymupdf_2_2_or_newer(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    _installed(monkeypatch, {"pymupdf": version})

    assert PyMuPDF4LLMEngine().is_available() is True


@pytest.mark.parametrize(
    "versions",
    [
        {},
        {"pymupdf4llm": "1.28.0", "pymupdf": "1.28.0"},
        {"pymupdf": "2"},  # niepełna wersja < 2.2
        # Sam shim pymupdf4llm bez PyMuPDF nie wystarczy — kod 4LLM jest w kole pymupdf 2.x.
        {"pymupdf4llm": "2.2"},
    ],
)
def test_is_unavailable_without_pymupdf_2_2(
    monkeypatch: pytest.MonkeyPatch, versions: dict[str, str]
) -> None:
    _installed(monkeypatch, versions)

    assert PyMuPDF4LLMEngine().is_available() is False


@pytest.mark.parametrize(
    "version",
    [
        "2.2rc1",  # wydanie próbne przed 2.2 — nie ma jeszcze gwarancji API 2.2
        "2.2.0b1",
        "2.2.dev0",
        "",  # uszkodzone metadane
        "nieznana",
        "2.2-niepoprawna+",
    ],
)
def test_is_unavailable_with_prerelease_or_invalid_pymupdf_version(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    _installed(monkeypatch, {"pymupdf": version, "pymupdf4llm": "2.2"})

    assert PyMuPDF4LLMEngine().is_available() is False


def test_convert_with_prerelease_pymupdf_names_required_version(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    _installed(monkeypatch, {**OCR_LITE_22, "pymupdf": "2.2rc1"})
    captured: dict[str, object] = {}
    _fake_pymupdf(monkeypatch, captured)

    with pytest.raises(RuntimeError, match=r">= 2\.2 \(jest 2\.2rc1\)"):
        PyMuPDF4LLMEngine().convert(str(pdf))

    assert "imported" not in captured


def test_convert_with_old_pymupdf_names_required_version(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    _installed(monkeypatch, {"pymupdf4llm": "1.28.0", "pymupdf": "1.28.0"})

    with pytest.raises(RuntimeError, match=r"2\.2") as exc:
        PyMuPDF4LLMEngine().convert(str(pdf))

    assert "1.28.0" in str(exc.value)
    assert "--extra pymupdf" in str(exc.value)


# ── supports_ocr: obecność pakietów w wymaganych wersjach ─────────────────────


def test_supports_ocr_false_without_rapidocr(monkeypatch: pytest.MonkeyPatch) -> None:
    _installed(monkeypatch, BASE_22)

    assert PyMuPDF4LLMEngine().supports_ocr is False


def test_supports_ocr_true_with_ocr_lite(monkeypatch: pytest.MonkeyPatch) -> None:
    _installed(monkeypatch, OCR_LITE_22)

    assert PyMuPDF4LLMEngine().supports_ocr is True


def test_supports_ocr_follows_environment_after_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rejestr tworzy silnik przy imporcie — flaga nie może zamrozić stanu z tamtej chwili."""
    _installed(monkeypatch, BASE_22)
    engine = PyMuPDF4LLMEngine()
    assert engine.supports_ocr is False

    _installed(monkeypatch, OCR_LITE_22)

    assert engine.supports_ocr is True


@pytest.mark.parametrize(
    "versions",
    [
        # RapidOCR bez onnxruntime nie ma czym liczyć.
        {"pymupdf": "2.2", "rapidocr": "3.9.0"},
        # Za stare wersje: backend RapidOCR w PyMuPDF 2.2 wymaga rapidocr 3.9+.
        {**BASE_22, "rapidocr": "3.8.2"},
        {**OCR_LITE_22, "onnxruntime": "1.19.2"},
        # Wydania próbne przed wymaganym minimum i uszkodzone metadane — zachowawczo bez OCR.
        {**BASE_22, "rapidocr": "3.9.0rc1"},
        {**OCR_LITE_22, "onnxruntime": "1.20.0b1"},
        {**OCR_LITE_22, "rapidocr": "nieznana"},
        # Pakiety OCR przy starym PyMuPDF: 1.x nie ma ścieżki OCR przez RapidOCR.
        {"pymupdf": "1.28.0", "pymupdf4llm": "1.28.0", "rapidocr": "3.9.0", "onnxruntime": "1.25"},
    ],
)
def test_supports_ocr_false_with_unsupported_environment(
    monkeypatch: pytest.MonkeyPatch, versions: dict[str, str]
) -> None:
    _installed(monkeypatch, versions)

    assert PyMuPDF4LLMEngine().supports_ocr is False


# ── konwersja przez Document.to_markdown() ────────────────────────────────────


def test_convert_without_ocr_disables_pymupdf_ocr(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    _installed(monkeypatch, BASE_22)
    captured: dict[str, object] = {}
    _fake_pymupdf(monkeypatch, captured)

    result = PyMuPDF4LLMEngine().convert(str(pdf), lang="pol+eng")

    assert (result.markdown, result.pages, result.engine_used) == ("# markdown", 4, "PyMuPDF4LLM")
    assert captured["opened"] == str(pdf)
    assert captured["closed"] is True
    # PyMuPDF 2.2 ma use_ocr=True domyślnie — bez RapidOCR OCR wyłączony jawnie
    # (żadnego Tesseracta z systemu), a ``lang`` nie trafia do PyMuPDF.
    assert captured["to_markdown"] == {"use_ocr": False}
    assert captured["imported"] == ["pymupdf"]


def test_convert_with_ocr_lite_selects_rapidocr_explicitly(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    """Samo use_ocr=True wybrałoby w PyMuPDF hybrydę z Tesseractem — wykonawca musi być wprost.

    ``lang`` (kody Tesseracta) nie wybiera modelu RapidOCR, więc nie jest przekazywane.
    """
    _installed(monkeypatch, OCR_LITE_22)
    captured: dict[str, object] = {}
    _fake_pymupdf(monkeypatch, captured)

    PyMuPDF4LLMEngine().convert(str(pdf), lang="pol+eng", pages=[0])

    assert captured["to_markdown"] == {
        "pages": [0],
        "use_ocr": KEEP_OLD,
        "ocr_function": _rapidocr_exec_ocr,
    }


@pytest.mark.parametrize("versions", [BASE_22, OCR_LITE_22])
def test_convert_explicit_use_ocr_false_disables_ocr(
    monkeypatch: pytest.MonkeyPatch, pdf: Path, versions: dict[str, str]
) -> None:
    """Jawne ``use_ocr=False`` wyłącza OCR także przy RapidOCR: bez wykonawcy i jego importu."""
    _installed(monkeypatch, versions)
    captured: dict[str, object] = {}
    _fake_pymupdf(monkeypatch, captured)

    PyMuPDF4LLMEngine().convert(str(pdf), use_ocr=False, pages=[0])

    assert captured["to_markdown"] == {"pages": [0], "use_ocr": False}
    assert captured["imported"] == ["pymupdf"]


@pytest.mark.parametrize("versions", [BASE_22, OCR_LITE_22])
@pytest.mark.parametrize(
    "requested",
    # Jawne ``use_ocr=False`` jest respektowane (test wyżej); inne wartości nie wybierają OCR.
    [{"use_ocr": True}, {"use_ocr": 0}, {"force_ocr": True}, {"ocr_function": print}],
)
def test_convert_ignores_caller_ocr_switches(
    monkeypatch: pytest.MonkeyPatch,
    pdf: Path,
    versions: dict[str, str],
    requested: dict[str, object],
) -> None:
    """O OCR decyduje środowisko: bez RapidOCR nie włączy się Tesseract, z nim — inny wykonawca."""
    _installed(monkeypatch, versions)
    captured: dict[str, object] = {}
    _fake_pymupdf(monkeypatch, captured)

    PyMuPDF4LLMEngine().convert(str(pdf), **requested)

    expected = (
        {"use_ocr": KEEP_OLD, "ocr_function": _rapidocr_exec_ocr}
        if "rapidocr" in versions
        else {"use_ocr": False}
    )
    assert captured["to_markdown"] == expected


# ── skan z samą niewidoczną stopką: OCR obrazu mimo SELECT_KEEP_OLD ──────────────────────

_PRE_OCR = ("ocr", {"dpi": 150, "language": "eng", "keep_ocr_text": False})


def _scan_pages() -> list[_FakePage]:
    return [
        _FakePage(0, scan=True, hidden=True),  # skan z samą niewidoczną stopką
        _FakePage(1, scan=False, hidden=True),  # pełna niewidoczna warstwa (po wcześniejszym OCR)
        _FakePage(2, scan=True, hidden=False),  # skan z widoczną stopką — decyduje PyMuPDF
        _FakePage(3, scan=False, hidden=None),  # skan bez tekstu — decyduje PyMuPDF
    ]


def test_convert_reocrs_only_scan_pages_with_hidden_marginal_text(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    """PyMuPDF 2.2 w ``SELECT_KEEP_OLD`` bierze niewidoczną stopkę za gotowy OCR strony."""
    _installed(monkeypatch, OCR_LITE_22)
    captured: dict[str, object] = {}
    pages = _scan_pages()
    _fake_pymupdf(monkeypatch, captured, pages=pages)

    PyMuPDF4LLMEngine().convert(str(pdf), lang="pol+eng")

    options = captured["to_markdown"]
    assert isinstance(options, dict)
    assert options["use_ocr"] == KEEP_OLD and set(options) == {"use_ocr", "ocr_function"}
    # Strona ze stopką: obrót zdjęty jak w bibliotece, jeden OCR — drugi (z to_markdown) pominięty.
    assert pages[0].events == [("remove_rotation", None), _PRE_OCR]
    # Pozostałe strony adapter zostawia PyMuPDF: bez zmian przed to_markdown, OCR z jego decyzji.
    assert [page.events for page in pages[1:]] == [[_PRE_OCR]] * 3


@pytest.mark.parametrize(
    ("selected", "reocr"),
    [
        (0, True),
        ([0], True),
        (-4, True),
        ([-4], True),
        ([-8], True),
        (1, False),
        ([1], False),
        (-1, False),
    ],
)
def test_convert_reocr_respects_selected_pages(
    monkeypatch: pytest.MonkeyPatch, pdf: Path, selected: object, reocr: bool
) -> None:
    _installed(monkeypatch, OCR_LITE_22)
    captured: dict[str, object] = {}
    pages = _scan_pages()
    _fake_pymupdf(monkeypatch, captured, pages=pages)

    PyMuPDF4LLMEngine().convert(str(pdf), pages=selected)

    options = captured["to_markdown"]
    assert isinstance(options, dict) and options["pages"] == selected
    assert (("remove_rotation", None) in pages[0].events) is reocr
    # Bez strony do ponownego OCR wykonawca trafia do PyMuPDF bez opakowania.
    assert (options["ocr_function"] is _rapidocr_exec_ocr) is not reocr


def test_convert_reocr_uses_caller_ocr_dpi_and_language(
    monkeypatch: pytest.MonkeyPatch, pdf: Path
) -> None:
    _installed(monkeypatch, OCR_LITE_22)
    captured: dict[str, object] = {}
    pages = _scan_pages()
    _fake_pymupdf(monkeypatch, captured, pages=pages)

    PyMuPDF4LLMEngine().convert(str(pdf), ocr_dpi=300, ocr_language="pol", pages=[0])

    expected = ("ocr", {"dpi": 300, "language": "pol", "keep_ocr_text": False})
    assert pages[0].events == [("remove_rotation", None), expected]


@pytest.mark.parametrize(
    ("versions", "options"),
    [(BASE_22, {}), (OCR_LITE_22, {"use_ocr": False})],
)
def test_convert_without_ocr_leaves_hidden_footer_pages_untouched(
    monkeypatch: pytest.MonkeyPatch,
    pdf: Path,
    versions: dict[str, str],
    options: dict[str, object],
) -> None:
    _installed(monkeypatch, versions)
    captured: dict[str, object] = {}
    pages = _scan_pages()
    _fake_pymupdf(monkeypatch, captured, pages=pages)

    PyMuPDF4LLMEngine().convert(str(pdf), **options)

    assert captured["to_markdown"] == {"use_ocr": False}
    assert captured["imported"] == ["pymupdf"]
    assert [page.events for page in pages] == [[], [], [], []]


def test_convert_does_not_swap_process_stdout(monkeypatch: pytest.MonkeyPatch, pdf: Path) -> None:
    """Bez lokalnego redirect_stdout: podmiana sys.stdout jest globalna dla wszystkich wątków;
    w ``--json`` stdout przekierowuje CLI (cli/json_output.py)."""
    _installed(monkeypatch, OCR_LITE_22)
    captured: dict[str, object] = {}
    _fake_pymupdf(monkeypatch, captured)
    before = sys.stdout

    PyMuPDF4LLMEngine().convert(str(pdf))

    assert captured["stdout"] is before


def test_convert_closes_document_on_error(monkeypatch: pytest.MonkeyPatch, pdf: Path) -> None:
    _installed(monkeypatch, BASE_22)
    captured: dict[str, object] = {}
    _fake_pymupdf(monkeypatch, captured, fail=True)

    with pytest.raises(ValueError, match="uszkodzony"):
        PyMuPDF4LLMEngine().convert(str(pdf))

    assert captured["closed"] is True


# ── list-engines / doctor: efektywne OCR bez ciężkich importów ────────────────


def _heavy_modules() -> set[str]:
    return {
        name
        for name in sys.modules
        if name.split(".")[0] in {"pymupdf", "pymupdf4llm", "fitz", "rapidocr", "onnxruntime"}
    }


@pytest.fixture
def only_pymupdf(monkeypatch: pytest.MonkeyPatch) -> None:
    import pdf2md.engines  # noqa: F401 — rejestracja przed podmianą listy
    from pdf2md.core.registry import engine_registry

    monkeypatch.setattr(engine_registry, "_engines", [PyMuPDF4LLMEngine()])
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)


def _pymupdf_row() -> dict[str, object]:
    from pdf2md.cli.main import cli

    result = CliRunner().invoke(cli, ["list-engines", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)["data"]["engines"]
    (row,) = [row for row in rows if row["key"] == "pymupdf4llm"]
    assert isinstance(row, dict)
    return row


@pytest.mark.usefixtures("only_pymupdf")
@pytest.mark.parametrize(("versions", "ocr"), [(BASE_22, False), (OCR_LITE_22, True), ({}, False)])
def test_list_engines_reports_effective_ocr(
    monkeypatch: pytest.MonkeyPatch, versions: dict[str, str], ocr: bool
) -> None:
    _installed(monkeypatch, versions)
    heavy_before = _heavy_modules()

    row = _pymupdf_row()

    assert row["ocr"] is ocr
    assert row["available"] is bool(versions)
    assert _heavy_modules() == heavy_before


@pytest.mark.usefixtures("only_pymupdf")
def test_doctor_engine_table_reports_effective_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    from io import StringIO

    from rich.console import Console

    from pdf2md.cli.main import _print_engine_table
    from pdf2md.detection.hardware import HardwareInfo

    _installed(monkeypatch, OCR_LITE_22)
    out = StringIO()
    hw = HardwareInfo(state="no_gpu", name="", vram_gb=None, arch="", driver_cuda="")

    _print_engine_table(hw, Console(file=out, width=300, no_color=True))

    line = next(line for line in out.getvalue().splitlines() if "PyMuPDF4LLM" in line)
    cells = [cell.strip() for cell in re.split(r"[│┃|]", line) if cell.strip()]
    assert cells[4] == "tak"  # kolumna OCR


# ── profil skanu: walidacja ścisła, niezależna od zainstalowanych pakietów ───


@pytest.mark.parametrize("versions", [BASE_22, OCR_LITE_22])
@pytest.mark.parametrize("name", ["pymupdf4llm", "pymupdf", "PyMuPDF4LLM"])
def test_scan_profile_rejects_pymupdf_as_ocr_engine(
    monkeypatch: pytest.MonkeyPatch, versions: dict[str, str], name: str
) -> None:
    """Efektywne OCR w list-engines nie czyni PyMuPDF4LLM silnikiem OCR profilu skanu."""
    from pdf2md.scan.profiles import ProfileError, scan_ocr_engine_keys, validate_scan_profile

    _installed(monkeypatch, versions)

    assert "pymupdf4llm" not in scan_ocr_engine_keys()
    with pytest.raises(ProfileError, match="Nieznany silnik OCR"):
        validate_scan_profile({"ocr": {"engine": name}})


# ── deklaracja zależności ─────────────────────────────────────────────────────


def _extras() -> dict[str, list[str]]:
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras: dict[str, list[str]] = data["project"]["optional-dependencies"]
    return extras


def _spec(deps: list[str], name: str) -> str | None:
    for dep in deps:
        head = dep.split(";")[0].strip()
        if re.split(r"[\[<>=!~ ]", head, maxsplit=1)[0].lower() == name:
            return head
    return None


@pytest.mark.parametrize("extra", ["pymupdf", "engines-core", "ocr-lite"])
def test_pymupdf_extras_require_2_2(extra: str) -> None:
    deps = _extras()[extra]

    assert _spec(deps, "pymupdf4llm") == "pymupdf4llm>=2.2"
    assert _spec(deps, "pymupdf") == "pymupdf>=2.2"


def test_packaging_is_direct_runtime_dependency() -> None:
    """Adapter porównuje wersje przez ``packaging`` — nie może polegać na zależności przechodniej."""
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert _spec(data["project"]["dependencies"], "packaging") is not None


def test_ocr_lite_extra_matches_adapter_minimums() -> None:
    """``uv sync --extra ocr-lite`` samo instaluje wszystko, czego adapter wymaga do OCR."""
    deps = _extras()["ocr-lite"]

    for package, minimum in OCR_LITE_MIN.items():
        assert _spec(deps, package) == f"{package}>={'.'.join(map(str, minimum))}"
