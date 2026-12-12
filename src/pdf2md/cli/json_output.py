"""Tryb maszynowy CLI (`--json`): koperta wyniku, kody błędów i grupa Click pilnująca stdout.

Kontrakt (opisany w ``docs/USAGE.md``, zamrożony testami ``tests/unit/test_cli_json.py``
i ``tests/unit/test_cli_json_process.py``):

* przy ``--json`` na stdout trafia WYŁĄCZNIE jeden dokument JSON — także dla błędu użycia,
  błędu nieoczekiwanego i przerwania (Ctrl+C); wszystko inne (dzienniki, panele Rich,
  ``print`` i ``os.write(1, …)`` z bibliotek silników, wyjście procesów potomnych) idzie
  na stderr;
* dokument jest czystym ASCII (znaki spoza ASCII jako ``\\uXXXX``), więc nie zależy od
  kodowania stdout (CP1252, ASCII…);
* kody wyjścia: 0 — wszystko udane, 1 — co najmniej jeden plik nieudany albo błąd
  środowiska/wykonania, 2 — błąd użycia.

Tryb maszynowy dotyczy tylko komend z ``JSON_COMMANDS`` (oraz wywołań, w których komendy
nie da się rozpoznać). Pozostałe komendy — m.in. ``forms`` z własnym ``--format json`` —
działają dokładnie jak dotąd.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from collections.abc import Sequence
from types import TracebackType
from typing import IO, Any

import click

from pdf2md import __version__

#: Wersja schematu koperty i danych komend. Zmiana niekompatybilna = podbicie.
SCHEMA_VERSION = 1

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

#: Komendy z opcją ``--json`` (zakres E02).
JSON_COMMANDS = frozenset(
    {"convert", "scan", "compare", "list-engines", "list-llm", "list-profiles", "doctor"}
)

_JSON_FLAG = "--json"
_HELP_FLAGS = frozenset({"--help", "--version"})
_RAW_ARGS_KEY = "pdf2md.raw_args"
_CAPTURE_KEY = "pdf2md.json_capture"
_COMMAND_KEY = "pdf2md.json_command"
_SECRETS_KEY = "pdf2md.json_secrets"
_PASSWORD_FLAG = "--password"
#: Krótszych wartości nie maskujemy — zamiana np. „1" zniszczyłaby komunikaty.
_MIN_SECRET_LEN = 4
_REDACTED = "***"


class CliError(click.ClickException):
    """Błąd wykonania/środowiska z kodem maszynowym (kod wyjścia 1)."""

    exit_code = EXIT_FAILED

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class CliUsageError(CliError):
    """Błąd użycia wykryty przez komendę (kod wyjścia 2).

    Celowo nie dziedziczy po ``click.UsageError`` — komunikat tekstowy zostaje w dotychczasowej
    postaci ``Error: …`` bez dopisku ``Usage:``/``Try --help``.
    """

    exit_code = EXIT_USAGE


def error_dict(code: str, message: str) -> dict[str, str]:
    """Obiekt błędu w schemacie JSON."""
    return {"code": code, "message": message}


def _head(args: Sequence[str]) -> list[str]:
    """Argumenty przed separatorem ``--`` (po nim są już tylko wartości pozycyjne)."""
    head: list[str] = []
    for arg in args:
        if arg == "--":
            break
        head.append(arg)
    return head


def json_requested(args: Sequence[str]) -> bool:
    """Czy wywołanie żąda trybu maszynowego (``--json`` przed ``--``, bez ``--help``)."""
    head = _head(args)
    return _JSON_FLAG in head and not _HELP_FLAGS.intersection(head)


def secrets_from_args(args: Sequence[str]) -> list[str]:
    """Wartości ``--password`` z surowych argumentów (do maskowania w komunikatach JSON)."""
    secrets: list[str] = []
    head = _head(args)
    for index, arg in enumerate(head):
        if arg == _PASSWORD_FLAG and index + 1 < len(head):
            secrets.append(head[index + 1])
        elif arg.startswith(f"{_PASSWORD_FLAG}="):
            secrets.append(arg.split("=", 1)[1])
    return secrets


def register_secrets(ctx: click.Context, values: Sequence[str]) -> None:
    """Dopisuje sekrety (np. klucze API) do maskowania w komunikatach dokumentu JSON."""
    known: list[str] = ctx.find_root().meta.setdefault(_SECRETS_KEY, [])
    known.extend(value for value in values if value)


def _redact_text(text: str, secrets: Sequence[str]) -> str:
    for secret in secrets:
        if len(secret) >= _MIN_SECRET_LEN:
            text = text.replace(secret, _REDACTED)
    return text


def redact(value: Any, secrets: Sequence[str]) -> Any:
    """Maskuje sekrety w komunikatach (``message``, ``warnings``) dokumentu JSON.

    Ścieżki (``input``/``output``) i pozostałe pola są nietykane — maszynowy odbiorca musi
    dostać je dosłownie; sekret nie ma jak do nich trafić.
    """
    if not secrets:
        return value
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key == "message" and isinstance(item, str):
                result[key] = _redact_text(item, secrets)
            elif key == "warnings" and isinstance(item, list):
                result[key] = [
                    _redact_text(entry, secrets) if isinstance(entry, str) else entry
                    for entry in item
                ]
            else:
                result[key] = redact(item, secrets)
        return result
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    return value


def envelope(
    command: str | None,
    *,
    data: dict[str, Any] | None,
    exit_code: int = EXIT_OK,
    error: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Buduje kopertę wyniku — identyczny zestaw kluczy dla każdej komendy i każdego wyniku."""
    return {
        "schema_version": SCHEMA_VERSION,
        "pdf2md_version": __version__,
        "command": command,
        "ok": exit_code == EXIT_OK and error is None,
        "exit_code": exit_code,
        "error": error,
        "data": data,
    }


