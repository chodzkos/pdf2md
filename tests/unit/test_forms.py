"""Testy ekstrakcji pól formularzy PDF (F10) — parser, serializery i komenda CLI."""

from __future__ import annotations

import codecs
import errno
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from pdf2md.cli.main import cli
from pdf2md.core.forms import (
    FormField,
    extract_form_fields,
    to_csv,
    to_json,
    to_markdown,
)


def _write_form_pdf(path: Path, fields: list[tuple[str | bytes, str]]) -> Path:
    """Buduje PDF z AcroForm — każde pole na osobnej stronie (test wielostronicowości).

    Nazwa jako ``bytes`` trafia do ``/T`` bajt w bajt (kontrola kodowania, #193).
    """
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        ByteStringObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        TextStringObject,
    )

    writer = PdfWriter()
    refs = []
    for name, value in fields:
        page = writer.add_blank_page(width=300, height=300)
        field = DictionaryObject()
        field[NameObject("/FT")] = NameObject("/Tx")
        field[NameObject("/T")] = (
            ByteStringObject(name) if isinstance(name, bytes) else TextStringObject(name)
        )
        field[NameObject("/V")] = TextStringObject(value)
        field[NameObject("/Subtype")] = NameObject("/Widget")
        field[NameObject("/Rect")] = ArrayObject([NumberObject(n) for n in (50, 50, 250, 70)])
        ref = writer._add_object(field)
        page[NameObject("/Annots")] = ArrayObject([ref])
        refs.append(ref)
    acro = DictionaryObject()
    acro[NameObject("/Fields")] = ArrayObject(refs)
    writer._root_object[NameObject("/AcroForm")] = acro
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def _write_nested_form_pdf(
    path: Path, parent_name: bytes, child_name: bytes, value: str, *, mapping: bytes | None = None
) -> Path:
    """PDF z polem potomnym: ``/Parent`` → ``/T`` rodzica, opcjonalnie ``/TM`` potomka."""
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        ByteStringObject,
        DictionaryObject,
        NameObject,
        TextStringObject,
    )

    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    child = DictionaryObject()
    child[NameObject("/FT")] = NameObject("/Tx")
    child[NameObject("/T")] = ByteStringObject(child_name)
    child[NameObject("/V")] = TextStringObject(value)
    if mapping is not None:
        child[NameObject("/TM")] = ByteStringObject(mapping)
    child_ref = writer._add_object(child)
    parent = DictionaryObject()
    parent[NameObject("/T")] = ByteStringObject(parent_name)
    parent[NameObject("/Kids")] = ArrayObject([child_ref])
    parent_ref = writer._add_object(parent)
    child[NameObject("/Parent")] = parent_ref
    acro = DictionaryObject()
    acro[NameObject("/Fields")] = ArrayObject([parent_ref])
    writer._root_object[NameObject("/AcroForm")] = acro
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def _plain_pdf(path: Path) -> Path:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


# ── parser (prawdziwy round-trip pypdf) ──────────────────────────────────────


def test_extract_form_fields_multipage(tmp_path: Path) -> None:
    pdf = _write_form_pdf(tmp_path / "form.pdf", [("imie", "Jan"), ("nazwisko", "Kowalski")])

    fields = extract_form_fields(pdf)

    assert [f.name for f in fields] == ["imie", "nazwisko"]
    assert [f.value for f in fields] == ["Jan", "Kowalski"]
    assert all(f.field_type == "text" for f in fields)


def test_extract_form_fields_no_form(tmp_path: Path) -> None:
    pdf = _plain_pdf(tmp_path / "plain.pdf")
    assert extract_form_fields(pdf) == []


@pytest.mark.parametrize(
    ("raw_name", "expected"),
    [
        ("duże pole".encode(), "duże pole"),  # PyMuPDF: UTF-8 bez BOM (#193)
        ("duże pole".encode("utf-8-sig"), "duże pole"),
        (codecs.BOM_UTF16_BE + "duże pole".encode("utf-16-be"), "duże pole"),
        (b"z\x9boty mi\xf3d", "złoty miód"),  # PDFDocEncoding, niepoprawne jako UTF-8
    ],
    ids=["utf8_no_bom", "utf8_bom", "utf16_bom", "pdfdocencoding"],
)
def test_extract_form_fields_decodes_name_bytes(
    tmp_path: Path, raw_name: bytes, expected: str
) -> None:
    pdf = _write_form_pdf(tmp_path / "form.pdf", [(raw_name, "żółć")])

    assert extract_form_fields(pdf) == [FormField(expected, "żółć", "text")]


