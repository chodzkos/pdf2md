"""Orkiestrator konwersji — łączy silnik konwersji z opcjonalnym LLM."""

from __future__ import annotations

import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from loguru import logger

from pdf2md.core import history as conversion_history
from pdf2md.core.encryption import PdfPasswordError, decrypt_pdf, is_pdf_encrypted
from pdf2md.core.image_input import image_to_preprocessed_pdf
from pdf2md.core.input_types import is_image_input, is_supported_input
from pdf2md.core.redaction import redact_exception, redact_text, secret_scope
from pdf2md.core.staging import StagedOutput, atomic_write_text, commit_output
from pdf2md.engines.base import ConversionEngine, ConversionResult
from pdf2md.llm.base import LLMProvider

#: Kod błędu „silnik zwrócił pusty Markdown" — wspólny dla CLI (`--json`), GUI i historii.
EMPTY_OUTPUT_CODE = "empty_output"


class ConversionError(Exception):
    """Błąd podczas konwersji pliku PDF."""


class EngineFatalError(ConversionError):
    """Silnik zgłosił błąd krytyczny w ``result.metadata["error"]`` (np. HTTP 500 po
    stronie 1) — częściowy wynik nie jest zapisywany, także z ``allow_empty``."""


def empty_output_message(engine_name: str) -> str:
    """Komunikat błędu pustego wyniku (jedno źródło treści dla CLI, GUI i historii)."""
    return (
        f"Pusty wynik konwersji ({EMPTY_OUTPUT_CODE}): silnik '{engine_name}' nie zwrócił "
        "żadnego tekstu, wynik nie został zapisany. Skan bez warstwy tekstowej wymaga "
        "silnika z OCR."
    )


def error_code_for(exc: BaseException) -> str:
    """Mapuje wyjątek konwersji pojedynczego pliku na stabilny kod błędu (tryb `--json`)."""
    if isinstance(exc, EngineFatalError):
        return "engine_error"
    if isinstance(exc, ConversionError):
        return "conversion_error"
    if isinstance(exc, OSError):
        return "io_error"
    if isinstance(exc, RuntimeError):
        return "engine_error"
    return "internal_error"


def empty_output_warning(engine_name: str, *, allow_empty: bool) -> str:
    """Ostrzeżenie dopisywane do ``ConversionResult.warnings`` (prefiks = kod błędu)."""
    if allow_empty:
        return (
            f"{EMPTY_OUTPUT_CODE}: silnik '{engine_name}' zwrócił pusty Markdown "
            "(dopuszczony przez allow-empty)."
        )
    return (
        f"{EMPTY_OUTPUT_CODE}: silnik '{engine_name}' zwrócił pusty Markdown — "
        "wynik nie został zapisany."
    )


