"""E18: przykładowa bramka zasobów `deploy/resource_gate.py` i pliki pakietu wdrożeniowego.

Bez sieci, usług i prawdziwego zegara: czas, środowisko i odpowiedź ComfyUI są atrapami.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import urllib.request
from datetime import datetime
from http.client import HTTPMessage
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SCRIPT = DEPLOY / "resource_gate.py"

SECRET_URL = "http://127.0.0.1:8188"
DAY = datetime(2026, 6, 15, 12, 0)
EMPTY_QUEUE = b'{"queue_running": [], "queue_pending": []}'


def _load_gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pdf2md_deploy_resource_gate", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    return _load_gate()


class _Fetch:
    """Atrapa ComfyUI: zapisuje wywołania i zwraca treść albo zgłasza wyjątek."""

    def __init__(self, body: bytes = EMPTY_QUEUE, error: Exception | None = None) -> None:
        self.body = body
        self.error = error
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if self.error is not None:
            raise self.error
        return self.body


def _env(url: str = SECRET_URL) -> dict[str, str]:
    return {"PDF2MD_GATE_COMFYUI_URL": url}


@pytest.mark.parametrize("hour, minute", [(22, 0), (23, 59), (0, 0), (3, 30), (6, 59)])
def test_noca_odmawia_bez_pytania_comfyui(gate: ModuleType, hour: int, minute: int) -> None:
    fetch = _Fetch()
    allowed, reason = gate.decide(_env(), datetime(2026, 6, 15, hour, minute), fetch)
    assert not allowed
    assert "noc" in reason
    assert fetch.urls == []


@pytest.mark.parametrize("hour, minute", [(7, 0), (12, 0), (21, 59)])
def test_w_dzien_pusta_kolejka_oznacza_zgode(gate: ModuleType, hour: int, minute: int) -> None:
    fetch = _Fetch()
    allowed, _ = gate.decide(_env(), datetime(2026, 6, 15, hour, minute), fetch)
    assert allowed
    assert fetch.urls == [f"{SECRET_URL}/queue"]


def test_adres_z_prefiksem_i_ukosnikiem_daje_jeden_adres_kolejki(gate: ModuleType) -> None:
    fetch = _Fetch()
    allowed, _ = gate.decide(_env("https://[::1]/ui/"), DAY, fetch)
    assert allowed
    assert fetch.urls == ["https://[::1]/ui/queue"]


@pytest.mark.parametrize("env", [{}, {"PDF2MD_GATE_COMFYUI_URL": ""}, _env("   ")])
def test_brak_konfiguracji_odmawia_bez_polaczenia(gate: ModuleType, env: dict[str, str]) -> None:
    fetch = _Fetch()
    allowed, reason = gate.decide(env, DAY, fetch)
    assert not allowed
    assert "PDF2MD_GATE_COMFYUI_URL" in reason
    assert fetch.urls == []


@pytest.mark.parametrize(
    "url",
    [
        "ftp://127.0.0.1/",
        "file:///queue",
        "127.0.0.1:8188",
        "http://",
        "http://user@127.0.0.1:8188",
        f"{SECRET_URL}/?q=sekret",
        f"{SECRET_URL}/#fragment",
        "http://127.0.0.1:port",
        f"{SECRET_URL}/a b",
        f"{SECRET_URL}/\nX-Wstrzykniety: 1",
    ],
)
def test_zly_adres_odmawia_bez_polaczenia_i_bez_ujawniania(gate: ModuleType, url: str) -> None:
    fetch = _Fetch()
    allowed, reason = gate.decide(_env(url), DAY, fetch)
    assert not allowed
    assert fetch.urls == []
    assert "sekret" not in reason and "127.0.0.1" not in reason


@pytest.mark.parametrize(
    "body",
    [
        b'{"queue_running": [["zadanie"]], "queue_pending": []}',
        b'{"queue_running": [], "queue_pending": [[1, "id"]]}',
    ],
)
def test_niepusta_kolejka_odmawia(gate: ModuleType, body: bytes) -> None:
    allowed, reason = gate.decide(_env(), DAY, _Fetch(body))
    assert not allowed
    assert "kolejka" in reason.lower()


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html>zajete</html>",
        b"\xff\xfe",
        b"[]",
        b"null",
        b"{}",
        b'{"queue_running": []}',
        b'{"queue_pending": []}',
        b'{"queue_running": 0, "queue_pending": []}',
        b'{"queue_running": [], "queue_pending": {}}',
        b'{"queue_running": [], "queue_pending": null}',
    ],
)
def test_zla_odpowiedz_odmawia(gate: ModuleType, body: bytes) -> None:
    allowed, reason = gate.decide(_env(), DAY, _Fetch(body))
    assert not allowed
    assert "zajete" not in reason


@pytest.mark.parametrize(
    "error",
    [
        OSError(f"brak połączenia z {SECRET_URL}"),
        TimeoutError("timed out"),
        ValueError("odpowiedź za duża"),
        RuntimeError("niespodzianka"),
    ],
)
def test_blad_polaczenia_odmawia_i_nie_ujawnia_szczegolow(
    gate: ModuleType, error: Exception
) -> None:
    allowed, reason = gate.decide(_env(), DAY, _Fetch(error=error))
    assert not allowed
    assert SECRET_URL not in reason
    assert str(error) not in reason


def test_main_kod_wyjscia_i_jeden_wiersz_powodu(
    gate: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert gate.main([], env=_env(), now=lambda: DAY, fetch=_Fetch()) == 0
    capsys.readouterr()

    busy = _Fetch(b'{"queue_running": [1], "queue_pending": []}')
    assert gate.main([], env=_env(), now=lambda: DAY, fetch=busy) == 1
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1
    assert SECRET_URL not in out


def test_main_odmawia_gdy_zegar_zawiedzie(
    gate: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken_clock() -> datetime:
        raise OSError(f"zegar {SECRET_URL}")

    fetch = _Fetch()
    assert gate.main([], env=_env(), now=broken_clock, fetch=fetch) == 1
    assert fetch.urls == []
    assert SECRET_URL not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["--help"], ["-h"], ["cokolwiek"]])
def test_main_z_argumentami_nigdy_nie_pozwala(gate: ModuleType, argv: list[str]) -> None:
    fetch = _Fetch()
    assert gate.main(argv, env=_env(), now=lambda: DAY, fetch=fetch) != 0
    assert fetch.urls == []


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, amount: int) -> bytes:
        return self.body[:amount]


class _Opener:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.calls: list[tuple[str, Any]] = []

    def open(self, url: str, timeout: Any = None) -> _Response:
        self.calls.append((url, timeout))
        return _Response(self.body)


def test_pobranie_ma_krotki_limit_czasu_i_limit_rozmiaru(gate: ModuleType) -> None:
    opener = _Opener(EMPTY_QUEUE)
    assert gate.fetch_queue(f"{SECRET_URL}/queue", opener=opener) == EMPTY_QUEUE
    [(url, timeout)] = opener.calls
    assert url == f"{SECRET_URL}/queue"
    assert 0 < timeout <= 5

    huge = _Opener(b"x" * (gate.MAX_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError):
        gate.fetch_queue(f"{SECRET_URL}/queue", opener=huge)
    allowed, _ = gate.decide(_env(), DAY, lambda url: gate.fetch_queue(url, opener=huge))
    assert not allowed


def test_polaczenie_bez_przekierowan_i_bez_proxy(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:3128")
    opener = gate.build_opener()

    redirects = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert len(redirects) == 1
    request = urllib.request.Request(f"{SECRET_URL}/queue")
    new = redirects[0].redirect_request(
        request, BytesIO(), 302, "Found", HTTPMessage(), "http://[::1]/queue"
    )
    assert new is None
    proxies = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert all(not getattr(handler, "proxies", None) for handler in proxies)
    assert not any(
        isinstance(h, urllib.request.FileHandler | urllib.request.FTPHandler)
        for h in opener.handlers
    )


def test_jednostka_slucha_lokalnie_i_nie_ma_tokenu_w_poleceniu() -> None:
    unit = (DEPLOY / "pdf2md.service").read_text(encoding="utf-8")
    assert "--host 127.0.0.1" in unit
    assert "EnvironmentFile=/etc/pdf2md/pdf2md.env" in unit
    assert "ExecStartPre=" in unit and "PDF2MD_SERVE_TOKEN" in unit
    assert "PDF2MD_SERVE_TOKEN=" not in unit
    assert "PDF2MD_SERVE_TOKEN" not in unit.split("ExecStart=", 1)[1]
    assert "resource_gate.py" in unit

    env_example = (DEPLOY / "pdf2md.env.example").read_text(encoding="utf-8")
    values = dict(
        line.split("=", 1) for line in env_example.splitlines() if line and not line.startswith("#")
    )
    assert values == {"PDF2MD_SERVE_TOKEN": "", "PDF2MD_GATE_COMFYUI_URL": ""}


def test_skill_ma_naglowek_zgodny_z_hermesem() -> None:
    skill = (DEPLOY / "hermes" / "pdf2md" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\n")
    _, header, body = skill.split("---\n", 2)
    fields = yaml.safe_load(header)
    assert fields["name"] == "pdf2md"
    assert len(fields["description"]) <= 60 and fields["description"].endswith(".")
    assert {"version", "author", "license", "platforms"} <= fields.keys()
    assert fields["metadata"]["hermes"]["tags"]
    assert body.strip()


def test_skill_kaze_sprawdzic_ilustracje_w_zip_i_zglosic_braki() -> None:
    skill = (DEPLOY / "hermes" / "pdf2md" / "SKILL.md").read_text(encoding="utf-8")
    section = skill.split("\n## Weryfikacja\n", 1)[1].split("\n## ", 1)[0].lower()
    [point] = [p for p in re.split(r"\n\d+\. ", section) if "zip" in p]
    assert all(word in point for word in ("sprawdź", "ilustracj", "zgłoś", "brak"))


SERVER_DOC = ROOT / "docs" / "SERVER.md"
BASH = Path("/bin/bash")
FAKE_TOKEN = "atrapa-tokenu-" + "0123456789abcdef" * 2
HEALTHY = '{"status":"ok","worker_running":true}'

# Atrapa curl (prawdziwy nie jest uruchamiany): rozpoznaje wywołanie po argumentach.
CURL_STUB = """
curl() {
    local header
    if [[ $* == *'-H @-'* ]]; then
        read -r header
        [[ $header == "Authorization: Bearer $FAKE_TOKEN" ]] || return 22
        printf '%s' "$FAKE_BODY"
        return "$FAKE_AUTH_RC"
    fi
    [[ $* == *'%{http_code}'* ]] || return 2
    printf '%s' "$FAKE_ANON_CODE"
}
"""


def _step(number: int) -> str:
    text = SERVER_DOC.read_text(encoding="utf-8")
    return text.split(f"\n## {number}. ", 1)[1].split("\n## ", 1)[0]


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not BASH.is_file(), reason="wymaga Linuksa i bash"
)
@pytest.mark.parametrize(
    "body, auth_rc, anon_code, ok",
    [
        (HEALTHY, 0, "401", True),
        (HEALTHY, 0, "200", False),
        (HEALTHY, 0, "403", False),
        ('{"status":"ok","worker_running":false}', 0, "401", False),
        (HEALTHY, 7, "401", False),
    ],
)
def test_sprawdzenie_health_z_kroku_5_konczy_sie_bledem_gdy_cos_nie_gra(
    body: str, auth_rc: int, anon_code: str, ok: bool
) -> None:
    block = _step(5).split("```bash\n", 1)[1].split("\n```", 1)[0]
    env = {"FAKE_BODY": body, "FAKE_AUTH_RC": str(auth_rc), "FAKE_ANON_CODE": anon_code}
    result = subprocess.run(
        [str(BASH), "-c", CURL_STUB + block],
        input=FAKE_TOKEN + "\n",
        env={"PATH": "/nonexistent", "FAKE_TOKEN": FAKE_TOKEN, **env},
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        check=False,
    )
    assert (result.returncode == 0) is ok, result.stderr
    assert bool(result.stdout.strip()) is ok
    assert FAKE_TOKEN not in result.stdout + result.stderr


def test_cofniecie_z_kroku_9_nie_startuje_przed_przywroceniem_kopii() -> None:
    _, first, between, second = _step(9).split("```", 4)[:4]
    assert first.rstrip().rsplit("\n", 1)[-1].startswith("sudo ln ")
    assert "start" not in first
    assert "daemon-reload" in second and "systemctl start" in second
    assert "/var/lib/pdf2md" in between and "kopii z kroku 8" in between
