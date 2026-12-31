"""Silnik Scan Pipeline (premium) — pełny przepływ skanu książki do EPUB/Markdown.

Orkiestruje: preprocessing → VLM-OCR → (unload VLM) → korekta LLM → walidacja → składanie →
eksport. WYMUSZA sekwencję VRAM: cały OCR z załadowanym modelem wizyjnym, potem
``unload_model()``, dopiero potem korekta LLM (oba modele nigdy naraz — patrz Etap 12/13).

Wybór silnika OCR i dostawcy korekty (E03):

- silnik OCR: wyłącznie po kluczu katalogu (``ocr.engine``/``ocr.primary``, potem
  ``ocr.secondary``), na końcu silnik zapasowy Marker (dodatek ``marker``, do E12 była nim
  Surya 0.17); nieznana nazwa → ``ProfileError``;
- korekta LLM: sterowana sekcją ``llm_cleanup`` profilu albo jawnym ``llm_provider``; dostawca
  niedostępny → brak korekty z ostrzeżeniem. Nigdy nie jest brany „pierwszy dostępny" dostawca,
  więc dostawca chmurowy działa tylko wtedy, gdy profil albo flaga wskazuje go wprost.

Ciężkie zależności pozostają leniwe (silniki VLM/scan importują je dopiero w metodach).
"""

from __future__ import annotations

import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from loguru import logger

from pdf2md.engines.base import ConversionCancelled, ConversionEngine, ConversionResult

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pdf2md.scan.assembly import Chapter
    from pdf2md.scan.correction import CorrectionUsage

#: Plik strony zapisany przez silnik OCR: ``page_0007.md`` → strona 7 PDF-a źródłowego.
_PAGE_FILE_RE = re.compile(r"page_(\d+)\.md")


