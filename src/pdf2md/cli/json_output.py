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

import contextlib
import json
import os
import sys
import traceback
from collections.abc import Sequence
from types import TracebackType
from typing import IO, Any

import click

from pdf2md import __version__
from pdf2md.core.config import peek_api_keys
from pdf2md.core.redaction import active_secrets, redact_text, secret_scope

#: Wersja schematu koperty i danych komend. Zmiana niekompatybilna = podbicie.
SCHEMA_VERSION = 1

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

#: Komendy z opcją ``--json`` (zakres E02; ``bench`` od E04).
JSON_COMMANDS = frozenset(
    {
        "convert",
        "scan",
        "compare",
        "bench",
        "list-engines",
        "list-llm",
        "list-profiles",
        "doctor",
    }
)

_JSON_FLAG = "--json"
_RAW_ARGS_KEY = "pdf2md.raw_args"
_CAPTURE_KEY = "pdf2md.json_capture"
_COMMAND_KEY = "pdf2md.json_command"
_SECRETS_KEY = "pdf2md.json_secrets"
_PASSWORD_FLAG = "--password"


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


def _value_options(command: click.Command | None) -> dict[str, int]:
    """Opcje komendy przyjmujące wartość → liczba wartości (``nargs``).

    Czytane wyłącznie z metadanych opcji Click — bez parsowania i bez callbacków.
    """
    if command is None:
        return {}
    return {
        name: param.nargs
        for param in command.params
        if isinstance(param, click.Option) and not param.is_flag and not param.count
        for name in (*param.opts, *param.secondary_opts)
    }


def _split_flags(
    args: Sequence[str],
    value_options: dict[str, int],
    secrets: list[str],
    *,
    interspersed: bool = True,
) -> tuple[list[str], list[str]]:
    """Dzieli argumenty tak jak parser Click: (opcje w roli flag, argumenty pozycyjne).

    Wartość opcji nigdy nie jest flagą — także gdy wygląda jak ``--help``, ``--json`` albo
    ``--`` (Click zjada następny argument bezwarunkowo). Obsługiwane granice: separator
    ``--``, długa opcja z ``=``, krótki alias z wartością osobno (``-o x``) i doklejoną
    (``-ox``), zbitka krótkich flag (``-vo x``). Nieznana opcja liczy się jako flaga —
    parser Click zgłosi ją potem jako błąd użycia.
    """
    flags: list[str] = []
    rest = iter(args)
    for arg in rest:
        if arg == "--":
            return flags, list(rest)
        if not arg.startswith("-") or len(arg) == 1:
            if not interspersed:
                return flags, [arg, *rest]
            continue
        if arg.startswith("--"):
            name, has_value, attached_value = arg.partition("=")
            flags.append(name)
            arity = value_options.get(name, 0)
            if arity and has_value and name == _PASSWORD_FLAG:
                secrets.append(attached_value)
            for _ in range(arity - bool(has_value)):
                value = next(rest, None)
                if value is not None and name == _PASSWORD_FLAG:
                    secrets.append(value)
            continue
        for index, char in enumerate(arg[1:], start=2):
            name = f"-{char}"
            flags.append(name)
            if name in value_options:
                attached = 1 if index < len(arg) else 0  # reszta zbitki to wartość
                for _ in range(value_options[name] - attached):
                    next(rest, None)
                break
    return flags, []


def _parse(
    group: click.Group | None, args: Sequence[str]
) -> tuple[str | None, list[str], list[str], list[str]]:
    """Zwraca nazwę komendy, flagi grupy, flagi podkomendy i sekrety."""
    secrets: list[str] = []
    group_flags, rest = _split_flags(args, _value_options(group), secrets, interspersed=False)
    if not rest:
        return None, group_flags, [], secrets
    command = None if group is None else group.commands.get(rest[0])
    flags, _ = _split_flags(rest[1:], _value_options(command), secrets)
    return (rest[0] if command is not None else None), group_flags, flags, secrets


def json_requested(args: Sequence[str], group: click.Group | None = None) -> bool:
    """Czy w argumentach podano opcję ``--json`` (nie wartość innej opcji).

    Liczą się tylko argumenty w roli flag (zob. ``_split_flags``); z ``group`` wartości
    opcji komendy są rozpoznawane po metadanych Click.
    """
    _, group_flags, command_flags, _ = _parse(group, args)
    return _JSON_FLAG in group_flags or _JSON_FLAG in command_flags


def register_secrets(ctx: click.Context, values: Sequence[str]) -> None:
    """Rejestruje sekrety (hasło PDF, klucze API) na czas bieżącego wywołania CLI.

    Sekrety trafiają do metadanych kontekstu (maskowanie dokumentu JSON) oraz do zakresu
    ``pdf2md.core.redaction`` — tego samego, z którego korzystają ``Converter``, historia
    i dziennik loguru. Zakres zamyka się razem z kontekstem głównym Clicka.
    """
    root = ctx.find_root()
    fresh = [value for value in values if value]
    known: list[str] = root.meta.setdefault(_SECRETS_KEY, [])
    known.extend(fresh)
    if fresh:
        root.with_resource(secret_scope(fresh))


def _redact_text(text: str, secrets: Sequence[str]) -> str:
    """Maskuje sekrety wywołania i sekrety aktywnego zakresu — bez progu długości."""
    return redact_text(text, (*secrets, *active_secrets()))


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


_C_STDIO_LIBRARIES: list[Any] | None = None