@pytest.mark.parametrize(
    ("parent", "child", "expected"),
    [
        (
            codecs.BOM_UTF16_BE + "dział".encode("utf-16-be"),
            "duże pole".encode(),
            "dział.duże pole",
        ),
        ("dział".encode(), b"z\x9boty", "dział.złoty"),
    ],
    ids=["utf16_utf8", "utf8_pdfdocencoding"],
)
def test_extract_form_fields_nested_name_mixed_encodings(
    tmp_path: Path, parent: bytes, child: bytes, expected: str
) -> None:
    pdf = _write_nested_form_pdf(tmp_path / "form.pdf", parent, child, "żółć")

    fields = {field.name: field for field in extract_form_fields(pdf)}

    field = fields[expected]
    assert (field.value, field.field_type) == ("żółć", "text")


def test_extract_form_fields_mapping_name_replaces_hierarchy(tmp_path: Path) -> None:
    pdf = _write_nested_form_pdf(
        tmp_path / "form.pdf", b"grupa", b"pole", "żółć", mapping="eksport żółty".encode()
    )

    fields = {field.name: field for field in extract_form_fields(pdf)}

    # /TM zastępuje całą nazwę złożoną (bez przedrostka rodzica), jak w pypdf.
    assert fields["eksport żółty"].value == "żółć"
    assert "grupa.pole" not in fields


# ── serializery ──────────────────────────────────────────────────────────────

_FIELDS = [FormField("imie", "Jan", "text"), FormField("zgoda", "/Yes", "button")]


def test_to_json_roundtrips() -> None:
    data = json.loads(to_json(_FIELDS))
    assert data == [
        {"name": "imie", "value": "Jan", "field_type": "text"},
        {"name": "zgoda", "value": "/Yes", "field_type": "button"},
    ]


def test_to_csv_has_header_and_rows() -> None:
    lines = to_csv(_FIELDS).splitlines()
    assert lines[0] == "name,value,type"
    assert lines[1] == "imie,Jan,text"
    assert lines[2] == "zgoda,/Yes,button"


def test_to_markdown_table_and_escaping() -> None:
    md = to_markdown([FormField("a|b", "x\ny", "text")])
    assert md.startswith("| Pole | Wartość | Typ |\n| --- | --- | --- |\n")
    # pionowa kreska w treści jest zescapowana, nowa linia zamieniona na spację
    assert "| a\\|b | x y | text |" in md


# ── komenda CLI ──────────────────────────────────────────────────────────────


@pytest.fixture()
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from pdf2md.core import config

    config_dir = tmp_path / "config"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda verbose=False: None)
    return tmp_path


def test_forms_cli_json_to_stdout(cli_env: Path) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("imie", "Jan")])

    result = CliRunner().invoke(cli, ["forms", str(pdf), "--format", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == [{"name": "imie", "value": "Jan", "field_type": "text"}]


@pytest.mark.parametrize("output_format", ["json", "csv", "md"])
def test_forms_cli_utf8_field_name_in_every_format(cli_env: Path, output_format: str) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("duże pole".encode(), "żółć")])

    result = CliRunner().invoke(cli, ["forms", str(pdf), "--format", output_format])

    assert result.exit_code == 0, result.output
    assert "duże pole" in result.output
    assert "żółć" in result.output
    assert "text" in result.output


def test_forms_cli_writes_output_file(cli_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("imie", "Jan"), ("nazwisko", "Kowalski")])
    # Krótka ścieżka względna: Rich nie zawinie komunikatu, a [maj] nie może zniknąć (#193).
    monkeypatch.chdir(cli_env)
    out = Path("wynik [maj].csv")
    before = pdf.read_bytes()

    result = CliRunner().invoke(cli, ["forms", str(pdf), "--format", "csv", "--output", str(out)])

    assert result.exit_code == 0, result.output
    assert "Zapisano: wynik [maj].csv (2 pól)" in result.output
    rows = out.read_text(encoding="utf-8").splitlines()
    assert rows[0] == "name,value,type"
    assert "imie,Jan,text" in rows
    assert pdf.read_bytes() == before


