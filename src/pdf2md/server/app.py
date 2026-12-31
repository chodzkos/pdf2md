"""Aplikacja FastAPI nad kolejką zadań (`pdf2md serve`, E15; dodatek ``server``).

Punkty końcowe (wszystkie pod ``/api``): ``POST /jobs`` (plik jako surowe ciało żądania),
``GET /jobs``, ``GET /jobs/{id}``, ``GET /jobs/{id}/result``, ``POST /jobs/{id}/cancel``,
``GET /engines``, ``GET /health``. Pod ``/`` — statyczna aplikacja PWA (E16, zob. ``pwa.py``).

Zasady bezpieczeństwa:

- **Host, pochodzenie, token — przed odczytem ciała.** Nagłówek ``Host`` musi wystąpić raz
  i dokładnie (bez wzorców) odpowiadać jednej z dozwolonych wartości. Żądanie z nagłówkiem
  ``Origin`` innym niż ``http(s)://<ten host>`` albo powtórzonym jest odrzucane; nagłówków
  CORS nie ma wcale. Gdy ustawiono token (zmienna ``PDF2MD_SERVE_TOKEN``), każde żądanie
  wymaga dokładnie jednego ``Authorization: Bearer`` — poza ``GET`` plików aplikacji PWA
  z dokładnej listy ``pwa.STATIC_FILES`` (nie zawierają danych; Host i Origin obowiązują).
- **Plik:** limit rozmiaru pilnowany w trakcie odbierania strumienia, typ rozpoznawany po
  pierwszych 8 bajtach (PDF, PNG, JPEG, TIFF; krótszy plik jest odrzucany). Nazwa od klienta
  nie jest czytana — plik trafia do ``<uploads>/<losowy identyfikator>/document.<typ>``.
- **Opcje zadania:** zamknięta lista ``format``, ``engine``, ``lang``, ``allow_empty``; każdy
  inny parametr odrzuca żądanie. Bez hasła PDF, LLM i ``scan-pipeline``. ``engine=auto``
  dobiera lokalny silnik po odebraniu pliku (zob. ``auto.py``).
- **Odpowiedzi** nie zawierają ścieżek serwera ani tekstu błędu silnika czy bramki — tylko
  stały opis; szczegóły zostają w bazie zadań. Ostrzeżenia konwersji (``warnings``) przechodzą
  tylko w postaci znanych szablonów z numerami stron (``service/safe_warnings.py``); każde
  inne zastępuje stały opis. Wydawany jest wyłącznie główny wynik zadania
  (pierwsza zapisana ścieżka, z rozszerzeniem zamówionego formatu) oraz — dla ``epub``
  i ``zip`` — Markdown o tym samym rdzeniu nazwy; tylko zwykłe pliki bezpośrednio
  w katalogu zadania. Klient zawsze dostaje nazwę ``document.<format>``.
- **Wykonawca:** gdy pętla kolejki nie działa (awaria, zatrzymywanie usługi), ``POST /jobs``
  i ``GET /health`` odpowiadają 503 — plik nie jest przyjmowany do kolejki, której nikt
  nie obsłuży.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import re
import signal
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from datetime import timedelta
from pathlib import Path
from types import FrameType
from typing import Annotated, Any, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from pdf2md import __version__
from pdf2md.core.engine_catalog import catalog_key
from pdf2md.core.input_types import SIGNATURE_BYTES as _HEAD_BYTES
from pdf2md.core.input_types import sniff_suffix
from pdf2md.server.auto import AUTO, auto_engine
from pdf2md.server.pwa import STATIC_FILES, add_static_routes
from pdf2md.server.results import FORMATS, ResultRunner, available_formats, job_format
from pdf2md.service import CommandGate, ConversionRunner, Job, JobState, JobStore, Worker
from pdf2md.service.jobs import MAX_LIST_LIMIT
from pdf2md.service.safe_warnings import safe_warnings

__all__ = ["TOKEN_ENV", "create_app", "default_allowed_hosts", "openapi_schema", "serve"]

#: Zmienna środowiskowa z tokenem; token nigdy nie jest przyjmowany z wiersza poleceń.
TOKEN_ENV = "PDF2MD_SERVE_TOKEN"
DEFAULT_MAX_UPLOAD_BYTES = 200 * 1024 * 1024

_JOB_OPTIONS = frozenset({"format", "engine", "lang", "allow_empty"})
_LANG_PATTERN = r"^[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*$"
_MEDIA_TYPES = {
    "md": "text/markdown",
    "epub": "application/epub+zip",
    "pdf": "application/pdf",
    "zip": "application/zip",
}
_BINARY = {"schema": {"type": "string", "format": "binary"}}
_UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "description": "Plik PDF, PNG, JPEG albo TIFF jako surowe ciało żądania.",
        "content": {"application/octet-stream": _BINARY},
    }
}
# Nazwa hosta, adres IPv4 albo IPv6 w nawiasach, opcjonalnie z portem — nic więcej.
_HOST_ENTRY = re.compile(r"(?:[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:.]+\])(?::[0-9]{1,5})?")
# Stałe opisy dla klienta; tekst wyjątku silnika i odpowiedź bramki zostają w bazie zadań.
_SAFE_ERRORS = {
    JobState.FAILED: "Zadanie zakończyło się błędem. Szczegóły zna operator usługi.",
    JobState.INTERRUPTED: "Zadanie przerwane przez restart usługi. Wyślij plik ponownie.",
}
_SAFE_WAIT = "Zadanie czeka na zgodę bramki zasobów."
_NO_AUTO = (
    "Brak dostępnego lokalnego silnika dla tego dokumentu (skan lub zdjęcie wymaga OCR). "
    "Wybierz silnik ręcznie."
)
_NO_WORKER = "Wykonawca kolejki nie działa albo usługa kończy pracę. Pliki nie są przyjmowane."

Format = Literal["md", "epub", "pdf", "zip"]
JobId = Annotated[str, PathParam(pattern="^[0-9a-f]{32}$", description="Identyfikator zadania.")]


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorView(BaseModel):
    """Postać każdej odpowiedzi błędu poza błędami walidacji parametrów (422)."""

    detail: ErrorDetail


def _errors(**described: str) -> dict[int | str, dict[str, Any]]:
    """Opis odpowiedzi błędów dla OpenAPI: ``_errors(e404="...")``."""
    return {
        int(status[1:]): {"model": ErrorView, "description": text}
        for status, text in described.items()
    }


class JobView(BaseModel):
    """Zadanie widziane przez klienta — bez ścieżek serwera."""

    id: str
    state: JobState
    progress: float
    format: str
    engine: str | None
    lang: str | None
    error: str | None
    wait_reason: str | None
    cancel_requested: bool
    created_at: str
    started_at: str | None
    finished_at: str | None
    results: list[str]  # formaty gotowe do pobrania; zamówiony pierwszy
    warnings: list[str]  # ostrzeżenia konwersji; tylko znane szablony, reszta jako stały opis


class EngineView(BaseModel):
    key: str
    name: str
    available: bool
    allowed: bool
    heavy: bool
    ocr: bool


class HealthView(BaseModel):
    status: str
    version: str
    worker_running: bool
    queued: int
    running: int
    max_upload_bytes: int
    formats: dict[str, bool]


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


class _Guard:
    """Sprawdza Host, pochodzenie i token, zanim żądanie (i jego ciało) trafi do aplikacji."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        hosts: frozenset[str],
        token: str | None,
        public: frozenset[str] = frozenset(),
    ) -> None:
        self.app = app
        self.hosts = hosts
        self.token = token
        self.public = public  # dokładne ścieżki, których GET nie wymaga tokenu

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        denied = None
        if scope["type"] == "http":
            public = scope["method"] == "GET" and scope["path"] in self.public
            denied = self._deny(Headers(scope=scope), public=public)
        await (denied or self.app)(scope, receive, send)

    def _deny(self, headers: Headers, *, public: bool = False) -> JSONResponse | None:
        hosts = headers.getlist("host")
        if len(hosts) != 1 or hosts[0].lower() not in self.hosts:
            return self._response(400, "invalid_host", "Niedozwolony nagłówek Host.")
        host, origins = hosts[0].lower(), headers.getlist("origin")
        if origins and (
            len(origins) != 1 or origins[0].lower() not in (f"http://{host}", f"https://{host}")
        ):
            return self._response(403, "foreign_origin", "Żądanie z obcego pochodzenia.")
        if self.token is not None and not public:
            credentials = headers.getlist("authorization")
            scheme, _, value = (credentials[0] if len(credentials) == 1 else "").partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(
                value.encode(), self.token.encode()
            ):
                return self._response(
                    401, "unauthorized", "Wymagany token.", {"WWW-Authenticate": "Bearer"}
                )
        return None

    @staticmethod
    def _response(
        status: int, code: str, message: str, headers: dict[str, str] | None = None
    ) -> JSONResponse:
        return JSONResponse({"detail": {"code": code, "message": message}}, status, headers)


