"""Bezpieczny zapis wyników: atomowa podmiana pliku i odroczone zatwierdzanie artefaktów.

* ``atomic_write_text`` — plik docelowy zmienia się jednym ``os.replace`` (ten sam katalog,
  więc ten sam system plików); przy błędzie poprzednia zawartość zostaje bajt w bajt, a plik
  tymczasowy jest usuwany. Nowy plik dostaje zwykłe uprawnienia (0666 ograniczone umask),
  istniejący zachowuje swoje.
* ``StagedOutput`` — wynik silnika, który sam pisze pliki (Docling: Markdown + obrazy),
  powstaje w prywatnym katalogu tymczasowym obok celu. ``discard()`` usuwa wyłącznie własny
  katalog tymczasowy; cudzych plików nie dotyka.
* ``commit_output`` — JEDYNE miejsce zatwierdzania zestawu „obrazy + dokument": publikuje
  obrazy, woła końcowy zapis dokumentu, a przy błędzie któregokolwiek kroku wycofuje
  publikację (poprzednie obrazy wracają, nowe znikają). To wycofanie w obrębie działającego
  procesu, nie transakcja systemu plików: nagłe przerwanie procesu (np. zanik zasilania)
  może zostawić zestaw częściowy i katalog ``.pdf2md_stage_*``.
* ``same_file`` + ``SAME_FILE_MESSAGE`` — wspólne dla komend (``ocr-pdf``, ``forms``)
  rozpoznanie wyjścia wskazującego plik wejściowy i komunikat odmowy.
"""

from __future__ import annotations

import contextlib
import filecmp
import os
import shutil
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from loguru import logger

#: Prefiks własnych plików/katalogów tymczasowych (ukryte, w katalogu wyniku).
STAGE_PREFIX = ".pdf2md_stage_"
#: Podkatalog katalogu tymczasowego na poprzednie wersje podmienianych plików.
_BACKUP_DIR = ".pdf2md_backup"

#: Komunikat odmowy zapisu wyniku na pliku wejściowym (``{path}`` — ścieżka wejścia).
SAME_FILE_MESSAGE = (
    "Wyjście wskazuje ten sam plik co wejście ({path}) — także przez inny zapis ścieżki albo "
    "dowiązanie. Podaj inną ścieżkę w -o; wejście nie zostało zmienione."
)

_T = TypeVar("_T")


def same_file(source: Path, target: Path) -> bool:
    """Czy ``target`` to ten sam plik co ``source`` (ścieżka, dowiązanie symboliczne, twarde)."""
    try:
        if os.path.samefile(source, target):
            return True
    except OSError:
        pass  # cel jeszcze nie istnieje — zostaje porównanie ścieżek
    resolved_source, resolved_target = source.resolve(), target.resolve()
    return os.path.normcase(resolved_source) == os.path.normcase(resolved_target)


def atomic_write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> Path:
    """Zapisuje ``text`` do ``path`` atomowo (plik tymczasowy obok + ``os.replace``).

    Uprawnienia: nowy plik powstaje z trybem 0666 ograniczonym przez umask procesu (nakłada
    go jądro — umask nie jest czytany ani zmieniany); istniejący cel zachowuje swój tryb.
    Plik tymczasowy leży w prywatnym katalogu (0700) obok celu i od utworzenia ma tryb nie
    szerszy niż cel, więc podmiana prywatnego wyniku nie odsłania treści nawet na moment.

    Args:
        path: Plik docelowy (katalog nadrzędny zostanie utworzony).
        text: Treść.
        encoding: Kodowanie pliku.

    Returns:
        Ścieżka zapisanego pliku.

    Raises:
        OSError: Zapis albo podmiana się nie powiodły — cel pozostaje nietknięty.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous_mode: int | None = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        previous_mode = None
    tmp_dir = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=str(target.parent)))  # 0700
    try:
        tmp_path = tmp_dir / target.name
        descriptor = os.open(
            tmp_path,
            # O_BINARY (Windows): końce linii tłumaczy wyłącznie warstwa tekstowa Pythona.
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            0o666 if previous_mode is None else previous_mode,
        )
        # Domyślna translacja końców linii — identycznie jak dotychczasowe Path.write_text().
        with os.fdopen(descriptor, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            # System plików bez fsync — podmiana i tak jest atomowa.
            with contextlib.suppress(OSError):
                os.fsync(handle.fileno())
        if previous_mode is not None:
            # Dokładnie tryb poprzedniego pliku (także bity, które zdjąłby umask).
            os.chmod(tmp_path, previous_mode)
        os.replace(tmp_path, target)
    finally:
        _remove_tree(tmp_dir)
    return target


def atomic_write_file(path: str | Path, write: Callable[[Path], None]) -> Path:
    """Jak ``atomic_write_text``, ale treść zapisuje ``write(tmp_path)`` (np. kontener ZIP).

    ``write`` dostaje ścieżkę pliku tymczasowego w prywatnym katalogu (0700) obok celu;
    cel jest podmieniany jednym ``os.replace`` dopiero po powrocie ``write`` bez wyjątku
    i tylko gdy plik tymczasowy istnieje i nie jest pusty. Przy błędzie (także obcięciu
    pliku przed ``OSError``) poprzednia zawartość celu zostaje bajt w bajt. Istniejący cel
    zachowuje swój tryb.

    Raises:
        OSError: Zapis nie powiódł się albo nie dał niepustego pliku — cel nietknięty.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous_mode: int | None = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        previous_mode = None
    tmp_dir = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=str(target.parent)))  # 0700
    try:
        tmp_path = tmp_dir / target.name
        write(tmp_path)
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise OSError(f"Zapis nie utworzył niepustego pliku: {target}")
        if previous_mode is not None:
            os.chmod(tmp_path, previous_mode)
        os.replace(tmp_path, target)
    finally:
        _remove_tree(tmp_dir)
    return target


