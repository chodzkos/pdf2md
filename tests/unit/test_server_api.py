"""E15: API HTTP (`pdf2md serve`) — klient testowy i atrapa silnika, bez sieci i modeli."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import stat
import threading
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

pytest.importorskip("fastapi")

import uvicorn

from pdf2md.core.staging import atomic_write_file
from pdf2md.engines.base import ConversionResult
from pdf2md.server import app as app_module
from pdf2md.server import results as results_module
from pdf2md.server.app import create_app, default_allowed_hosts, openapi_schema
from pdf2md.server.results import ResultRunner
from pdf2md.service import ConversionRunner, GateDecision, Job, JobState, JobStore, Worker
from pdf2md.service import jobs as jobs_module
from pdf2md.service.lease import WorkerAlreadyRunningError, WorkerLease
from tests.unit.test_service_runner import FakeEngine

HOST = "pdf2md.test:8000"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF = (FIXTURES / "marker_bars.pdf").read_bytes()
BIG_PDF = (FIXTURES / "test_scan.pdf").read_bytes()
PNG = (FIXTURES / "bench" / "test_text_1page-s001-czysta.png").read_bytes()
JPG = (FIXTURES / "bench" / "test_text_1page-s001-zepsuta.jpg").read_bytes()
TIFF_LE = b"II*\x00" + bytes(16)  # sama sygnatura: API rozpoznaje typ, nie sprawdza obrazu
TIFF_BE = b"MM\x00*" + bytes(16)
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


IMAGE_WARNING = "image_extraction_failed: Nie udało się dołączyć obrazów z PDF."
IMAGE_LINK = "![](<document_images/page3_img1.png>)"
ORIGINAL_MD = "# Tytuł\n\nZażółć\n".replace("\n", os.linesep).encode("utf-8")


def _picture_pdf(tmp_path: Path, *, scans: bool = True, picture: bool = True) -> bytes:
    """PDF: skan całej strony, skan na stronie obróconej i strona z tekstem oraz ilustracją."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    pil_image: Any = pytest.importorskip("PIL.Image")
    tmp_path.mkdir(parents=True, exist_ok=True)
    scan, figure = tmp_path / "skan.png", tmp_path / "rycina.png"
    pil_image.new("RGB", (210, 297), "white").save(scan)
    pil_image.new("RGB", (140, 120), "red").save(figure)
    doc = pymupdf.open()
    if scans:
        for rotation in (0, 90):
            page = doc.new_page(width=210, height=297)
            page.insert_image(page.rect, filename=str(scan))
            page.set_rotation(rotation)
    page = doc.new_page(width=210, height=297)
    if scans and picture:  # Skan i mniejsza ilustracja na tej samej stronie.
        page.insert_image(page.rect, filename=str(scan))
    page.insert_text((20, 40), "Tekst obok ryciny")
    if picture:
        page.insert_image(pymupdf.Rect(20, 60, 160, 180), filename=str(figure))
    content: bytes = doc.tobytes(deflate=True)
    doc.close()
    assert len(content) < LIMIT
    return content


def _zip_job(service: Service, client: Client, content: bytes, query: str = "") -> dict[str, Any]:
    """Wykonuje zadanie ZIP; zwraca stan zadania z polami ``names`` i ``files`` archiwum."""
    job_id = _submit(client, f"?format=zip{query}", content)
    service.worker.run_once()
    response = client.get(f"/api/jobs/{job_id}")
    state: dict[str, Any] = response.json()
    assert state["state"] == "done" and state["results"] == ["zip", "md"], state
    result = client.get(f"/api/jobs/{job_id}/result")
    assert result.status_code == 200 and result.headers["content-type"] == MIME["zip"]
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert all(stat.S_ISREG(info.external_attr >> 16) for info in archive.infolist())
        state["names"] = sorted(archive.namelist())
        state["files"] = {name: archive.read(name) for name in archive.namelist()}
    job_dir = service.job_dir(job_id)
    state["left"] = sorted(p.relative_to(job_dir).as_posix() for p in job_dir.rglob("*"))
    state["text"] = response.text
    return state


def test_zip_z_pdf_z_ilustracja_ma_dzialajacy_link_i_obraz_bez_skanow_stron(
    service: Service, client: Client, tmp_path: Path
) -> None:
    pil_image: Any = pytest.importorskip("PIL.Image")
    state = _zip_job(service, client, _picture_pdf(tmp_path / "pdf"))

    # Skany całych stron (w tym obrócona 2) pominięte, ilustracja ze strony 3 zostaje.
    assert state["names"] == ["document.md", "document_images/page3_img1.png"]
    assert state["warnings"] == []
    markdown = state["files"]["document.md"].decode("utf-8")
    assert markdown.startswith("# Tytuł\n\nZażółć\n") and markdown.count("![](") == 1
    assert markdown.rstrip().endswith(IMAGE_LINK)
    assert client.get(f"/api/jobs/{state['id']}/result?format=md").content == ORIGINAL_MD
    with pil_image.open(io.BytesIO(state["files"]["document_images/page3_img1.png"])) as image:
        assert image.format == "PNG" and image.size == (140, 120)
    # W katalogu zadania zostaje tylko wynik; pliki pośrednie ekstrakcji znikają.
    assert state["left"] == ["document.md", "document.zip"]


def test_zip_z_pdf_o_wspolnych_resources_ma_ilustracje_tylko_ze_strony_z_obrazem(
    service: Service, client: Client
) -> None:
    """Obraz widoczny w Resources obu stron, ale narysowany tylko na stronie 2."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    figure = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 140, 120))
    figure.set_rect(figure.irect, (255, 0, 0))
    doc = pymupdf.open()
    for number in (1, 2):
        doc.new_page(width=210, height=297).insert_text((20, 40), f"Tekst strony {number}")
    doc[1].insert_image(pymupdf.Rect(20, 60, 160, 180), pixmap=figure)
    doc.xref_set_key(doc[0].xref, "Resources", doc.xref_get_key(doc[1].xref, "Resources")[1])
    content: bytes = doc.tobytes(deflate=True)
    doc.close()

    state = _zip_job(service, client, content)

    assert state["names"] == ["document.md", "document_images/page2_img1.png"]
    assert state["warnings"] == []
    markdown = state["files"]["document.md"].decode("utf-8")
    assert markdown.count("![](") == 1
    assert "![](<document_images/page2_img1.png>)" in markdown


def _masked_picture_pdf() -> bytes:
    """PDF z czarnym rysunkiem na przezroczystym tle (PNG RGBA) — alfa w osobnej masce PDF."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    pil_image: Any = pytest.importorskip("PIL.Image")
    figure = pil_image.new("RGBA", (140, 120), (0, 0, 0, 0))  # tło: czerń o alfie 0
    figure.paste((0, 0, 0, 255), (30, 30, 110, 90))
    figure.putpixel((5, 5), (0, 0, 0, 128))
    png = io.BytesIO()
    figure.save(png, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=210, height=297)
    page.insert_text((20, 40), "Tekst obok ryciny")
    page.insert_image(pymupdf.Rect(20, 60, 160, 180), stream=png.getvalue())
    content: bytes = doc.tobytes(deflate=True)
    doc.close()
    with pymupdf.open(stream=content, filetype="pdf") as saved:
        ((_, smask, width, height, *_rest),) = saved.get_page_images(0)
    assert smask > 0 and (width, height) == (140, 120)  # przezroczystość w osobnej masce
    return content