def _sniff(head: bytes, *, pdf_only: bool) -> str:
    """Rozszerzenie pliku na podstawie pierwszych bajtów albo błąd 415."""
    suffix = sniff_suffix(head, pdf_only=pdf_only)
    if suffix is not None:
        return suffix
    expected = "pliku PDF" if pdf_only else "pliku PDF, PNG, JPEG albo TIFF"
    raise _error(415, "unsupported_type", f"Zawartość nie jest rozpoznana: wymaga {expected}.")


async def _receive(request: Request, target: Path, limit: int, *, pdf_only: bool) -> str:
    """Zapisuje ciało żądania do ``target``; zwraca rozszerzenie rozpoznane po zawartości."""
    head, size, suffix = b"", 0, None
    with target.open("wb") as handle:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise _error(413, "file_too_large", f"Plik przekracza limit {limit} bajtów.")
            if suffix is not None:
                handle.write(chunk)
                continue
            head += chunk
            if len(head) >= _HEAD_BYTES:
                suffix = _sniff(head, pdf_only=pdf_only)
                handle.write(head)
    if suffix is None:  # krócej niż nagłówek typu: nic nie zostało zapisane
        raise _error(415, "unsupported_type", "Plik jest za krótki, by rozpoznać jego typ.")
    return suffix