def render(payload: dict[str, Any], secrets: Sequence[str] = ()) -> str:
    """Serializuje dokument: czyste ASCII (niezależne od kodowania stdout) + znak nowej linii."""
    return json.dumps(redact(payload, secrets), ensure_ascii=True, indent=2) + "\n"


def _is_process_stdout(stream: object) -> bool:
    """Czy ``stream`` to prawdziwy stdout procesu (deskryptor 1), a nie podmieniony strumień.

    ``CliRunner``, pytest i inne osadzenia podmieniają ``sys.stdout`` — wtedy deskryptora 1
    nie ruszamy (należy do gospodarza), a przechwytywanie działa tylko na poziomie Pythona.
    """
    real = sys.__stdout__
    if real is None or stream is not real:
        return False
    try:
        return real.fileno() == 1
    except (AttributeError, OSError, ValueError):
        return False


def _sync_windows_std_handle() -> None:
    """Windows: ustawia ``STD_OUTPUT_HANDLE`` na uchwyt bieżącego deskryptora 1.

    Procesy potomne (``subprocess`` bez ``stdout=``) dziedziczą uchwyt z ``GetStdHandle``,
    a nie deskryptor CRT, więc samo ``os.dup2`` nie musi wystarczyć. Na innych systemach
    funkcja nic nie robi.
    """
    if sys.platform == "win32":
        import ctypes
        import msvcrt

        try:
            handle = msvcrt.get_osfhandle(1)
            ctypes.windll.kernel32.SetStdHandle(-11, ctypes.c_void_p(handle))
        except (OSError, ValueError):
            pass


def log_unexpected(exc: BaseException, context: str, secrets: Sequence[str] = ()) -> None:
    """Ślad nieoczekiwanego wyjątku na stderr — bez wartości zmiennych lokalnych.

    Celowo nie ``logger.exception``: loguru z ``diagnose`` dopisuje do śladu wartości
    zmiennych (np. hasło PDF). Tu trafia zwykły ślad Pythona, z zamaskowanymi sekretami.
    """
    trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    click.echo(_redact_text(f"{context}\n{trace}", secrets).rstrip(), err=True)


def current_secrets() -> list[str]:
    """Sekrety zarejestrowane dla bieżącego wywołania (hasło z ``--password``, klucze API)."""
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return []
    known: list[str] = ctx.find_root().meta.get(_SECRETS_KEY, [])
    return list(known)


