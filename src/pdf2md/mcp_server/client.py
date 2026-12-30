"""Klient API ``pdf2md serve`` dla narzędzi MCP (E17). Wymaga httpx, nie wymaga SDK MCP.

Zasady:

- **Limit czasu całego wywołania.** Każda metoda publiczna działa pod jednym limitem
  (``ClientConfig.timeout``, kilka sekund) obejmującym kontrolę pliku, detekcję, wysyłkę
  i odbiór — nie tylko pojedynczy odczyt z gniazda. Konwersja trwa w kolejce usługi;
  narzędzia nigdy na nią nie czekają.
- **Pętla zdarzeń nie jest blokowana:** HTTP jest asynchroniczne, plik lokalny czytany
  w wątku, detekcja typu PDF to osobny proces zabijany po limicie.
- **Lokalny plik:** otwierany raz, musi być zwykłym plikiem z sygnaturą PDF, PNG, JPEG albo
  TIFF (te same sygnatury co w usłudze) — inaczej nic nie jest wysyłane. Do usługi idą same
  bajty z otwartego uchwytu: bez nazwy i ścieżki.
- **Sieć:** tylko adres z konfiguracji; bez przekierowań, proxy i zmiennych środowiska
  (``trust_env=False``). Token wyłącznie w nagłówku ``Authorization``. Identyfikator zadania
  jest sprawdzany przed zbudowaniem adresu.
- **Błędy:** klient MCP dostaje stałe opisy. Treść odpowiedzi usługi, tekst wyjątków,
  adresy i token nie trafiają do komunikatów.
- **Wynik:** zapisywany strumieniowo do nowego pliku (``mkstemp``: prawa 0600, nigdy nie
  nadpisuje), a do odpowiedzi trafia najwyżej ustawiona liczba znaków podglądu.
"""

from __future__ import annotations

import asyncio
import codecs
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import AsyncIterator, Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO, TypeVar

import httpx
from loguru import logger

from pdf2md.core.config import Settings
from pdf2md.core.input_types import SIGNATURE_BYTES, sniff_suffix
from pdf2md.server.auto import AUTO, AUTO_ENGINES, select_auto_engine
from pdf2md.service.jobs import TERMINAL_STATES, JobState
from pdf2md.utils.subprocess_flags import NO_WINDOW_FLAGS

__all__ = ["FORMATS", "ClientConfig", "McpError", "PdfApi"]

#: Formaty wyniku przyjmowane przez usługę.
FORMATS: tuple[str, ...] = ("md", "epub", "pdf", "zip")
MAX_JSON_BYTES = 1024 * 1024
MAX_RESULT_BYTES = 2 * 1024 * 1024 * 1024
_UPLOAD_CHUNK = 1024 * 1024
#: Część limitu czasu wywołania na lokalną detekcję typu PDF i (równolegle) listę silników.
_SURVEY_SHARE = 0.6

_JOB_ID = re.compile(r"[0-9a-f]{32}")
_LANG = re.compile(r"[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*")
_ENGINE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,63}")
_ERROR_CODE = re.compile(r"[a-z_]{1,40}")
_MEDIA_FORMATS = {
    "text/markdown": "md",
    "application/epub+zip": "epub",
    "application/pdf": "pdf",
    "application/zip": "zip",
}
_PDF_TYPES = frozenset({"native", "scanned", "mixed", "unknown"})
_STATES = frozenset(state.value for state in JobState)
_FINISHED = frozenset(state.value for state in TERMINAL_STATES)
#: Zmienne z sekretami usługi i klienta — nie trafiają do procesu detekcji.
_SECRET_ENV = ("PDF2MD_SERVE_", "PDF2MD_API_TOKEN")

