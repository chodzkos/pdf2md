"""E15: API HTTP (`pdf2md serve`) — klient testowy i atrapa silnika, bez sieci i modeli."""

from __future__ import annotations

import asyncio
import io
import json
import os
import secrets
import shutil
import stat
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

pytest.importorskip("fastapi")

from pdf2md.engines.base import ConversionResult
from pdf2md.server import app as app_module
from pdf2md.server import results as results_module
from pdf2md.server.app import create_app, default_allowed_hosts, openapi_schema
from pdf2md.server.results import ResultRunner
from pdf2md.service import ConversionRunner, GateDecision, Job, JobState, JobStore, Worker
from tests.unit.test_service_runner import FakeEngine

HOST = "pdf2md.test:8000"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF = (FIXTURES / "marker_bars.pdf").read_bytes()
BIG_PDF = (FIXTURES / "test_scan.pdf").read_bytes()
PNG = (FIXTURES / "bench" / "test_text_1page-s001-czysta.png").read_bytes()
JPG = (FIXTURES / "bench" / "test_text_1page-s001-zepsuta.jpg").read_bytes()
TEXT = (FIXTURES / "bench" / "test_text_1page-s001-czysta.txt").read_bytes()
LIMIT = 256 * 1024  # mieści PDF, PNG i JPG z fixture'ów; BIG_PDF go przekracza
MIME = {
    "md": "text/markdown",
    "epub": "application/epub+zip",
    "pdf": "application/pdf",
    "zip": "application/zip",
}

Headers = dict[str, str] | list[tuple[str, str]]


@dataclass
class Response:
    status_code: int
    headers: dict[str, str]
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")

    def json(self) -> Any:
        return json.loads(self.content)