class StdoutCapture:
    """Na czas komendy kieruje stdout na stderr; dokument JSON pisze na PRAWDZIWY stdout.

    * poziom Pythona: ``sys.stdout`` → ``sys.stderr`` (``print``, Rich, ``click.echo``);
    * poziom systemu (tylko gdy ``sys.stdout`` to prawdziwy stdout procesu): deskryptor 1
      zostaje zduplikowany (``os.dup``) i podmieniony na stderr (``os.dup2``), więc
      ``os.write(1, …)``, biblioteki C i procesy potomne też piszą na stderr.

    ``__exit__`` zawsze przywraca oba poziomy (także przy wyjątku i przerwaniu).
    """

    def __init__(self) -> None:
        self._py_stdout: IO[str] | None = None
        self._saved_fd: int | None = None
        self._active = False
        self.emitted = False

    def __enter__(self) -> StdoutCapture:
        self._py_stdout = sys.stdout
        self._active = True
        target = sys.stderr
        if target is None:  # brak konsoli (pythonw) — nie ma dokąd przekierować
            return self
        if _is_process_stdout(sys.stdout):
            try:
                sys.stdout.flush()
                target.flush()
                err_fd = target.fileno()
                duplicate = os.dup(1)
            except (AttributeError, OSError, ValueError):
                pass
            else:
                try:
                    os.dup2(err_fd, 1)
                except OSError:
                    os.close(duplicate)
                else:
                    self._saved_fd = duplicate
                    _sync_windows_std_handle()
        sys.stdout = target
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.restore()

    def restore(self) -> None:
        """Przywraca ``sys.stdout`` i deskryptor 1. Idempotentne."""
        if not self._active:
            return
        self._active = False
        original = self._py_stdout
        try:
            # Opróżnij bufory PRZED oddaniem deskryptora: to, co biblioteka dopisała do
            # zapamiętanego wcześniej obiektu stdout, ma trafić na stderr, a nie za JSON.
            for stream in (sys.stdout, original):
                try:
                    if stream is not None:
                        stream.flush()
                except (OSError, ValueError):
                    pass
        finally:
            if original is not None:
                sys.stdout = original
            saved_fd, self._saved_fd = self._saved_fd, None
            if saved_fd is not None:
                try:
                    os.dup2(saved_fd, 1)
                    _sync_windows_std_handle()
                finally:
                    os.close(saved_fd)

    def write_document(self, payload: dict[str, Any], secrets: Sequence[str] = ()) -> None:
        """Pisze dokument JSON na prawdziwy stdout (zduplikowany deskryptor albo strumień)."""
        text = render(payload, secrets)
        self.emitted = True
        if self._active and self._saved_fd is not None:
            data = text.encode("ascii")
            while data:
                written = os.write(self._saved_fd, data)
                data = data[written:]
            return
        stream = self._py_stdout if self._active else sys.stdout
        if stream is None:
            return
        stream.write(text)
        stream.flush()


def emit_result(
    data: dict[str, Any] | None,
    *,
    exit_code: int = EXIT_OK,
    error: dict[str, str] | None = None,
) -> None:
    """Wypisuje dokument JSON bieżącej komendy na PRAWDZIWY stdout i kończy z ``exit_code``.

    Wołane przez komendy w trybie ``--json`` (stdout procesu jest wtedy przekierowany na
    stderr, a właściwy strumień trzyma ``StdoutCapture`` w kontekście głównym).
    """
    ctx = click.get_current_context()
    root = ctx.find_root()
    capture: StdoutCapture | None = root.meta.get(_CAPTURE_KEY)
    command: str | None = root.meta.get(_COMMAND_KEY)
    secrets: list[str] = root.meta.get(_SECRETS_KEY, [])
    payload = envelope(command, data=data, exit_code=exit_code, error=error)
    if capture is None:  # komenda wywołana poza JsonAwareGroup (np. bezpośrednio w teście)
        sys.stdout.write(render(payload, secrets))
        sys.stdout.flush()
    else:
        capture.write_document(payload, secrets)
    if exit_code != EXIT_OK:
        ctx.exit(exit_code)