def test_zip_z_pdf_z_ilustracja_z_maska_zachowuje_przezroczystosc(
    service: Service, client: Client
) -> None:
    """Bez maski (smask) przezroczyste tło staje się czarne i zlewa się z rysunkiem."""
    pil_image: Any = pytest.importorskip("PIL.Image")
    state = _zip_job(service, client, _masked_picture_pdf())

    assert state["names"] == ["document.md", "document_images/page1_img1.png"]
    assert state["warnings"] == []
    markdown = state["files"]["document.md"].decode("utf-8")
    assert markdown.count("![](") == 1
    assert markdown.rstrip().endswith("![](<document_images/page1_img1.png>)")
    with pil_image.open(io.BytesIO(state["files"]["document_images/page1_img1.png"])) as image:
        assert image.format == "PNG" and image.size == (140, 120)
        pixels = image.convert("RGBA")
    assert pixels.getpixel((0, 0))[3] == 0 and pixels.getpixel((120, 100))[3] == 0  # tło
    assert pixels.getpixel((30, 30)) == pixels.getpixel((70, 60)) == (0, 0, 0, 255)  # rysunek
    assert pixels.getpixel((109, 89)) == (0, 0, 0, 255)
    assert pixels.getpixel((5, 5)) == (0, 0, 0, 128)  # alfa pośrednia bez zmian


@pytest.mark.parametrize(
    "mask_size",
    [(200, 200), (800, 800), (200, 800)],
    ids=["mniejsza", "wieksza", "inna-proporcja"],
)
def test_zip_z_pdf_z_maska_w_innej_rozdzielczosci_niz_obraz_ma_wszystkie_ilustracje(
    service: Service, client: Client, mask_size: tuple[int, int]
) -> None:
    """#191: maska o innych wymiarach niż obraz nie może zabrać z ZIP wszystkich ilustracji."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    pil_image: Any = pytest.importorskip("PIL.Image")

    def png(image: Any) -> bytes:
        data = io.BytesIO()
        image.save(data, format="PNG")
        return data.getvalue()

    mask = pil_image.new("L", mask_size, 0)  # nieprzezroczysta tylko lewa górna ćwiartka
    mask.paste(255, (0, 0, mask_size[0] // 2, mask_size[1] // 2))
    doc = pymupdf.open()
    doc.new_page().insert_image(
        pymupdf.Rect(20, 40, 220, 240),
        stream=png(pil_image.new("RGB", (400, 400), "blue")),
        mask=png(mask),
    )
    doc.new_page().insert_image(
        pymupdf.Rect(20, 40, 160, 160), stream=png(pil_image.new("RGB", (140, 120), "green"))
    )
    content: bytes = doc.tobytes(deflate=True)
    doc.close()

    state = _zip_job(service, client, content)

    names = [f"document_images/page{number}_img1.png" for number in (1, 2)]
    assert state["names"] == ["document.md", *names]
    assert state["warnings"] == []
    markdown = state["files"]["document.md"].decode("utf-8")
    assert [markdown.count(f"![](<{name}>)") for name in names] == [1, 1], markdown
    with pil_image.open(io.BytesIO(state["files"][names[0]])) as image:
        assert image.format == "PNG" and image.size == (400, 400)  # wymiary obrazu, nie maski
        pixels = image.convert("RGBA")
    for point in [(50, 50), (150, 150)]:  # wnętrze lewej górnej ćwiartki
        assert pixels.getpixel(point) == (0, 0, 255, 255), point
    for point in [(250, 50), (50, 250), (350, 350)]:  # pozostałe ćwiartki: obie osie maski
        assert pixels.getpixel(point)[3] == 0, point
    with pil_image.open(io.BytesIO(state["files"][names[1]])) as image:
        assert image.format == "PNG" and image.size == (140, 120)
        assert image.convert("RGBA").getpixel((70, 60)) == (0, 128, 0, 255)


def test_zip_z_pdf_z_dwoma_obrazami_o_tym_samym_rgb_i_roznych_maskach_ma_oba(
    service: Service, client: Client, tmp_path: Path
) -> None:
    """Identyczne piksele RGB, różne maski: to dwie ilustracje, nie duplikat jednego xref."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    pil_image: Any = pytest.importorskip("PIL.Image")
    doc = pymupdf.open()
    page = doc.new_page(width=210, height=297)
    page.insert_text((20, 30), "Tekst obok rycin")
    for index, opaque in enumerate([(0, 0, 70, 120), (70, 0, 140, 120)]):  # lewa, prawa połowa
        figure = pil_image.new("RGBA", (140, 120), (0, 0, 0, 0))
        figure.paste((0, 0, 0, 255), opaque)
        path = tmp_path / f"maska{index}.png"
        figure.save(path)
        top = 40 + 130 * index
        page.insert_image(pymupdf.Rect(20, top, 160, top + 120), filename=str(path))
    content: bytes = doc.tobytes(deflate=True)
    doc.close()

    state = _zip_job(service, client, content)

    assert state["warnings"] == []
    names = [name for name in state["names"] if name != "document.md"]
    markdown = state["files"]["document.md"].decode("utf-8")
    assert len(names) == 2 and markdown.count("![](") == 2, (names, markdown)
    alphas: set[tuple[int, int]] = set()
    for name in names:  # kolejność plików dowolna — obrazy rozpoznawane po masce
        assert name.startswith("document_images/page1_") and name.endswith(".png"), name
        assert markdown.count(f"![](<{name}>)") == 1, markdown
        with pil_image.open(io.BytesIO(state["files"][name])) as image:
            assert image.format == "PNG" and image.size == (140, 120)
            pixels = image.convert("RGBA")
        alphas.add((pixels.getpixel((35, 60))[3], pixels.getpixel((105, 60))[3]))
    assert alphas == {(255, 0), (0, 255)}