def _symlink(link: Path, target: str) -> None:
    try:
        # Path(target): Windows zapisuje względny cel dosłownie, więc "nowy/cel.csv"
        # musi trafić do dowiązania z natywnym separatorem.
        link.symlink_to(Path(target))
    except (OSError, NotImplementedError):  # Windows bez uprawnień do dowiązań
        pytest.skip("brak uprawnień lub obsługi dowiązań symbolicznych")


@pytest.mark.parametrize(
    ("operation", "error"),
    [
        ("os.replace", OSError(errno.ENOSPC, "dysk pełny")),
        ("tempfile.mkdtemp", PermissionError(errno.EACCES, "brak uprawnień")),
        ("os.replace", KeyboardInterrupt()),
    ],
    ids=["replace_oserror", "mkdtemp_permission", "interrupt_before_replace"],
)
def test_forms_cli_failed_write_keeps_previous_output(
    cli_env: Path, operation: str, error: BaseException
) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("imie", "Jan")])
    out = cli_env / "wynik" / "out.csv"
    out.parent.mkdir()
    previous = b"poprzedni wynik\r\n\xff"
    out.write_bytes(previous)
    with patch(operation, side_effect=error):
        result = CliRunner().invoke(cli, ["forms", str(pdf), "--format", "csv", "-o", str(out)])

    assert result.exit_code == 1, result.output
    # SystemExit = błąd obsłużony przez CLI; surowy wyjątek oznaczałby traceback u użytkownika.
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Traceback" not in result.output
    assert "Zapisano" not in result.output
    assert out.read_bytes() == previous
    assert list(out.parent.iterdir()) == [out]
    if isinstance(error, OSError):
        assert out.name in result.stderr
        assert error.strerror in result.stderr


@pytest.mark.parametrize("target", ["cel.csv", "nowy/cel.csv"], ids=["existing", "new_dir"])
def test_forms_cli_writes_through_relative_symlink(cli_env: Path, target: str) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("imie", "Jan")])
    real = cli_env / target
    if real.parent == cli_env:
        real.write_text("stare", encoding="utf-8")
    link = cli_env / "out.csv"
    _symlink(link, target)  # względne — liczone od katalogu dowiązania, nie od cwd

    result = CliRunner().invoke(cli, ["forms", str(pdf), "--format", "csv", "-o", str(link)])

    assert result.exit_code == 0, result.output
    assert "Zapisano" in result.output
    assert link.is_symlink()
    assert link.samefile(real)
    expected = to_csv([FormField("imie", "Jan", "text")]).replace("\n", os.linesep)
    assert real.read_bytes() == expected.encode("utf-8")


def test_forms_cli_refuses_symlink_loop(cli_env: Path) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("imie", "Jan")])
    first, second = cli_env / "a.csv", cli_env / "b.csv"
    _symlink(first, second.name)
    _symlink(second, first.name)

    result = CliRunner().invoke(cli, ["forms", str(pdf), "--format", "csv", "-o", str(first)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Error:" in result.stderr
    assert "Zapisano" not in result.output
    assert first.is_symlink() and second.is_symlink()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="wymaga potoków FIFO")
def test_forms_cli_does_not_replace_fifo(cli_env: Path) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("imie", "Jan")])
    fifo = cli_env / "wynik"
    os.mkfifo(fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)  # nie blokuj także starego write_text
    try:
        result = CliRunner().invoke(cli, ["forms", str(pdf), "-o", str(fifo)])
    finally:
        os.close(reader)

    assert fifo.is_fifo()
    assert result.exit_code == 1, result.output
    assert "zwykłego pliku" in result.stderr


