#!/usr/bin/python3
"""Przykładowa bramka zasobów dla `pdf2md serve --gate-command` (E18).

Kod wyjścia 0 = wolno zacząć ciężkie zadanie; każdy inny = zadanie czeka (docs/SERVICE.md).
Pierwszy wiersz wyjścia trafia do `wait_reason` zadania, dlatego nie zawiera adresu,
treści odpowiedzi ani tekstu wyjątku.

Bramka odmawia, gdy:

- jest noc: od 22:00 do 7:00 czasu lokalnego (bez żadnego połączenia);
- nie ustawiono adresu ComfyUI w zmiennej `PDF2MD_GATE_COMFYUI_URL` albo adres jest błędny;
- ComfyUI nie odpowiada, odpowiada błędem, przekierowaniem albo niepoprawnym JSON;
- kolejka ComfyUI (`GET <adres>/queue`) nie jest pusta.

Tylko biblioteka standardowa. Skrypt nie przyjmuje argumentów — każdy argument to odmowa.
Uruchamiaj interpreterem systemowym: `/usr/bin/python3 -I -X utf8 resource_gate.py`.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from urllib.parse import urlsplit

URL_ENV = "PDF2MD_GATE_COMFYUI_URL"
NIGHT_START_HOUR = 22
NIGHT_END_HOUR = 7
#: Limit jednej operacji sieciowej. Cały skrypt i tak kończy limit `CommandGate` (10 s).
TIMEOUT_SECONDS = 3.0
MAX_RESPONSE_BYTES = 1024 * 1024

REASON_ALLOWED = "Wolno: dzień i pusta kolejka ComfyUI."
REASON_NIGHT = "Okno nocne 22:00-7:00: ciężkie zadania czekają do rana."
REASON_NO_CONFIG = f"Brak konfiguracji bramki: ustaw {URL_ENV}."
REASON_BAD_URL = f"Błędny adres w {URL_ENV}: dozwolone tylko http(s)://host[:port][/ścieżka]."
REASON_UNREACHABLE = "Nie udało się sprawdzić kolejki ComfyUI."
REASON_BAD_RESPONSE = "Niepoprawna odpowiedź ComfyUI."
REASON_BUSY = "Kolejka ComfyUI nie jest pusta."
REASON_ERROR = "Błąd bramki zasobów."
REASON_USAGE = f"Bramka nie przyjmuje argumentów; konfiguracja: {URL_ENV}."

Fetch = Callable[[str], bytes]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Przekierowanie nie jest wykonywane — odpowiedź 3xx kończy się błędem HTTP."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def build_opener() -> urllib.request.OpenerDirector:
    """Klient tylko dla http i https: bez proxy, bez przekierowań, bez `file:` i `ftp:`."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.UnknownHandler(),
        _NoRedirect(),
    ):
        opener.add_handler(handler)
    return opener


def is_night(now: datetime) -> bool:
    """Czy `now` (czas lokalny) wypada w oknie 22:00-7:00."""
    return now.hour >= NIGHT_START_HOUR or now.hour < NIGHT_END_HOUR


def queue_url(raw: str) -> str | None:
    """Adres `…/queue` dla adresu ComfyUI albo `None`, gdy adres jest niedozwolony."""
    if any(char.isspace() or ord(char) < 0x20 for char in raw):
        return None
    try:
        parts = urlsplit(raw)
        _ = parts.port  # ValueError dla błędnego portu
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.query or parts.fragment or "?" in raw or "#" in raw:
        return None
    return raw.rstrip("/") + "/queue"


def fetch_queue(url: str, *, opener: urllib.request.OpenerDirector | None = None) -> bytes:
    """Pobiera stan kolejki. Błąd sieci, status inny niż 2xx i za duża odpowiedź to wyjątek."""
    director = build_opener() if opener is None else opener
    with director.open(url, timeout=TIMEOUT_SECONDS) as response:
        body: bytes = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("odpowiedź za duża")
    return body


def decide(env: Mapping[str, str], now: datetime, fetch: Fetch = fetch_queue) -> tuple[bool, str]:
    """Zwraca (czy wolno, powód). Każda wątpliwość to odmowa."""
    if is_night(now):
        return False, REASON_NIGHT
    raw = env.get(URL_ENV, "").strip()
    if not raw:
        return False, REASON_NO_CONFIG
    url = queue_url(raw)
    if url is None:
        return False, REASON_BAD_URL
    try:
        body = fetch(url)
    except Exception:
        return False, REASON_UNREACHABLE
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return False, REASON_BAD_RESPONSE
    if not isinstance(data, dict):
        return False, REASON_BAD_RESPONSE
    running, pending = data.get("queue_running"), data.get("queue_pending")
    if not isinstance(running, list) or not isinstance(pending, list):
        return False, REASON_BAD_RESPONSE
    if running or pending:
        return False, REASON_BUSY
    return True, REASON_ALLOWED


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    now: Callable[[], datetime] = datetime.now,
    fetch: Fetch = fetch_queue,
) -> int:
    """Wypisuje jeden wiersz powodu i zwraca kod wyjścia: 0 = wolno, 1 = odmowa, 2 = użycie."""
    args = sys.argv[1:] if argv is None else list(argv)
    if args:
        print(REASON_USAGE)
        return 2
    try:
        allowed, reason = decide(os.environ if env is None else env, now(), fetch)
    except Exception:
        allowed, reason = False, REASON_ERROR
    print(reason)
    return 0 if allowed else 1


if __name__ == "__main__":
    raise SystemExit(main())