def _c_stdio_libraries() -> list[Any]:
    """Biblioteki C, których bufory stdio trzeba opróżnić (ładowane raz, leniwie).

    * POSIX (glibc, musl, macOS libSystem): ``CDLL(None)`` — symbole już załadowane do
      procesu, czyli dokładnie ta libc, której używają Python i natywne rozszerzenia.
    * Windows: UCRT (``ucrtbase`` — CRT Pythona i współczesnych rozszerzeń) oraz, jeśli
      jest załadowany, stary ``msvcrt`` (rozszerzenia budowane MinGW); każdy CRT ma
      własne bufory.

    Brak biblioteki albo ``ctypes`` nie jest błędem — wtedy po prostu nie ma czego opróżniać.
    """
    global _C_STDIO_LIBRARIES
    if _C_STDIO_LIBRARIES is None:
        libraries: list[Any] = []
        try:
            import ctypes

            names: tuple[str | None, ...] = (
                ("ucrtbase", "msvcrt") if sys.platform == "win32" else (None,)
            )
            for name in names:
                try:
                    library = ctypes.CDLL(name)
                    library.fflush.argtypes = [ctypes.c_void_p]
                    library.fflush.restype = ctypes.c_int
                except (OSError, AttributeError):
                    continue
                libraries.append(library)
        except ImportError:  # interpreter bez ctypes
            pass
        _C_STDIO_LIBRARIES = libraries
    return _C_STDIO_LIBRARIES


def _flush_c_stdio() -> None:
    """``fflush(NULL)``: opróżnia wszystkie bufory wyjściowe stdio biblioteki C.

    ``printf``/``fputs`` z natywnych bibliotek silników buforują dane poza Pythonem
    (``sys.stdout.flush()`` ich nie widzi). Bufor trafia tam, dokąd W CHWILI opróżnienia
    prowadzi deskryptor 1 — dlatego opróżniamy go tuż przed przywróceniem deskryptora.
    """
    for library in _c_stdio_libraries():
        with contextlib.suppress(OSError, ValueError):
            library.fflush(None)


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
    known: list[str] = [] if ctx is None else list(ctx.find_root().meta.get(_SECRETS_KEY, []))
    return [*known, *(secret for secret in active_secrets() if secret not in known)]


def redact_message(text: str) -> str:
    """Komunikat bez sekretów bieżącego wywołania — do stderr, historii i wyjątków CLI."""
    return _redact_text(text, current_secrets())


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
                # Bufora stdio C celowo NIE opróżniamy tutaj: cokolwiek biblioteka C
                # zbuforowała przed komendą, wyszłoby na stdout przed dokumentem JSON.
                # Zostaje w buforze i trafia na stderr przy przywracaniu deskryptora.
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
                    # Bufor stdio C (printf/fputs silnika) opróżniamy, PÓKI deskryptor 1
                    # prowadzi na stderr — po przywróceniu wylałby się na stdout za JSON.
                    _flush_c_stdio()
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


def _reconfigure_windows_stdio() -> None:
    """Ustaw kodowanie oryginalnych strumieni, zanim stdout zostanie przekierowany."""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                reconfigure(encoding="utf-8", errors="replace")


def show_command_help(ctx: click.Context, param: click.Parameter, value: bool) -> None:
    """Dopiero wykonanie callbacku pomocy przez Click przełącza stdout z JSON na tekst."""
    if not value or ctx.resilient_parsing:
        return
    text = ctx.get_help()
    capture: StdoutCapture | None = ctx.find_root().meta.get(_CAPTURE_KEY)
    if capture is not None:
        capture.restore()
    click.echo(text, color=ctx.color)
    if capture is not None:
        capture.emitted = True  # pomoc jest całym wynikiem; nie dopisuj koperty JSON
    ctx.exit()


class JsonAwareGroup(click.Group):
    """Grupa Click, która w trybie ``--json`` gwarantuje jeden dokument JSON na stdout.

    Bez ``--json`` — oraz dla komend spoza ``JSON_COMMANDS`` — zachowanie jest standardowe.
    """

    def _command_name(self, args: Sequence[str]) -> str | None:
        return _parse(self, args)[0]

    def _json_mode(self, args: Sequence[str]) -> bool:
        if not json_requested(args, self):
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
        _reconfigure_windows_stdio()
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
            sys.stdout.write(render(payload, _parse(self, raw)[3]))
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
        register_secrets(ctx, _parse(self, raw)[3])
        secrets: list[str] = ctx.meta.setdefault(_SECRETS_KEY, [])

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
                if command == "convert" and isinstance(exc, click.UsageError):
                    # Click odrzuca opcję (np. --llm), zanim convert zarejestruje klucze
                    # API, a komunikat cytuje podaną wartość. Rejestrujemy je dopiero tu:
                    # sam odczyt, bez inicjalizacji i zapisów, poza ścieżką sukcesu.
                    register_secrets(ctx, peek_api_keys())
                shown = exc.format_message()
                redacted = _redact_text(shown, secrets)
                if redacted == shown:
                    exc.show(file=sys.stderr)
                else:  # sekret w komunikacie — na stderr idzie wersja zamaskowana
                    click.echo(f"Error: {redacted}", err=True)
                raise fail(exc.exit_code, _exception_error(exc)) from exc
            except Exception as exc:
                # Nieoczekiwany wyjątek: ślad na stderr (nie przemilczamy), JSON na stdout.
                log_unexpected(exc, f"Nieobsłużony błąd komendy {command or '?'}", secrets)
                message = _redact_text(f"{type(exc).__name__}: {exc}", secrets)
                click.echo(f"Error: {message}", err=True)
                raise fail(EXIT_FAILED, error_dict("internal_error", message)) from exc