def test_zip_z_pdf_z_ilustracja_cmyk_zachowuje_kontrast(service: Service, client: Client) -> None:
    """Naiwna konwersja CMYK→RGB zlewa czerń K z pełnym nadrukiem w jednolitą czerń."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    pil_image: Any = pytest.importorskip("PIL.Image")
    figure = pil_image.new("CMYK", (160, 120), (0, 0, 0, 255))  # tło: sama czerń K
    figure.paste((255, 255, 255, 255), (40, 32, 120, 88))  # prostokąt: pełny nadruk CMYK
    jpeg = io.BytesIO()
    figure.save(jpeg, format="JPEG", quality=95)
    points = [(16, 60), (80, 60)]  # tło i środek prostokąta
    rect = pymupdf.Rect(20, 60, 180, 180)
    doc = pymupdf.open()
    page = doc.new_page(width=210, height=297)
    page.insert_text((20, 40), "Tekst obok ryciny")
    page.insert_image(rect, stream=jpeg.getvalue())
    render = page.get_pixmap(clip=rect, colorspace=pymupdf.csRGB, alpha=False)
    assert (render.width, render.height) == (160, 120)
    background, ink = (render.pixel(*point) for point in points)
    content: bytes = doc.tobytes(deflate=True)
    doc.close()
    assert sum(background) > sum(ink)  # render PDF rozróżnia oba kolory, tło jest jaśniejsze

    state = _zip_job(service, client, content)

    assert state["names"] == ["document.md", "document_images/page1_img1.png"]
    assert state["warnings"] == []
    markdown = state["files"]["document.md"].decode("utf-8")
    assert markdown.count("![](") == 1
    assert markdown.rstrip().endswith("![](<document_images/page1_img1.png>)")
    with pil_image.open(io.BytesIO(state["files"]["document_images/page1_img1.png"])) as image:
        assert image.format == "PNG" and image.size == (160, 120)
        pixels = image.convert("RGB")
    found_background, found_ink = (pixels.getpixel(point) for point in points)
    assert sum(found_background) > sum(found_ink)  # kontrast zachowany, tło jaśniejsze
    assert found_background == pytest.approx(background, abs=2)  # kolory jak w renderze PDF
    assert found_ink == pytest.approx(ink, abs=2)


LIGHT, BLUE, GREEN = (240, 240, 240), (0, 0, 255), (0, 160, 0)


def _blue_figure(pymupdf: Any, side: int = 128) -> Any:
    """Kwadratowy raster: niebieski prostokąt w lewym górnym rogu jasnego tła."""
    figure = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, side, side))
    figure.set_rect(figure.irect, LIGHT)
    figure.set_rect(pymupdf.IRect(side // 8, side // 8, side * 5 // 8, side // 2), BLUE)
    return figure


def _inline_picture_pdf(
    *, side: int = 128, matrix: str = "128 0 0 128 30 30", clip: str = "", xobject: bool = False
) -> bytes:
    """Strona 400x400 z tekstem i obrazem inline (BI…EI w strumieniu tekstu, bez XObject).

    ``clip`` ("x y szerokość wysokość") przycina obraz ramką: ``re W n`` przed jego macierzą.
    """
    pymupdf: Any = pytest.importorskip("pymupdf")
    figure = _blue_figure(pymupdf, side)
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    page.insert_text((20, 20), "Tekst obok ryciny")
    xref = page.get_contents()[-1]
    frame = f"{clip} re W n " if clip else ""
    header = f"\nq {frame}{matrix} cm BI /W {side} /H {side} /BPC 8 /CS /RGB /F /Fl ID\n".encode()
    doc.update_stream(
        xref, doc.xref_stream(xref) + header + zlib.compress(figure.samples) + b"\nEI Q\n"
    )
    if xobject:  # Zwykły obraz (XObject) innego koloru obok obrazu inline.
        other = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 140, 120))
        other.set_rect(other.irect, GREEN)
        page.insert_image(pymupdf.Rect(200, 40, 340, 160), pixmap=other)
    assert len(page.get_images()) == int(xobject)
    content: bytes = doc.tobytes(deflate=True)
    doc.close()
    assert len(content) < LIMIT
    return content


def _zip_pictures(state: dict[str, Any]) -> dict[tuple[int, int], Any]:
    """ZIP bez ostrzeżeń, każdy PNG z dokładnie jednym odnośnikiem; obrazy RGB wg rozmiaru."""
    pil_image: Any = pytest.importorskip("PIL.Image")
    assert state["warnings"] == []
    names = [name for name in state["names"] if name != "document.md"]
    markdown = state["files"]["document.md"].decode("utf-8")
    assert markdown.startswith("# Tytuł\n\nZażółć\n")
    assert markdown.count("![](") == len(names), markdown
    pictures: dict[tuple[int, int], Any] = {}
    for name in names:
        assert name.startswith("document_images/page1_") and name.endswith(".png"), name
        assert markdown.count(f"![](<{name}>)") == 1, markdown
        with pil_image.open(io.BytesIO(state["files"][name])) as image:
            assert image.format == "PNG"
            pictures[image.size] = image.convert("RGB")
    assert len(pictures) == len(names)  # w tych testach każdy obraz ma inny rozmiar
    assert state["left"] == ["document.md", "document.zip"]
    return pictures


def _assert_blue_figure(picture: Any) -> None:
    assert picture.getpixel((40, 40)) == pytest.approx(BLUE, abs=2)
    assert picture.getpixel((100, 100)) == pytest.approx(LIGHT, abs=2)
    assert picture.getpixel((40, 100)) == pytest.approx(LIGHT, abs=2)  # bez odbicia w pionie
    assert picture.getpixel((100, 40)) == pytest.approx(LIGHT, abs=2)  # ani w poziomie


@pytest.mark.parametrize("xobject", [False, True], ids=["inline", "inline+xobject"])
def test_zip_z_pdf_z_obrazem_inline_ma_ilustracje_i_link(
    service: Service, client: Client, xobject: bool
) -> None:
    """Obraz inline (BI…EI) nie jest XObject-em, a też jest ilustracją strony."""
    pictures = _zip_pictures(_zip_job(service, client, _inline_picture_pdf(xobject=xobject)))

    expected = [(128, 128), (140, 120)] if xobject else [(128, 128)]
    assert sorted(pictures) == expected
    _assert_blue_figure(pictures[(128, 128)])
    if xobject:  # kolejność plików dowolna — obrazy rozpoznawane po rozmiarze
        assert pictures[(140, 120)].getpixel((70, 60)) == pytest.approx(GREEN, abs=2)


@pytest.mark.parametrize(
    ("side", "matrix"),
    [(128, "400 0 0 400 0 0"), (32, "128 0 0 128 30 30")],
    ids=["skan-strony", "maly-raster"],
)
def test_zip_z_pdf_pomija_obraz_inline_bedacy_skanem_strony_lub_malym_rastrem(
    service: Service, client: Client, side: int, matrix: str
) -> None:
    state = _zip_job(service, client, _inline_picture_pdf(side=side, matrix=matrix))

    assert state["names"] == ["document.md"] and state["warnings"] == []
    assert state["files"]["document.md"] == ORIGINAL_MD
    assert state["left"] == ["document.md", "document.zip"]


@pytest.mark.parametrize(
    ("matrix", "clip", "kept"),
    [
        # Obraz pod kątem 45° bez ramki: pole na stronie, nie prostokąt otaczający.
        ("195 195 -195 195 200 5", "", True),  # 47,53% strony, bbox 95,06%
        ("285 285 -285 285 200 -85", "", True),  # po przycięciu 83,47%, pełne pole ponad 100%
        ("320 320 -320 320 200 -120", "", False),  # po przycięciu 92%
        ("100 100 -100 100 460 360", "", False),  # na stronę nachodzi tylko bbox
        # Obraz przycięty ramką (``re W n``): pole widoczne w ramce, nie pole obrazu.
        ("400 0 0 400 0 0", "100 100 150 150", True),  # obraz 100% strony, w ramce 14,06%
        ("320 320 -320 320 200 -120", "125 125 150 150", True),  # bez ramki 92% strony
        ("400 0 0 400 0 0", "20 0 360 400", False),  # w ramce 90% strony: nadal skan
    ],
    ids=[
        "ukosny-pol-strony",
        "ukosny-przyciety-83",
        "ukosny-przyciety-92",
        "ukosny-tylko-bbox",
        "ramka-osiowy",
        "ramka-ukosny",
        "ramka-90",
    ],
)
def test_zip_filtruje_obraz_ukosny_lub_w_ramce_wedlug_pola_widocznego_na_stronie(
    service: Service, client: Client, matrix: str, clip: str, kept: bool
) -> None:
    """Skanem jest obraz, którego widoczna część (na stronie i w ramce) zajmuje 90% strony."""
    state = _zip_job(service, client, _inline_picture_pdf(matrix=matrix, clip=clip))

    assert state["warnings"] == []
    if kept:
        pictures = _zip_pictures(state)
        assert list(pictures) == [(128, 128)]  # PNG z pikselami oryginału, nie wycinek
        _assert_blue_figure(pictures[(128, 128)])
    else:
        assert state["names"] == ["document.md"]
        assert state["files"]["document.md"] == ORIGINAL_MD
        assert state["left"] == ["document.md", "document.zip"]
    # Odnośnik tylko w archiwum: wynik Markdown zadania pozostaje bez zmian.
    assert client.get(f"/api/jobs/{state['id']}/result?format=md").content == ORIGINAL_MD


@pytest.mark.parametrize("small_first", [False, True], ids=["skan-rycina", "rycina-skan"])
def test_zip_z_pdf_z_tym_samym_obrazem_jako_skan_i_rycina_ma_jedna_ilustracje(
    service: Service, client: Client, small_first: bool
) -> None:
    """Jeden xref umieszczony na 100% i na 6,25% strony to jedna ilustracja, nie dwie."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    page.insert_text((20, 20), "Tekst obok ryciny")
    rects = [page.rect, pymupdf.Rect(40, 60, 140, 160)]
    if small_first:
        rects.reverse()
    xref = page.insert_image(rects[0], pixmap=_blue_figure(pymupdf))
    assert page.insert_image(rects[1], xref=xref) == xref
    assert {int(image[0]) for image in page.get_images()} == {xref}
    content: bytes = doc.tobytes(deflate=True)
    doc.close()

    pictures = _zip_pictures(_zip_job(service, client, content))

    assert list(pictures) == [(128, 128)]
    _assert_blue_figure(pictures[(128, 128)])


