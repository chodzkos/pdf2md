"""Prawdziwe wykonanie zadania kolejki: konwersja przez ``pdf2md.core.Converter`` (E14).

``ConversionRunner`` to funkcja ``runner(job, ctx)`` dla :class:`pdf2md.service.Worker`::

    runner = ConversionRunner("/var/lib/pdf2md/wyniki")
    worker = Worker(store, runner, engine_of=runner.engine_key)

Zasady (ważne, bo zadania będą przychodzić z sieci — E15):

- **Opcje zadania to zamknięta lista:** ``engine`` (klucz z katalogu silników), ``lang``
  (język OCR, np. ``pol+eng``) i ``allow_empty`` (czy pusty wynik jest dopuszczalny). Każda
  inna opcja kończy zadanie błędem. Zadanie nie może więc wskazać polecenia, ścieżki wyniku,
  dostawcy LLM ani dowolnego parametru silnika.
- **Wynik zawsze w katalogu zadania:** ``<output_root>/<id zadania>/<nazwa wejścia>.md``
  (plus pliki towarzyszące silnika, np. obrazy). Identyfikator jest losowy i nadawany przez
  kolejkę, więc zadania nie nadpisują sobie wyników ani plików użytkownika.
- **Nic do chmury bez decyzji operatora:** wykonanie nigdy nie używa post-processingu LLM,
  a silnik ``scan-pipeline`` (który może wołać LLM z profilu) jest wyłączony, dopóki operator
  nie poda go jawnie w ``allowed_engines``. Silniki serwerowe (``vlm-endpoint``,
  ``paddleocr-vl``) łączą się wyłącznie z adresem z konfiguracji operatora.
- **Bez hasła do PDF:** opcje zadania leżą w bazie jawnym tekstem, więc hasło nie jest
  przyjmowane; zaszyfrowany PDF kończy zadanie czytelnym błędem.
- Historia konwersji użytkownika (GUI/CLI) nie jest uzupełniana.

Anulowanie jest sprawdzane przed startem silnika; w trakcie — tylko w silnikach, które
przyjmują ``should_cancel`` (silniki VLM, Marker i Scan Pipeline). Pozostałe kończą
bieżący dokument i zadanie zostaje ``DONE``.

Moduł nie importuje GUI ani CLI. Silniki i ``Converter`` są ładowane dopiero przy pierwszym
zadaniu, więc sam ``import pdf2md.service`` pozostaje lekki.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pdf2md.core.engine_catalog import ENGINE_CATALOG, catalog_key
from pdf2md.service.jobs import Job
from pdf2md.service.worker import JobCancelled, JobContext

if TYPE_CHECKING:
    from pdf2md.engines.base import ConversionEngine

__all__ = ["ALLOWED_OPTIONS", "ConversionRunner"]

#: Jedyne opcje zadania przyjmowane przez :class:`ConversionRunner`.
ALLOWED_OPTIONS: frozenset[str] = frozenset({"engine", "lang", "allow_empty"})

#: Silniki wyłączone, dopóki operator nie wymieni ich w ``allowed_engines``.
_OPT_IN_ENGINES: frozenset[str] = frozenset({"scan-pipeline"})

_START_PROGRESS = 0.05  # zadanie ruszyło; silniki nie raportują postępu stron


def _normalize(name: str) -> str:
    return name.lower().replace(" ", "").replace("-", "").replace("_", "")


def _registered_engines() -> list[ConversionEngine]:
    import pdf2md.engines  # noqa: F401 — rejestruje silniki
    from pdf2md.core.registry import engine_registry

    return engine_registry.get_all()


def _uses_ocr(engine: ConversionEngine) -> bool:
    """Czy silnik w bieżącej konfiguracji używa OCR.

    Wymaga ``supports_ocr``; adapter może to tylko zawęzić właściwością ``ocr_enabled``
    (Docling z ``docling_pipeline = vlm`` nie używa OCR). Odczyt może zgłosić wyjątek,
    np. przy błędnej konfiguracji.
    """
    return bool(engine.supports_ocr) and bool(getattr(engine, "ocr_enabled", True))


class ConversionRunner:
    """Wykonuje zadanie kolejki jako konwersję do Markdown — opis w dokumentacji modułu.

    Args:
        output_root: Katalog wyników; każde zadanie dostaje w nim własny podkatalog.
            Ścieżka względna jest zamieniana na bezwzględną od razu, w konstruktorze.
        default_engine: Silnik zadań bez opcji ``engine``; domyślnie ``default_engine``
            z konfiguracji pdf2md.
        default_lang: Język OCR zadań bez opcji ``lang``; domyślnie ``default_language``
            z konfiguracji pdf2md.
        allowed_engines: Klucze silników, których wolno użyć. Domyślnie wszystkie z katalogu
            poza ``scan-pipeline``.
        engines: Źródło obiektów silników (do testów); domyślnie rejestr pdf2md.
    """

    def __init__(
        self,
        output_root: str | Path,
        *,
        default_engine: str | None = None,
        default_lang: str | None = None,
        allowed_engines: Iterable[str] | None = None,
        engines: Callable[[], list[ConversionEngine]] | None = None,
    ) -> None:
        # Ścieżka względna znaczy katalog roboczy z chwili utworzenia obiektu, nie z chwili zadania.
        self.output_root = Path(output_root).absolute()
        self._default_engine = default_engine
        self._default_lang = default_lang
        if allowed_engines is None:
            self._allowed = frozenset(
                str(item["key"]) for item in ENGINE_CATALOG if item["key"] not in _OPT_IN_ENGINES
            )
        else:
            allowed: set[str] = set()
            for name in allowed_engines:
                key = catalog_key(name)
                if key is None:
                    raise ValueError(f"allowed_engines: nieznany silnik '{name}'.")
                allowed.add(key)
            self._allowed = frozenset(allowed)
        self._engines = engines if engines is not None else _registered_engines

    # ── opcje i silnik ────────────────────────────────────────────────────────────────────

    def validate_options(self, options: Mapping[str, Any]) -> None:
        """Zgłasza ``ValueError``, gdy opcje zadania wykraczają poza dozwoloną listę.

        Do użycia także przed ``JobStore.enqueue`` (np. w API), żeby odrzucić zadanie od razu.
        Wartości opcji nie trafiają do komunikatu błędu.
        """
        unknown = sorted(str(key) for key in options if key not in ALLOWED_OPTIONS)
        if unknown:
            raise ValueError(
                f"Nieobsługiwane opcje zadania: {', '.join(unknown)}. "
                f"Dozwolone: {', '.join(sorted(ALLOWED_OPTIONS))}."
            )
        for key in ("engine", "lang"):
            value = options.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"Opcja zadania '{key}' musi być niepustym napisem.")
        if not isinstance(options.get("allow_empty", False), bool):
            raise ValueError("Opcja zadania 'allow_empty' musi być wartością logiczną.")

    def _engine_name(self, job: Job) -> str:
        name = job.options.get("engine")
        if isinstance(name, str) and name.strip():
            return name.strip()
        if self._default_engine:
            return self._default_engine
        from pdf2md.core.config import get_settings

        return str(get_settings().default_engine)

    def engine_key(self, job: Job) -> str | None:
        """Silnik, którym zadanie zostanie wykonane: klucz katalogu albo podana nazwa.

        Dla ``Worker(engine_of=...)`` — na tej podstawie wykonawca ocenia, czy zadanie jest
        ciężkie. Nigdy nie zgłasza wyjątku; ``None`` znaczy „nie da się ustalić”.
        """
        try:
            name = self._engine_name(job)
        except Exception:
            return None
        return catalog_key(name) or name

    def _resolve_engine(self, job: Job) -> ConversionEngine:
        name = self._engine_name(job)
        key = catalog_key(name)
        if key is None:
            from pdf2md.core.retired_engines import retired_engine_notice

            notice = retired_engine_notice(name)
            raise ValueError(notice or f"Nieznany silnik '{name}'.")
        if key not in self._allowed:
            raise ValueError(
                f"Silnik '{key}' nie jest dozwolony w tej usłudze "
                f"(dozwolone: {', '.join(sorted(self._allowed))})."
            )
        display = next(str(item["name"]) for item in ENGINE_CATALOG if item["key"] == key)
        wanted = {_normalize(key), _normalize(display)}
        for engine in self._engines():
            if _normalize(engine.name) in wanted:
                return engine
        raise ValueError(f"Silnik '{key}' nie jest zarejestrowany w tej instalacji.")

    @property
    def allowed_engines(self) -> frozenset[str]:
        """Klucze silników, których wolno użyć w tej usłudze."""
        return self._allowed

    def describe_engines(self, only: Iterable[str] | None = None) -> list[dict[str, object]]:
        """Silniki z katalogu ze stanem w tej usłudze (dla API): dozwolony, dostępny, ciężki.

        ``only`` ogranicza wynik do podanych kluczy — dostępność pozostałych silników
        (np. serwerowych) nie jest wtedy w ogóle sprawdzana. ``ocr`` mówi, czy silnik
        w bieżącej konfiguracji używa OCR (zob. ``_uses_ocr``); wykonania zadań to nie zmienia.
        """
        registered = {_normalize(engine.name): engine for engine in self._engines()}
        wanted = None if only is None else frozenset(only)
        rows: list[dict[str, object]] = []
        for item in ENGINE_CATALOG:
            key, name = str(item["key"]), str(item["name"])
            if wanted is not None and key not in wanted:
                continue
            engine = registered.get(_normalize(key)) or registered.get(_normalize(name))
            try:
                available = engine is not None and bool(engine.is_available())
                ocr = _uses_ocr(engine) if engine is not None else bool(item["ocr"])
            except Exception:
                # Błąd sondy jednego silnika (także odczytu OCR) nie psuje opisu pozostałych.
                available, ocr = False, False
            rows.append(
                {
                    "key": key,
                    "name": name,
                    "available": available,
                    "allowed": key in self._allowed,
                    "heavy": bool(item["heavy"]),
                    "ocr": ocr,
                }
            )
        return rows

    def _lang(self, job: Job) -> str:
        lang = job.options.get("lang")
        if isinstance(lang, str) and lang.strip():
            return lang.strip()
        if self._default_lang:
            return self._default_lang
        from pdf2md.core.config import get_settings

        return str(get_settings().default_language)

    # ── wykonanie ─────────────────────────────────────────────────────────────────────────

    def job_dir(self, job_id: str) -> Path:
        """Katalog wyników zadania."""
        return self.output_root / job_id

    def __call__(self, job: Job, ctx: JobContext) -> list[Path]:
        self.validate_options(job.options)
        if not job.input_path.is_absolute():
            # Wiersz sprzed kotwiczenia ścieżek w ``enqueue``: nie wiadomo, w jakim katalogu
            # dodano zadanie, a katalog wykonawcy mógłby wskazać zupełnie inny plik.
            raise ValueError(
                "Ścieżka wejściowa zadania jest względna i nie wiadomo, względem jakiego "
                "katalogu ją podano. Dodaj zadanie ponownie."
            )
        engine = self._resolve_engine(job)
        ctx.raise_if_cancelled()

        from pdf2md.core.converter import Converter, empty_output_message
        from pdf2md.core.redaction import redact_text
        from pdf2md.engines.base import ConversionCancelled

        engine_kwargs: dict[str, object] = {}
        if engine.supports_ocr:
            engine_kwargs["lang"] = self._lang(job)
        if getattr(engine, "accepts_should_cancel", False) is True:
            engine_kwargs["should_cancel"] = ctx.should_cancel

        stem = job.input_path.stem.strip(". ") or "document"
        out_dir = self.job_dir(job.id)
        output = out_dir / f"{stem}.md"
        out_dir.mkdir(parents=True, exist_ok=True)
        ctx.report_progress(_START_PROGRESS)
        try:
            result = Converter().convert(
                str(job.input_path),
                engine,
                output_path=str(output),
                engine_kwargs=engine_kwargs,
                record_history=False,
                allow_empty=bool(job.options.get("allow_empty", False)),
            )
            if not output.is_file():
                # Converter nie zapisuje odrzuconego pustego wyniku — dla kolejki to błąd.
                reason = (
                    empty_output_message(engine.name)
                    if result.is_empty
                    else (f"Silnik '{engine.name}' nie zapisał wyniku.")
                )
                raise RuntimeError(reason)
        except ConversionCancelled as exc:
            self._remove_if_empty(out_dir)
            raise JobCancelled(str(exc)) from exc
        except Exception as exc:
            self._remove_if_empty(out_dir)
            raise RuntimeError(redact_text(str(exc)) or type(exc).__name__) from exc
        ctx.add_warnings(result.warnings)
        extras = sorted(path for path in out_dir.rglob("*") if path.is_file() and path != output)
        return [output, *extras]

    @staticmethod
    def _remove_if_empty(directory: Path) -> None:
        """Usuwa pusty katalog zadania; niepustego (częściowe pliki silnika) nie rusza."""
        with contextlib.suppress(OSError):
            directory.rmdir()
