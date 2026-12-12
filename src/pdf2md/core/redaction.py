"""Maskowanie sekretów (hasło PDF, klucze API) w komunikatach — wspólne dla API, CLI i GUI.

Moduł jest niezależny od CLI. Sekret obowiązuje w zakresie (``secret_scope``): ``Converter``
otwiera go na czas konwersji z hasłem, CLI — na czas komendy (hasło z ``--password`` i klucze
API). W zakresie maskowane są: komunikaty wyjątków (``redact_exception`` — jeszcze zanim
wyjątek trafi do dziennika, historii, JSON czy wołającego), ostrzeżenia wyniku oraz rekordy
loguru (``patch_log_record``, podpinany w ``setup_logging``).

Nie ma progu długości: zamaskowany zostaje także jedno- czy dwuznakowy sekret, nawet kosztem
czytelności komunikatu (wyciek hasła jest gorszy niż ``***`` w środku zdania). Treść
dokumentu (Markdown) i ścieżki w polach strukturalnych nie są redagowane.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any

#: Zamiennik sekretu w komunikatach.
REDACTED = "***"

_ACTIVE: ContextVar[tuple[str, ...]] = ContextVar("pdf2md_active_secrets", default=())

#: Atrybuty wyjątków (m.in. ``OSError``), z których powstaje ``str(exc)`` poza ``args``.
_TEXT_ATTRIBUTES = ("strerror", "filename", "filename2", "msg", "message", "reason")


def _clean(secrets: Iterable[str | None]) -> tuple[str, ...]:
    """Niepuste, unikalne sekrety — najdłuższe najpierw (sekret zawarty w innym nie psuje go)."""
    unique = {secret for secret in secrets if isinstance(secret, str) and secret}
    return tuple(sorted(unique, key=lambda item: (-len(item), item)))


def active_secrets() -> tuple[str, ...]:
    """Sekrety obowiązujące w bieżącym zakresie (kontekście wykonania)."""
    return _ACTIVE.get()


@contextmanager
def secret_scope(secrets: Iterable[str | None]) -> Iterator[None]:
    """Na czas bloku dopisuje ``secrets`` do sekretów aktywnych (zakresy się zagnieżdżają)."""
    token = _ACTIVE.set(_clean((*_ACTIVE.get(), *secrets)))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def redact_text(text: str, secrets: Iterable[str | None] | None = None) -> str:
    """Zamienia każde wystąpienie sekretu na ``***``.

    Args:
        text: Komunikat do zamaskowania.
        secrets: Sekrety; ``None`` = sekrety aktywne w bieżącym zakresie.

    Returns:
        Komunikat bez sekretów. Bez progu długości — puste wartości są pomijane.
    """
    known = active_secrets() if secrets is None else _clean(secrets)
    for secret in known:
        if secret in text:
            text = text.replace(secret, REDACTED)
    return text


def _redact_value(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, tuple):
        return tuple(_redact_value(item, secrets) for item in value)
    if isinstance(value, list):
        return [_redact_value(item, secrets) for item in value]
    return value


def redact_exception(
    exc: BaseException, secrets: Iterable[str | None] | None = None
) -> BaseException:
    """Maskuje sekrety w komunikacie wyjątku i całego łańcucha przyczyn — W MIEJSCU.

    Typ wyjątku i ślad zostają; zmieniają się tylko teksty (``args`` i atrybuty tekstowe),
    więc każdy późniejszy ``str(exc)`` — w dzienniku, historii, JSON, GUI czy u wołającego
    API — jest już bezpieczny.

    Args:
        exc: Wyjątek do oczyszczenia.
        secrets: Sekrety; ``None`` = sekrety aktywne w bieżącym zakresie.

    Returns:
        Ten sam obiekt wyjątku.
    """
    known = active_secrets() if secrets is None else _clean(secrets)
    if not known:
        return exc
    seen: set[int] = set()
    pending: list[BaseException | None] = [exc]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        with suppress(AttributeError, TypeError):
            current.args = _redact_value(current.args, known)
        for attribute in _TEXT_ATTRIBUTES:
            value = getattr(current, attribute, None)
            if isinstance(value, str) and any(secret in value for secret in known):
                with suppress(AttributeError, TypeError):
                    setattr(current, attribute, redact_text(value, known))
        pending.extend((current.__cause__, current.__context__))
        nested = getattr(current, "exceptions", None)  # ExceptionGroup
        if isinstance(nested, tuple):
            pending.extend(item for item in nested if isinstance(item, BaseException))
    return exc


def patch_log_record(record: Any) -> None:
    """Patcher loguru: maskuje aktywne sekrety w treści rekordu i w dołączonym wyjątku.

    Podpinany przez ``setup_logging`` (``logger.configure(patcher=…)``), więc działa dla
    każdego ujścia — konsoli (stderr) i plików logu — także dla wpisów samych silników.
    """
    secrets = active_secrets()
    if not secrets:
        return
    message = record["message"]
    if isinstance(message, str):
        record["message"] = redact_text(message, secrets)
    exception = record["exception"]
    value = getattr(exception, "value", None)
    if isinstance(value, BaseException):
        redact_exception(value, secrets)