@pytest.mark.parametrize(
    ("make_pdf", "key"),
    [(_masked_picture_pdf, "mask"), (_inline_picture_pdf, "image")],
    ids=["maska", "obraz-inline"],
)
def test_zip_po_bledzie_ekstrakcji_maski_ma_oryginalny_tekst_i_ostrzezenie(
    service: Service,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    make_pdf: Callable[[], bytes],
    key: str,
) -> None:
    """Blok obrazu strony bez bajtów maski albo (obraz inline) bez bajtów samego obrazu."""
    pymupdf: Any = pytest.importorskip("pymupdf")
    extract_dict = pymupdf.TextPage.extractDICT
    removed: list[int] = []

    def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
        result = extract_dict(self, *args, **kwargs)
        for block in result["blocks"]:
            if block["type"] == 1 and block.get(key):  # rzeczywisty blok ma te dane
                block[key] = None
                removed.append(block["number"])
        return result

    monkeypatch.setattr(pymupdf.TextPage, "extractDICT", broken)
    state = _zip_job(service, client, make_pdf())

    # Obraz bez maski byłby czarnym prostokątem — lepiej brak ilustracji i ostrzeżenie;
    # tak samo przy braku danych samego obrazu.
    assert len(removed) == 1
    assert state["error"] is None and state["warnings"] == [IMAGE_WARNING]
    assert state["names"] == ["document.md"]
    assert state["files"]["document.md"] == ORIGINAL_MD
    assert state["left"] == ["document.md", "document.zip"]