# Stałe opisy błędów usługi według jej kodu (``detail.code``) albo statusu HTTP.
_ERRORS = {
    "unauthorized": "Usługa pdf2md wymaga tokenu albo token jest błędny (pdf2md_api_token).",
    "invalid_host": "Usługa pdf2md nie dopuszcza tego adresu; operator ustawia --allowed-host.",
    "foreign_origin": "Usługa pdf2md odrzuciła żądanie z powodu pochodzenia.",
    "job_not_found": "Nie ma takiego zadania.",
    "not_ready": "Zadanie nie ma wyniku: jeszcze trwa albo zakończyło się bez niego. "
    "Sprawdź job_status.",
    "result_not_found": "Zadanie nie ma wyniku w tym formacie. Gotowe formaty podaje job_status.",
    "file_too_large": "Plik przekracza limit rozmiaru usługi.",
    "unsupported_type": "Usługa nie przyjmuje takiego pliku (wymaga PDF, PNG, JPEG albo TIFF; "
    "format pdf — tylko PDF).",
    "unknown_engine": "Usługa nie dopuszcza tego silnika. Dozwolone silniki podaje list_engines.",
    "unknown_option": "Usługa odrzuciła opcję zadania.",
    "invalid_option": "Format pdf przyjmuje tylko opcję lang.",
    "format_unavailable": "Ten format wyniku nie jest zainstalowany w usłudze.",
    "auto_unavailable": "Usługa nie ma dostępnego lokalnego silnika dla tego dokumentu.",
    "worker_unavailable": "Wykonawca kolejki usługi nie działa; pliki nie są przyjmowane.",
}
_STATUS_ERRORS = {
    401: _ERRORS["unauthorized"],
    404: "Usługa pdf2md nie zna tego adresu albo zadania.",
    413: _ERRORS["file_too_large"],
    415: _ERRORS["unsupported_type"],
    422: "Usługa odrzuciła parametr żądania (np. lang albo format).",
    503: _ERRORS["worker_unavailable"],
}
_REDIRECT = (
    "Usługa odpowiedziała przekierowaniem; przekierowania nie są obsługiwane. "
    "Sprawdź pdf2md_api_url."
)
_BAD_RESPONSE = "Nieoczekiwana odpowiedź usługi pdf2md."
_NO_ENGINE = (
    "Usługa nie ma dostępnego lokalnego silnika dla tego dokumentu (skan lub obraz wymaga "
    "OCR). Wybierz silnik jawnie — listę podaje list_engines."
)

_WINDOWS = os.name == "nt"

_T = TypeVar("_T")


class McpError(Exception):
    """Błąd z opisem bezpiecznym dla klienta MCP (bez ścieżek usługi, tokenu, treści wyjątku)."""


class _DeadlineError(McpError):
    """Przekroczony limit czasu całego wywołania."""


@dataclass(frozen=True)
class ClientConfig:
    """Ustawienia klienta: adres i token usługi, limit czasu, podgląd, katalog wyników."""

    base_url: str
    token: str | None = field(default=None, repr=False)  # sekret: nigdy w repr() ani logach
    timeout: float = 5.0
    preview_chars: int = 2000
    output_dir: Path | None = None  # None = prywatny katalog tymczasowy

    @classmethod
    def from_settings(cls, settings: Settings) -> ClientConfig:
        directory = settings.mcp_output_dir
        return cls(
            base_url=settings.pdf2md_api_url,
            token=settings.pdf2md_api_token or None,
            timeout=settings.mcp_timeout,
            preview_chars=settings.mcp_preview_chars,
            output_dir=Path(directory).expanduser() if directory else None,
        )


def _reject_network_path(path_text: str) -> None:
    """Windows: odrzuca ścieżki UNC i przestrzeni urządzeń — plik ma być lokalny.

    ``\\\\serwer\\udział\\…`` (także ``//serwer/udział/…`` i ``\\\\?\\UNC\\…``) otworzyłoby
    połączenie sieciowe z obcym komputerem, a ``\\\\.\\…`` — urządzenie albo potok. Sprawdzane
    przed jakimkolwiek dotknięciem ścieżki. Dysk sieciowy zamapowany na literę nie jest tu
    rozpoznawany.
    """
    if _WINDOWS and PureWindowsPath(path_text).drive.startswith("\\\\"):
        raise McpError(
            "Ścieżka sieciowa (UNC) albo ścieżka urządzenia nie jest obsługiwana — "
            "podaj plik na lokalnym dysku."
        )