class Converter:
    """Orkiestrator: silnik konwersji → opcjonalny LLM → zapis pliku."""

    def convert(
        self,
        pdf_path: str,
        engine: ConversionEngine,
        llm: LLMProvider | None = None,
        output_path: str | None = None,
        llm_mode: str = "none",
        engine_kwargs: dict[str, object] | None = None,
        engine_options: dict[str, object] | None = None,
        record_history: bool = True,
        password: str | None = None,
        allow_empty: bool = False,
        defer_commit: bool = False,
    ) -> ConversionResult:
        """Konwertuje jeden plik PDF do Markdown.

        Args:
            pdf_path: Ścieżka do pliku PDF.
            engine: Silnik konwersji do użycia.
            llm: Opcjonalny dostawca LLM do post-processingu.
            output_path: Ścieżka wyjściowa pliku .md (None = nie zapisuj). Zapisuje ją
                wyłącznie Converter; silnik z ``supports_deferred_output`` dostaje ją też
                i przygotowuje pliki towarzyszące, publikowane razem z dokumentem — obok
                niej albo, dla Scan Pipeline z niepustym ``output_dir`` w ``engine_kwargs``,
                jako zestaw książki w tym katalogu (dokument wskazuje jego ilustracje;
                ``output_dir=None`` znaczy to samo co brak klucza).
            llm_mode: Tryb post-processingu LLM.
            engine_kwargs: Opcje specyficzne dla silnika konwersji.
            engine_options: Opcje przekazywane bezpośrednio do silnika konwersji.
            record_history: Czy zapisać wpis historii w tej warstwie.
            password: Hasło do zaszyfrowanego PDF (None = plik nieszyfrowany).
            allow_empty: Czy pusty Markdown jest wynikiem dopuszczalnym. Domyślnie nie:
                pusty wynik nie jest zapisywany do ``output_path``, a historia dostaje
                wpis błędu ``empty_output``.
            defer_commit: Wołający sam zapisze ostateczny dokument (CLI: eksport po
                konwersji). Zaakceptowany wynik silnika piszącego własne pliki (Docling)
                NIE jest wtedy publikowany: wraca otwarty w ``result.staged_output``
                i wołający MUSI go zakończyć — ``commit_output(staged, zapis)`` albo
                ``staged.discard()``. Bez znaczenia, gdy podano ``output_path``.

        Returns:
            Wynik konwersji z Markdown i metadanymi. Pusty Markdown (``result.is_empty``)
            niesie ostrzeżenie z prefiksem ``empty_output:`` w ``result.warnings`` —
            wyjątek nie jest rzucany, o potraktowaniu wyniku jako błędu decyduje wołający.

        Raises:
            ConversionError: Plik nie istnieje, silnik niedostępny albo złe/brak hasła.

        Hasło jest sekretem na czas całej konwersji: komunikaty wyjątków (także ich
        przyczyn), ostrzeżenia wyniku, wpis historii i dziennik są z niego oczyszczane,
        zanim opuszczą tę metodę (``pdf2md.core.redaction``).
        """
        with secret_scope([password]):
            return self._convert(
                pdf_path,
                engine,
                llm=llm,
                output_path=output_path,
                llm_mode=llm_mode,
                engine_kwargs=engine_kwargs,
                engine_options=engine_options,
                record_history=record_history,
                password=password,
                allow_empty=allow_empty,
                defer_commit=defer_commit,
            )

    def _convert(
        self,
        pdf_path: str,
        engine: ConversionEngine,
        *,
        llm: LLMProvider | None,
        output_path: str | None,
        llm_mode: str,
        engine_kwargs: dict[str, object] | None,
        engine_options: dict[str, object] | None,
        record_history: bool,
        password: str | None,
        allow_empty: bool,
        defer_commit: bool,
    ) -> ConversionResult:
        """Właściwa konwersja — wołana w zakresie sekretów otwartym przez ``convert``."""
        start = time.monotonic()
        staged: StagedOutput | None = None
        try:
            path = Path(pdf_path)
            if not path.exists():
                raise ConversionError(f"Plik nie istnieje: {pdf_path}")
            if not is_supported_input(path):
                raise ConversionError(
                    "Nieobsługiwany format wejściowy. Obsługiwane: PDF, JPG, PNG, TIFF."
                )
            input_is_image = is_image_input(path)
            if input_is_image and not engine.supports_ocr:
                raise ConversionError(
                    f"Wejście obrazowe wymaga silnika OCR, a '{engine.name}' go nie obsługuje."
                )
            if not engine.is_available():
                raise ConversionError(f"Silnik '{engine.name}' nie jest dostępny")

            logger.info(f"Konwertuję: {path.name} (silnik: {engine.name})")
            with ExitStack() as stack:
                effective_path = str(path)
                if input_is_image:
                    tmp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="pdf2md_img_"))
                    effective_path = str(image_to_preprocessed_pdf(path, tmp_dir))
                    logger.info(
                        f"Obraz wejściowy przygotowany jako tymczasowy PDF: {effective_path}"
                    )
                elif is_pdf_encrypted(path):
                    dec_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="pdf2md_dec_"))
                    try:
                        effective_path = str(decrypt_pdf(path, password or "", dec_dir))
                    except PdfPasswordError as exc:
                        raise ConversionError(str(exc)) from exc
                    logger.info(f"PDF odszyfrowany do tymczasowego pliku: {effective_path}")

                options = {**(engine_kwargs or {}), **(engine_options or {})}
                deferred = getattr(engine, "supports_deferred_output", False) is True
                if output_path is not None and (
                    engine.name.lower() in {"docling", "marker"} or deferred
                ):
                    # Silnik z zestawem (Scan Pipeline) zawsze dostaje cel dokumentu: pliki
                    # pomocnicze powstają obok niego (nie w CWD), a z jawnym ``output_dir``
                    # (book.md/EPUB/raport tam) dokument wskazuje ilustracje zestawu.
                    options.setdefault("output_path", output_path)
                if deferred and options.get("output_path"):
                    # Silnik, który sam pisze pliki (Docling), przygotowuje je w katalogu
                    # tymczasowym; zatwierdzamy je niżej, dopiero po akceptacji wyniku.
                    # Wymuszone (także wbrew engine_options i gdy ścieżkę podało tylko
                    # CLI): o zapisie decyduje ta warstwa, nie silnik.
                    options["defer_commit"] = True
                if getattr(engine, "accepts_allow_empty", False) is True:
                    # Silnik sam eksportuje wynik (Scan Pipeline) — musi znać decyzję,
                    # inaczej ostrzeżenie i zawartość dysku rozjechałyby się z allow_empty.
                    # Parametr Convertera wygrywa ze sprzecznym engine_options.
                    options["allow_empty"] = allow_empty
                result = engine.convert(effective_path, **options)
                staged = result.staged_output
            fatal_error = result.metadata.get("error")
            if fatal_error:
                # Przed LLM, obsługą pustego wyniku i zapisem: plik docelowy nietknięty,
                # zestaw silnika (staged) sprząta `finally`, wpis historii — `except`.
                raise EngineFatalError(str(fatal_error))
            result.warnings = [redact_text(warning) for warning in result.warnings]
            result.conversion_time = time.monotonic() - start
            if input_is_image:
                result.metadata.setdefault("source", str(path))
                result.metadata["input_type"] = "image"

            if llm is not None and result.is_empty:
                # Pustego wyniku silnika NIE wysyłamy do LLM: model „poprawiający" pustkę
                # mógłby wymyślić treść i zamaskować błąd empty_output.
                logger.warning(f"Pomijam post-processing LLM — pusty wynik silnika: {path.name}")
            elif llm is not None:
                logger.info(f"Post-processing LLM: {llm.name}")
                llm_result = llm.postprocess(result.markdown, mode=llm_mode)
                result.markdown = llm_result.text

            rejected_empty = result.is_empty and not allow_empty
            if result.is_empty:
                prefix = f"{EMPTY_OUTPUT_CODE}:"
                if not any(warning.startswith(prefix) for warning in result.warnings):
                    result.warnings.append(
                        empty_output_warning(engine.name, allow_empty=allow_empty)
                    )
                logger.warning(f"Pusty wynik konwersji: {path.name} (silnik: {engine.name})")

            hand_over = False
            if rejected_empty:
                if staged is not None:
                    staged.discard()  # odrzucony → katalog tymczasowy znika bez śladu
            elif output_path is not None:
                # Jedyny zapis pliku docelowego (silnik go nie dotyka), atomowy — razem
                # z obrazami silnika jako jeden zestaw (błąd zapisu wycofuje obrazy).
                final_markdown = result.markdown
                out = commit_output(staged, lambda: atomic_write_text(output_path, final_markdown))
                logger.info(f"Zapisano: {out}")
            elif staged is not None:
                if defer_commit:
                    hand_over = True  # dokument zapisze wołający — on zatwierdza zestaw
                else:
                    staged.commit()  # brak dokumentu do zapisania: same obrazy
            if not hand_over:
                result.staged_output = None

            duration = time.monotonic() - start
            if record_history:
                self._record_history(
                    pdf_path=pdf_path,
                    engine=engine,
                    llm=llm,
                    llm_mode=llm_mode,
                    output_path=output_path,
                    status="error" if rejected_empty else "ok",
                    duration_s=duration,
                    error_msg=empty_output_message(engine.name) if rejected_empty else None,
                )
            logger.info(f"Gotowe: {path.name} — {result.pages} str., {result.conversion_time:.1f}s")
            if hand_over:
                staged = None  # od teraz za zestaw odpowiada wołający
            return result
        except Exception as exc:
            # Najpierw oczyść wyjątek (w miejscu, razem z przyczynami) — dopiero potem
            # trafia do historii, dziennika i do wołającego (CLI, GUI, compare, API).
            redact_exception(exc)
            if record_history:
                self._record_history(
                    pdf_path=pdf_path,
                    engine=engine,
                    llm=llm,
                    llm_mode=llm_mode,
                    output_path=output_path,
                    status="error",
                    duration_s=time.monotonic() - start,
                    error_msg=redact_text(str(exc)),
                )
            raise
        finally:
            if staged is not None:
                staged.discard()  # po commit() nic nie robi; po błędzie sprząta

    def convert_batch(
        self,
        pdf_paths: list[str],
        engine: ConversionEngine,
        llm: LLMProvider | None = None,
        output_dir: str | None = None,
        llm_mode: str = "none",
        allow_empty: bool = False,
    ) -> list[ConversionResult]:
        """Konwertuje wiele plików PDF.

        Args:
            pdf_paths: Lista ścieżek do plików PDF.
            engine: Silnik konwersji.
            llm: Opcjonalny dostawca LLM.
            output_dir: Katalog wyjściowy dla plików .md (None = nie zapisuj, zwróć wynik tylko w pamięci).
            llm_mode: Tryb post-processingu LLM.
            allow_empty: Czy pusty Markdown wolno zapisać (zob. ``convert``).

        Returns:
            Lista wyników (w kolejności wejściowej). Wynik pusty ma ostrzeżenie
            ``empty_output:`` w ``warnings`` i — bez ``allow_empty`` — nie jest zapisywany.
        """
        results: list[ConversionResult] = []
        for pdf_path in pdf_paths:
            out: str | None = None
            if output_dir is not None:
                stem = Path(pdf_path).stem
                out = str(Path(output_dir) / f"{stem}.md")
            try:
                result = self.convert(
                    pdf_path,
                    engine,
                    llm,
                    output_path=out,
                    llm_mode=llm_mode,
                    allow_empty=allow_empty,
                )
            except ConversionError as exc:
                # `exc` jest już oczyszczony z hasła przez convert(); redact_text domyka
                # sekrety zakresu wołającego (np. klucze API zarejestrowane przez CLI).
                message = redact_text(str(exc))
                logger.error(f"Błąd przy {pdf_path}: {message}")
                result = ConversionResult(
                    markdown="",
                    engine_used=engine.name,
                    pages=0,
                    warnings=[message],
                )
            results.append(result)
        return results

    def _record_history(
        self,
        *,
        pdf_path: str,
        engine: ConversionEngine,
        llm: LLMProvider | None,
        llm_mode: str,
        output_path: str | None,
        status: conversion_history.HistoryStatus,
        duration_s: float,
        error_msg: str | None = None,
    ) -> None:
        conversion_history.record_safely(
            input_path=pdf_path,
            engine=engine.name,
            llm_provider=llm.name if llm is not None else "none",
            llm_mode=llm_mode,
            output_path=output_path,
            status=status,
            duration_s=duration_s,
            error_msg=error_msg,
        )