class Client:
    """Najprostszy klient ASGI: jedno żądanie, ciało w kawałkach — bez sieci i bez zależności."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def request(
        self,
        method: str,
        url: str,
        *,
        content: bytes | Iterable[bytes] = b"",
        headers: Headers | None = None,
    ) -> Response:
        path, _, query = url.partition("?")
        sent = list(headers.items()) if isinstance(headers, dict) else list(headers or [])
        if not any(name.lower() == "host" for name, _ in sent):
            sent.append(("host", HOST))
        if isinstance(content, bytes):  # iterator = strumień bez Content-Length
            sent.append(("content-length", str(len(content))))
            content = [content]
        pending = list(content)
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": unquote(path),
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in sent],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }
        response = Response(0, {}, b"")

        async def receive() -> dict[str, Any]:
            if not pending:  # klient czeka na odpowiedź i się nie rozłącza
                await asyncio.Event().wait()
            return {"type": "http.request", "body": pending.pop(0), "more_body": bool(pending)}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                response.status_code = message["status"]
                response.headers = {k.decode(): v.decode() for k, v in message["headers"]}
            elif message["type"] == "http.response.body":
                response.content += message.get("body", b"")

        asyncio.run(self.app(scope, receive, send))
        return response

    def get(self, url: str, **kwargs: Any) -> Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Response:
        return self.request("POST", url, **kwargs)


def _symlink(link: Path, target: Path) -> bool:
    try:
        link.symlink_to(target)
    except OSError:  # Windows bez uprawnienia do dowiązań
        return False
    return True


class ImageEngine(FakeEngine):
    """Atrapa silnika: obok Markdown zapisuje ilustrację i pliki, których API nie może wydać."""

    outside: Path

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        out = Path(str(kwargs["output_path"]))
        images = out.parent / "images"
        images.mkdir()
        (images / "p1.png").write_bytes(PNG)
        (images / ".ukryty.png").write_bytes(PNG)
        (images / "notatki.txt").write_bytes(TEXT)
        _symlink(images / "link.png", self.outside)
        for extra in ("document.pdf", "document.epub", "inny.zip"):
            (out.parent / extra).write_bytes(PDF)
        return super().convert(pdf_path, **kwargs)


class Gate:
    """Bramka zasobów z ustawianą odmową (pytana tylko o ciężkie silniki, np. Docling)."""

    reason: str | None = None

    def check(self, job: Job) -> GateDecision:
        return GateDecision(allowed=self.reason is None, reason=self.reason)


@dataclass
class Service:
    root: Path
    store: JobStore
    runner: ResultRunner
    worker: Worker
    engine: FakeEngine
    gate: Gate
    outside: Path

    def client(self, **app_kwargs: Any) -> Client:
        app_kwargs.setdefault("max_upload_bytes", LIMIT)
        return Client(create_app(self.store, self.runner, allowed_hosts=[HOST], **app_kwargs))

    def files(self) -> list[str]:
        """Wszystkie pliki przesłane przez klientów (względem katalogu przesłanych plików)."""
        uploads = self.root / "uploads"
        return sorted(p.relative_to(uploads).as_posix() for p in uploads.rglob("*") if p.is_file())

    def job_dir(self, job_id: str) -> Path:
        return self.root / "results" / job_id


@pytest.fixture
def service(tmp_path: Path) -> Iterator[Service]:
    root = tmp_path / "dane"
    outside = tmp_path / "poza.md"
    outside.write_text("poza katalogiem zadania", encoding="utf-8")
    engine = FakeEngine(markdown="# Tytuł\n\nZażółć\n")
    # Converter przekazuje cel dokumentu tylko wybranym silnikom, m.in. Doclingowi.
    docling = ImageEngine("Docling", markdown="# Tytuł\n\nZażółć ![il](images/p1.png)\n")
    docling.outside = outside
    store = JobStore(root / "jobs.sqlite3")
    runner = ResultRunner(
        ConversionRunner(
            root / "results",
            engines=lambda: [engine, docling],
            default_engine="pymupdf4llm",
            default_lang="pol+eng",
        ),
        root / "uploads",
    )
    gate = Gate()
    with Worker(store, runner, engine_of=runner.engine_key, gate=gate) as worker:
        yield Service(root, store, runner, worker, engine, gate, outside)


@pytest.fixture
def client(service: Service) -> Client:
    return service.client()


def _submit(client: Client, query: str = "", content: bytes = PDF) -> str:
    response = client.post(f"/api/jobs{query}", content=content)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


# ── zadanie: wysłanie, stan, wynik ────────────────────────────────────────────────────────


def test_wyslanie_pliku_tworzy_zadanie_a_wynik_md_da_sie_pobrac(
    service: Service, client: Client
) -> None:
    response = client.post("/api/jobs", content=PDF)

    assert response.status_code == 201
    body = response.json()
    assert body["state"] == "queued" and body["format"] == "md" and body["results"] == []
    assert str(service.root) not in response.text  # żadnych ścieżek serwera
    assert len(service.files()) == 1 and service.files()[0].endswith("/document.pdf")
    assert (service.root / "uploads" / service.files()[0]).read_bytes() == PDF

    finished = service.worker.run_once()
    assert finished is not None and finished.state is JobState.DONE

    state = client.get(f"/api/jobs/{body['id']}").json()
    assert state["state"] == "done" and state["progress"] == 1.0 and state["results"] == ["md"]
    result = client.get(f"/api/jobs/{body['id']}/result")
    assert result.status_code == 200
    assert result.text.startswith("# Tytuł")
    assert result.headers["content-type"].startswith(MIME["md"])
    assert result.headers["content-disposition"] == 'attachment; filename="document.md"'
    assert service.files() == []  # przesłany plik znika po wykonaniu zadania
    assert [job["id"] for job in client.get("/api/jobs").json()] == [body["id"]]


def test_plik_w_malych_kawalkach_jest_zapisywany_w_calosci(
    service: Service, client: Client
) -> None:
    pieces = [PDF[:5], PDF[5:7], PDF[7:9], PDF[9:]]  # nagłówek typu rozcięty między kawałki
    assert client.post("/api/jobs", content=iter(pieces)).status_code == 201
    assert (service.root / "uploads" / service.files()[0]).read_bytes() == PDF


def test_zip_zawiera_tylko_markdown_i_obrazy_o_bezpiecznych_nazwach(
    service: Service, client: Client
) -> None:
    job_id = _submit(client, "?format=zip&engine=docling")
    service.worker.run_once()

    state = client.get(f"/api/jobs/{job_id}").json()
    assert state["results"] == ["zip", "md"] and state["engine"] == "docling"
    result = client.get(f"/api/jobs/{job_id}/result")
    assert result.headers["content-type"] == MIME["zip"]
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        # bez notatki tekstowej, PDF/EPUB silnika, pliku ukrytego i dowiązania poza katalog
        assert sorted(archive.namelist()) == ["document.md", "images/p1.png"]
        assert archive.read("images/p1.png") == PNG
        assert all(stat.S_ISREG(info.external_attr >> 16) for info in archive.infolist())
    assert client.get(f"/api/jobs/{job_id}/result?format=md").text.startswith("# Tytuł")


def test_wydawane_sa_tylko_formaty_wytworzone_dla_zadania(service: Service, client: Client) -> None:
    job_id = _submit(client, "?format=zip&engine=docling")  # silnik zostawia też PDF i EPUB
    service.worker.run_once()

    job = service.store.get(job_id)
    assert job is not None
    assert service.job_dir(job_id) / "document.pdf" in job.output_paths
    for fmt in ("pdf", "epub"):
        assert client.get(f"/api/jobs/{job_id}/result?format={fmt}").status_code == 404

    md_only = _submit(client, "?engine=docling")
    service.worker.run_once()
    assert client.get(f"/api/jobs/{md_only}").json()["results"] == ["md"]
    assert client.get(f"/api/jobs/{md_only}/result?format=zip").status_code == 404


def test_epub_powstaje_bez_czytania_plikow_wskazanych_w_markdown(
    service: Service, client: Client
) -> None:
    pytest.importorskip("ebooklib")
    pytest.importorskip("markdown_it")
    job_id = _submit(client, "?format=epub&engine=docling")
    service.worker.run_once()

    assert client.get(f"/api/jobs/{job_id}").json()["results"] == ["epub", "md"]
    result = client.get(f"/api/jobs/{job_id}/result")
    assert result.status_code == 200
    assert result.headers["content-type"] == MIME["epub"]
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert archive.read("mimetype") == b"application/epub+zip"
        payload = b"".join(archive.read(name) for name in archive.namelist())
    assert "Zażółć".encode() in payload
    assert PNG not in payload  # plik z odnośnika w Markdown nie został wczytany
    assert PDF not in payload  # podłożony document.epub nie jest wynikiem


def test_format_pdf_uzywa_ocrmypdf_zamiast_silnika(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, str]] = []

    def fake_ocr(source: Path, target: Path, *, lang: str) -> None:
        calls.append((Path(source), lang))
        Path(target).parent.mkdir(parents=True)
        shutil.copyfile(source, target)

    monkeypatch.setattr(results_module, "ocrmypdf_version", lambda: "17.0")
    monkeypatch.setattr(results_module, "run_ocr_pdf", fake_ocr)

    job_id = _submit(client, "?format=pdf&lang=pol")
    assert service.worker.run_once() is not None

    assert client.get(f"/api/jobs/{job_id}").json()["results"] == ["pdf"]
    result = client.get(f"/api/jobs/{job_id}/result")
    assert result.status_code == 200 and result.content == PDF
    assert result.headers["content-type"] == MIME["pdf"]
    assert [lang for _, lang in calls] == ["pol"] and calls[0][0].name == "document.pdf"
    assert service.engine.calls == []
    assert client.get(f"/api/jobs/{job_id}/result?format=md").status_code == 404


def test_format_pdf_odrzuca_silnik_obraz_i_brak_ocrmypdf(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(results_module, "ocrmypdf_version", lambda: None)
    assert client.post("/api/jobs?format=pdf", content=PDF).status_code == 400

    monkeypatch.setattr(results_module, "ocrmypdf_version", lambda: "17.0")
    assert client.post("/api/jobs?format=pdf&engine=docling", content=PDF).status_code == 400
    assert client.post("/api/jobs?format=pdf", content=PNG).status_code == 415
    assert service.store.list() == [] and service.files() == []


@pytest.mark.parametrize(
    ("content", "name"), [(PNG, "document.png"), (JPG, "document.jpg")], ids=["png", "jpg"]
)
def test_obraz_jest_przyjmowany_po_zawartosci(
    service: Service, client: Client, content: bytes, name: str
) -> None:
    _submit(client, content=content)
    (stored,) = service.files()
    assert stored.endswith(f"/{name}")
    assert (service.root / "uploads" / stored).read_bytes() == content


# ── definicja ukończenia: za duży plik, zły typ, nazwa z ../, obcy Host, brak tokenu ──────


def test_za_duzy_plik_jest_odrzucany_takze_w_trakcie_strumienia(
    service: Service, client: Client
) -> None:
    assert len(BIG_PDF) > LIMIT
    assert client.post("/api/jobs", content=BIG_PDF).status_code == 413  # po Content-Length

    step = 64 * 1024  # bez Content-Length: limit musi zadziałać w trakcie strumienia
    chunks = (BIG_PDF[start : start + step] for start in range(0, len(BIG_PDF), step))
    assert client.post("/api/jobs", content=chunks).status_code == 413
    assert service.store.list() == [] and service.files() == []

    tight = service.client(max_upload_bytes=len(PDF) - 1)
    assert tight.post("/api/jobs", content=iter([PDF])).status_code == 413
    assert service.store.list() == [] and service.files() == []
    exact = service.client(max_upload_bytes=len(PDF))
    assert exact.post("/api/jobs", content=iter([PDF])).status_code == 201


def test_zly_typ_jest_rozpoznawany_po_zawartosci(service: Service, client: Client) -> None:
    headers = {"content-type": "application/pdf"}
    assert client.post("/api/jobs", content=TEXT, headers=headers).status_code == 415
    assert service.store.list() == [] and service.files() == []


@pytest.mark.parametrize("size", [0, 3, 5, 7])
def test_plik_krotszy_niz_naglowek_typu_jest_odrzucany(
    service: Service, client: Client, size: int
) -> None:
    assert client.post("/api/jobs", content=PDF[:size]).status_code == 415
    assert client.post("/api/jobs", content=iter([PDF[:size]])).status_code == 415
    assert service.store.list() == [] and service.files() == []


def test_nazwa_pliku_z_kropkami_nie_jest_sciezka(service: Service, client: Client) -> None:
    headers = {
        "content-disposition": 'attachment; filename="../../../evil.pdf"',
        "x-filename": "../../evil.pdf",
    }
    response = client.post("/api/jobs", content=PDF, headers=headers)

    assert response.status_code == 201 and "evil" not in response.text
    assert [Path(name).name for name in service.files()] == ["document.pdf"]
    for directory in (service.root, *list(service.root.parents)[:3]):
        assert not list(directory.glob("evil*"))
    job = service.store.list()[0]
    assert job.input_path.parent.parent == service.root / "uploads"
    # ...a parametr z nazwą jest odrzucany jak każda nieznana opcja
    assert client.post("/api/jobs?filename=../x.pdf", content=PDF).status_code == 400


def test_identyfikator_zadania_nie_jest_sciezka(service: Service, client: Client) -> None:
    (service.root / "results").mkdir(exist_ok=True)
    for bad in ("..%2F..%2Fjobs.sqlite3", "%2e%2e", "abc", "a" * 33):
        assert client.get(f"/api/jobs/{bad}/result").status_code in (404, 422)
        assert client.get(f"/api/jobs/{bad}").status_code in (404, 422)
    assert client.get(f"/api/jobs/{'0' * 32}").status_code == 404


def test_obcy_naglowek_host_jest_odrzucany(service: Service, client: Client) -> None:
    for host in ("evil.example", "pdf2md.test", f"{HOST}.evil.example", "localhost:8000", ""):
        response = client.get("/api/health", headers={"host": host})
        assert response.status_code == 400, host
    twice = [("host", HOST), ("host", HOST)]
    assert client.get("/api/health", headers=twice).status_code == 400
    assert (
        client.post("/api/jobs", content=PDF, headers={"host": "evil.example"}).status_code == 400
    )
    assert service.store.list() == [] and service.files() == []
    assert client.get("/api/health", headers={"host": HOST.upper()}).status_code == 200


@pytest.mark.parametrize(
    "hosts",
    [
        [],
        ["*"],
        ["dom.example", "*.example.org"],
        [""],
        [" "],
        ["http://dom.example"],
        ["dom.example/sciezka"],
        ["dom.example:port"],
        ["dom example"],
    ],
)
def test_lista_hostow_przyjmuje_tylko_dokladne_nazwy(
    service: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hosts: list[str]
) -> None:
    monkeypatch.setattr(app_module.uvicorn, "run", lambda app, **kwargs: None)  # nigdy na żywo
    with pytest.raises(ValueError):
        create_app(service.store, service.runner, allowed_hosts=hosts)
    with pytest.raises(ValueError):
        default_allowed_hosts("127.0.0.1", 8642, hosts or ["*"], token=None)
    with pytest.raises(ValueError):  # przed utworzeniem plików i startem wykonawcy
        app_module.serve(tmp_path / "nowe", host="127.0.0.1", port=8642, allowed_hosts=hosts)
    assert not (tmp_path / "nowe").exists()


def test_brak_tokenu_gdy_jest_wymagany(service: Service) -> None:
    token = secrets.token_urlsafe()
    client = service.client(token=token)
    ok = ("authorization", f"Bearer {token}")
    assert client.get("/api/health").status_code == 401
    wrong = {"authorization": f"Bearer {secrets.token_urlsafe()}"}
    assert client.get("/api/jobs", headers=wrong).status_code == 401
    assert client.get("/api/jobs", headers={"authorization": token}).status_code == 401
    assert client.get("/api/jobs", headers=[ok, ok]).status_code == 401  # niejednoznaczne
    missing = client.post("/api/jobs", content=PDF)
    assert missing.status_code == 401 and token not in missing.text
    assert missing.headers["www-authenticate"] == "Bearer"
    assert service.store.list() == [] and not (service.root / "uploads").exists()

    assert client.get("/api/health", headers=[ok]).status_code == 200
    assert client.post("/api/jobs", content=PDF, headers=[ok]).status_code == 201


@pytest.mark.parametrize(
    "origin",
    [
        ["https://evil.example"],
        ["null"],
        [HOST],  # bez schematu
        [f"ftp://{HOST}"],
        [f"chrome-extension://{HOST}"],
        [f"http://{HOST}/"],
        [f"http://{HOST}.evil.example"],
        [f"http://{HOST}", f"http://{HOST}"],  # dwa nagłówki
        [f"http://{HOST}", "https://evil.example"],
    ],
)
def test_zadanie_z_obcego_pochodzenia_jest_odrzucane(
    service: Service, client: Client, origin: list[str]
) -> None:
    headers = [("origin", value) for value in origin]
    blocked = client.post("/api/jobs", content=PDF, headers=headers)
    assert blocked.status_code == 403
    assert service.store.list() == [] and not (service.root / "uploads").exists()


def test_brak_cors(client: Client) -> None:
    foreign = {"origin": "https://evil.example", "access-control-request-method": "POST"}
    preflight = client.request("OPTIONS", "/api/jobs", headers=foreign)
    assert preflight.status_code >= 400
    responses = [preflight]
    for scheme in ("http", "https", "HTTP"):
        same = client.get("/api/health", headers={"origin": f"{scheme}://{HOST}"})
        assert same.status_code == 200
        responses.append(same)
    for response in responses:
        assert not [name for name in response.headers if name.startswith("access-control-")]


# ── opcje, anulowanie, lista silników, stan usługi ────────────────────────────────────────


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("?engine=nie-ma-takiego", 400),
        ("?engine=scan-pipeline", 400),  # wyłączony w usłudze
        ("?lang=pol;rm%20-rf", 422),
        ("?lang=" + "a" * 65, 422),
        ("?format=docx", 422),
        ("?allow_empty=moze", 422),
        ("?password=tajne", 400),
        ("?llm=claude", 400),
        ("?output=/tmp/x.md", 400),
    ],
)
def test_niepoprawne_opcje_sa_odrzucane_przed_zapisem(
    service: Service, client: Client, query: str, status: int
) -> None:
    response = client.post(f"/api/jobs{query}", content=PDF)
    assert response.status_code == status, response.text
    assert "tajne" not in response.text
    assert service.store.list() == [] and not (service.root / "uploads").exists()


def test_opcje_trafiaja_do_zadania(service: Service, client: Client) -> None:
    job_id = _submit(client, "?engine=PyMuPDF4LLM&lang=pol%2Beng&allow_empty=true")
    job = service.store.get(job_id)
    assert job is not None
    assert job.options == {
        "format": "md",
        "engine": "pymupdf4llm",
        "lang": "pol+eng",
        "allow_empty": True,
    }


def test_anulowanie_zadania_w_kolejce_usuwa_przeslany_plik(
    service: Service, client: Client
) -> None:
    job_id = _submit(client)
    response = client.post(f"/api/jobs/{job_id}/cancel")

    assert response.status_code == 200 and response.json()["state"] == "cancelled"
    assert service.files() == [] and service.worker.run_once() is None
    assert client.post(f"/api/jobs/{'0' * 32}/cancel").status_code == 404
    assert client.get(f"/api/jobs/{job_id}/result").status_code == 409
    assert [job["id"] for job in client.get("/api/jobs?state=cancelled").json()] == [job_id]
    assert client.get("/api/jobs?state=done").json() == []


def test_api_nie_ujawnia_tekstu_bledu_silnika(service: Service, client: Client) -> None:
    secret = secrets.token_urlsafe()
    detail = f"nie udało się otworzyć /srv/obce/plik.pdf (klucz {secret})"
    job_id = _submit(client)
    service.engine.error = RuntimeError(detail)
    service.worker.run_once()

    state = client.get(f"/api/jobs/{job_id}")
    assert state.json()["state"] == "failed" and state.json()["error"]
    for text in (state.text, client.get("/api/jobs").text):
        assert secret not in text and "/srv/obce" not in text and str(service.root) not in text
    stored = service.store.get(job_id)
    assert stored is not None and stored.error == detail  # szczegóły zostają w bazie


def test_api_nie_ujawnia_powodu_odmowy_bramki(service: Service, client: Client) -> None:
    secret = secrets.token_urlsafe()
    service.gate.reason = f"kolejka zajęta: /srv/obce/kolejka?token={secret}"
    job_id = _submit(client, "?engine=docling")
    assert service.worker.run_once() is None

    state = client.get(f"/api/jobs/{job_id}")
    assert state.json()["state"] == "queued" and state.json()["wait_reason"]
    assert secret not in state.text and "/srv/obce" not in state.text
    stored = service.store.get(job_id)
    assert stored is not None and stored.wait_reason == service.gate.reason
    assert client.get(f"/api/jobs/{_submit(client)}").json()["wait_reason"] is None


def test_wynik_spoza_katalogu_zadania_nie_jest_wydawany(service: Service, tmp_path: Path) -> None:
    store = JobStore(tmp_path / "inna.sqlite3")
    job = store.enqueue(tmp_path / "wejscie.pdf", {})
    with Worker(store, lambda job, ctx: [service.outside]) as worker:
        assert worker.run_once() is not None
    client = Client(create_app(store, service.runner, allowed_hosts=[HOST]))

    state = client.get(f"/api/jobs/{job.id}").json()
    assert state["state"] == "done" and state["results"] == []
    assert client.get(f"/api/jobs/{job.id}/result").status_code == 404


def test_dowiazanie_w_miejscu_wyniku_nie_jest_wydawane(service: Service, client: Client) -> None:
    job_id = _submit(client)
    service.worker.run_once()
    document = service.job_dir(job_id) / "document.md"
    assert client.get(f"/api/jobs/{job_id}/result").status_code == 200

    document.unlink()
    if not _symlink(document, service.outside):
        pytest.skip("brak uprawnienia do tworzenia dowiązań")
    assert client.get(f"/api/jobs/{job_id}").json()["results"] == []
    assert client.get(f"/api/jobs/{job_id}/result").status_code == 404


def test_podmieniony_katalog_zadania_nie_jest_wydawany(service: Service, client: Client) -> None:
    job_id = _submit(client)
    service.worker.run_once()
    job_dir = service.job_dir(job_id)
    moved = service.root / "przeniesione"
    job_dir.rename(moved)  # moved/document.md istnieje i jest zwykłym plikiem
    if not _symlink(job_dir, moved):
        pytest.skip("brak uprawnienia do tworzenia dowiązań")

    assert (job_dir / "document.md").is_file()
    assert client.get(f"/api/jobs/{job_id}").json()["results"] == []
    assert client.get(f"/api/jobs/{job_id}/result").status_code == 404


def test_lista_silnikow_z_dostepnoscia(service: Service, client: Client) -> None:
    engines = {item["key"]: item for item in client.get("/api/engines").json()}

    assert engines["pymupdf4llm"] == {
        "key": "pymupdf4llm",
        "name": "PyMuPDF4LLM",
        "available": True,
        "allowed": True,
        "heavy": False,
        "ocr": False,
    }
    assert engines["docling"]["available"] is True and engines["docling"]["heavy"] is True
    assert engines["marker"]["available"] is False
    assert engines["scan-pipeline"]["allowed"] is False


def test_stan_uslugi(service: Service, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(results_module, "ocrmypdf_version", lambda: None)
    client = service.client(worker_running=lambda: True)
    _submit(client)
    health = client.get("/api/health").json()

    assert health["status"] == "ok" and health["worker_running"] is True
    assert health["queued"] == 1 and health["running"] == 0
    assert health["max_upload_bytes"] == LIMIT
    assert health["formats"]["md"] is True and health["formats"]["pdf"] is False
    assert str(service.root) not in str(health)


# ── uruchomienie i schemat ────────────────────────────────────────────────────────────────


def test_domyslne_hosty_tylko_dla_adresu_lokalnego() -> None:
    token = secrets.token_urlsafe()
    assert default_allowed_hosts("127.0.0.1", 8642, (), token=None) == {
        "127.0.0.1:8642",
        "localhost:8642",
    }
    # port 80: klient pomija go w nagłówku Host
    assert default_allowed_hosts("127.0.0.1", 80, (), token=None) == {
        "127.0.0.1",
        "localhost",
        "127.0.0.1:80",
        "localhost:80",
    }
    assert default_allowed_hosts("::1", 8642, (), token=None) == {"[::1]:8642", "localhost:8642"}
    assert default_allowed_hosts("0.0.0.0", 80, [" Dom.Example "], token=token) == {"dom.example"}
    with pytest.raises(ValueError, match="PDF2MD_SERVE_TOKEN"):
        default_allowed_hosts("0.0.0.0", 80, ["dom.example"], token=None)
    with pytest.raises(ValueError, match="allowed-host"):
        default_allowed_hosts("0.0.0.0", 80, (), token=token)


def test_serve_tworzy_katalog_danych_0700_i_nie_loguje_adresow_zadan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(app_module.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    root = tmp_path / "nadrzedny" / "dane"

    app_module.serve(root, host="127.0.0.1", port=8642, allowed_hosts=["localhost:8642"])

    (kwargs,) = calls  # atrapa uvicorn: żaden serwer nie rusza
    assert kwargs["access_log"] is False
    assert (kwargs["host"], kwargs["port"]) == ("127.0.0.1", 8642)
    assert (root / "jobs.sqlite3").is_file()
    if os.name != "nt":
        for directory in (root, root / "uploads", root / "results"):
            assert stat.S_IMODE(directory.stat().st_mode) & 0o777 == 0o700, directory


@pytest.mark.parametrize("token", [None, "", "   "], ids=["brak", "pusty", "spacje"])
def test_serve_poza_adresem_lokalnym_wymaga_tokenu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("serve bez tokenu nie może dojść do wykonawcy ani nasłuchu")

    monkeypatch.setattr(app_module.uvicorn, "run", forbidden)  # nigdy na żywo
    monkeypatch.setattr(app_module, "Worker", forbidden)
    root = tmp_path / "nadrzedny" / "dane"

    with pytest.raises(ValueError, match="PDF2MD_SERVE_TOKEN"):
        app_module.serve(
            root, host="0.0.0.0", port=8642, allowed_hosts=["dom.example:8642"], token=token
        )

    assert not root.exists()  # przed utworzeniem plików i startem wykonawcy


def test_katalog_przeslanych_plikow_jest_prywatny(service: Service, client: Client) -> None:
    _submit(client)
    if os.name != "nt":
        uploads = service.root / "uploads"
        for directory in (uploads, *uploads.iterdir()):
            assert stat.S_IMODE(directory.stat().st_mode) & 0o777 == 0o700, directory


def test_schemat_openapi_opisuje_api_i_nie_tworzy_plikow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    schema = openapi_schema()

    assert set(schema["paths"]) == {
        "/api/health",
        "/api/engines",
        "/api/jobs",
        "/api/jobs/{job_id}",
        "/api/jobs/{job_id}/result",
        "/api/jobs/{job_id}/cancel",
    }
    upload = schema["paths"]["/api/jobs"]["post"]
    assert "application/octet-stream" in upload["requestBody"]["content"]
    assert "multipart/form-data" not in str(schema)
    assert schema == openapi_schema()  # deterministyczny
    assert list(tmp_path.iterdir()) == []


def test_schemat_openapi_opisuje_wynik_binarny_bledy_i_opcjonalny_token() -> None:
    schema = openapi_schema()
    paths = schema["paths"]

    result = paths["/api/jobs/{job_id}/result"]["get"]["responses"]
    assert set(result["200"]["content"]) == set(MIME.values())
    for media in result["200"]["content"].values():
        assert media["schema"] == {"type": "string", "format": "binary"}
    assert {"404", "409"} <= set(result)
    assert {"400", "413", "415"} <= set(paths["/api/jobs"]["post"]["responses"])
    assert "404" in paths["/api/jobs/{job_id}"]["get"]["responses"]
    assert "404" in paths["/api/jobs/{job_id}/cancel"]["post"]["responses"]
    for path in paths.values():
        for operation in path.values():
            assert {"400", "401", "403"} <= set(operation["responses"])
            error = operation["responses"]["401"]["content"]["application/json"]["schema"]
            assert error == {"$ref": "#/components/schemas/ErrorView"}
            assert "security" not in operation  # obowiązuje ustawienie globalne
    # pusty wariant = token nie jest wymagany, gdy usługa działa bez niego
    assert schema["security"] == [{}, {"bearer": []}]
    assert schema["components"]["securitySchemes"]["bearer"]["scheme"] == "bearer"
    detail = schema["components"]["schemas"]["ErrorDetail"]["properties"]
    assert set(detail) == {"code", "message"}
