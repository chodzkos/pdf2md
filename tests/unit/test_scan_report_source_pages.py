"""report.html Scan Pipeline: kolumna „Strona" to numer strony PDF-a źródłowego.

Silnik OCR pomijający stronę (strażnik VLM: ``failed_pages``, brak pliku w ``md_pages``) nie
może przesuwać numeracji w raporcie. Testy idą przez prawdziwy ``ScanPipelineEngine.convert``
i czytają opublikowany ``report.html``. Atrapy OCR i dostawcy korekty nie używają sieci
ani modeli. Plikowy OCR zapisuje ``md_pages`` tak jak ``VLMEndpointEngine``.

Przypadek „wszystkie strony odrzucone" idzie przez prawdziwe ``pdf2md scan --allow-empty
--json`` (Click): pusta książka jest publikowana, ale raport nie może wymyślać strony.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from click.testing import CliRunner
from loguru import logger
from pypdf import PdfReader, PdfWriter

from pdf2md.cli.main import cli
from pdf2md.core import config
from pdf2md.core.registry import engine_registry
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine

_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL_RE = re.compile(r"<td>(.*?)</td>", re.S)


def _page_text(number: int) -> str:
    """Tekst strony o długości zależnej od numeru — metryki wskazują, czyja to treść."""
    return f"Source page {number} " + "x" * (40 + 10 * number)


def _rejection_warning(number: int) -> str:
    """Ostrzeżenie strażnika o odrzuconej stronie źródła — jedno na stronę."""
    return f"Strona {number}: odrzucona przez strażnika OCR (test)"


def _make_pdf(path: Path, pages: int) -> Path:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


class _SkippingOCREngine(ConversionEngine):
    """OCR każdej strony PDF-a; strony z ``skip`` odrzuca jak strażnik ``VLMEndpointEngine``."""

    name = "SkippingOCR"
    description = "test"
    supports_ocr = True
    supports_llm = False

    def __init__(self, skip: set[int], blank: frozenset[int] = frozenset()) -> None:
        self._skip = skip
        self._blank = blank  # strony przyjęte, ale bez treści (plik md_pages istnieje)

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        md_pages = Path(str(kwargs["output_dir"])) / "md_pages"
        md_pages.mkdir(parents=True, exist_ok=True)
        texts: list[str] = []
        failed: list[int] = []
        warnings: list[str] = []
        total = len(PdfReader(pdf_path).pages)
        for number in range(1, total + 1):
            if number in self._skip:
                failed.append(number)
                warnings.append(_rejection_warning(number))
                continue
            text = "" if number in self._blank else _page_text(number)
            texts.append(text)
            (md_pages / f"page_{number:04d}.md").write_text(text, encoding="utf-8")
        return ConversionResult(
            markdown="\n\n---\n\n".join(t for t in texts if t.strip()),
            engine_used=self.name,
            pages=total,
            warnings=warnings,
            metadata={"failed_pages": failed},
        )


def _report_rows(report: Path) -> list[list[str]]:
    body = report.read_text(encoding="utf-8").split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    return [_CELL_RE.findall(row) for row in _ROW_RE.findall(body)]


def _expected_row(number: int) -> list[str]:
    return [str(number), str(len(_page_text(number))), "0", "0", "0", "nie"]


def _run(
    tmp_path: Path, *, pages: int, ocr: ConversionEngine, llm_provider: object = None
) -> tuple[ConversionResult, Path]:
    pdf = _make_pdf(tmp_path / "ksiazka.pdf", pages)
    out = tmp_path / "out"
    result = ScanPipelineEngine().convert(
        str(pdf),
        output_dir=str(out),
        ocr_engine=ocr,
        llm_provider=llm_provider,
        profile={"output": {"epub": False, "quality_report": True}},
    )
    report = out / "report.html"
    assert result.metadata["report_path"] == str(report)
    return result, report


def test_report_keeps_source_number_when_first_page_skipped(tmp_path: Path) -> None:
    """PDF 2 strony, OCR pomija stronę 1 → jedyny wiersz raportu to strona 2."""
    result, report = _run(tmp_path, pages=2, ocr=_SkippingOCREngine({1}))

    assert result.pages == 2
    assert result.metadata["failed_pages"] == [1]
    assert _report_rows(report) == [_expected_row(2)]


def test_report_keeps_source_numbers_when_middle_page_skipped(tmp_path: Path) -> None:
    """PDF 3 strony, OCR pomija stronę 2 → wiersze raportu to strony 1 i 3."""
    result, report = _run(tmp_path, pages=3, ocr=_SkippingOCREngine({2}))

    assert result.pages == 3
    assert result.metadata["failed_pages"] == [2]
    assert _report_rows(report) == [_expected_row(1), _expected_row(3)]


def test_report_numbering_stays_continuous_without_skips(tmp_path: Path) -> None:
    """Bez pominiętych stron numeracja jest ciągła: 1, 2, 3."""
    _result, report = _run(tmp_path, pages=3, ocr=_SkippingOCREngine(set()))

    assert _report_rows(report) == [_expected_row(1), _expected_row(2), _expected_row(3)]


@pytest.mark.parametrize("explicit_pages", [False, True], ids=["markdown", "page_markdowns"])
def test_report_uses_failed_pages_without_page_files(tmp_path: Path, explicit_pages: bool) -> None:
    texts = [_page_text(2), _page_text(3)]
    ocr = Mock(spec=ConversionEngine)
    ocr.convert.return_value = ConversionResult(
        markdown="" if explicit_pages else "\n\n---\n\n".join(texts),
        page_markdowns=texts if explicit_pages else None,
        engine_used="MemoryOCR",
        pages=3,
        metadata={"failed_pages": [1]},
    )

    _, report = _run(tmp_path, pages=3, ocr=ocr)

    assert _report_rows(report) == [_expected_row(2), _expected_row(3)]


def test_report_keeps_source_numbers_after_batch_correction(tmp_path: Path) -> None:
    """Korekta zmienia długości tekstów, pomija pustą stronę 3, ale nie jej wiersz."""
    ocr = _SkippingOCREngine({2}, blank=frozenset({3}))
    provider = Mock()
    provider.name = "TestLLM"
    provider.correct.side_effect = lambda text, **kwargs: text + "!"

    _, report = _run(tmp_path, pages=4, ocr=ocr, llm_provider=provider)

    corrected = [call.args[0] for call in provider.correct.call_args_list]
    assert corrected == [_page_text(1), _page_text(4)]
    assert [row[:2] for row in _report_rows(report)] == [
        ["1", str(len(_page_text(1) + "!"))],
        ["3", "0"],
        ["4", str(len(_page_text(4) + "!"))],
    ]


def test_validation_warns_only_for_mismatched_page_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(logger, "warning", warnings.append)
    engine = ScanPipelineEngine()
    pages = [_page_text(2), _page_text(4)]

    engine._validate_pages(pages)
    engine._validate_pages(pages, [2, 4])
    assert not warnings

    rows = engine._validate_pages(pages, [2])
    assert [row["page"] for row in rows] == [1, 2]
    assert len(warnings) == 1
    assert "numeracja według pozycji" in warnings[0]


# ── pdf2md scan --allow-empty --json: wszystkie strony odrzucone ─────────────


class _CliPipeline(ScanPipelineEngine):
    """Prawdziwy Scan Pipeline pod CLI: OCR-atrapa, bez korekty LLM i sond środowiska."""

    def __init__(self, ocr: ConversionEngine) -> None:
        super().__init__()
        self._test_ocr = ocr

    def is_available(self) -> bool:
        return True

    def is_available_for(self, profile: object) -> bool:
        return True

    def _select_ocr_engine(
        self, explicit: object, profile: dict[str, object], warnings: list[str]
    ) -> Any:
        return self._test_ocr

    def _select_llm_provider(
        self, explicit: object, profile: dict[str, object], model: object, warnings: list[str]
    ) -> Any:
        return None


@pytest.fixture()
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Izoluje config, profile użytkownika i logowanie; zwraca ścieżkę profilu bez EPUB-u."""
    from pdf2md.scan import profiles

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr(profiles, "_USER_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    profile = tmp_path / "raport.yaml"
    profile.write_text(
        "name: raport-test\ndpi: 100\nocr: {engine: vlm-endpoint}\n"
        "llm_cleanup: {enabled: false}\n"
        "output: {markdown: true, epub: false, quality_report: true}\n",
        encoding="utf-8",
    )
    return profile


def _scan_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: Path,
    ocr: ConversionEngine,
    *extra: str,
) -> tuple[int, dict[str, Any], Path]:
    monkeypatch.setattr(engine_registry, "_engines", [_CliPipeline(ocr)])
    pdf = _make_pdf(tmp_path / "ksiazka.pdf", 2)
    out = tmp_path / "out"
    result = CliRunner().invoke(
        cli, ["scan", str(pdf), "--profile", str(profile), "-o", str(out), "--json", *extra]
    )
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == result.exit_code
    return result.exit_code, payload, out


