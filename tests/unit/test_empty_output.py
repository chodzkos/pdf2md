"""E02: pusty Markdown to wynik wadliwy — `Converter` (ostrzeżenie, brak zapisu) i porównywarka."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pdf2md.core import history
from pdf2md.core.compare import compare_engines
from pdf2md.core.converter import EMPTY_OUTPUT_CODE, Converter, empty_output_message
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.llm.base import LLMProvider, LLMResult


class FakeEngine(ConversionEngine):
    """Silnik-atrapa: stały Markdown albo wyjątek."""

    def __init__(
        self, name: str, *, markdown: str = "# Tytuł\n", raises: Exception | None = None
    ) -> None:
        self.name = name
        self.description = "atrapa"
        self.supports_ocr = False
        self.supports_llm = False
        self._markdown = markdown
        self._raises = raises

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        if self._raises is not None:
            raise self._raises
        markdown = "" if Path(pdf_path).name.startswith("pusty") else self._markdown
        return ConversionResult(markdown=markdown, engine_used=self.name, pages=1)


def _pdf(tmp_path: Path, name: str = "doc.pdf") -> Path:
    pdf = tmp_path / name
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
    return pdf


def _llm(output: str) -> LLMProvider:
    llm = MagicMock(spec=LLMProvider)
    llm.name = "mock_llm"
    llm.postprocess.return_value = LLMResult(text=output, provider_used="mock_llm")
    return llm


def test_empty_output_code_is_frozen() -> None:
    assert EMPTY_OUTPUT_CODE == "empty_output"
    message = empty_output_message("Silnik")
    assert "empty_output" in message
    assert "Silnik" in message


# ── Converter ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("markdown", ["", "  \n\t\n"])
def test_converter_empty_result_gets_warning_and_is_not_written(
    tmp_path: Path, markdown: str
) -> None:
    out = tmp_path / "out" / "doc.md"

    result = Converter().convert(
        str(_pdf(tmp_path)), FakeEngine("E", markdown=markdown), output_path=str(out)
    )

    assert result.is_empty
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("empty_output:")
    assert not out.exists()
    assert not out.parent.exists()


def test_converter_empty_result_does_not_overwrite_existing_file(tmp_path: Path) -> None:
    out = tmp_path / "doc.md"
    out.write_text("# stary wynik", encoding="utf-8")

    Converter().convert(str(_pdf(tmp_path)), FakeEngine("E", markdown=""), output_path=str(out))

    assert out.read_text(encoding="utf-8") == "# stary wynik"


def test_converter_empty_result_recorded_as_error_in_history(tmp_path: Path) -> None:
    Converter().convert(str(_pdf(tmp_path)), FakeEngine("E", markdown=""))

    (entry,) = history.list_recent()
    assert entry.status == "error"
    assert "empty_output" in entry.error_msg


def test_converter_allow_empty_writes_file_and_keeps_warning(tmp_path: Path) -> None:
    out = tmp_path / "doc.md"

    result = Converter().convert(
        str(_pdf(tmp_path)), FakeEngine("E", markdown=""), output_path=str(out), allow_empty=True
    )

    assert out.read_text(encoding="utf-8") == ""
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("empty_output:")
    (entry,) = history.list_recent()
    assert entry.status == "ok"


def test_converter_llm_emptying_the_document_is_empty_output(tmp_path: Path) -> None:
    out = tmp_path / "doc.md"

    result = Converter().convert(
        str(_pdf(tmp_path)), FakeEngine("E"), llm=_llm(" \n"), output_path=str(out)
    )

    assert result.is_empty
    assert result.warnings[0].startswith("empty_output:")
    assert not out.exists()


@pytest.mark.parametrize("allow_empty", [False, True])
def test_converter_does_not_send_empty_engine_output_to_llm(
    tmp_path: Path, allow_empty: bool
) -> None:
    """Pusty wynik silnika nie trafia do LLM — model nie może „dopisać" treści do pustki."""
    out = tmp_path / "doc.md"
    llm = _llm("# Tekst wymyślony przez model\n")

    result = Converter().convert(
        str(_pdf(tmp_path)),
        FakeEngine("E", markdown=" \n"),
        llm=llm,
        llm_mode="whole_document",
        output_path=str(out),
        allow_empty=allow_empty,
    )

    llm.postprocess.assert_not_called()  # type: ignore[attr-defined]
    assert result.is_empty
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("empty_output:")
    assert out.exists() is allow_empty
    if allow_empty:
        assert out.read_text(encoding="utf-8").strip() == ""