def _remove_tree(path: Path) -> None:
    """Usuwa własny katalog tymczasowy; nie rzuca wyjątków."""
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning(f"Nie udało się usunąć katalogu tymczasowego {path}: {exc}")


class StagedOutput:
    """Wynik silnika przygotowany w katalogu tymczasowym, czekający na zatwierdzenie.

    Układ katalogu tymczasowego odwzorowuje katalog docelowy (te same nazwy względne),
    więc odwołania do obrazów w Markdown są poprawne przed i po zatwierdzeniu.

    Cykl życia: ``publish()`` → (``rollback()``) → ``discard()``. Zestaw razem z dokumentem
    zatwierdza ``commit_output``; ``commit()`` to sama publikacja plików, bez dokumentu.
    """

    def __init__(self, final_dir: Path, *, exclude: tuple[str, ...] = ()) -> None:
        """Tworzy katalog tymczasowy w ``final_dir``.

        Args:
            final_dir: Katalog docelowy wyniku.
            exclude: Nazwy względne (POSIX) plików, których publikacja NIE przenosi —
                np. Markdown, który wołający zapisze sam, już w ostatecznej postaci.
        """
        final_dir.mkdir(parents=True, exist_ok=True)
        self.final_dir = final_dir
        self.exclude = frozenset(exclude)
        self.stage_dir = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=str(final_dir)))
        self._open = True
        self._publish_started = False
        self._keep_stage = False
        #: Dziennik publikacji do wycofania: (plik docelowy, poprzednia wersja albo None).
        self._published: list[tuple[Path, Path | None]] = []
        self._created_dirs: list[Path] = []

    @property
    def is_open(self) -> bool:
        """Czy wynik wciąż czeka na ``commit()``/``discard()``."""
        return self._open

    def path_for(self, name: str) -> Path:
        """Ścieżka w katalogu tymczasowym odpowiadająca ``final_dir / name``."""
        return self.stage_dir / name

    def publish(self) -> None:
        """Przenosi pliki do katalogu docelowego, zapamiętując, jak to cofnąć.

        Niczego nie usuwa z katalogu docelowego: pliki, których nie było w tym przebiegu,
        zostają nietknięte, a plik o tej samej nazwie i identycznej treści nie jest nawet
        zapisywany ponownie. Plik o tej samej nazwie i INNEJ treści jest podmieniany, a jego
        poprzednia wersja czeka w katalogu tymczasowym do ``discard()`` — ``rollback()``
        przywraca ją pod pierwotną nazwę. Błąd w trakcie sam wycofuje już przeniesione pliki.
        """
        if not self._open or self._publish_started:
            return
        self._publish_started = True
        backup_dir = self.stage_dir / _BACKUP_DIR
        sources = [path for path in sorted(self.stage_dir.rglob("*")) if path.is_file()]
        try:
            for index, source in enumerate(sources):
                relative = source.relative_to(self.stage_dir)
                if relative.as_posix() in self.exclude:
                    continue
                destination = self.final_dir / relative
                self._make_dirs(destination.parent)
                if destination.is_file() and filecmp.cmp(source, destination, shallow=False):
                    continue
                backup: Path | None = None
                if destination.is_dir():
                    # Cudzy katalog pod nazwą pliku: nie przenosimy go ani nie nadpisujemy.
                    raise IsADirectoryError(
                        f"Pod nazwą pliku wyniku istnieje katalog: {destination} — usuń go "
                        "lub przenieś i uruchom konwersję ponownie."
                    )
                if destination.is_file():
                    # Nadaj prawa w stagingu, zanim nowa treść będzie widoczna pod celem.
                    source.chmod(stat.S_IMODE(destination.stat().st_mode) & 0o777)
                if destination.exists() or destination.is_symlink():
                    backup = backup_dir / str(index)
                    backup_dir.mkdir(exist_ok=True)
                # Zapisz zamiar przed przeniesieniem także poprzedniej wersji.
                self._published.append((destination, backup))
                if backup is not None:
                    os.replace(destination, backup)
                os.replace(source, destination)
        except BaseException:
            self.rollback()
            raise

    def _make_dirs(self, directory: Path) -> None:
        """Tworzy brakujące katalogi; istniejący przodek musi być katalogiem w ``final_dir``.

        Plik pod nazwą katalogu albo dowiązanie wychodzące poza katalog wyniku przerywa
        publikację (``NotADirectoryError``) — zapis nigdy nie idzie śladem takiej ścieżki.
        """
        missing: list[Path] = []
        current = directory
        while current != self.final_dir and not (current.exists() or current.is_symlink()):
            missing.append(current)
            current = current.parent
        if current != self.final_dir and (
            not current.is_dir() or not current.resolve().is_relative_to(self.final_dir.resolve())
        ):
            raise NotADirectoryError(
                f"Nie można opublikować wyniku: {current} nie jest katalogiem w {self.final_dir} "
                "(plik albo dowiązanie poza katalog wyniku) — usuń lub przenieś tę ścieżkę "
                "i uruchom konwersję ponownie."
            )
        for path in reversed(missing):
            path.mkdir()
            self._created_dirs.append(path)

    def rollback(self) -> None:
        """Cofa ``publish()``: poprzednie pliki wracają, nowe (tylko własne) znikają.

        Idempotentne, nie rzuca wyjątków; po ``discard()`` nic nie robi (publikacja utrwalona).
        """
        if not self._open:
            return
        while self._published:
            destination, backup = self._published.pop()
            try:
                if backup is None:
                    destination.unlink(missing_ok=True)
                elif backup.exists() or backup.is_symlink():
                    os.replace(backup, destination)
            except OSError as exc:
                if backup is not None:
                    # Wtórny błąd: poprzednia wersja istnieje już tylko w katalogu
                    # tymczasowym — discard() go nie usunie.
                    self._keep_stage = True
                    logger.error(
                        f"Nie udało się przywrócić pliku {destination}: {exc}. "
                        f"Poprzednia wersja pozostaje w: {backup}"
                    )
                else:
                    logger.warning(f"Nie udało się wycofać pliku {destination}: {exc}")
        while self._created_dirs:
            # Tylko katalogi utworzone tutaj i tylko puste — cudze pliki zostają.
            with contextlib.suppress(OSError):
                self._created_dirs.pop().rmdir()

    def commit(self) -> None:
        """Publikuje pliki i sprząta (bez dokumentu — z dokumentem: ``commit_output``).

        Idempotentne. Błąd publikacji wycofuje już przeniesione pliki.
        """
        if not self._open:
            return
        try:
            self.publish()
        finally:
            self.discard()

    def discard(self) -> None:
        """Usuwa katalog tymczasowy (tylko własny). Idempotentne, nie rzuca wyjątków.

        Przed ``publish()`` odrzuca wynik; po nim utrwala publikację (znikają poprzednie
        wersje podmienionych plików, więc ``rollback()`` nie jest już możliwy).
        """
        if not self._open:
            return
        self._open = False
        if self._keep_stage:
            # Nieudane wycofanie: w katalogu leży jedyna kopia poprzedniego pliku.
            logger.error(f"Katalog tymczasowy z kopią zapasową pozostawiony: {self.stage_dir}")
            return
        _remove_tree(self.stage_dir)