def test_zip_przy_zbyt_duzych_obrazach_strony_nie_czyta_ich_danych(
    service: Service, client: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Limit liczy każde narysowanie obrazu, także pominiętego skanu, przed odczytem danych."""
    from pdf2md.core import image_extraction

    content = _picture_pdf(tmp_path / "pdf")
    pymupdf: Any = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=content) as doc:
        textpage = doc[2].get_textpage(flags=pymupdf.TEXT_PRESERVE_IMAGES)
        total = sum(info["size"] for info in textpage.extractIMGINFO())
    extract_dict, calls = pymupdf.TextPage.extractDICT, []
    monkeypatch.setattr(
        pymupdf.TextPage,
        "extractDICT",
        lambda self, *args, **kwargs: calls.append(1) or extract_dict(self, *args, **kwargs),
    )

    monkeypatch.setattr(image_extraction, "_MAX_PAGE_IMAGE_BYTES", total - 1)
    state = _zip_job(service, client, content)
    assert calls == []
    assert state["names"] == ["document.md"] and state["warnings"] == [IMAGE_WARNING]
    assert state["files"]["document.md"] == ORIGINAL_MD

    monkeypatch.setattr(image_extraction, "_MAX_PAGE_IMAGE_BYTES", total)
    state = _zip_job(service, client, content)
    assert len(calls) == 1
    assert state["names"] == ["document.md", "document_images/page3_img1.png"]


def test_zip_nie_czyta_sciezek_wektorowych(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zwykła ilustracja bez obróconej ramki: lista ścieżek strony nie jest do niczego potrzebna."""
    from unittest.mock import Mock

    pymupdf: Any = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    page.insert_text((20, 20), "Tekst obok ryciny")
    page.insert_image(pymupdf.Rect(30, 30, 158, 158), pixmap=_blue_figure(pymupdf))
    for y in (200, 220, 240):
        page.draw_line((20, y), (380, y))
    page.draw_line((20, 260), (380, 380))
    assert len(page.get_drawings()) == 4  # PDF rzeczywiście ma ścieżki wektorowe
    content: bytes = doc.tobytes(deflate=True)
    doc.close()
    assert len(content) < LIMIT

    traps = {
        name: Mock(side_effect=AssertionError(f"odczyt ścieżek wektorowych: Page.{name}"))
        for name in ("get_cdrawings", "get_drawings")
    }
    for name, trap in traps.items():
        monkeypatch.setattr(pymupdf.Page, name, trap)

    state = _zip_job(service, client, content)

    for trap in traps.values():
        trap.assert_not_called()
    pictures = _zip_pictures(state)  # bez ostrzeżeń, PNG z dokładnie jednym odnośnikiem
    assert list(pictures) == [(128, 128)]  # pełny PNG z pikselami oryginału
    _assert_blue_figure(pictures[(128, 128)])


def test_zip_z_pdf_bez_obrazow_i_z_samymi_skanami_stron_ma_sam_markdown(
    service: Service, client: Client, tmp_path: Path
) -> None:
    for content in (
        _picture_pdf(tmp_path / "tekst", scans=False, picture=False),
        _picture_pdf(tmp_path / "skan", picture=False),
    ):
        state = _zip_job(service, client, content)

        assert state["names"] == ["document.md"] and state["warnings"] == []
        assert state["files"]["document.md"] == ORIGINAL_MD
        assert state["left"] == ["document.md", "document.zip"]


def test_zip_z_obrazem_silnika_nie_dubluje_ilustracji_z_pdf(
    service: Service, client: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2md.core.image_extraction import extract_pdf_images

    calls: list[object] = []
    monkeypatch.setattr(
        results_module,
        "extract_pdf_images",
        lambda *args, **kwargs: calls.append(args) or extract_pdf_images(*args, **kwargs),
        raising=False,
    )
    content = _picture_pdf(tmp_path / "pdf")
    state = _zip_job(service, client, content, "&engine=docling")

    assert state["names"] == ["document.md", "images/p1.png"] and state["warnings"] == []
    assert state["files"]["images/p1.png"] == PNG
    assert "Obrazy z PDF" not in state["files"]["document.md"].decode("utf-8")
    assert calls == []

    # Pozostałe formaty i wejścia (obraz: atrapa silnika z OCR): bez ekstrakcji.
    service.engine.supports_ocr = True
    cases = [("", content), ("?format=zip", PNG)]
    if results_module.available_formats()["epub"]:
        cases.append(("?format=epub", content))
    for query, body in cases:
        job_id = _submit(client, query, body)
        service.worker.run_once()
        job = service.store.get(job_id)
        assert job is not None and job.state is JobState.DONE, job
        assert job.warnings == ()
        assert "Obrazy z PDF" not in (service.job_dir(job_id) / "document.md").read_text("utf-8")
        assert not list(service.job_dir(job_id).rglob("*.png"))
    assert calls == []


@pytest.mark.parametrize("cause", ["wyjatek", "brak_zaleznosci"])
def test_zip_po_bledzie_ekstrakcji_ma_oryginalny_tekst_i_stale_ostrzezenie(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    from pdf2md.core import image_extraction

    secret = secrets.token_urlsafe()
    if cause == "wyjatek":

        def broken(pdf_path: object, output_dir: Path, **kwargs: object) -> list[object]:
            Path(output_dir).mkdir(parents=True, exist_ok=True)
            (Path(output_dir) / "page1_img1.png").write_bytes(PNG[:20])  # plik częściowy
            raise RuntimeError(f"/srv/obce/{secret}: uszkodzony obraz")

        monkeypatch.setattr(results_module, "extract_pdf_images", broken, raising=False)
    else:
        real_import = image_extraction.importlib.import_module

        def no_pymupdf(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "pymupdf":
                raise ModuleNotFoundError(f"No module named 'pymupdf' /srv/obce/{secret}")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(image_extraction.importlib, "import_module", no_pymupdf)
    _engine_warns(service, monkeypatch, SAFE_WARNINGS[:1])
    state = _zip_job(service, client, PDF)

    assert state["error"] is None
    assert state["warnings"] == [SAFE_WARNINGS[0], IMAGE_WARNING]  # komunikat w całości
    assert state["names"] == ["document.md"]  # bez pliku częściowego
    assert state["files"]["document.md"] == ORIGINAL_MD  # bez linków
    assert state["left"] == ["document.md", "document.zip"]
    for text in (state["text"], client.get("/api/jobs").text):
        assert secret not in text and "/srv/obce" not in text and "pip install" not in text
    stored = service.store.get(state["id"])
    assert stored is not None and stored.warnings == (SAFE_WARNINGS[0], IMAGE_WARNING)


def test_zip_nie_pisze_obrazow_ani_nie_czyta_markdown_przez_dowiazania(
    service: Service, client: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    foreign = tmp_path / "obce"
    foreign.mkdir()
    content = _picture_pdf(tmp_path / "pdf")
    original = ConversionRunner.__call__
    swap_markdown = False

    def planted(self: ConversionRunner, job: Job, ctx: Any) -> list[Path]:
        outputs = original(self, job, ctx)
        if swap_markdown:
            outputs[0].unlink()
            linked = _symlink(outputs[0], service.outside)
        else:
            linked = _symlink(outputs[0].parent / "document_images", foreign)
        if not linked:
            pytest.skip("brak dowiązań symbolicznych")
        return outputs

    monkeypatch.setattr(ConversionRunner, "__call__", planted)

    # Nazwa katalogu obrazów zajęta przez dowiązanie poza katalog zadania.
    state = _zip_job(service, client, content)
    assert state["names"] == ["document.md", "document_images/page3_img1.png"]
    assert IMAGE_LINK in state["files"]["document.md"].decode("utf-8")
    assert list(foreign.iterdir()) == []  # nic nie zapisano przez dowiązanie

    # Markdown podmieniony na dowiązanie: treść jego celu nie trafia do archiwum.
    swap_markdown = True
    job_id = _submit(client, "?format=zip", content)
    service.worker.run_once()
    for path in service.job_dir(job_id).rglob("*.zip"):
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                assert "poza katalogiem" not in archive.read(name).decode("utf-8", "replace")
    assert service.outside.read_text(encoding="utf-8") == "poza katalogiem zadania"


def test_zip_ostrzezenie_o_obrazach_jest_bezpiecznym_szablonem_tylko_w_calosci() -> None:
    from pdf2md.service.safe_warnings import GENERIC_WARNING, safe_warnings

    assert safe_warnings([IMAGE_WARNING]) == [IMAGE_WARNING]
    for unsafe in (f"{IMAGE_WARNING} /srv/obce/plik.pdf", "image_extraction_failed: RuntimeError"):
        assert safe_warnings([unsafe]) == [GENERIC_WARNING]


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


def test_epub_ma_tytul_z_pdf_albo_z_nazwy_pliku_wejsciowego(
    service: Service, client: Client
) -> None:
    """#176: ``dc:title`` z ``/Title`` wejściowego PDF-a; bez niego z nazwy pliku wejściowego."""
    pytest.importorskip("ebooklib")
    pytest.importorskip("markdown_it")
    from tests.unit.epub_title_support import SPECIAL, assert_epub_title, pdf_bytes

    for content, expected in ((pdf_bytes(SPECIAL), SPECIAL), (pdf_bytes("  "), "document")):
        job_id = _submit(client, "?format=epub", content=content)
        service.worker.run_once()

        result = client.get(f"/api/jobs/{job_id}/result")
        assert result.status_code == 200, result.text
        assert_epub_title(result.content, expected, "h2")


def test_format_pdf_uzywa_ocrmypdf_zamiast_silnika(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, str]] = []

    def fake_ocr(source: Path, target: Path, *, lang: str) -> None:
        calls.append((Path(source), lang))
        atomic_write_file(target, lambda staged: shutil.copyfile(source, staged))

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
    ("content", "name"),
    [
        (PNG, "document.png"),
        (JPG, "document.jpg"),
        (TIFF_LE, "document.tif"),
        (TIFF_BE, "document.tif"),
    ],
    ids=["png", "jpg", "tiff-le", "tiff-be"],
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
    monkeypatch.setattr(app_module._Server, "run", lambda self: None)  # nigdy na żywo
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


SAFE_WARNINGS = [
    "image_pages_without_text: bez OCR nie odczytano tekstu z obrazów (strony: 2, 14). "
    "Użyj silnika z OCR albo zainstaluj dodatek ocr-lite.",
    "empty_output: silnik 'PyMuPDF4LLM' zwrócił pusty Markdown (dopuszczony przez allow-empty).",
    "llm_empty_correction: strona 3: dostawca LLM zwrócił pustą korektę — zachowano tekst OCR.",
    "llm_empty_correction: strona o nieznanym numerze: dostawca LLM zwrócił pustą korektę — "
    "zachowano tekst OCR.",
    "VLM Endpoint: 2 z 9 stron nieudanych (strony: 4, 7) — brak ich treści w wyniku",
    "VLM Endpoint: 315 z 400 stron nieudanych (strony: 2–3, 5 … i jeszcze 312 stron) — "  # noqa: RUF001
    "brak ich treści w wyniku",
]


def _engine_warns(service: Service, monkeypatch: pytest.MonkeyPatch, texts: list[str]) -> None:
    """Atrapa silnika dopisuje ``texts`` do ostrzeżeń wyniku konwersji."""
    convert = service.engine.convert

    def warned(pdf_path: str, **kwargs: object) -> ConversionResult:
        result = convert(pdf_path, **kwargs)
        result.warnings.extend(texts)
        return result

    monkeypatch.setattr(service.engine, "convert", warned)


def test_zadanie_ma_liste_ostrzezen_takze_pusta(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet = client.post("/api/jobs", content=PDF)
    assert quiet.status_code == 201 and quiet.json()["warnings"] == []
    service.worker.run_once()
    # W bazie mogą też pozostać długie listy kolejnych stron zapisane przed #186.
    legacy = SAFE_WARNINGS[0].replace("2, 14", ", ".join(map(str, range(1, 501))))
    warnings = [*SAFE_WARNINGS, legacy]
    _engine_warns(service, monkeypatch, warnings)
    warned = _submit(client)
    service.worker.run_once()

    state = client.get(f"/api/jobs/{quiet.json()['id']}")
    assert state.status_code == 200
    assert state.json()["state"] == "done" and state.json()["warnings"] == []
    state = client.get(f"/api/jobs/{warned}")
    assert state.status_code == 200 and state.json()["state"] == "done"
    assert state.json()["results"] == ["md"] and state.json()["error"] is None
    assert state.json()["warnings"] == warnings  # znane szablony i numery stron bez zmian
    listed = client.get("/api/jobs")
    assert listed.status_code == 200
    assert [job["warnings"] for job in listed.json()] == [[], warnings]
    assert client.get(f"/api/jobs/{warned}/result").status_code == 200


def test_zadanie_zakonczone_bledem_nie_ma_ostrzezen(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = _submit(client)
    _engine_warns(service, monkeypatch, SAFE_WARNINGS[:1])
    service.engine.markdown = ""  # pusty wynik bez allow_empty to błąd zadania
    service.worker.run_once()

    state = client.get(f"/api/jobs/{job_id}").json()
    assert state["state"] == "failed" and state["warnings"] == [] and state["results"] == []


def test_api_nie_ujawnia_tresci_nieznanych_ostrzezen(
    service: Service, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sam prefiks kodu nie czyni ostrzeżenia bezpiecznym — liczy się cały znany szablon."""
    secret = secrets.token_urlsafe()
    safe = SAFE_WARNINGS[0]
    unsafe = [
        f"image_pages_without_text: nie udało się otworzyć /srv/obce/plik.pdf (klucz {secret})",
        f"{safe} Zobacz {service.root}/uploads i klucz {secret}.",
        safe.replace("strony: 2, 14", f"strony: 2, /srv/obce/{secret}"),
        f"{safe}\n/srv/obce/{secret}",
        f"empty_output: silnik '/srv/obce/{secret}' zwrócił pusty Markdown "
        "(dopuszczony przez allow-empty).",
        f"RuntimeError: /srv/obce/model.bin: klucz {secret}",
        f"/srv/obce/{secret}: 2 z 9 stron nieudanych (strony: 4, 7) — brak ich treści w wyniku",
    ]
    _engine_warns(service, monkeypatch, [unsafe[0], safe, *unsafe[1:]])
    job_id = _submit(client)
    service.worker.run_once()

    state = client.get(f"/api/jobs/{job_id}")
    assert state.status_code == 200 and state.json()["state"] == "done"
    shown = state.json()["warnings"]
    # Nieznane ostrzeżenia zastępuje jeden stały opis; znane zostaje w swoim miejscu.
    assert len(shown) == 2 and shown[1] == safe and shown[0] != safe
    assert "operator" in shown[0]
    for text in (state.text, client.get("/api/jobs").text):
        assert secret not in text and "/srv/obce" not in text and str(service.root) not in text
    stored = service.store.get(job_id)
    assert stored is not None and len(stored.warnings) == len(unsafe) + 1  # szczegóły w bazie
    assert stored.warnings[1] == safe


def test_szablony_bezpiecznych_ostrzezen_odpowiadaja_komunikatom_silnikow() -> None:
    """Zmiana komunikatu w silniku bez poprawienia szablonu ukryłaby numery stron w API."""
    from pdf2md.core.converter import empty_output_warning
    from pdf2md.scan.correction import correct_page
    from pdf2md.service.safe_warnings import GENERIC_WARNING, safe_warnings

    class Blank:
        name = "atrapa"

        def correct(self, text: str, **kwargs: object) -> str:
            return ""

    produced = [empty_output_warning("PyMuPDF4LLM", allow_empty=True)]
    for page in (3, None):
        correct_page("tekst OCR", Blank(), page=page, warnings=produced)  # type: ignore[arg-type]

    assert produced == SAFE_WARNINGS[1:4]
    assert safe_warnings(SAFE_WARNINGS) == SAFE_WARNINGS
    assert safe_warnings(tuple(SAFE_WARNINGS)) == SAFE_WARNINGS
    assert safe_warnings(["x", SAFE_WARNINGS[0], "y", SAFE_WARNINGS[0], 7]) == [
        GENERIC_WARNING,
        SAFE_WARNINGS[0],
    ]
    assert safe_warnings(None) == safe_warnings("tekst") == safe_warnings([]) == []
    # Odrzucony pusty wynik kończy zadanie błędem — ten komunikat nie jest szablonem.
    assert safe_warnings([empty_output_warning("PyMuPDF4LLM", allow_empty=False)]) == [
        GENERIC_WARNING
    ]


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
    running, _, _, cancelled = (_submit(client) for _ in range(4))
    assert service.store.claim(service.worker._lease, running) is not None
    assert client.post(f"/api/jobs/{cancelled}/cancel").json()["state"] == "cancelled"

    def forbidden(row: tuple[Any, ...]) -> Job:
        pytest.fail("/api/health ma liczyć zadania w bazie, a nie odtwarzać obiekty Job")

    monkeypatch.setattr(jobs_module, "_job_from_row", forbidden)
    response = client.get("/api/health")

    assert response.status_code == 200, response.text
    health = response.json()
    assert health["status"] == "ok" and health["worker_running"] is True
    assert health["queued"] == 2 and health["running"] == 1
    assert health["max_upload_bytes"] == LIMIT
    assert health["formats"]["md"] is True and health["formats"]["pdf"] is False
    assert str(service.root) not in str(health)


def test_lista_zadan_z_limitem_zwraca_najnowsze_a_liczniki_obejmuja_wszystkie(
    service: Service,
) -> None:
    client = service.client(worker_running=lambda: True)
    store = service.store
    ids = [
        store.enqueue(service.root / f"{n}.pdf", {"engine": "pymupdf4llm"}).id for n in range(35)
    ]
    assert store.claim(service.worker._lease, ids[0]) is not None  # najstarsze — w toku
    for job_id in ids[1:4]:
        store.cancel(job_id)

    def listed(query: str = "") -> list[str]:
        response = client.get(f"/api/jobs{query}")
        assert response.status_code == 200, response.text
        return [job["id"] for job in response.json()]

    assert listed() == ids  # bez limitu jak dotąd: wszystko, w kolejności dodania
    assert listed("?limit=30") == ids[5:]  # najnowsze, nadal od najstarszego z nich
    assert listed("?limit=1") == ids[-1:]
    assert listed("?limit=100") == ids
    assert listed(f"?limit={2**63 - 1}") == ids
    # Filtr stanu działa przed limitem.
    assert listed("?state=running&limit=30") == ids[:1]
    assert listed("?state=cancelled&limit=2") == ids[2:4]
    assert listed("?state=queued&limit=30") == ids[5:]
    assert listed("?state=queued") == ids[4:]
    assert listed("?state=done&limit=30") == []
    for bad in ("0", "-1", "abc", "1.5", "", str(2**63)):
        assert client.get(f"/api/jobs?limit={bad}").status_code == 422, bad
    # Zadanie w toku nie mieści się w trzydziestce — liczniki stanu usługi je obejmują.
    health = client.get("/api/health").json()
    assert (health["queued"], health["running"]) == (31, 1)


def test_wynik_zadania_dodanego_poza_api_ma_nazwe_pliku_wejsciowego(
    service: Service, client: Client, tmp_path: Path
) -> None:
    """E14: ``JobStore.enqueue("raport.pdf")`` bez opcji ``format`` daje ``raport.md``."""
    source = tmp_path / "raport.pdf"
    source.write_bytes(PDF)
    job = service.store.enqueue(source)
    finished = service.worker.run_once()
    assert finished is not None and finished.state is JobState.DONE
    assert finished.output_paths == (service.job_dir(job.id) / "raport.md",)

    state = client.get(f"/api/jobs/{job.id}").json()
    assert state["state"] == "done" and state["format"] == "md" and state["results"] == ["md"]
    result = client.get(f"/api/jobs/{job.id}/result")
    assert result.status_code == 200 and result.text.startswith("# Tytuł")
    assert result.headers["content-disposition"] == 'attachment; filename="document.md"'
    assert "raport" not in str(result.headers) + json.dumps(state)


def _external_job(service: Service) -> tuple[Job, Path]:
    """E14: plik użytkownika dodany przez ``JobStore.enqueue``, ułożony jak przesłany przez API."""
    directory = service.root / "uploads" / ("ab" * 16)
    directory.mkdir(parents=True)
    (directory / "document.pdf").write_bytes(PDF)
    (directory / "notatki.txt").write_bytes(TEXT)
    return service.store.enqueue(directory / "document.pdf"), directory


def test_konwersja_zadania_spoza_api_nie_usuwa_plikow_z_katalogu_uploads(
    service: Service, client: Client
) -> None:
    job, directory = _external_job(service)

    finished = service.worker.run_once()

    assert finished is not None and finished.id == job.id and finished.state is JobState.DONE
    assert client.get(f"/api/jobs/{job.id}").json()["state"] == "done"
    assert sorted(path.name for path in directory.iterdir()) == ["document.pdf", "notatki.txt"]
    assert (directory / "document.pdf").read_bytes() == PDF
    assert (directory / "notatki.txt").read_bytes() == TEXT


def test_anulowanie_zadania_spoza_api_nie_usuwa_plikow_z_katalogu_uploads(
    service: Service, client: Client
) -> None:
    job, directory = _external_job(service)

    response = client.post(f"/api/jobs/{job.id}/cancel")

    assert response.status_code == 200 and response.json()["state"] == "cancelled"
    stored = service.store.get(job.id)
    assert stored is not None and stored.state is JobState.CANCELLED
    assert sorted(path.name for path in directory.iterdir()) == ["document.pdf", "notatki.txt"]
    assert (directory / "document.pdf").read_bytes() == PDF
    assert (directory / "notatki.txt").read_bytes() == TEXT


def test_po_zadaniu_api_znika_tylko_przeslany_plik_a_sasiedni_zostaje(
    service: Service, client: Client
) -> None:
    converted, cancelled = _submit(client), _submit(client)
    neighbours = sorted(Path(name).with_name("notatki.txt").as_posix() for name in service.files())
    assert len(neighbours) == 2
    for name in neighbours:
        (service.root / "uploads" / name).write_bytes(TEXT)

    assert client.post(f"/api/jobs/{cancelled}/cancel").json()["state"] == "cancelled"
    finished = service.worker.run_once()

    assert finished is not None and finished.id == converted and finished.state is JobState.DONE
    assert service.files() == neighbours  # oba przesłane pliki zniknęły, sąsiednie nie
    for name in neighbours:
        assert (service.root / "uploads" / name).read_bytes() == TEXT


def test_wydawany_jest_tylko_glowny_wynik_o_wlasciwym_rozszerzeniu(
    service: Service, tmp_path: Path
) -> None:
    store = JobStore(tmp_path / "inna.sqlite3")
    client = Client(create_app(store, service.runner, allowed_hosts=[HOST]))

    def results(options: dict[str, Any], names: list[str]) -> Any:
        job = store.enqueue(tmp_path / "wejscie.pdf", options)

        def runner(job: Job, ctx: Any) -> list[Path]:
            paths = [service.runner.job_dir(job.id) / name for name in names]
            for path in paths:
                atomic_write_file(path, lambda staged: staged.write_bytes(TEXT))
            return paths

        with Worker(store, runner, engine_of=lambda job: "pymupdf4llm") as worker:
            assert worker.run_once() is not None
        return client.get(f"/api/jobs/{job.id}").json()["results"]

    assert results({}, ["a.md", "b.md", "a.zip"]) == ["md"]
    assert results({}, ["a.txt", "a.md"]) == []  # główny wynik ma złe rozszerzenie
    assert results({}, ["pod/a.md"]) == []  # nie bezpośrednio w katalogu zadania
    assert results({"format": "zip"}, ["a.zip", "a.md", "a.pdf"]) == ["zip", "md"]
    assert results({"format": "zip"}, ["a.zip", "inny.md"]) == ["zip"]  # inny rdzeń nazwy
    assert results({"format": "zip"}, ["a.zip", "obraz.png", "a.md"]) == ["zip"]
    assert results({"format": "pdf"}, ["a.pdf", "a.md"]) == ["pdf"]  # md tylko dla epub/zip


@pytest.mark.parametrize("path", ["/api/health", "/api/jobs"], ids=["health", "jobs"])
def test_bez_wykonawcy_usluga_odpowiada_503(service: Service, path: str) -> None:
    client = service.client(worker_running=lambda: False)

    response = client.post(path, content=PDF) if path == "/api/jobs" else client.get(path)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "worker_unavailable"
    assert str(service.root) not in response.text
    assert service.store.list() == [] and service.files() == []
    assert not (service.root / "uploads").exists()  # odmowa przed odbiorem pliku
    assert client.get("/api/jobs").status_code == 200  # odczyt stanu działa dalej


def test_wykonawca_padl_w_trakcie_odbioru_plik_jest_sprzatany(service: Service) -> None:
    answers = iter([True, False])  # żywy przed odbiorem, martwy przed dodaniem do kolejki
    client = service.client(worker_running=lambda: next(answers))

    response = client.post("/api/jobs", content=PDF)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "worker_unavailable"
    assert service.store.list() == [] and service.files() == []
    assert list((service.root / "uploads").iterdir()) == []


def test_wykonawca_zatrzymany_gdy_dodanie_do_kolejki_czeka_na_baze_plik_jest_sprzatany(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wykonawca kończy pracę, gdy ``enqueue`` czeka na blokadę zapisu: zadanie nie powstaje."""
    connect = sqlite3.connect
    enqueue_waits = threading.Event()

    def trace(statement: str) -> None:
        if statement.upper().startswith("BEGIN IMMEDIATE"):
            enqueue_waits.set()

    def traced_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(trace)
        return conn

    thread = threading.Thread(target=service.worker.run, daemon=True)  # pusta kolejka
    client = service.client(worker_running=thread.is_alive)
    blocker = connect(service.store.db_path, isolation_level=None)
    pool = ThreadPoolExecutor(max_workers=1)
    thread.start()
    try:
        blocker.execute("BEGIN IMMEDIATE")  # blokada zapisu: enqueue musi poczekać
        monkeypatch.setattr(sqlite3, "connect", traced_connect)
        upload = pool.submit(client.post, "/api/jobs", content=PDF)

        assert enqueue_waits.wait(timeout=30), "POST nie doszedł do zapisu w kolejce"
        assert [Path(name).name for name in service.files()] == ["document.pdf"]
        assert not upload.done()  # czeka na blokadę trzymaną przez test
        service.worker.stop()
        thread.join(timeout=30)
        assert not thread.is_alive()

        blocker.execute("ROLLBACK")
        response = upload.result(timeout=30)
    finally:
        blocker.close()  # zwalnia blokadę także po błędzie — POST nie zostaje zawieszony
        service.worker.stop()
        thread.join(timeout=30)
        pool.shutdown(wait=True)

    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "worker_unavailable"
    assert service.store.list() == [] and service.files() == []
    assert list((service.root / "uploads").iterdir()) == []


def test_po_awarii_watku_wykonawcy_api_nie_przyjmuje_plikow(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_finish(*args: Any, **kwargs: Any) -> Job:
        raise sqlite3.OperationalError("disk I/O error: /tajna/sciezka")

    def run() -> None:
        # awaria kolejki kończy pętlę wykonawcy — o to chodzi w teście
        with contextlib.suppress(sqlite3.OperationalError):
            service.worker.run()

    thread = threading.Thread(target=run, daemon=True)
    client = service.client(worker_running=thread.is_alive)
    monkeypatch.setattr(service.store, "finish", broken_finish)
    service.store.enqueue(service.outside)
    thread.start()
    thread.join(timeout=30)
    assert not thread.is_alive()
    before = service.store.list()

    for response in (client.post("/api/jobs", content=PDF), client.get("/api/health")):
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "worker_unavailable"
        assert "tajna" not in response.text and "disk" not in response.text
    assert service.store.list() == before and service.files() == []


def test_bez_informacji_o_wykonawcy_api_przyjmuje_pliki(service: Service, client: Client) -> None:
    """Ręczne ``create_app`` bez ``worker_running``: kolejkę obsługuje ktoś inny."""
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["worker_running"] is False
    _submit(client)


def test_token_jest_normalizowany_jak_w_cli(service: Service) -> None:
    token = secrets.token_urlsafe()
    client = service.client(token=f" {token}\n")
    ok = client.get("/api/health", headers={"authorization": f"Bearer {token}"})
    assert ok.status_code == 200
    assert client.get("/api/health").status_code == 401
    # same białe znaki = brak tokenu, jak w CLI
    assert service.client(token=" \t ").get("/api/health").status_code == 200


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
    calls: list[Any] = []

    async def no_serving(self: Any) -> None:  # nasłuch otwarty, pętla kończy się od razu
        calls.append(self.config)

    monkeypatch.setattr(uvicorn.Server, "main_loop", no_serving)
    root = tmp_path / "nadrzedny" / "dane"

    # Port 0: katalog i baza powstają dopiero po otwarciu prawdziwego nasłuchu.
    app_module.serve(root, host="127.0.0.1", port=0, allowed_hosts=["localhost:8642"])

    (config,) = calls
    assert config.access_log is False and config.server_header is False
    assert (config.host, config.port) == ("127.0.0.1", 0)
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

    monkeypatch.setattr(app_module._Server, "run", forbidden)  # nigdy na żywo
    monkeypatch.setattr(app_module, "Worker", forbidden)
    root = tmp_path / "nadrzedny" / "dane"

    with pytest.raises(ValueError, match="PDF2MD_SERVE_TOKEN"):
        app_module.serve(
            root, host="0.0.0.0", port=8642, allowed_hosts=["dom.example:8642"], token=token
        )

    assert not root.exists()  # przed utworzeniem plików i startem wykonawcy


def test_zajety_port_nie_rusza_kolejki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nieudany nasłuch: wykonawca nie startuje, więc niczego nie przerywa ani nie pobiera."""
    picked: list[str] = []

    def no_models(self: ResultRunner, job: Job, ctx: Any) -> list[Path]:
        picked.append(job.id)
        return []

    monkeypatch.setattr(ResultRunner, "__call__", no_models)
    root = tmp_path / "dane"
    store = JobStore(root / "jobs.sqlite3")
    options: dict[str, Any] = {"engine": "pymupdf4llm"}  # jawnie: bez ustawień użytkownika
    running = store.enqueue(tmp_path / "a.pdf", options)
    queued = store.enqueue(tmp_path / "b.pdf", options)
    with WorkerLease(store.db_path) as lease:  # zadanie „w toku” po poprzednim procesie
        assert store.claim(lease, running.id) is not None
    before = store.list()
    assert [job.state for job in before] == [JobState.RUNNING, JobState.QUEUED]

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        with pytest.raises(SystemExit):
            app_module.serve(root, host="127.0.0.1", port=port, allowed_hosts=[f"127.0.0.1:{port}"])

    assert store.list() == before and picked == []
    assert store.get(queued.id) == before[1]
    with Worker(store, lambda job, ctx: []):  # własność bazy została zwolniona
        pass


def test_zajety_port_nie_migruje_bazy_e14(tmp_path: Path) -> None:
    """Nieudany nasłuch: baza w schemacie E14 i katalog danych zostają nietknięte."""
    root = tmp_path / "dane"
    db_path = root / "jobs.sqlite3"
    JobStore(db_path).enqueue(tmp_path / "a.pdf", {"engine": "pymupdf4llm"})
    with contextlib.closing(sqlite3.connect(db_path)) as conn:  # schemat E14: bez is_upload
        conn.execute("ALTER TABLE jobs DROP COLUMN is_upload")
        conn.commit()

    def snapshot() -> tuple[list[Any], list[Any], list[str]]:
        # Czytamy bezpośrednio przez SQLite — JobStore przy otwarciu sam migruje schemat.
        with contextlib.closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as conn:
            columns = conn.execute("PRAGMA table_info(jobs)").fetchall()
            rows = conn.execute("SELECT * FROM jobs").fetchall()
        return columns, rows, sorted(path.name for path in root.iterdir())

    before = snapshot()
    columns, rows, files = before
    assert "is_upload" not in {column[1] for column in columns}
    assert len(rows) == 1 and JobState.QUEUED.value in rows[0]
    assert files == ["jobs.sqlite3"]

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        with pytest.raises(SystemExit) as exit_info:
            app_module.serve(root, host="127.0.0.1", port=port, allowed_hosts=[f"127.0.0.1:{port}"])

    assert exit_info.value.code not in (0, None)
    assert snapshot() == before


def test_zajeta_baza_konczy_serve_bez_sladu_anulowania(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """Bazę obsługuje inny wykonawca: błąd wraca do wywołującego, a serwer zamyka się czysto."""
    root = tmp_path / "dane"
    store = JobStore(root / "jobs.sqlite3")

    with WorkerLease(store.db_path), pytest.raises(WorkerAlreadyRunningError):
        app_module.serve(root, host="127.0.0.1", port=0, allowed_hosts=["127.0.0.1"])

    logged = capsys.readouterr().err + caplog.text
    assert "Traceback" not in logged and "CancelledError" not in logged
    assert store.list() == []


def test_sigterm_zatrzymuje_wykonawce_zanim_petla_zdarzen_wykona_zlecone_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pierwsze zadanie kończy się po sygnale, a przed taktem pętli zdarzeń: drugie nie rusza."""
    store = JobStore(tmp_path / "jobs.sqlite3")
    first, second = store.enqueue(tmp_path / "a.pdf"), store.enqueue(tmp_path / "b.pdf")
    entered, release = threading.Event(), threading.Event()
    started: list[str] = []
    checks: dict[str, bool] = {}  # sprawdzane po asyncio.run: asercja w pętli woła shutdown()

    def convert(job: Job, ctx: Any) -> list[Path]:
        started.append(job.id)
        if job.id == first.id:
            entered.set()
            assert release.wait(timeout=30)
        else:
            worker.stop()  # kod bez poprawki: nie czekaj na takt pętli zdarzeń
        return []

    worker = Worker(store, convert, engine_of=lambda job: "pymupdf4llm")

    async def held_main_loop(self: Any) -> None:
        # Bez await: pętla zdarzeń stoi, więc nic zleconego przez call_soon_threadsafe
        # nie wykona się, zanim wątek wykonawcy skończy pracę.
        checks["entered"] = entered.wait(timeout=30)
        if checks["entered"]:
            self.handle_exit(signal.SIGTERM, None)
        release.set()
        self._thread.join(timeout=30)
        checks["joined"] = not self._thread.is_alive()

    monkeypatch.setattr(uvicorn.Server, "main_loop", held_main_loop)  # bez sieci
    runner = ResultRunner(ConversionRunner(tmp_path / "results"), tmp_path / "uploads")
    app = create_app(store, runner, allowed_hosts=[HOST])
    server = app_module._Server(uvicorn.Config(app), lambda: (worker, runner))

    asyncio.run(server.main_loop())

    assert checks == {"entered": True, "joined": True} and server.should_exit
    done, waiting = store.get(first.id), store.get(second.id)
    assert done is not None and done.state is JobState.DONE
    assert waiting is not None and waiting.state is JobState.QUEUED
    assert waiting.started_at is None and started == [first.id]
    with Worker(store, lambda job, ctx: []):  # własność bazy została zwolniona
        pass


def test_schemat_w_docs_jest_aktualny() -> None:
    """``docs/openapi.json`` odtwarza się poleceniem z ``docs/API.md`` — tu tylko porównanie."""
    stored = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"
    schema = openapi_schema()
    assert json.loads(stored.read_text(encoding="utf-8")) == schema
    assert "503" in schema["paths"]["/api/jobs"]["post"]["responses"]
    assert "503" in schema["paths"]["/api/health"]["get"]["responses"]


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