def _open_document(path_text: str, *, pdf_only: bool = False) -> tuple[BinaryIO, int, str]:
    """Otwiera lokalny dokument: uchwyt od początku pliku, rozmiar i typ według sygnatury.

    Typ i rozmiar pochodzą z tego samego otwartego uchwytu, z którego potem idzie wysyłka,
    więc podmiana pliku na ścieżce niczego nie zmienia.
    """
    _reject_network_path(path_text)
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        raise McpError("Podaj bezwzględną ścieżkę pliku.")
    _reject_network_path(str(path))
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)

    def opener(name: str, _flags: int) -> int:
        return os.open(name, flags)  # O_NONBLOCK: kolejka FIFO nie zawiesi otwarcia

    try:
        # open() z ``opener`` samo zamyka deskryptor, gdy odrzuci go po otwarciu (katalog na
        # Linuksie); os.fdopen() w tej sytuacji zostawiało go otwartego.
        handle = open(path, "rb", opener=opener)  # noqa: SIM115 — uchwyt wraca do wywołującego
    except IsADirectoryError:
        raise McpError("Ścieżka nie wskazuje zwykłego pliku.") from None
    except (OSError, ValueError):
        raise McpError("Nie można otworzyć pliku: nie istnieje albo brak uprawnień.") from None
    try:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise McpError("Ścieżka nie wskazuje zwykłego pliku.")
        head = handle.read(SIGNATURE_BYTES)
        suffix = sniff_suffix(head) if len(head) >= SIGNATURE_BYTES else None
        if suffix is None:
            raise McpError(
                "Zawartość pliku nie jest dokumentem PDF, PNG, JPEG ani TIFF "
                "(albo plik jest za krótki). Plik nie został wysłany."
            )
        if pdf_only and suffix != ".pdf":
            raise McpError("Format pdf wymaga pliku PDF. Plik nie został wysłany.")
        handle.seek(0)
    except OSError:
        handle.close()
        raise McpError("Nie można odczytać pliku.") from None
    except BaseException:
        handle.close()
        raise
    return handle, info.st_size, suffix


async def _chunks(handle: BinaryIO, size: int) -> AsyncIterator[bytes]:
    """Dokładnie ``size`` bajtów z uchwytu; odczyt w wątku, żeby nie blokować pętli zdarzeń."""
    left = size
    while left > 0:
        chunk = await asyncio.to_thread(handle.read, min(_UPLOAD_CHUNK, left))
        if not chunk:
            return
        left -= len(chunk)
        yield chunk


def _detect_command(path: str) -> list[str]:
    # -P: katalog roboczy procesu MCP nie trafia na ścieżkę importów procesu potomnego.
    return [sys.executable, "-P", "-m", "pdf2md.mcp_server.detect", path]


async def _detect(path: str, limit: float) -> dict[str, Any]:
    """Typ PDF z osobnego procesu; błąd, limit czasu i zła odpowiedź dają ``unknown``."""
    unknown = {"type": "unknown", "pages": 0, "text_pages": 0, "scan_pages": 0, "detector": None}
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(_SECRET_ENV)
    }
    try:
        process = await asyncio.create_subprocess_exec(
            *_detect_command(path),  # stałe polecenie jako lista argumentów, bez powłoki
            stdin=asyncio.subprocess.DEVNULL,  # stdin i stdout serwera to protokół MCP
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            creationflags=NO_WINDOW_FLAGS,
        )
    except (OSError, ValueError):
        return unknown
    try:
        output, _ = await asyncio.wait_for(process.communicate(), limit)
        found = json.loads(output)
        counts = {name: int(found[name]) for name in ("pages", "text_pages", "scan_pages")}
        if found["type"] not in _PDF_TYPES or min(counts.values()) < 0:
            return unknown
        detector = found.get("detector")
        return {"type": found["type"], **counts, "detector": detector if detector else None}
    except (TimeoutError, ValueError, KeyError, TypeError):
        return unknown
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


