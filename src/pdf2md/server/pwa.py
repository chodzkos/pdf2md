"""Pliki statyczne aplikacji PWA serwowane przez ``pdf2md serve`` pod ``/`` (E16).

Lista :data:`STATIC_FILES` jest zamknięta: adres → (plik w ``static/``, typ). Żaden fragment
adresu żądania nie jest używany jako ścieżka — treść plików jest wczytywana raz, przy
budowie aplikacji. Tylko te adresy (i tylko ``GET``) są dostępne bez tokenu, bo przeglądarka
pobiera manifest i service worker bez nagłówka ``Authorization``; nie zawierają danych.
Polityka CSP nie dopuszcza skryptów ani stylów w treści strony, obcych adresów ani ramek.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import resources

from fastapi import FastAPI
from fastapi.responses import Response

__all__ = ["CONTENT_SECURITY_POLICY", "STATIC_FILES", "add_static_routes"]

_JS = "text/javascript"
#: Adres → (nazwa pliku w ``pdf2md/server/static``, typ zawartości).
STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/app.mjs": ("app.mjs", _JS),
    "/markdown.mjs": ("markdown.mjs", _JS),
    "/sw.js": ("sw.js", _JS),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
}

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # Zawsze sprawdzaj świeżość na serwerze; tryb offline zapewnia service worker.
    "Cache-Control": "no-cache",
}


def _endpoint(body: bytes, media_type: str) -> Callable[[], Response]:
    if media_type.startswith("text/"):
        media_type += "; charset=utf-8"
    headers = {**_HEADERS, "Content-Type": media_type}
    return lambda: Response(body, headers=headers)


def add_static_routes(app: FastAPI) -> None:
    """Rejestruje ``GET`` dla każdego adresu z :data:`STATIC_FILES` (poza schematem OpenAPI)."""
    root = resources.files("pdf2md.server") / "static"
    for url, (name, media_type) in STATIC_FILES.items():
        app.add_api_route(
            url,
            _endpoint((root / name).read_bytes(), media_type),
            methods=["GET"],
            include_in_schema=False,
            response_class=Response,
        )
