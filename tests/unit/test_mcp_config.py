"""#173: ustawienia MCP zatrzymują wyłącznie `pdf2md mcp`, a `mcp` nie naprawia config.toml.

Bez sieci i bez prawdziwego serwera MCP: moduł serwera zastępuje atrapa, silnik też.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner, Result

from pdf2md.cli.main import cli
from pdf2md.core import config
from pdf2md.core.config import Settings, get_settings, save_settings
from pdf2md.core.registry import engine_registry
from pdf2md.detection.hardware import HardwareInfo
from pdf2md.engines.base import ConversionEngine, ConversionResult

TEXT_PDF = Path(__file__).parent.parent / "fixtures" / "test_text_1page.pdf"
OLD_NAMES = ("MCP_TIMEOUT", "MCP_PREVIEW_CHARS", "MCP_OUTPUT_DIR")
NEW_NAMES = tuple(f"PDF2MD_{name}" for name in OLD_NAMES)
MCP_FIELDS = ("mcp_timeout", "mcp_preview_chars", "mcp_output_dir")
#: Nieprawidłowy TOML (`\U` bez ośmiu cyfr) poza sekcją [mcp].
BROKEN = b'[conversion]\ndefault_output_dir = "C:\\Users"\n\n[mcp]\nmcp_timeout = 5.0\n'
#: Fikcyjny znacznik wartości (nie sekret): nie może trafić do komunikatu błędu.
MCP_ARRAY_MARKER = "znacznik-wartosci-178"
#: Poprawny TOML, ale `[[mcp]]` to tablica tabel, a nie sekcja `[mcp]`.
MCP_ARRAY = f'[[mcp]]\nmcp_timeout = 30\nmcp_output_dir = "/{MCP_ARRAY_MARKER}"\n'


class FakeEngine(ConversionEngine):
    name = "Atrapa"
    description = "atrapa"
    supports_ocr = False
    supports_llm = False

    def is_available(self) -> bool:
        return True

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        return ConversionResult(markdown="# Tytuł\n", engine_used=self.name, pages=1)


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """config.toml w tmp (jeszcze nieutworzony), czyste środowisko, bez sond sprzętu."""
    import pdf2md.engines  # noqa: F401 — rejestracja prawdziwych silników PRZED podmianą listy

    config_file = tmp_path / "config" / "config.toml"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_file.parent)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(config, "_settings_cache", None)
    monkeypatch.setattr("pdf2md.cli.main.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr(
        "pdf2md.cli.main.detect_hardware",
        lambda: HardwareInfo(state="no_gpu", name="", vram_gb=None, arch="", driver_cuda=""),
    )
    monkeypatch.setattr(engine_registry, "_engines", [FakeEngine()])
    for var in (*OLD_NAMES, *NEW_NAMES, "PDF2MD_API_URL", "PDF2MD_API_TOKEN", "PDF2MD_DEV"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return config_file


@pytest.fixture()
def server(monkeypatch: pytest.MonkeyPatch) -> list[Settings]:
    """Atrapa modułu serwera MCP; lista zbiera ustawienia, z którymi serwer by wystartował."""
    calls: list[Settings] = []
    monkeypatch.setitem(sys.modules, "pdf2md.mcp_server.app", SimpleNamespace(run=calls.append))
    return calls


def _run(*args: str) -> Result:
    config._settings_cache = None  # każde wywołanie jak nowy proces
    return CliRunner().invoke(cli, list(args))


def _write(cfg: Path, content: str | bytes) -> bytes:
    data = content.encode() if isinstance(content, str) else content
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_bytes(data)
    return data


def _assert_mcp_refused(result: Result, server: list[Settings]) -> None:
    assert result.exit_code == 1, result.output
    assert result.stdout == ""  # stdout należy do protokołu
    assert server == []


# ── Nazwy zmiennych ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("args", [["list-engines"], ["history"], ["config", "show"]])
def test_mcp_timeout_bez_prefiksu_nie_blokuje_komend(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    monkeypatch.setenv("MCP_TIMEOUT", "30")

    result = _run(*args)

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("variable", ["MCP_TIMEOUT", "PDF2MD_MCP_TIMEOUT"])
def test_mcp_timeout_nie_blokuje_konwersji(
    cfg: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    variable: str,
    server: list[Settings],
) -> None:
    monkeypatch.setenv(variable, "30")
    pdf = tmp_path / "tekst.pdf"
    pdf.write_bytes(TEXT_PDF.read_bytes())

    result = _run("convert", str(pdf), "--engine", "atrapa")

    assert result.exit_code == 0, result.output
    assert "# Tytuł" in (tmp_path / "tekst.md").read_text(encoding="utf-8")
    if variable == "PDF2MD_MCP_TIMEOUT":
        _assert_mcp_refused(_run("mcp"), server)


def test_nazwy_bez_prefiksu_sa_ignorowane_a_z_prefiksem_dzialaja(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: list[Settings]
) -> None:
    values = ("3", "7", str(tmp_path))
    for name, value in zip(OLD_NAMES, values, strict=True):
        monkeypatch.setenv(name, value)

    settings = get_settings()

    assert [getattr(settings, field) for field in MCP_FIELDS] == [5.0, 2000, ""]
    assert not settings.env_sources.keys() & set(MCP_FIELDS)

    for name, value in zip(NEW_NAMES, values, strict=True):
        monkeypatch.setenv(name, value)
    result = _run("mcp")

    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    (started,) = server
    assert [getattr(started, field) for field in MCP_FIELDS] == [3.0, 7, str(tmp_path)]
    assert [started.env_sources[field] for field in MCP_FIELDS] == list(NEW_NAMES)


def test_dotenv_w_trybie_dev_czyta_tylko_nazwy_z_prefiksem(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: list[Settings]
) -> None:
    monkeypatch.setenv("PDF2MD_DEV", "1")
    dotenv = tmp_path / ".env"
    dotenv.write_text("MCP_TIMEOUT=30\nMCP_PREVIEW_CHARS=7\nPDF2MD_MCP_TIMEOUT=2\n", "utf-8")

    settings = get_settings()

    assert (settings.mcp_timeout, settings.mcp_preview_chars) == (2.0, 2000)
    assert settings.env_sources["mcp_timeout"] == "PDF2MD_MCP_TIMEOUT"

    dotenv.write_text("PDF2MD_MCP_TIMEOUT=31.5\n", "utf-8")
    assert _run("list-engines").exit_code == 0
    result = _run("mcp")

    _assert_mcp_refused(result, server)
    assert "PDF2MD_MCP_TIMEOUT" in result.stderr and ".env" in result.stderr
    assert "31.5" not in result.stderr


def test_mcp_bledne_utf8_dotenv(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: list[Settings]
) -> None:
    monkeypatch.setenv("PDF2MD_DEV", "1")
    before = _write(cfg, "[mcp]\nmcp_timeout = 3.0\n")
    (tmp_path / ".env").write_bytes(b"PDF2MD_MCP_TIMEOUT=2\n\xff\n")

    result = _run("mcp")

    _assert_mcp_refused(result, server)
    # Sama wzmianka o wczytywaniu .env nie wystarcza: komunikat ma nazwać przyczynę.
    assert ".env" in result.stderr and "utf-8" in result.stderr.lower()
    assert "config.toml" not in result.stderr
    assert cfg.read_bytes() == before


# ── Błędne wartości ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        pytest.param("PDF2MD_MCP_TIMEOUT", "31.5", id="timeout-zakres"),
        pytest.param("PDF2MD_MCP_TIMEOUT", "szybko", id="timeout-typ"),
        pytest.param("PDF2MD_MCP_PREVIEW_CHARS", "duzo", id="preview-typ"),
        pytest.param("PDF2MD_MCP_OUTPUT_DIR", "wzgledny/katalog", id="output-dir"),
        pytest.param(
            "PDF2MD_MCP_OUTPUT_DIR",
            "~brak-uzytkownika-173/katalog",
            id="tylda",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="Windows nie sprawdza konta"),
        ),
        pytest.param("PDF2MD_API_URL", "nie-adres", id="api-url"),
        pytest.param("PDF2MD_API_TOKEN", "dwa slowa", id="api-token"),
    ],
)
def test_zla_zmienna_zatrzymuje_tylko_mcp(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, server: list[Settings], variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)

    for args in (["list-engines"], ["history"], ["config", "show"]):
        other = _run(*args)
        assert other.exit_code == 0, other.output
    result = _run("mcp")

    _assert_mcp_refused(result, server)
    assert variable in result.stderr
    assert value not in result.stderr


@pytest.mark.parametrize(
    ("key", "value"),
    [
        pytest.param("mcp_timeout", "31.5", id="timeout-zakres"),
        pytest.param("mcp_timeout", '"szybko"', id="timeout-typ"),
        pytest.param("mcp_preview_chars", '"duzo"', id="preview-typ"),
        pytest.param("mcp_output_dir", "31337", id="output-dir-typ"),
        pytest.param("mcp_output_dir", r'"/wyniki\u0000test"', id="output-dir-nul"),
        pytest.param("pdf2md_api_url", '"nie-adres"', id="api-url"),
        pytest.param("pdf2md_api_token", "31337", id="api-token-typ"),
    ],
)
def test_zla_wartosc_w_toml_zatrzymuje_tylko_mcp(
    cfg: Path, server: list[Settings], key: str, value: str
) -> None:
    before = _write(cfg, f'[ui]\ntheme = "dark"\n\n[mcp]\n{key} = {value}\n')

    for args in (["list-engines"], ["config", "show"]):
        other = _run(*args)
        assert other.exit_code == 0, other.output
    assert get_settings().theme == "dark"  # reszta pliku nadal obowiązuje
    result = _run("mcp")

    _assert_mcp_refused(result, server)
    assert key in result.stderr and str(cfg) in result.stderr
    assert value.strip('"') not in result.stderr
    assert cfg.read_bytes() == before


def test_zla_zmienna_nie_przeslania_ani_nie_gubi_wartosci_z_pliku(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, server: list[Settings]
) -> None:
    _write(cfg, "[mcp]\nmcp_timeout = 3.0\n")
    monkeypatch.setenv("PDF2MD_MCP_TIMEOUT", "31.5")

    settings = get_settings()

    assert settings.mcp_timeout == 3.0
    assert "mcp_timeout" not in settings.env_sources
    _assert_mcp_refused(_run("mcp"), server)

    save_settings(settings.model_copy(update={"theme": "dark"}))

    saved = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert saved["ui"]["theme"] == "dark"
    assert saved["mcp"]["mcp_timeout"] == 3.0


def test_config_set_nie_zapisuje_zmiennej_mcp_i_nadal_waliduje(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(cfg, "[mcp]\nmcp_timeout = 3.0\n")
    monkeypatch.setenv("PDF2MD_MCP_TIMEOUT", "2")

    assert _run("config", "set", "theme", "dark").exit_code == 0
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp"]["mcp_timeout"] == 3.0

    explicit = _run("config", "set", "mcp_timeout", "4")
    assert explicit.exit_code == 0, explicit.output
    assert "PDF2MD_MCP_TIMEOUT" in explicit.stderr  # ostrzeżenie o przesłonięciu
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp"]["mcp_timeout"] == 4.0

    before = cfg.read_bytes()
    invalid = _run("config", "set", "mcp_timeout", "30")
    assert invalid.exit_code != 0
    assert "mcp_timeout" in invalid.output
    assert cfg.read_bytes() == before


@pytest.mark.parametrize("via_cli", [True, False])
def test_zapis_innego_pola_zachowuje_bledne_ustawienia_mcp(
    cfg: Path, server: list[Settings], via_cli: bool
) -> None:
    _write(cfg, '[mcp]\nmcp_timeout = 30\nmcp_preview_chars = "blad"\n')
    if via_cli:
        result = _run("config", "set", "theme", "dark")
        assert result.exit_code == 0, result.output
    else:
        save_settings(get_settings().model_copy(update={"theme": "dark"}))

    saved = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert saved["ui"]["theme"] == "dark"
    assert saved["mcp"]["mcp_timeout"] == 30
    assert saved["mcp"]["mcp_preview_chars"] == "blad"
    _assert_mcp_refused(_run("mcp"), server)


def test_zmienna_ma_pierwszenstwo_przed_blednym_limitem_z_pliku(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, server: list[Settings]
) -> None:
    _write(cfg, "[mcp]\nmcp_timeout = 30\n")
    monkeypatch.setenv("PDF2MD_MCP_TIMEOUT", "3")
    result = _run("mcp")
    assert result.exit_code == 0, result.output
    assert server[0].mcp_timeout == 3.0


def test_config_set_naprawia_zla_wartosc_w_pliku(cfg: Path, server: list[Settings]) -> None:
    _write(cfg, "[mcp]\nmcp_timeout = 31.5\n")

    assert _run("config", "set", "mcp_timeout", "4").exit_code == 0
    result = _run("mcp")

    assert result.exit_code == 0, result.output
    assert server[0].mcp_timeout == 4.0


def test_mcp_jako_tablica_tabel_zatrzymuje_tylko_mcp(cfg: Path, server: list[Settings]) -> None:
    before = _write(cfg, MCP_ARRAY)

    shown = _run("config", "show")
    assert shown.exit_code == 0, shown.output
    result = _run("mcp")

    _assert_mcp_refused(result, server)
    assert "config.toml" in result.stderr and "[mcp]" in result.stderr
    assert MCP_ARRAY_MARKER not in result.stderr
    assert cfg.read_bytes() == before


def test_config_set_odmawia_zapisu_gdy_mcp_jest_tablica_tabel(cfg: Path) -> None:
    before = _write(cfg, MCP_ARRAY)

    result = _run("config", "set", "theme", "dark")

    assert result.exit_code != 0, result.output
    assert "[mcp]" in result.output
    assert cfg.read_bytes() == before


# ── Uszkodzony config.toml ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(BROKEN, id="inna-sekcja"),
        pytest.param(b"[mcp]\nmcp_timeout = \n", id="sekcja-mcp"),
        pytest.param(b'[ui\ntheme = "dark"\n', id="naglowek"),
        pytest.param(b"[mcp]\n\xff", id="utf-8"),
    ],
)
def test_mcp_nie_startuje_i_nie_rusza_uszkodzonego_toml(
    cfg: Path, server: list[Settings], content: bytes
) -> None:
    _write(cfg, content)

    result = _run("mcp")

    _assert_mcp_refused(result, server)
    assert str(cfg) in result.stderr
    assert cfg.read_bytes() == content
    assert [path.name for path in cfg.parent.iterdir()] == ["config.toml"]  # bez .broken


def test_mcp_czyta_plik_od_nowa_mimo_cache(cfg: Path, server: list[Settings]) -> None:
    get_settings()  # poprawny, domyślny plik trafia do cache
    _write(cfg, BROKEN)

    result = CliRunner().invoke(cli, ["mcp"])  # bez czyszczenia cache

    _assert_mcp_refused(result, server)
    assert cfg.read_bytes() == BROKEN


def test_inne_komendy_nadal_odtwarzaja_uszkodzony_toml(cfg: Path, server: list[Settings]) -> None:
    _write(cfg, BROKEN)
    _assert_mcp_refused(_run("mcp"), server)

    result = _run("config", "show")

    assert result.exit_code == 0, result.output
    (backup,) = cfg.parent.glob("config.toml.broken-*")
    assert backup.read_bytes() == BROKEN
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp"]["mcp_timeout"] == 5.0