def _exception_error(exc: click.ClickException) -> dict[str, str]:
    code = getattr(exc, "code", None)
    if not isinstance(code, str):
        code = "usage_error" if isinstance(exc, click.UsageError) else "error"
    return error_dict(code, exc.format_message())


class JsonAwareGroup(click.Group):
    """Grupa Click, która w trybie ``--json`` gwarantuje jeden dokument JSON na stdout.

    Bez ``--json`` — oraz dla komend spoza ``JSON_COMMANDS`` — zachowanie jest standardowe.
    """

    def _command_name(self, args: Sequence[str]) -> str | None:
        for arg in _head(args):
            if not arg.startswith("-"):
                return arg if arg in self.commands else None
        return None

    def _json_mode(self, args: Sequence[str]) -> bool:
        if not json_requested(args):
            return False
        command = self._command_name(args)
        return command is None or command in JSON_COMMANDS

    def make_context(
        self,
        info_name: str | None,
        args: list[str],
        parent: click.Context | None = None,
        **extra: Any,
    ) -> click.Context:
        raw = list(args)
        try:
            ctx = super().make_context(info_name, args, parent, **extra)
        except click.ClickException as exc:
            if not self._json_mode(raw):
                raise
            exc.show(file=sys.stderr)
            payload = envelope(
                self._command_name(raw),
                data=None,
                exit_code=exc.exit_code,
                error=_exception_error(exc),
            )
            sys.stdout.write(render(payload, secrets_from_args(raw)))
            sys.stdout.flush()
            raise click.exceptions.Exit(exc.exit_code) from exc
        ctx.meta[_RAW_ARGS_KEY] = raw
        return ctx

    def invoke(self, ctx: click.Context) -> Any:
        raw: list[str] = ctx.meta.get(_RAW_ARGS_KEY, [])
        if not self._json_mode(raw):
            return super().invoke(ctx)

        command = self._command_name(raw)
        capture = StdoutCapture()
        ctx.meta[_CAPTURE_KEY] = capture
        ctx.meta[_COMMAND_KEY] = command
        secrets: list[str] = ctx.meta.setdefault(_SECRETS_KEY, [])
        secrets.extend(secrets_from_args(raw))

        def fail(exit_code: int, error: dict[str, str]) -> click.exceptions.Exit:
            payload = envelope(command, data=None, exit_code=exit_code, error=error)
            capture.write_document(payload, secrets)
            return click.exceptions.Exit(exit_code)

        # Przechwytywanie obejmuje całą komendę; `with` przywraca stdout także przy
        # wyjątku i przerwaniu, a dokument JSON powstaje jeszcze przed przywróceniem.
        with capture:
            try:
                return super().invoke(ctx)
            except click.exceptions.Exit as exc:
                if not capture.emitted:
                    # Komenda zakończyła się bez dokumentu (np. ctx.exit w głębi Clicka).
                    error = (
                        None
                        if exc.exit_code == EXIT_OK
                        else error_dict("error", f"Komenda zakończona kodem {exc.exit_code}.")
                    )
                    capture.write_document(
                        envelope(command, data=None, exit_code=exc.exit_code, error=error),
                        secrets,
                    )
                raise
            except (KeyboardInterrupt, EOFError, click.Abort) as exc:
                # Przerwanie (Ctrl+C): jak w Clicku „Aborted!" na stderr i kod 1, ale
                # stdout nadal dostaje jeden dokument JSON.
                if capture.emitted:
                    raise
                click.echo("Aborted!", err=True)
                raise fail(EXIT_FAILED, error_dict("interrupted", "Przerwano.")) from exc
            except click.ClickException as exc:
                exc.show(file=sys.stderr)
                raise fail(exc.exit_code, _exception_error(exc)) from exc
            except Exception as exc:
                # Nieoczekiwany wyjątek: ślad na stderr (nie przemilczamy), JSON na stdout.
                log_unexpected(exc, f"Nieobsłużony błąd komendy {command or '?'}", secrets)
                message = f"{type(exc).__name__}: {exc}"
                click.echo(f"Error: {_redact_text(message, secrets)}", err=True)
                raise fail(EXIT_FAILED, error_dict("internal_error", message)) from exc