def _exact_hosts(allowed_hosts: Iterable[str]) -> frozenset[str]:
    """Dozwolone wartości ``Host`` małymi literami; ``ValueError`` dla pustej listy i wzorców."""
    hosts = frozenset(host.strip().lower() for host in allowed_hosts)
    if not hosts or not all(_HOST_ENTRY.fullmatch(host) for host in hosts):
        raise ValueError(
            "Lista --allowed-host musi zawierać dokładne nazwy hosta (opcjonalnie z portem): "
            "bez wzorców, schematu, ścieżki i pustych wartości."
        )
    return hosts


def create_app(
    store: JobStore,
    runner: ResultRunner,
    *,
    allowed_hosts: Iterable[str],
    token: str | None = None,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    worker_running: Callable[[], bool] | None = None,
) -> FastAPI:
    """Buduje aplikację API dla kolejki ``store`` i wykonania ``runner``.

    Args:
        allowed_hosts: Dozwolone wartości nagłówka ``Host`` — dokładne, z portem, jeśli
            klient go wysyła (np. ``127.0.0.1:8642``). Wzorce (``*``) są odrzucane.
        token: Jeśli podany, wymagany w ``Authorization: Bearer``. Białe znaki na brzegach
            są pomijane; pusty napis i same białe znaki znaczą „bez tokenu” (jak w CLI).
        max_upload_bytes: Największy przyjmowany plik.
        worker_running: Czy wykonawca kolejki działa. Gdy zwraca fałsz, ``POST /api/jobs``
            i ``GET /api/health`` odpowiadają 503. Bez tej funkcji aplikacja nie wie nic
            o wykonawcy: przyjmuje pliki, a ``/api/health`` podaje ``worker_running: false``.
    """
    hosts = _exact_hosts(allowed_hosts)
    token = (token or "").strip() or None

    def require_worker() -> None:
        if worker_running is not None and not worker_running():
            raise _error(503, "worker_unavailable", _NO_WORKER)

    app = FastAPI(
        title="pdf2md",
        version=__version__,
        description="API kolejki konwersji pdf2md: wysłanie pliku, stan zadania, pobranie wyniku.",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses=_errors(
            e400="Niedozwolony nagłówek Host albo niepoprawna opcja zadania.",
            e401="Brak albo zły token (tylko gdy usługa ma ustawiony token).",
            e403="Żądanie z obcego pochodzenia (nagłówek Origin).",
        ),
    )
    app.add_middleware(_Guard, hosts=hosts, token=token, public=frozenset(STATIC_FILES))
    add_static_routes(app)
    base_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        # Token sprawdza _Guard, więc schemat opisujemy ręcznie; pusty wariant = opcjonalny.
        schema = base_openapi()
        schema["components"]["securitySchemes"] = {
            "bearer": {
                "type": "http",
                "scheme": "bearer",
                "description": f"Wymagany tylko wtedy, gdy usługa ma token ({TOKEN_ENV}).",
            }
        }
        schema["security"] = [{}, {"bearer": []}]
        return schema

    app.openapi = openapi  # type: ignore[method-assign]

    def result_files(job: Job) -> dict[str, Path]:
        """Pliki wyniku według formatu — z zapisanych ścieżek zadania, nie z nazw na dysku.

        Umowa ``ResultRunner``: pierwsza ścieżka to wynik w zamówionym formacie; dla ``epub``
        i ``zip`` druga to Markdown o tym samym rdzeniu nazwy. Pozostałe ścieżki (pliki
        towarzyszące silnika) nie są wydawane. Nazwa zależy od pliku wejściowego
        (``raport.pdf`` → ``raport.md``), więc liczy się rozszerzenie, nie nazwa.
        """
        fmt, paths = job_format(job), job.output_paths
        found: dict[str, Path] = {}
        if job.state is not JobState.DONE or fmt not in FORMATS or not paths:
            return found
        wanted = [(fmt, paths[0])]
        if fmt in ("epub", "zip") and len(paths) > 1 and paths[1].stem == paths[0].stem:
            wanted.append(("md", paths[1]))
        job_dir = runner.job_dir(job.id)
        real_dir = runner.conversion.output_root.resolve() / job.id
        for name, path in wanted:
            direct = path.parent == job_dir and path.suffix == f".{name}"
            # Dowiązanie (pliku albo podmienionego katalogu zadania) rozwiązuje się inaczej.
            if direct and path.resolve() == real_dir / path.name and path.is_file():
                found[name] = path
        return found

    def view(job: Job) -> JobView:
        engine, lang = job.options.get("engine"), job.options.get("lang")
        return JobView(
            id=job.id,
            state=job.state,
            progress=job.progress,
            format=job_format(job),
            engine=engine if isinstance(engine, str) else None,
            lang=lang if isinstance(lang, str) else None,
            error=_SAFE_ERRORS.get(job.state),
            wait_reason=_SAFE_WAIT if job.wait_reason and job.state is JobState.QUEUED else None,
            cancel_requested=job.cancel_requested,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            results=list(result_files(job)),
            warnings=safe_warnings(job.warnings),
        )

    def require(job: Job | None) -> Job:
        if job is None:
            raise _error(404, "job_not_found", "Nie ma takiego zadania.")
        return job

    @app.post(
        "/api/jobs",
        status_code=201,
        response_model=JobView,
        openapi_extra=_UPLOAD_BODY,
        summary="Wysyła plik i tworzy zadanie",
        responses=_errors(
            e413="Plik przekracza limit rozmiaru.",
            e415="Zawartość nie jest plikiem PDF, PNG, JPEG ani TIFF (albo jest za krótka).",
            e503="Wykonawca kolejki nie działa; plik nie został przyjęty.",
        ),
    )
    async def create_job(
        request: Request,
        format: Format = "md",
        engine: Annotated[str | None, Query(max_length=64)] = None,
        lang: Annotated[str | None, Query(pattern=_LANG_PATTERN, max_length=64)] = None,
        allow_empty: bool = False,
    ) -> JobView:
        require_worker()  # przed odbiorem pliku
        if not _JOB_OPTIONS.issuperset(request.query_params):
            raise _error(
                400,
                "unknown_option",
                f"Dozwolone opcje zadania: {', '.join(sorted(_JOB_OPTIONS))}.",
            )
        if not available_formats()[format]:
            raise _error(400, "format_unavailable", f"Format {format} nie jest zainstalowany.")
        options: dict[str, Any] = {"format": format}
        if format == "pdf":
            if engine is not None or allow_empty:
                raise _error(400, "invalid_option", "Format pdf przyjmuje tylko opcję lang.")
        else:
            if engine is not None and engine != AUTO:
                allowed = runner.conversion.allowed_engines
                options["engine"] = catalog_key(engine)
                if options["engine"] not in allowed:
                    raise _error(
                        400, "unknown_engine", f"Dozwolone silniki: {', '.join(sorted(allowed))}."
                    )
            if allow_empty:
                options["allow_empty"] = True
        if lang is not None:
            options["lang"] = lang
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > max_upload_bytes:
            raise _error(413, "file_too_large", f"Plik przekracza limit {max_upload_bytes} bajtów.")

        runner.uploads_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        upload_dir = runner.uploads_root / uuid.uuid4().hex
        upload_dir.mkdir(mode=0o700)
        source = upload_dir / "upload.part"
        try:
            suffix = await _receive(request, source, max_upload_bytes, pdf_only=format == "pdf")
            source = source.rename(upload_dir / f"document{suffix}")
            if engine == AUTO:
                # Detekcja typu PDF to osobny proces; czekanie w wątku nie blokuje pętli ASGI.
                options["engine"] = await run_in_threadpool(auto_engine, runner.conversion, source)
                if options["engine"] is None:
                    raise _error(400, "auto_unavailable", _NO_AUTO)
            require_worker()  # odbiór mógł trwać długo; błąd niżej sprząta przesłany plik
            # I jeszcze raz pod blokadą zapisu: czekanie na SQLite też mogło potrwać.
            job = await run_in_threadpool(
                store.enqueue, source, options, is_upload=True, before_insert=require_worker
            )
        except BaseException:
            runner.remove_upload(source)  # tylko ten plik i pusty podkatalog
            raise
        return view(job)

    @app.get("/api/jobs", response_model=list[JobView], summary="Lista zadań w kolejności dodania")
    def list_jobs(
        state: JobState | None = None,
        limit: Annotated[
            int | None,
            Query(
                ge=1,
                le=MAX_LIST_LIMIT,
                description="Tylko tyle najnowszych zadań (po filtrze stanu), w kolejności dodania.",
            ),
        ] = None,
    ) -> list[JobView]:
        return [view(job) for job in store.list(state, limit=limit)]

    not_found = _errors(e404="Nie ma takiego zadania.")

    @app.get(
        "/api/jobs/{job_id}", response_model=JobView, summary="Stan zadania", responses=not_found
    )
    def get_job(job_id: JobId) -> JobView:
        return view(require(store.get(job_id)))

    @app.get(
        "/api/jobs/{job_id}/result",
        response_class=FileResponse,
        summary="Pobiera wynik (domyślnie w zamówionym formacie)",
        responses={
            200: {
                "description": "Plik wyniku; typ zależy od formatu.",
                "content": dict.fromkeys(_MEDIA_TYPES.values(), _BINARY),
            },
            **_errors(
                e404="Nie ma takiego zadania albo wyniku w tym formacie.",
                e409="Zadanie nie jest zakończone powodzeniem.",
            ),
        },
    )
    def get_result(job_id: JobId, format: Format | None = None) -> FileResponse:
        job = require(store.get(job_id))
        if job.state is not JobState.DONE:
            raise _error(409, "not_ready", f"Zadanie nie ma wyniku (stan: {job.state.value}).")
        fmt = format or job_format(job)
        path = result_files(job).get(fmt)
        if path is None:
            raise _error(404, "result_not_found", "Zadanie nie ma wyniku w tym formacie.")
        return FileResponse(
            path,
            media_type=_MEDIA_TYPES[fmt],
            filename=f"document.{fmt}",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    @app.post(
        "/api/jobs/{job_id}/cancel",
        response_model=JobView,
        summary="Anuluje zadanie",
        responses=not_found,
    )
    def cancel_job(job_id: JobId) -> JobView:
        job = require(store.cancel(job_id))
        if job.state is JobState.CANCELLED and job.started_at is None:
            runner.discard_upload(job)  # nigdy nie ruszy, więc wykonanie go nie posprząta
        return view(job)

    @app.get("/api/engines", response_model=list[EngineView], summary="Silniki z dostępnością")
    def list_engines() -> list[EngineView]:
        return [EngineView.model_validate(row) for row in runner.conversion.describe_engines()]

    @app.get(
        "/api/health",
        response_model=HealthView,
        summary="Stan usługi",
        responses=_errors(e503="Wykonawca kolejki nie działa."),
    )
    def health() -> HealthView:
        require_worker()
        queued, running = store.active_counts()
        return HealthView(
            status="ok",
            version=__version__,
            worker_running=worker_running is not None,
            queued=queued,
            running=running,
            max_upload_bytes=max_upload_bytes,
            formats=available_formats(),
        )

    return app


def openapi_schema() -> dict[str, Any]:
    """Schemat OpenAPI bez uruchamiania usługi (do ``docs/``); niczego nie zostawia na dysku."""
    with tempfile.TemporaryDirectory() as tmp:
        runner = ResultRunner(ConversionRunner(Path(tmp, "results")), Path(tmp, "uploads"))
        app = create_app(JobStore(Path(tmp, "jobs.sqlite3")), runner, allowed_hosts=["localhost"])
        return app.openapi()


def _require_listen_rules(host: str, hosts: frozenset[str], token: str | None) -> None:
    """Nasłuch poza pętlą zwrotną wymaga tokenu i niepustej listy ``hosts`` — ``ValueError``.

    ``hosts`` to lista już sprawdzona przez ``_exact_hosts`` (albo pusta, gdy jej nie podano).
    Brak tokenu, pusty napis i same białe znaki nie są tokenem.
    """
    try:
        local = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if local:
        return
    if not token or not token.strip():
        raise ValueError(
            f"Nasłuch poza adresem lokalnym ({host}) wymaga tokenu w zmiennej {TOKEN_ENV}."
        )
    if not hosts:
        raise ValueError(
            f"Nasłuch poza adresem lokalnym ({host}) wymaga listy nazw w --allowed-host."
        )


def default_allowed_hosts(
    host: str, port: int, allowed_hosts: Iterable[str], *, token: str | None
) -> frozenset[str]:
    """Dozwolone wartości ``Host`` dla nasłuchu ``host:port``.

    Adres lokalny bez podanej listy dopuszcza ``<adres>:<port>`` i ``localhost:<port>``,
    a dla portu 80 także te nazwy bez portu (klient pomija go w nagłówku). Nasłuch poza
    adresem lokalnym wymaga tokenu i jawnej listy; lista z wzorcem albo pustą wartością
    jest błędem — w obu przypadkach ``ValueError``.
    """
    given = list(allowed_hosts)
    hosts = _exact_hosts(given) if given else frozenset()
    _require_listen_rules(host, hosts, token)
    if hosts:
        return hosts
    names = (f"[{host}]" if ":" in host else host, "localhost")
    defaults = {f"{name}:{port}" for name in names}
    return frozenset(defaults | set(names) if port == 80 else defaults)


class _DeferredApp:
    """Aplikacja ASGI podstawiana dopiero po otwarciu nasłuchu (zob. ``_Server.main_loop``).

    Wymaga ``lifespan="off"``: uvicorn woła zdarzenia lifespan przed otwarciem nasłuchu,
    a aplikacja API i tak nie ma własnych haków startu ani zamknięcia.
    """

    def __init__(self) -> None:
        self.app: ASGIApp | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Brak aplikacji jest możliwy tylko w trakcie zamykania po nieudanym przygotowaniu.
        app = self.app
        if app is None:
            detail = {"code": "worker_unavailable", "message": _NO_WORKER}
            app = JSONResponse({"detail": detail}, 503)
        await app(scope, receive, send)


class _Server(uvicorn.Server):
    """Serwer HTTP, którego pętla główna obejmuje cały cykl życia wykonawcy kolejki.

    ``prepare`` (katalogi, baza zadań z migracją schematu, wykonawca, aplikacja) jest wołane
    dopiero po udanym otwarciu nasłuchu, więc zajęty port nie zmienia katalogu danych ani
    kolejki. Błąd startu wykonawcy to inny przypadek: katalogi i baza już wtedy istnieją.
    Wykonawca kończy przed zamknięciem serwera: zadanie w toku jest doprowadzane do końca,
    kolejne nie jest pobierane.
    """

    def __init__(
        self, config: uvicorn.Config, prepare: Callable[[], tuple[Worker, ResultRunner]]
    ) -> None:
        super().__init__(config)
        self._prepare = prepare
        self._worker: Worker | None = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def worker_running(self) -> bool:
        """Czy pętla wykonawcy żyje i usługa nie kończy pracy."""
        thread = self._thread
        return thread is not None and thread.is_alive() and not self.should_exit

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # Bez zapamiętywania sygnału: uvicorn wysłałby go ponownie po zamknięciu serwera,
        # a domyślna obsługa SIGTERM zabija proces. Tu zatrzymanie jest zawsze łagodne.
        if self.should_exit and sig == signal.SIGINT:
            self.force_exit = True  # drugie Ctrl+C: uvicorn nie czeka na połączenia HTTP
        # Ta flaga zatrzymuje wykonawcę od razu: jego pętla czyta ją jako ``should_stop``
        # (także tuż przed pobraniem zadania), więc kolejne zadanie nie ruszy, nawet gdy
        # bieżące skończy się przed następnym taktem pętli zdarzeń.
        self.should_exit = True
        worker = self._worker  # brak, gdy sygnał wyprzedził przygotowanie w main_loop
        if self._loop is not None and worker is not None:
            # Tylko obudzenie wykonawcy czekającego na zadania. Przez pętlę zdarzeń, bo
            # stop() bierze blokadę, a obsługa sygnału przerywa wątek główny w dowolnym
            # miejscu i nie powinna sama sięgać po blokady.
            self._loop.call_soon_threadsafe(worker.stop)

    async def main_loop(self) -> None:
        self._loop = asyncio.get_running_loop()
        worker: Worker | None = None
        try:
            # uvicorn woła main_loop zaraz po otwarciu nasłuchu, a do pierwszego await niżej
            # pętla zdarzeń nie obsłuży żadnego żądania — aplikacja zdąży powstać.
            worker, runner = self._prepare()
            self._worker = worker
            for job in worker.start():  # przerwane restartem nie ruszą — przesyłki są zbędne
                runner.discard_upload(job)
            if not self.should_exit:  # sygnał mógł nadejść w trakcie przygotowania i startu
                thread = threading.Thread(
                    target=worker.run,
                    args=(lambda: self.should_exit,),
                    name="pdf2md-worker",
                    daemon=True,
                )
                thread.start()
                self._thread = thread
            await super().main_loop()
        except BaseException:
            # uvicorn nie woła shutdown(), gdy main_loop rzuci: bez tego nasłuch zostaje otwarty.
            await self.shutdown()
            raise
        finally:
            self.should_exit = True
            if worker is not None:
                worker.stop()
                if self._thread is not None:
                    # Zadanie w toku jest zawsze kończone; serwer dalej odpowiada
                    # na pytania o stan.
                    await asyncio.to_thread(self._thread.join)
                worker.close()


def serve(
    data_dir: str | Path,
    *,
    host: str,
    port: int,
    allowed_hosts: Iterable[str],
    token: str | None = None,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    gate_command: Sequence[str] | None = None,
    retention: timedelta | None = None,
) -> None:
    """Uruchamia wykonawcę kolejki i serwer HTTP; wraca po zatrzymaniu serwera.

    W ``data_dir`` (tworzonym z prawami 0700) powstają ``jobs.sqlite3``, ``uploads/``
    i ``results/`` — dopiero po otwarciu nasłuchu.

    Lista ``allowed_hosts`` musi być poprawna i niepusta. Poza pętlą zwrotną token musi
    zawierać znak inny niż biały. W obu przypadkach ``ValueError`` następuje przed
    otwarciem nasłuchu, utworzeniem katalogów i startem wykonawcy. Zgłasza
    ``WorkerAlreadyRunningError``, gdy tę bazę obsługuje inny proces.

    Katalogi, baza (wraz z migracją schematu) i wykonawca powstają dopiero po otwarciu
    nasłuchu: zajęty port kończy się ``SystemExit`` bez zmian w katalogu danych, bazie
    i kolejce. SIGTERM i Ctrl+C zatrzymują usługę łagodnie — zadanie w toku jest zawsze
    kończone, kolejne nie jest pobierane, a funkcja wraca normalnie. Drugie Ctrl+C skraca
    tylko czekanie na otwarte połączenia HTTP.
    """
    hosts = _exact_hosts(allowed_hosts)
    _require_listen_rules(host, hosts, token)
    root = Path(data_dir).absolute()
    deferred = _DeferredApp()

    def prepare() -> tuple[Worker, ResultRunner]:
        for directory in (root, root / "uploads", root / "results"):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        store = JobStore(root / "jobs.sqlite3")
        runner = ResultRunner(ConversionRunner(root / "results"), root / "uploads")
        worker = Worker(
            store,
            runner,
            engine_of=runner.engine_key,
            gate=CommandGate(list(gate_command)) if gate_command else None,
            retention=retention,
        )
        deferred.app = create_app(
            store,
            runner,
            allowed_hosts=hosts,
            token=token,
            max_upload_bytes=max_upload_bytes,
            worker_running=server.worker_running,
        )
        return worker, runner

    # Bez dziennika żądań: adresy zawierają identyfikatory zadań i parametry klienta.
    # Bez lifespan: uvicorn wołałby aplikację przed otwarciem nasłuchu (zob. _DeferredApp).
    config = uvicorn.Config(
        deferred, host=host, port=port, server_header=False, access_log=False, lifespan="off"
    )
    server = _Server(config, prepare)
    server.run()