class _Preview:
    """Pierwsze ``limit`` znaków Unicode ze strumienia UTF-8, bez trzymania całej treści."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.text = ""
        self.truncated = False
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def feed(self, chunk: bytes, final: bool = False) -> None:
        if self.truncated:
            return
        self.text += self._decoder.decode(chunk, final)
        if len(self.text) > self.limit:
            self.text, self.truncated = self.text[: self.limit], True


def _clip(value: object) -> str | None:
    return value[:300] if isinstance(value, str) else None


def _job_view(data: object) -> dict[str, Any]:
    """Zadanie z odpowiedzi usługi: tylko znane pola, sprawdzony identyfikator i stan."""
    if not isinstance(data, dict):
        raise McpError(_BAD_RESPONSE)
    job_id, state, progress = data.get("id"), data.get("state"), data.get("progress")
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id) or state not in _STATES:
        raise McpError(_BAD_RESPONSE)
    results = data.get("results")
    return {
        "id": job_id,
        "state": state,
        "finished": state in _FINISHED,
        "progress": min(max(float(progress), 0.0), 1.0)
        if isinstance(progress, (int, float))
        else 0.0,
        "format": _clip(data.get("format")),
        "engine": _clip(data.get("engine")),
        "lang": _clip(data.get("lang")),
        "error": _clip(data.get("error")),
        "wait_reason": _clip(data.get("wait_reason")),
        "cancel_requested": data.get("cancel_requested") is True,
        "created_at": _clip(data.get("created_at")),
        "started_at": _clip(data.get("started_at")),
        "finished_at": _clip(data.get("finished_at")),
        "results": [fmt for fmt in results if fmt in FORMATS] if isinstance(results, list) else [],
    }


def _engine_rows(data: object) -> list[dict[str, Any]]:
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise McpError(_BAD_RESPONSE)
    rows = []
    for row in data:
        key = _clip(row.get("key"))
        if not key:
            raise McpError(_BAD_RESPONSE)
        flags = {name: row.get(name) is True for name in ("available", "allowed", "heavy", "ocr")}
        rows.append({"key": key, "name": _clip(row.get("name")) or key, **flags})
    return rows


def _check_job_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise McpError(
            "Niepoprawny identyfikator zadania: oczekiwane 32 znaki 0-9 i a-f, "
            "takie jak pole id z convert_start."
        )
    return job_id


class PdfApi:
    """Operacje narzędzi MCP na API ``pdf2md serve``. Każda wraca w ``config.timeout``."""

    def __init__(
        self, config: ClientConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.config = config
        self._transport = transport  # atrapa usługi w testach
        self._temp_dir: Path | None = None

    # ── Narzędzia ────────────────────────────────────────────────────────────

    async def list_engines(self) -> dict[str, Any]:
        return await self._guard(self._list_engines())

    async def inspect(self, path: str) -> dict[str, Any]:
        return await self._guard(self._inspect(path))

    async def convert_start(
        self,
        path: str,
        format: str = "md",
        engine: str = AUTO,
        lang: str | None = None,
        allow_empty: bool = False,
    ) -> dict[str, Any]:
        progress = {"posting": False}
        try:
            return await self._guard(
                self._convert_start(path, format, engine, lang, allow_empty, progress)
            )
        except _DeadlineError:
            if not progress["posting"]:
                raise
            raise McpError(
                "Przekroczono limit czasu podczas wysyłania pliku. Nie wiadomo, czy usługa "
                "przyjęła zadanie — nie ponawiaj w pętli; większy limit ustawia mcp_timeout."
            ) from None

    async def job_status(self, job_id: str) -> dict[str, Any]:
        return await self._guard(self._job("GET", job_id, ""))

    async def job_cancel(self, job_id: str) -> dict[str, Any]:
        return await self._guard(self._job("POST", job_id, "/cancel"))

    async def job_result(
        self, job_id: str, format: str | None = None, max_chars: int | None = None
    ) -> dict[str, Any]:
        return await self._guard(self._job_result(job_id, format, max_chars))

    # ── Wspólne: limit czasu, klient HTTP, błędy ─────────────────────────────

    async def _guard(self, work: Coroutine[Any, Any, _T]) -> _T:
        """Wykonuje ``work`` pod limitem czasu całego wywołania; każdy błąd → ``McpError``."""
        try:
            async with asyncio.timeout(self.config.timeout):
                return await work
        except McpError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise _DeadlineError(
                f"Przekroczono limit czasu wywołania ({self.config.timeout:g} s). Usługa pdf2md "
                "nie odpowiedziała na czas; limit ustawia mcp_timeout."
            ) from None
        except httpx.HTTPError as exc:
            logger.warning("MCP: błąd połączenia z usługą pdf2md ({})", type(exc).__name__)
            raise McpError(
                "Brak połączenia z usługą pdf2md. Sprawdź, czy działa `pdf2md serve` "
                "i czy pdf2md_api_url jest poprawny."
            ) from None
        except Exception as exc:
            # Tylko nazwa typu: tekst wyjątku może zawierać ścieżki, adresy albo token.
            logger.warning("MCP: nieoczekiwany błąd narzędzia ({})", type(exc).__name__)
            raise McpError("Narzędzie nie mogło wykonać operacji (błąd wewnętrzny).") from None
        finally:
            work.close()  # gdy limit minął przed startem — bez ostrzeżenia o korutynie

    def _client(self) -> httpx.AsyncClient:
        headers = {"Accept": "*/*"}
        if self.config.token:
            headers["Authorization"] = f"Bearer {self.config.token}"
        return httpx.AsyncClient(
            base_url=self.config.base_url,
            headers=headers,
            timeout=self.config.timeout,
            follow_redirects=False,
            trust_env=False,  # bez proxy, .netrc i certyfikatów ze zmiennych środowiska
            transport=self._transport,
        )

    @staticmethod
    async def _body(response: httpx.Response) -> bytes:
        body = b""
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_JSON_BYTES:
                raise McpError(_BAD_RESPONSE)
        return body

    async def _failure(self, response: httpx.Response) -> McpError:
        """Stały opis błędu według kodu usługi albo statusu; treść odpowiedzi nie jest cytowana."""
        status = response.status_code
        if 300 <= status < 400:
            return McpError(_REDIRECT)
        code: object = None
        with suppress(ValueError, McpError):
            data = json.loads(await self._body(response))
            detail = data.get("detail") if isinstance(data, dict) else None
            code = detail.get("code") if isinstance(detail, dict) else None
        if isinstance(code, str) and _ERROR_CODE.fullmatch(code) and code in _ERRORS:
            return McpError(_ERRORS[code])
        return McpError(
            _STATUS_ERRORS.get(status) or f"Usługa pdf2md odrzuciła żądanie (HTTP {status})."
        )

    async def _json(self, method: str, url: str, *, expected: int = 200, **options: Any) -> Any:
        async with self._client() as client, client.stream(method, url, **options) as response:
            if response.status_code != expected:
                raise await self._failure(response)
            try:
                return json.loads(await self._body(response))
            except ValueError:
                raise McpError(_BAD_RESPONSE) from None

    # ── Operacje ─────────────────────────────────────────────────────────────

    async def _engines(self) -> list[dict[str, Any]]:
        return _engine_rows(await self._json("GET", "/api/engines"))

    async def _list_engines(self) -> dict[str, Any]:
        rows = await self._engines()
        return {"engines": [row | {"auto": row["key"] in AUTO_ENGINES} for row in rows]}

    async def _job(self, method: str, job_id: str, suffix: str) -> dict[str, Any]:
        return _job_view(await self._json(method, f"/api/jobs/{_check_job_id(job_id)}{suffix}"))

    async def _survey(
        self, path: str, is_pdf: bool
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | McpError]:
        """Równolegle: lokalny typ PDF (tylko dla PDF) i lista silników usługi (albo jej błąd)."""

        share = self.config.timeout * _SURVEY_SHARE

        async def detection() -> dict[str, Any] | None:
            return await _detect(path, share) if is_pdf else None

        async def engines() -> list[dict[str, Any]] | McpError:
            try:
                return await asyncio.wait_for(self._engines(), share)
            except McpError as exc:
                return exc
            except (TimeoutError, httpx.HTTPError):
                return McpError("Brak połączenia z usługą pdf2md albo nie odpowiada na czas.")

        found, rows = await asyncio.gather(detection(), engines())
        return found, rows

    @staticmethod
    def _needs_ocr(found: dict[str, Any] | None) -> bool:
        """Jak w usłudze: bez OCR obejdzie się tylko PDF z tekstem na każdej stronie."""
        return found is None or found["type"] != "native"

    async def _inspect(self, path: str) -> dict[str, Any]:
        handle, size, suffix = await asyncio.to_thread(_open_document, path)
        handle.close()  # inspect niczego nie wysyła
        is_pdf = suffix == ".pdf"
        found, rows = await self._survey(str(Path(path).expanduser()), is_pdf)
        ocr = self._needs_ocr(found)
        notes: list[str] = []
        if found is not None and found["type"] == "unknown":
            notes.append(
                "Nie udało się rozpoznać typu PDF (uszkodzony, zaszyfrowany albo za duży na "
                "limit czasu); przyjęto, że wymaga OCR."
            )
        elif found is not None and found["detector"] == "pypdf":
            notes.append(
                "Typ rozpoznany uproszczoną regułą (pypdf, bez PyMuPDF): skan ze stopką albo "
                "numerem strony może wyjść jako strona tekstowa."
            )
        engine = None
        if isinstance(rows, McpError):
            notes.append(f"Brak propozycji silnika: {rows}")
        else:
            engine = select_auto_engine(rows, lambda: ocr)
            if engine is None:
                notes.append(_NO_ENGINE)
        return {
            "kind": "pdf" if is_pdf else "image",
            "size_bytes": size,
            "pdf_type": found["type"] if found else None,
            "pages": found["pages"] if found else None,
            "text_pages": found["text_pages"] if found else None,
            "scan_pages": found["scan_pages"] if found else None,
            "needs_ocr": ocr,
            "recommended_engine": engine,
            "note": " ".join(notes),
        }

    async def _convert_start(
        self,
        path: str,
        fmt: str,
        engine: str,
        lang: str | None,
        allow_empty: bool,
        progress: dict[str, bool],
    ) -> dict[str, Any]:
        if fmt not in FORMATS:
            raise McpError(f"Nieznany format wyniku. Dozwolone: {', '.join(FORMATS)}.")
        if lang is not None and (len(lang) > 64 or not _LANG.fullmatch(lang)):
            raise McpError("Niepoprawny język OCR. Przykłady: pol, eng, pol+eng.")
        automatic = not engine or engine.strip().lower() == AUTO
        if not automatic and not _ENGINE.fullmatch(engine):
            raise McpError("Niepoprawny klucz silnika. Klucze podaje list_engines.")
        params = {"format": fmt}
        if fmt == "pdf" and (not automatic or allow_empty):
            raise McpError(_ERRORS["invalid_option"])
        handle, size, suffix = await asyncio.to_thread(_open_document, path, pdf_only=fmt == "pdf")
        try:
            if fmt != "pdf":
                if automatic:
                    # Dobór lokalny zamiast engine=auto w usłudze: odpowiedź na wysyłkę nie
                    # czeka wtedy na detekcję po stronie usługi (jej limit to 20 s).
                    found, rows = await self._survey(str(Path(path).expanduser()), suffix == ".pdf")
                    if isinstance(rows, McpError):
                        raise rows
                    chosen = select_auto_engine(rows, lambda: self._needs_ocr(found))
                    if chosen is None:
                        raise McpError(_NO_ENGINE)
                    engine = chosen
                params["engine"] = engine
            if lang is not None:
                params["lang"] = lang
            if allow_empty:
                params["allow_empty"] = "true"
            progress["posting"] = True
            data = await self._json(
                "POST",
                "/api/jobs",
                expected=201,
                params=params,
                content=_chunks(handle, size),
                headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)},
            )
        finally:
            handle.close()
        return _job_view(data)

    def _result_dir(self) -> Path:
        """Katalog na wyniki: z konfiguracji albo prywatny tymczasowy (0700) tego procesu."""
        if self.config.output_dir is not None:
            self.config.output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            return self.config.output_dir
        if self._temp_dir is None or not self._temp_dir.is_dir():
            self._temp_dir = Path(tempfile.mkdtemp(prefix="pdf2md-mcp-"))
        return self._temp_dir

    async def _job_result(
        self, job_id: str, fmt: str | None, max_chars: int | None
    ) -> dict[str, Any]:
        _check_job_id(job_id)
        if fmt is not None and fmt not in FORMATS:
            raise McpError(f"Nieznany format wyniku. Dozwolone: {', '.join(FORMATS)}.")
        limit = self.config.preview_chars
        if max_chars is not None:
            limit = min(max(max_chars, 0), limit)
        params = {"format": fmt} if fmt else None
        url = f"/api/jobs/{job_id}/result"
        async with self._client() as client, client.stream("GET", url, params=params) as response:
            if response.status_code != 200:
                raise await self._failure(response)
            media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            got = _MEDIA_FORMATS.get(media)
            if got is None or (fmt is not None and got != fmt):
                raise McpError(_BAD_RESPONSE)
            directory = await asyncio.to_thread(self._result_dir)
            # mkstemp: nowy plik o losowej nazwie, prawa 0600, nigdy nie nadpisuje istniejącego.
            descriptor, name = tempfile.mkstemp(
                prefix=f"pdf2md-{job_id}-", suffix=f".{got}", dir=directory
            )
            preview, size = _Preview(limit), 0
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_RESULT_BYTES:
                            raise McpError("Wynik jest za duży, by go pobrać tym narzędziem.")
                        handle.write(chunk)
                        if got == "md":
                            preview.feed(chunk)
            except BaseException:  # także anulowanie po limicie czasu: bez niedokończonego pliku
                with suppress(OSError):
                    os.unlink(name)
                raise
        if got == "md":
            preview.feed(b"", final=True)
        return {
            "id": job_id,
            "format": got,
            "path": str(Path(name).resolve()),
            "size_bytes": size,
            "preview": preview.text,
            "preview_limit": limit,
            "truncated": preview.truncated,
        }
