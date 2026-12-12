"""Bezpieczny zapis wyników: atomowa podmiana pliku i odroczone zatwierdzanie artefaktów.

* ``atomic_write_text`` — plik docelowy zmienia się jednym ``os.replace`` (ten sam katalog,
  więc ten sam system plików); przy błędzie poprzednia zawartość zostaje bajt w bajt, a plik
  tymczasowy jest usuwany.
* ``StagedOutput`` — wynik silnika, który sam pisze pliki (Docling: Markdown + obrazy),
  powstaje w prywatnym katalogu tymczasowym obok celu. Do katalogu docelowego trafia dopiero
  po ``commit()`` — czyli gdy ostateczny wynik (także po LLM) został zaakceptowany.
  ``discard()`` usuwa wyłącznie własny katalog tymczasowy; cudzych plików nie dotyka.
"""

from __future__ import annotations

import contextlib
import filecmp
import os
import shutil
import tempfile
from pathlib import Path

from loguru import logger

#: Prefiks własnych plików/katalogów tymczasowych (ukryte, w katalogu wyniku).
STAGE_PREFIX = ".pdf2md_stage_"


def atomic_write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> Path:
    """Zapisuje ``text`` do ``path`` atomowo (plik tymczasowy obok + ``os.replace``).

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
    descriptor, tmp_name = tempfile.mkstemp(
        prefix=STAGE_PREFIX, suffix=target.suffix, dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        # Domyślna translacja końców linii — identycznie jak dotychczasowe Path.write_text().
        with os.fdopen(descriptor, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            # System plików bez fsync — podmiana i tak jest atomowa.
            with contextlib.suppress(OSError):
                os.fsync(handle.fileno())
        if target.exists():
            # Zachowaj uprawnienia poprzedniego pliku.
            with contextlib.suppress(OSError):
                shutil.copymode(target, tmp_path)
        # Nowy plik zostaje z uprawnieniami mkstemp (0600): odczyt umask wymagałby
        # os.umask(0), czyli chwilowej zmiany stanu całego procesu (wyścig między wątkami).
        os.replace(tmp_path, target)
    except BaseException:
        _unlink_quietly(tmp_path)
        raise
    return target


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning(f"Nie udało się usunąć pliku tymczasowego {path}: {exc}")


class StagedOutput:
    """Wynik silnika przygotowany w katalogu tymczasowym, czekający na zatwierdzenie.

    Układ katalogu tymczasowego odwzorowuje katalog docelowy (te same nazwy względne),
    więc odwołania do obrazów w Markdown są poprawne przed i po zatwierdzeniu.
    """

    def __init__(self, final_dir: Path, *, exclude: tuple[str, ...] = ()) -> None:
        """Tworzy katalog tymczasowy w ``final_dir``.

        Args:
            final_dir: Katalog docelowy wyniku.
            exclude: Nazwy względne (POSIX) plików, których ``commit()`` NIE przenosi —
                np. Markdown, który wołający zapisze sam, już w ostatecznej postaci.
        """
        final_dir.mkdir(parents=True, exist_ok=True)
        self.final_dir = final_dir
        self.exclude = frozenset(exclude)
        self.stage_dir = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=str(final_dir)))
        self._open = True

    @property
    def is_open(self) -> bool:
        """Czy wynik wciąż czeka na ``commit()``/``discard()``."""
        return self._open

    def path_for(self, name: str) -> Path:
        """Ścieżka w katalogu tymczasowym odpowiadająca ``final_dir / name``."""
        return self.stage_dir / name

    def commit(self) -> None:
        """Przenosi pliki z katalogu tymczasowego do docelowego i sprząta. Idempotentne.

        Niczego nie usuwa z katalogu docelowego: pliki, których nie było w tym przebiegu,
        zostają nietknięte, a plik o tej samej nazwie i identycznej treści nie jest nawet
        zapisywany ponownie. Tylko plik o tej samej nazwie i INNEJ treści jest podmieniany
        (``os.replace``, atomowo) — inaczej zaakceptowany Markdown wskazywałby stary obraz.
        """
        if not self._open:
            return
        try:
            for source in sorted(self.stage_dir.rglob("*")):
                if not source.is_file():
                    continue
                relative = source.relative_to(self.stage_dir)
                if relative.as_posix() in self.exclude:
                    continue
                destination = self.final_dir / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.is_file() and filecmp.cmp(source, destination, shallow=False):
                    continue
                os.replace(source, destination)
        finally:
            self.discard()

    def discard(self) -> None:
        """Usuwa katalog tymczasowy (tylko własny). Idempotentne, nie rzuca wyjątków."""
        if not self._open:
            return
        self._open = False
        try:
            shutil.rmtree(self.stage_dir)
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning(f"Nie udało się usunąć katalogu tymczasowego {self.stage_dir}: {exc}")