def commit_output(staged: StagedOutput | None, write: Callable[[], _T]) -> _T:
    """Zatwierdza zestaw: obrazy ze ``staged`` + dokument zapisywany przez ``write()``.

    Jedyne miejsce, w którym wynik silnika piszącego własne pliki trafia do katalogu
    docelowego razem z dokumentem — używają go adapter wołany samodzielnie, ``Converter``
    i CLI (końcowy eksport). Kolejność: publikacja obrazów → ``write()``. Gdy którykolwiek
    krok zawiedzie (także przerwanie Ctrl+C), publikacja jest wycofywana: poprzednie obrazy
    wracają pod swoje nazwy, nowe pliki i katalogi znikają, cudze pliki zostają — poprzedni
    dokument dalej wskazuje poprzednie obrazy. ``write()`` powinno podmieniać dokument
    atomowo (``atomic_write_text``).

    Args:
        staged: Otwarty wynik silnika albo ``None`` (silnik bez własnych plików).
        write: Końcowy zapis dokumentu; jego wynik jest zwracany.

    Raises:
        Exception: Błąd publikacji albo ``write()`` — po wycofaniu publikacji.
    """
    if staged is None:
        return write()
    try:
        staged.publish()
        return write()
    except BaseException:
        staged.rollback()
        raise
    finally:
        staged.discard()