class ScanPipelineEngine(ConversionEngine):
    """Premium pipeline dla skanowanych książek (VLM-OCR + korekta + składanie + EPUB)."""

    name = "Scan Pipeline (premium)"
    accepts_should_cancel = True
    description = "Skan książki → preprocessing, VLM-OCR, korekta LLM, składanie, EPUB"
    supports_ocr = True
    supports_llm = True
    #: GPU zależy od silnika OCR z profilu; zapasowy Marker (tryb fast) działa na CPU.
    requires_gpu = False
    accepts_allow_empty = True
    #: Silnik przyjmuje ``profile``/``llm_provider``/``llm_model`` i sam steruje korektą LLM —
    #: wołający (CLI/GUI) nie uruchamia dla niego generycznego post-processingu.
    accepts_scan_profile = True
    #: Z ``output_path`` (``convert``) ilustracje czekają w ``ConversionResult.staged_output``
    #: na zapis dokumentu przez wołającego — patrz ``_run_pipeline``.
    supports_deferred_output = True

    def is_available(self) -> bool:
        """Dostępny, gdy dostępny jest dowolny silnik OCR, którego pipeline może użyć.

        Bez profilu nie wiadomo, który silnik zostanie wskazany, więc liczy się każdy silnik
        OCR z katalogu (w tym zapasowy Marker). Dla konkretnego profilu: ``is_available_for``.
        """
        from pdf2md.scan.profiles import scan_ocr_engine_keys

        return any(self._ocr_key_available(key) for key in scan_ocr_engine_keys())

    def is_available_for(self, profile: Mapping[str, object] | None) -> bool:
        """Dostępny dla profilu: dowolny silnik OCR z profilu albo zapasowy (Marker).

        Nieznana nazwa silnika w profilu → ``ProfileError`` z listą poprawnych kluczy.
        """
        return any(self._ocr_key_available(key) for key in self._candidate_ocr_keys(profile or {}))

    def planned_llm_provider(
        self, profile: Mapping[str, object] | None, llm_provider: object = None
    ) -> str | None:
        """Nazwa dostawcy korekty WSKAZANEGO przez profil/flagę — bez kontaktu z dostawcą.

        Do planu (``--dry-run``): nie sprawdza dostępności ani nie wiąże modelu, więc nie
        otwiera żadnego połączenia. ``None`` = korekta wyłączona (``none``, ``enabled: false``,
        brak profilu). Faktycznie użytego dostawcę podaje ``metadata["llm_provider"]`` wyniku
        (``None``, gdy korekta została pominięta albo żadna strona nie trafiła do LLM).
        """
        if llm_provider is not None and not isinstance(llm_provider, str):
            return str(getattr(llm_provider, "name", llm_provider))
        key = self._requested_llm_key(llm_provider, profile or {})
        if key is None:
            return None
        provider = self._provider_for_key(key)
        return str(provider.name) if provider is not None else key

    def convert(self, pdf_path: str, **kwargs: object) -> ConversionResult:
        """Uruchamia pełny pipeline i zwraca ConversionResult (ścieżki w metadata).

        Opcjonalne ``llm_usage`` (``CorrectionUsage``) to stan korekty TEJ konwersji należący
        do wołającego: po pierwszym faktycznym wywołaniu LLM zawiera nazwę dostawcy — także
        wtedy, gdy ``convert()`` kończy się wyjątkiem i metadanych wyniku nie ma.
        """
        from pdf2md.scan.correction import CorrectionUsage
        from pdf2md.scan.preprocessing import DPI_OLD_BOOKS, cleanup_work_dir

        start = time.monotonic()
        usage = cast("CorrectionUsage | None", kwargs.pop("llm_usage", None)) or CorrectionUsage()
        from pdf2md.scan.profiles import unsupported_profile_settings, validate_scan_profile

        profile = cast("dict[str, object]", kwargs.pop("profile", None) or {})
        # Nazwy z profilu sprawdzamy, zanim powstanie katalog wyjściowy i ruszy OCR.
        validate_scan_profile(profile)
        warnings: list[str] = []
        unsupported = unsupported_profile_settings(profile)
        if unsupported:
            self._warn(
                warnings,
                "unsupported_profile_settings: profil ustawia sekcje/pola, których Scan "
                f"Pipeline jeszcze nie obsługuje (zignorowane): {', '.join(unsupported)}. "
                "Zob. docs/SCAN_PROFILES.md.",
            )
        ocr_engine = self._select_ocr_engine(kwargs.pop("ocr_engine", None), profile, warnings)
        llm_provider = self._select_llm_provider(
            kwargs.pop("llm_provider", None), profile, kwargs.pop("llm_model", None), warnings
        )

        dpi = int(cast(Any, profile.get("dpi", DPI_OLD_BOOKS)))
        batch_size = int(cast(Any, profile.get("batch_size", 20)))
        keep_work = bool(kwargs.pop("keep_work", False))
        allow_empty = bool(kwargs.pop("allow_empty", False))
        should_cancel = cast("Callable[[], bool] | None", kwargs.pop("should_cancel", None))

        # ``output_dir`` (``scan``, GUI z profilem): zestaw książki w tym katalogu; puste
        # albo ``None`` znaczy to samo co brak. Bez niego, z ``output_path`` (``convert``):
        # jeden dokument z ilustracjami obok — katalog roboczy nigdy nie trafia wtedy do CWD.
        # Dokument zapisuje wołający (``defer_commit``) albo ten silnik.
        output_dir = kwargs.pop("output_dir", None)
        output_path = kwargs.pop("output_path", None)
        defer_commit = bool(kwargs.pop("defer_commit", False))
        document_path = Path(str(output_path)) if output_path else None
        book_set = bool(output_dir) or document_path is None
        if output_dir:
            out_base = Path(str(output_dir))
        else:
            out_base = document_path.parent if document_path is not None else Path.cwd()
        out_base.mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix="pdf2md_scanpipe_", dir=str(out_base)))
        try:
            return self._run_pipeline(
                pdf_path,
                work_dir,
                out_base=out_base,
                book_set=book_set,
                document_path=document_path,
                defer_commit=defer_commit,
                ocr_engine=ocr_engine,
                llm_provider=llm_provider,
                usage=usage,
                profile=profile,
                warnings=warnings,
                dpi=dpi,
                batch_size=batch_size,
                keep_work=keep_work,
                allow_empty=allow_empty,
                should_cancel=should_cancel,
                start=start,
                kwargs=kwargs,
            )
        except BaseException:
            # Anulowanie (ConversionCancelled) albo błąd na dowolnym etapie: katalog roboczy
            # znika, chyba że --keep-work. Poprzednie wyniki chroni publikacja zestawem.
            if keep_work:
                logger.info(f"ScanPipeline: zachowuję katalog roboczy (--keep-work): {work_dir}")
            else:
                cleanup_work_dir(str(work_dir))
            raise

    def _run_pipeline(
        self,
        pdf_path: str,
        work_dir: Path,
        *,
        out_base: Path,
        book_set: bool,
        document_path: Path | None,
        defer_commit: bool,
        ocr_engine: ConversionEngine,
        llm_provider: Any,
        usage: CorrectionUsage,
        profile: dict[str, object],
        warnings: list[str],
        dpi: int,
        batch_size: int,
        keep_work: bool,
        allow_empty: bool,
        should_cancel: Callable[[], bool] | None,
        start: float,
        kwargs: dict[str, object],
    ) -> ConversionResult:
        """OCR → korekta → walidacja → składanie → eksport w istniejącym ``work_dir``.

        Bez ``book_set`` (``convert``) wynikiem jest jeden dokument ``document_path``: bez
        book.md, EPUB-u i raportu, ilustracje w zestawie ``StagedOutput`` obok dokumentu.
        Z ``book_set`` (``scan``, GUI, jawne ``output_dir``) book.md, raport, EPUB i ilustracje
        powstają w ``out_base`` jako zestaw publikowany naraz — błąd publikacji wycofuje
        wszystko, więc poprzedni wynik zostaje bajt w bajt. Gdy podano też ``document_path``,
        dokument dostaje Markdown książki z odnośnikami ilustracji wskazującymi pliki zestawu
        i jest zatwierdzany razem z nim (``commit_output``).
        """
        from pdf2md.scan.preprocessing import cleanup_work_dir

        # --- 1. OCR (VLM załadowany) → md_pages; VLMEngine.convert robi unload w finally ---
        logger.info(f"ScanPipeline: OCR silnikiem {getattr(ocr_engine, 'name', ocr_engine)}")
        ocr_result = ocr_engine.convert(
            pdf_path,
            output_dir=str(work_dir),
            dpi=dpi,
            batch_size=batch_size,
            should_cancel=should_cancel,
        )
        # Błąd krytyczny silnika OCR (np. HTTP 500 po stronie 1): częściowe md_pages nie
        # mogą trafić do eksportu — istniejące book.md/EPUB/raport zostają nietknięte,
        # także z allow_empty. Strony odrzucone przez strażnika (``failed_pages``) to
        # osobny, odzyskiwalny przypadek i idą dalej z ostrzeżeniami.
        fatal_error = ocr_result.metadata.get("error")
        if fatal_error:
            # Katalog roboczy sprząta (albo zachowuje przy --keep-work) `convert`.
            from pdf2md.core.converter import ConversionError

            raise ConversionError(f"ScanPipeline: błąd silnika OCR — {fatal_error}")
        # Jawna lista stron silnika (np. LiteParse) ma pierwszeństwo: granice z tego przebiegu,
        # bez zgadywania po separatorze i bez plików md_pages (korekta wtedy w pamięci).
        md_pages_dir: Path | None
        # Numery stron ŹRÓDŁA dla kolejnych pozycji ``ocr_pages`` (raport jakości); ``None``
        # — pozycja na liście jest numerem strony (lista jawna zachowuje puste strony).
        page_numbers: list[int] | None = None
        if ocr_result.page_markdowns is not None:
            ocr_pages = list(ocr_result.page_markdowns)
            md_pages_dir = None
        else:
            md_pages_dir = work_dir / "md_pages"
            page_files = sorted(md_pages_dir.glob("*.md"))
            if page_files:
                ocr_pages = [p.read_text(encoding="utf-8") for p in page_files]
                page_numbers = self._page_file_numbers(page_files)
            elif self._all_source_pages_rejected(ocr_result):
                # Silnik odrzucił KAŻDĄ stronę źródła: nie ma ani jednej przyjętej strony,
                # więc podział pustego zbiorczego Markdownu nie może wymyślać „strony 1".
                ocr_pages = []
            else:
                ocr_pages = ocr_result.markdown.split("\n\n---\n\n")
        # Ostrzeżenia silnika OCR (numery stron, strony pominięte) trafiają do wyniku raz —
        # silnik już je zalogował, więc bez ponownego logowania.
        for message in ocr_result.warnings:
            if message not in warnings:
                warnings.append(message)
        # Strony ŹRÓDŁA wg silnika OCR; md_pages nie zawiera stron pominiętych.
        source_pages = ocr_result.pages or len(ocr_pages)
        ocr_info = self._ocr_metadata(ocr_engine, ocr_result)
        failed_pages = list(cast("list[int]", ocr_result.metadata.get("failed_pages") or []))
        if page_numbers is None and failed_pages:
            # Bez plików stron: numery to strony źródła bez odrzuconych — tylko gdy liczba
            # się zgadza, inaczej zostaje numeracja po pozycji.
            skipped = set(failed_pages)
            kept = [n for n in range(1, source_pages + 1) if n not in skipped]
            if len(kept) == len(ocr_pages):
                page_numbers = kept

        # --- 2. Guard VRAM + sprawdzenie anulowania przed kosztowną korektą LLM ---
        from pdf2md.scan.correction import log_free_vram

        if should_cancel is not None and should_cancel():
            raise ConversionCancelled("ScanPipeline: anulowano po fazie OCR (przed korektą LLM)")
        log_free_vram("ScanPipeline: po unload VLM, przed korektą")

        # --- 3. Korekta LLM (tylko dostawcą wskazanym przez profil/flagę) ---
        pages = self._correct_pages(
            ocr_pages,
            md_pages_dir,
            work_dir,
            llm_provider,
            usage,
            page_numbers=page_numbers,
            warnings=warnings,
        )
        # Faktycznie użyty dostawca korekty — do `--json`. ``None``, gdy korekta była wyłączona
        # albo pominięta, także gdy żadna strona nie trafiła do LLM (same puste strony).
        llm_used = usage.provider

        # --- 4. Walidacja jakości ---
        validation_results = self._validate_pages(pages, page_numbers)

        # --- 5. Składanie ---
        chapters = self._assemble(pages)

        # --- 5a. Pusty wynik (E02): bez allow_empty NIC nie eksportujemy — istniejące
        # book.md/book.epub/report.html z poprzedniego przebiegu zostają nietknięte. ---
        from pdf2md.core.converter import empty_output_warning
        from pdf2md.core.staging import StagedOutput, atomic_write_text, commit_output
        from pdf2md.scan.export import (
            collect_local_images,
            document_images_dir,
            export_epub,
            export_markdown,
            export_quality_report,
            rebase_images,
            relocate_images,
            render_markdown,
            stage_images,
        )

        book_markdown = render_markdown(chapters)
        book_is_empty = not book_markdown.strip()
        if book_is_empty and not allow_empty:
            logger.warning("ScanPipeline: pusty wynik — pomijam eksport (book.md/EPUB/raport)")
            if keep_work:
                logger.info(f"ScanPipeline: zachowuję katalog roboczy (--keep-work): {work_dir}")
            else:
                cleanup_work_dir(str(work_dir))
            empty_result = ConversionResult(
                markdown="",
                engine_used=self.name,
                pages=source_pages,
                warnings=[empty_output_warning(self.name, allow_empty=False), *warnings],
                metadata={
                    "source": str(pdf_path),
                    "book_md_path": "",
                    "epub_path": "",
                    "report_path": "",
                    "chapters": len(chapters),
                    "work_dir": str(work_dir) if keep_work else "",
                    "llm_provider": llm_used,
                    "failed_pages": failed_pages,
                    "ocr": ocr_info,
                },
            )
            empty_result.conversion_time = time.monotonic() - start
            return empty_result

        # --- 6. Eksport ---

        output_cfg = cast("dict[str, object]", profile.get("output") or {})
        want_epub = bool(output_cfg.get("epub", True))
        want_report = bool(output_cfg.get("quality_report") or output_cfg.get("html_report", True))

        metadata = self._book_metadata(pdf_path, chapters, kwargs)
        # Ilustracje silnika OCR (np. Marker: work/images/*.png) — tylko odnośniki względne
        # wewnątrz katalogu roboczego; kopiowane do zestawu (``scan``: pod tym samym celem,
        # ``convert``: do ``<nazwa>_images/``), zanim katalog roboczy zostanie usunięty.
        book_images = collect_local_images(book_markdown, work_dir)
        staged_output: StagedOutput | None = None
        book_md = report = epub_path = ""
        epub_ok = False
        if document_path is not None and not book_set:
            # `convert`: jedynym dokumentem jest `output_path` — book.md/EPUB/raport nie
            # powstają (inaczej dwóch pisarzy i obce pliki obok wyniku). Ilustracje czekają
            # w zestawie i wchodzą razem z dokumentem (commit_output) — w katalogu
            # `<nazwa>_images/` pod nazwami z treści, więc inny dokument w tym samym
            # katalogu (także ten sam stem z innym rozszerzeniem) ich nie nadpisze.
            markdown, document_images = relocate_images(
                book_markdown, book_images, document_images_dir(document_path)
            )
            staged = StagedOutput(document_path.parent, exclude=(document_path.name,))
            try:
                stage_images(document_images, staged)
                if defer_commit:
                    staged_output = staged
                else:
                    target, text = document_path, markdown
                    commit_output(staged, lambda: atomic_write_text(target, text))
                    book_md = str(document_path)
            except BaseException:
                staged.discard()
                raise
            build_ok = True
        else:
            # `scan`/GUI: book.md, raport, EPUB i ilustracje jako jeden zestaw — publikacja
            # naraz, a jej błąd (np. plik `images`, katalog pod nazwą ilustracji) wycofuje
            # wszystko: poprzednie wyniki i pliki towarzyszące zostają bajt w bajt.
            staged = StagedOutput(out_base)
            try:
                staged_md = Path(export_markdown(chapters, staged.path_for("book.md")))
                stage_images(book_images, staged)
                if want_report:
                    export_quality_report(validation_results, staged.path_for("report.html"))
                    report = str(out_base / "report.html")
                if want_epub:
                    try:
                        epub_images = {ref: path.read_bytes() for ref, path in book_images.items()}
                        export_epub(chapters, metadata, staged.path_for("book.epub"), epub_images)
                        epub_path = str(out_base / "book.epub")
                        epub_ok = True
                    except OSError:
                        # Błąd zapisu EPUB-u przerywa cały zestaw: nic nie jest publikowane,
                        # poprzednie wyniki zostają, a `scan` kończy się `io_error`.
                        raise
                    except Exception as exc:
                        # Jak dotąd: brak/awaria opcjonalnego ebooklib nie blokuje book.md
                        # i raportu; katalog roboczy zostaje (build_ok=False).
                        logger.error(f"ScanPipeline: budowa EPUB nie powiodła się: {exc}")
                        staged.path_for("book.epub").unlink(missing_ok=True)
                markdown = staged_md.read_text(encoding="utf-8")
                if document_path is None:
                    staged.commit()
                else:
                    # Jawne `output_dir` i `output_path`: dokument poza katalogiem zestawu
                    # wskazuje ilustracje zestawu (w tym samym katalogu odnośniki bez zmian)
                    # i wchodzi razem z zestawem — błąd jego zapisu wycofuje publikację.
                    markdown = rebase_images(markdown, book_images, out_base, document_path.parent)
                    if defer_commit:
                        staged_output = staged
                    else:
                        target, text = document_path, markdown
                        commit_output(staged, lambda: atomic_write_text(target, text))
            except BaseException:
                staged.discard()
                raise
            book_md = str(out_base / "book.md")
            build_ok = epub_ok or not want_epub

        # --- 7. Sprzątanie work/ po udanym buildzie (EPUB lub MD gdy EPUB wyłączony) ---
        if build_ok and not keep_work:
            cleanup_work_dir(str(work_dir))
        elif keep_work:
            logger.info(f"ScanPipeline: zachowuję katalog roboczy (--keep-work): {work_dir}")

        result = ConversionResult(
            markdown=markdown,
            engine_used=self.name,
            pages=source_pages,
            warnings=list(warnings),
            staged_output=staged_output,
            metadata={
                "source": str(pdf_path),
                "book_md_path": book_md,
                "epub_path": epub_path,
                "report_path": report,
                "chapters": len(chapters),
                "work_dir": str(work_dir) if keep_work else "",
                "llm_provider": llm_used,
                "failed_pages": failed_pages,
                "ocr": ocr_info,
            },
        )
        if book_is_empty:
            result.warnings.append(empty_output_warning(self.name, allow_empty=True))
        result.conversion_time = time.monotonic() - start
        return result

    # ------------------------------------------------------------------
    # Pomocnicze
    # ------------------------------------------------------------------

    @staticmethod
    def _warn(warnings: list[str], message: str) -> None:
        """Ostrzeżenie do dziennika i do ``ConversionResult.warnings`` (widoczne w ``--json``)."""
        logger.warning(f"ScanPipeline: {message}")
        warnings.append(message)

    def _default_ocr_engine(self) -> ConversionEngine:
        """Silnik zapasowy (Marker) — z rejestru, a poza nim świeża instancja."""
        from pdf2md.scan.profiles import FALLBACK_OCR_ENGINE

        registered = self._engine_for_key(FALLBACK_OCR_ENGINE)
        if registered is not None:
            return registered
        from pdf2md.engines.marker_engine import MarkerEngine

        return MarkerEngine()

    def _engine_for_key(self, key: str) -> ConversionEngine | None:
        """Zarejestrowany silnik dla klucza katalogu (dokładna nazwa z katalogu, bez prefiksów)."""
        import pdf2md.engines  # noqa: F401  — populuje engine_registry
        from pdf2md.core.engine_catalog import ENGINE_CATALOG
        from pdf2md.core.registry import engine_registry

        for item in ENGINE_CATALOG:
            if item["key"] == key:
                engine = engine_registry.get_by_name(str(item["name"]))
                return None if isinstance(engine, ScanPipelineEngine) else engine
        return None

    def _ocr_engine_for_key(self, key: str) -> ConversionEngine | None:
        from pdf2md.scan.profiles import FALLBACK_OCR_ENGINE

        if key == FALLBACK_OCR_ENGINE:
            return self._default_ocr_engine()
        return self._engine_for_key(key)

    def _ocr_key_available(self, key: str) -> bool:
        engine = self._ocr_engine_for_key(key)
        return engine is not None and bool(engine.is_available())

    def _candidate_ocr_keys(self, profile: Mapping[str, object]) -> list[str]:
        """Klucze katalogu w kolejności prób: silniki z profilu, na końcu zapasowy."""
        from pdf2md.scan.profiles import (
            FALLBACK_OCR_ENGINE,
            profile_ocr_engine_names,
            resolve_ocr_engine_key,
        )

        keys: list[str] = []
        for name in profile_ocr_engine_names(profile):
            key = resolve_ocr_engine_key(name)
            if key not in keys:
                keys.append(key)
        if FALLBACK_OCR_ENGINE not in keys:
            keys.append(FALLBACK_OCR_ENGINE)
        return keys

    def _select_ocr_engine(
        self, explicit: object, profile: dict[str, object], warnings: list[str]
    ) -> ConversionEngine:
        """Silnik OCR: jawny obiekt → silniki z profilu (po kluczu katalogu) → zapasowy Marker.

        Nieznana nazwa → ``ProfileError``; żaden kandydat niedostępny → ``RuntimeError``.
        """
        if explicit is not None:
            return cast(ConversionEngine, explicit)
        from pdf2md.scan.profiles import ocr_engine_alias_target, profile_ocr_engine_names

        for name in profile_ocr_engine_names(profile):
            target = ocr_engine_alias_target(name)
            if target is not None:
                self._warn(
                    warnings,
                    f"nazwa silnika OCR '{name}' w profilu to przestarzały alias — użyj "
                    f"'{target}' (alias działa do wydania 2.0 włącznie).",
                )
        keys = self._candidate_ocr_keys(profile)
        for index, key in enumerate(keys):
            engine = self._ocr_engine_for_key(key)
            if engine is None or not engine.is_available():
                continue
            if index > 0:
                self._warn(
                    warnings,
                    f"silnik OCR z profilu niedostępny ({', '.join(keys[:index])}) — "
                    f"używam '{key}'.",
                )
            return engine
        raise RuntimeError(
            "Scan Pipeline: żaden silnik OCR nie jest dostępny "
            f"(sprawdzono: {', '.join(keys)}). Zob. `pdf2md doctor` i docs/SCAN_PROFILES.md."
        )

    def _provider_for_key(self, key: str) -> Any:
        """Zarejestrowany dostawca LLM dla klucza (``ollama``/``local``/``openai``/…)."""
        # Import rejestru dostawców (populuje llm_registry) — gdy silnik użyty standalone,
        # poza CLI/GUI, które robią to w _startup.
        import pdf2md.llm  # noqa: F401
        from pdf2md.core.registry import llm_registry
        from pdf2md.llm._metadata import provider_key_of

        for candidate in llm_registry.get_all():
            if provider_key_of(candidate) == key:
                return candidate
        return None

    @staticmethod
    def _requested_llm_key(explicit: object, profile: Mapping[str, object]) -> str | None:
        """Klucz dostawcy wskazanego nazwą: flaga wygrywa z ``llm_cleanup``; ``None`` = brak.

        Czysta decyzja z danych wejściowych — nie dotyka rejestru ani dostawcy. Nieznana
        nazwa → ``ProfileError``; ``"none"`` wyłącza korektę niezależnie od profilu.
        """
        from pdf2md.scan.profiles import resolve_llm_provider_key

        requested = explicit.strip().lower() if isinstance(explicit, str) else ""
        if requested == "none":
            return None
        if requested:
            return resolve_llm_provider_key(requested)
        cleanup = profile.get("llm_cleanup")
        if not isinstance(cleanup, dict) or not cleanup.get("enabled"):
            return None
        return resolve_llm_provider_key(str(cleanup.get("provider") or "ollama"))

    def _select_llm_provider(
        self,
        explicit: object,
        profile: dict[str, object],
        model: object,
        warnings: list[str],
    ) -> Any:
        """Dostawca korekty: jawny (obiekt albo nazwa z flagi) → ``llm_cleanup`` profilu → brak.

        Nigdy nie wybiera innego dostawcy niż wskazany: nieznana nazwa → ``ProfileError``,
        dostawca niedostępny → ``None`` (brak korekty) z ostrzeżeniem. ``"none"`` wyłącza
        korektę niezależnie od profilu.
        """
        from pdf2md.scan.profiles import resolve_llm_provider_key

        cleanup = cast("dict[str, object]", profile.get("llm_cleanup") or {})
        profile_enabled = bool(cleanup.get("enabled"))
        profile_name = str(cleanup.get("provider") or "ollama")
        bound_model = str(model) if model else ""

        if explicit is not None and not isinstance(explicit, str):
            provider: Any = explicit
            label = str(getattr(provider, "name", provider))
        else:
            requested_key = self._requested_llm_key(explicit, profile)
            if requested_key is None:
                logger.info("ScanPipeline: korekta LLM wyłączona (flaga/llm_cleanup) — surowy OCR")
                return None
            key = requested_key
            label = key
            provider = self._provider_for_key(key)
            if provider is None:
                self._warn(
                    warnings,
                    f"dostawca LLM '{label}' nie jest zarejestrowany — pomijam korektę "
                    "(surowy OCR); inny dostawca nie jest używany.",
                )
                return None
            # Model z profilu dotyczy dostawcy z profilu — nie przenosimy go na innego.
            if (
                not bound_model
                and profile_enabled
                and resolve_llm_provider_key(profile_name) == key
            ):
                bound_model = str(cleanup.get("model") or "")

        # Najpierw model, potem dostępność: dostawca `local` bez modelu w configu jest gotowy
        # dopiero z modelem z profilu/flagi (bind_model zwraca kopię — singleton nietknięty).
        bind_model = getattr(provider, "bind_model", None)
        if bound_model and callable(bind_model):
            provider = bind_model(bound_model)
        # Jedna sonda: dostawca z `availability_error()` podaje od razu powód niedostępności.
        # Metoda szukana na KLASIE: atrapy (MagicMock) i dostawcy bez niej → is_available().
        reason: str | None = None
        if callable(getattr(type(provider), "availability_error", None)):
            reason = provider.availability_error()
            unavailable = reason is not None
        else:
            is_available = getattr(provider, "is_available", None)
            unavailable = callable(is_available) and not is_available()
        if unavailable:
            detail = f" ({reason})" if isinstance(reason, str) and reason else ""
            self._warn(
                warnings,
                f"dostawca LLM '{label}' jest niedostępny{detail} — pomijam korektę "
                "(surowy OCR); inny dostawca nie jest używany.",
            )
            return None
        return provider

    #: Klucze metadanych silnika OCR przenoszone do wyniku (bez ścieżek katalogu roboczego).
    _OCR_METADATA_KEYS = ("dpi", "model", "preset", "error")

    @classmethod
    def _ocr_metadata(cls, ocr_engine: object, ocr_result: ConversionResult) -> dict[str, object]:
        """Faktyczne metadane fazy OCR: silnik, liczba stron źródła i dostępne pola silnika."""
        info: dict[str, object] = {
            "engine": ocr_result.engine_used or str(getattr(ocr_engine, "name", "")),
            "pages": ocr_result.pages,
        }
        for key in cls._OCR_METADATA_KEYS:
            if key in ocr_result.metadata:
                info[key] = ocr_result.metadata[key]
        return info

    def _read_pages(self, md_pages_dir: Path) -> list[str]:
        if not md_pages_dir.is_dir():
            return []
        return [p.read_text(encoding="utf-8") for p in sorted(md_pages_dir.glob("*.md"))]

    @staticmethod
    def _all_source_pages_rejected(ocr_result: ConversionResult) -> bool:
        """Czy silnik OCR sam zgłosił odrzucenie wszystkich stron źródła (``failed_pages``).

        Wymaga dowodu: znanej liczby stron, każdej z nich na liście ``failed_pages`` i braku
        treści w wyniku. Pusty tekst bez takiego zgłoszenia to przyjęta pusta strona.
        """
        failed = ocr_result.metadata.get("failed_pages")
        if not isinstance(failed, list) or ocr_result.pages < 1 or ocr_result.markdown.strip():
            return False
        return set(range(1, ocr_result.pages + 1)) <= set(failed)

    @staticmethod
    def _page_file_numbers(page_files: list[Path]) -> list[int] | None:
        """Numery źródłowe w kolejności odczytu, jeśli pliki mają nazwy ``page_NNNN.md``."""
        numbers: list[int] = []
        for path in page_files:
            match = _PAGE_FILE_RE.fullmatch(path.name)
            if match is None or int(match.group(1)) < 1:
                return None
            numbers.append(int(match.group(1)))
        return numbers

    def _correct_pages(
        self,
        ocr_pages: list[str],
        md_pages_dir: Path | None,
        work_dir: Path,
        llm_provider: Any,
        usage: CorrectionUsage,
        *,
        page_numbers: list[int] | None = None,
        warnings: list[str] | None = None,
    ) -> list[str]:
        """Korekta LLM stron; pusta korekta zostawia tekst OCR i ostrzega (``warnings``).

        ``page_numbers`` to numery stron źródła kolejnych stron (z plików ``page_NNNN.md``
        albo z ``failed_pages``); bez nich — albo gdy długości się nie zgadzają — numerem
        jest pozycja na liście.
        """
        if llm_provider is None:
            return ocr_pages
        logger.info(f"ScanPipeline: korekta LLM dostawcą {getattr(llm_provider, 'name', '?')}")
        from pdf2md.scan.correction import correct_pages_batch

        corrected_dir = work_dir / "corrected"
        if md_pages_dir is not None and md_pages_dir.is_dir():
            correct_pages_batch(
                str(md_pages_dir),
                llm_provider,
                str(corrected_dir),
                usage,
                page_numbers=page_numbers,
                warnings=warnings,
            )
            corrected = self._read_pages(corrected_dir)
            if corrected:
                return corrected
        # awaryjnie: korekta strona po stronie w pamięci (silnik OCR nie zapisał md_pages).
        # Model korekty zwalniamy tak samo jak w ścieżce wsadowej — także po błędzie, ale
        # tylko gdy jakaś strona faktycznie trafiła do LLM (puste strony niczego nie ładują).
        from pdf2md.scan.correction import correct_page, release_ollama_model

        if page_numbers is None or len(page_numbers) != len(ocr_pages):
            page_numbers = list(range(1, len(ocr_pages) + 1))
        try:
            return [
                correct_page(p, llm_provider, usage, page=number, warnings=warnings)
                for number, p in zip(page_numbers, ocr_pages, strict=True)
            ]
        finally:
            if usage.started:
                release_ollama_model(llm_provider)

    def _validate_pages(
        self, pages: list[str], page_numbers: list[int] | None = None
    ) -> list[dict[str, object]]:
        """Metryki jakości stron; ``page`` to numer strony PDF-a źródłowego.

        ``page_numbers`` podaje numer źródłowy każdej pozycji ``pages`` (korekta LLM nie
        zmienia ani liczby, ani kolejności stron). Bez niego — albo gdy długości się nie
        zgadzają — numerem jest pozycja na liście (1, 2, 3…).
        """
        from pdf2md.scan.validation import page_quality_score, should_rerun_page

        if page_numbers is None or len(page_numbers) != len(pages):
            if page_numbers is not None:
                logger.warning(
                    f"ScanPipeline: liczba numerów źródłowych ({len(page_numbers)}) różni się "
                    f"od liczby stron ({len(pages)}) — w raporcie numeracja według pozycji."
                )
            page_numbers = list(range(1, len(pages) + 1))
        results: list[dict[str, object]] = []
        for number, md in zip(page_numbers, pages, strict=True):
            score = page_quality_score(md)
            entry: dict[str, object] = {"page": number, **score, "rerun": should_rerun_page(score)}
            results.append(entry)
        return results

    def _assemble(self, pages: list[str]) -> list[Chapter]:
        from pdf2md.scan.assembly import (
            detect_chapters,
            fix_hyphenation,
            merge_paragraphs_across_pages,
            normalize_punctuation,
            remove_repeated_headers_footers,
        )

        cleaned = remove_repeated_headers_footers(pages)
        dehyphenated = [fix_hyphenation(p) for p in cleaned]
        merged = merge_paragraphs_across_pages(dehyphenated)
        merged = normalize_punctuation(merged)
        return detect_chapters(merged)

    def _book_metadata(
        self,
        pdf_path: str,
        chapters: list[Chapter],
        kwargs: dict[str, object],
    ) -> dict[str, str]:
        title = str(kwargs.get("title") or Path(pdf_path).stem)
        return {
            "title": title,
            "author": str(kwargs.get("author", "")),
            "language": str(kwargs.get("language", "pl")),
            "identifier": f"pdf2md-{Path(pdf_path).stem}",
        }