def test_converter_still_sends_non_empty_output_to_llm(tmp_path: Path) -> None:
    llm = _llm("# poprawiony\n")

    result = Converter().convert(str(_pdf(tmp_path)), FakeEngine("E"), llm=llm)

    llm.postprocess.assert_called_once()  # type: ignore[attr-defined]
    assert result.markdown == "# poprawiony\n"


def test_converter_does_not_duplicate_engine_empty_output_warning(tmp_path: Path) -> None:
    class _WarningEngine(FakeEngine):
        def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
            return ConversionResult(
                markdown="", engine_used=self.name, pages=1, warnings=["empty_output: z silnika"]
            )

    result = Converter().convert(str(_pdf(tmp_path)), _WarningEngine("E"))

    assert result.warnings == ["empty_output: z silnika"]


def test_converter_non_empty_result_has_no_warning(tmp_path: Path) -> None:
    out = tmp_path / "doc.md"

    result = Converter().convert(str(_pdf(tmp_path)), FakeEngine("E"), output_path=str(out))

    assert not result.is_empty
    assert result.warnings == []
    assert out.read_text(encoding="utf-8") == "# Tytuł\n"


def test_converter_batch_skips_empty_and_writes_rest(tmp_path: Path) -> None:
    empty_pdf = _pdf(tmp_path, "pusty.pdf")
    good_pdf = _pdf(tmp_path, "dobry.pdf")
    out_dir = tmp_path / "out"

    results = Converter().convert_batch(
        [str(empty_pdf), str(good_pdf)], FakeEngine("E"), output_dir=str(out_dir)
    )

    assert results[0].warnings[0].startswith("empty_output:")
    assert results[1].warnings == []
    assert sorted(path.name for path in out_dir.iterdir()) == ["dobry.md"]


def test_converter_batch_allow_empty_writes_empty_file(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"

    Converter().convert_batch(
        [str(_pdf(tmp_path, "pusty.pdf"))],
        FakeEngine("E"),
        output_dir=str(out_dir),
        allow_empty=True,
    )

    assert (out_dir / "pusty.md").read_text(encoding="utf-8") == ""


# ── porównywarka ─────────────────────────────────────────────────────────────


def test_compare_engines_marks_empty_output_as_error(tmp_path: Path) -> None:
    engines = [FakeEngine("Pusty", markdown=" \n"), FakeEngine("Dobry")]

    empty, good = compare_engines(_pdf(tmp_path), engines, tmp_path / "out")

    assert empty.status == "error"
    assert empty.error_code == "empty_output"
    assert empty.error is not None
    assert "empty_output" in empty.error
    assert empty.output_path is None
    assert empty.metrics is None
    assert good.status == "ok"
    assert good.error_code is None
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["doc_Dobry.md"]


def test_compare_engines_allow_empty_keeps_empty_result(tmp_path: Path) -> None:
    (result,) = compare_engines(
        _pdf(tmp_path), [FakeEngine("Pusty", markdown="")], tmp_path / "out", allow_empty=True
    )

    assert result.status == "ok"
    assert result.metrics is not None
    assert result.metrics.chars == 0
    assert (tmp_path / "out" / "doc_Pusty.md").exists()


def test_compare_engines_exception_has_error_code(tmp_path: Path) -> None:
    (result,) = compare_engines(
        _pdf(tmp_path), [FakeEngine("Wybuch", raises=RuntimeError("boom"))], tmp_path / "out"
    )

    assert result.status == "error"
    assert result.error_code == "engine_error"
    assert result.error == "boom"