@pytest.mark.skipif(os.name != "posix", reason="wymaga uprawnień POSIX")
def test_forms_cli_refuses_read_only_output(cli_env: Path) -> None:
    pdf = _write_form_pdf(cli_env / "form.pdf", [("imie", "Jan")])
    out = cli_env / "wynik" / "out.json"
    out.parent.mkdir()  # katalog zapisywalny — atomowa podmiana obeszłaby prawa pliku
    previous = b"poprzedni wynik\r\n\xff"
    out.write_bytes(previous)
    out.chmod(0o444)
    if os.access(out, os.W_OK):
        pytest.skip("proces może pisać mimo 0o444 (np. root)")

    result = CliRunner().invoke(cli, ["forms", str(pdf), "--format", "json", "-o", str(out)])

    assert result.exit_code == 1, result.output
    assert out.name in result.stderr
    assert os.strerror(errno.EACCES) in result.stderr
    assert "Zapisano" not in result.output
    assert out.read_bytes() == previous


def _colliding_args(kind: str, pdf: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Argumenty (wejście, -o) wskazujące ten sam plik na różne sposoby (#162)."""
    if kind == "same_path":
        return str(pdf), str(pdf)
    if kind == "dot_relative":
        monkeypatch.chdir(pdf.parent)
        return pdf.name, f"./{pdf.name}"
    if kind == "symlinked_dir":
        link = pdf.parent.parent / "link"
        try:
            link.symlink_to(pdf.parent, target_is_directory=True)
        except (OSError, NotImplementedError):  # Windows bez uprawnień do dowiązań
            pytest.skip("brak uprawnień lub obsługi dowiązań symbolicznych")
        return str(pdf), str(link / pdf.name)
    twin = pdf.parent / "twin.pdf"
    try:
        os.link(pdf, twin)
    except (OSError, NotImplementedError):
        pytest.skip("brak uprawnień lub obsługi twardych dowiązań")
    if kind == "hardlink_after_mkdir":
        return str(pdf), str(pdf.parent / "new" / ".." / twin.name)
    return str(pdf), str(twin)


@pytest.mark.parametrize(
    "kind", ["same_path", "dot_relative", "symlinked_dir", "hardlink", "hardlink_after_mkdir"]
)
@pytest.mark.parametrize("output_format", ["md", "json", "csv"])
def test_forms_cli_refuses_output_that_is_the_input(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, kind: str, output_format: str
) -> None:
    docs = cli_env / "docs"
    docs.mkdir()
    pdf = _write_form_pdf(docs / "s.pdf", [("imie", "Jan")])
    before = pdf.read_bytes()
    source, target = _colliding_args(kind, pdf, monkeypatch)

    result = CliRunner().invoke(cli, ["forms", source, "--format", output_format, "-o", target])

    assert result.exit_code == 2, result.output
    assert "Error:" in result.stderr
    assert "ten sam plik co wejście" in result.stderr
    assert "nie zostało zmienione" in result.stderr
    assert "Zapisano" not in result.output
    assert pdf.read_bytes() == before


def test_forms_cli_refuses_same_file_even_without_fields(cli_env: Path) -> None:
    pdf = _plain_pdf(cli_env / "plain.pdf")
    before = pdf.read_bytes()

    result = CliRunner().invoke(cli, ["forms", str(pdf), "-o", str(pdf)])

    assert result.exit_code == 2, result.output
    assert "ten sam plik co wejście" in result.stderr
    assert "Brak pól formularza" not in result.output
    assert pdf.read_bytes() == before


def test_forms_cli_no_fields_exits_cleanly(cli_env: Path) -> None:
    pdf = _plain_pdf(cli_env / "plain.pdf")

    result = CliRunner().invoke(cli, ["forms", str(pdf)])

    assert result.exit_code == 0
    assert "Brak pól formularza" in result.output


def test_forms_cli_rejects_non_pdf(cli_env: Path) -> None:
    txt = cli_env / "plik.txt"
    txt.write_text("nie pdf", encoding="utf-8")

    result = CliRunner().invoke(cli, ["forms", str(txt)])

    assert result.exit_code != 0
    assert "tylko pliki PDF" in result.output


def test_forms_cli_missing_file(cli_env: Path) -> None:
    result = CliRunner().invoke(cli, ["forms", str(cli_env / "nie_ma.pdf")])

    assert result.exit_code != 0
    assert "Plik nie istnieje" in result.output
