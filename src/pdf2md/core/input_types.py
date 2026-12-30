"""Wspólne typy wejścia obsługiwane przez CLI i GUI."""

from __future__ import annotations

from pathlib import Path

PDF_INPUT_EXTENSIONS = frozenset({".pdf"})
IMAGE_INPUT_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff"})
SUPPORTED_INPUT_EXTENSIONS = PDF_INPUT_EXTENSIONS | IMAGE_INPUT_EXTENSIONS

#: Tyle pierwszych bajtów wystarcza do rozpoznania typu dokumentu.
SIGNATURE_BYTES = 8
#: Sygnatury dokumentów przyjmowanych przez usługę (E15) i wysyłanych przez serwer MCP (E17).
DOCUMENT_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", ".pdf"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
)


def sniff_suffix(head: bytes, *, pdf_only: bool = False) -> str | None:
    """Rozszerzenie dokumentu według pierwszych bajtów albo ``None``; nazwa pliku się nie liczy."""
    for magic, suffix in DOCUMENT_SIGNATURES:
        if head.startswith(magic) and (suffix == ".pdf" or not pdf_only):
            return suffix
    return None


def is_pdf_input(path: str | Path) -> bool:
    """Czy ścieżka wygląda jak wejściowy PDF."""
    return Path(path).suffix.lower() in PDF_INPUT_EXTENSIONS


def is_image_input(path: str | Path) -> bool:
    """Czy ścieżka wygląda jak obsługiwany obraz dokumentu."""
    return Path(path).suffix.lower() in IMAGE_INPUT_EXTENSIONS


def is_supported_input(path: str | Path) -> bool:
    """Czy ścieżka ma obsługiwane rozszerzenie wejściowe."""
    return Path(path).suffix.lower() in SUPPORTED_INPUT_EXTENSIONS


def supported_input_pattern() -> str:
    """Zwraca wzorzec glob do dialogów plików."""
    preferred = [".pdf", ".jpg", ".jpeg", ".png", ".tiff", ".tif"]
    return " ".join(f"*{suffix}" for suffix in preferred)