def test_cli_scan_allow_empty_all_pages_rejected_reports_no_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_env: Path
) -> None:
    """PDF 2 strony, OCR odrzuca obie → pusta książka opublikowana, raport BEZ wierszy.

    Żadna strona nie została przyjęta, więc wiersz „strona 1, 0 znaków" byłby zmyślony —
    o odrzuceniu mówią ostrzeżenia (po jednym na stronę źródła).
    """
    code, payload, out = _scan_json(
        tmp_path, monkeypatch, cli_env, _SkippingOCREngine({1, 2}), "--allow-empty"
    )

    assert code == 0, payload
    assert payload["ok"] is True
    data = payload["data"]
    assert data["allow_empty"] is True
    entry = data["file"]
    assert entry["status"] == "ok"
    assert entry["pages"] == 2
    assert entry["chars"] == 0
    assert entry["output"] == str(out / "book.md")
    assert (out / "book.md").read_text(encoding="utf-8").strip() == ""
    assert data["report"] == str(out / "report.html")
    assert _report_rows(out / "report.html") == []
    for number in (1, 2):
        assert entry["warnings"].count(_rejection_warning(number)) == 1
    assert any(w.startswith("empty_output:") for w in entry["warnings"])


def test_cli_scan_allow_empty_accepted_blank_page_keeps_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_env: Path
) -> None:
    """Kontrola: strona 1 odrzucona, strona 2 przyjęta jako pusta → jeden wiersz: strona 2, 0."""
    code, payload, out = _scan_json(
        tmp_path,
        monkeypatch,
        cli_env,
        _SkippingOCREngine({1}, blank=frozenset({2})),
        "--allow-empty",
    )

    assert code == 0, payload
    entry = payload["data"]["file"]
    assert entry["status"] == "ok"
    assert entry["pages"] == 2
    assert (out / "book.md").read_text(encoding="utf-8").strip() == ""
    rows = _report_rows(out / "report.html")
    assert len(rows) == 1
    assert rows[0][:2] == ["2", "0"]  # strona źródła 2, zero znaków
    assert entry["warnings"].count(_rejection_warning(1)) == 1
    assert _rejection_warning(2) not in entry["warnings"]


def test_cli_scan_all_pages_rejected_without_allow_empty_publishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_env: Path
) -> None:
    """Bez --allow-empty nic się nie zmienia: empty_output, kod 1, żadnych artefaktów."""
    code, payload, out = _scan_json(tmp_path, monkeypatch, cli_env, _SkippingOCREngine({1, 2}))

    assert code == 1
    entry = payload["data"]["file"]
    assert entry["error"]["code"] == "empty_output"
    assert entry["pages"] == 2
    assert entry["output"] is None
    assert payload["data"]["report"] is None
    for number in (1, 2):
        assert _rejection_warning(number) in entry["warnings"]
    assert not (out / "book.md").exists()
    assert not (out / "report.html").exists()
