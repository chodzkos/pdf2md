# pdf2md — plan rozwoju v2 (wykonawca: Hermes)

Stan wyjściowy: `chodzkos/pdf2md`, `origin/main` na `ce5c359` (11 grudnia 2026).
Dokument jest zleceniem dla Hermesa. Opisuje zasady pracy, sposób audytu i 21 etapów (E00–E20).
Każdy etap = jedna gałąź = jeden PR = jeden audyt. Merge robi właściciel.

Źródła ustaleń: przegląd repo z 10–11.12, audyt z 9.12 (raport przechowywany poza repozytorium),
próba modeli OCR na polskich stronach z 11.12 (dodatek C).

---

## 1. Cel

Po zakończeniu planu pdf2md ma:

1. instalować się i działać na serwerze bez Qt, z wynikiem czytelnym dla programów (`--json`);
2. mieć aktualne silniki lokalne, w tym do skanów bez karty graficznej, i nigdy nie wysyłać dokumentu
   do chmury bez jawnego polecenia;
3. umieć zmierzyć jakość silnika na polskim tekście (błąd znakowy, polskie znaki);
4. dawać trzeci rodzaj wyniku: PDF z warstwą tekstu (obok Markdown i EPUB);
5. działać jako usługa z kolejką zadań, z aplikacją na telefon (PWA) i serwerem MCP dla Hermesa.

Poza planem: wdrożenie na serwerze, zmiany w konfiguracji Hermesa, llama-swap i Tailscale. Te kroki
wykonuje właściciel na podstawie pakietu z etapu E18.

---

## 2. Decyzje właściciela (podjęte 11.12.2026)

| Nr | Decyzja | Ustalenie |
|---|---|---|
| D1 | Kto jest niezależnym audytorem PR-ów | ChatGPT — osobna sesja uruchamiana przez właściciela na numerze PR, nie profil ani subagent Hermesa |
| D1a | Audyt końcowy | Po etapie E19 ogólny audyt całości trzema modelami: Claude, ChatGPT i Grok (etap E20) |
| D2 | Marker | Osobny dodatek `marker` w wersji 2.x, poza `engines-core`; adapter Surya 0.17 usunięty |
| D3 | Dostawcy LLM w chmurze (Claude, OpenAI, Gemini) | Zostają, ale tylko na jawne polecenie; nigdy wybierani automatycznie |
| D4 | Instalowanie silników CPU na koncie `hermes` do prób | Dozwolone w dzień, w izolowanych środowiskach; pobrania powyżej 2 GB po zgodzie. Próby w nocy tylko gdy serwer nie jest zajęty i po zgodzie właściciela na konkretną próbę |
| D5 | Biblioteka serwera HTTP | FastAPI + uvicorn jako dodatek `server` |

---

## 3. Zasady pracy (każdy etap)

### 3.1 Kolejność i stan

- Stan etapów jest w tabeli w sekcji 5 tego pliku **w `origin/main`**. PR etapu zmienia swój wiersz na
  `zrobione (PR #n)`; wiersz staje się prawdą w chwili scalenia.
- Na początku każdej sesji: `git fetch`, przeczytaj tabelę stanu, potem
  `gh pr list -R chodzkos/pdf2md --label v2 --state open`.
  1. Jest PR z werdyktem `FAIL` → najpierw poprawki do niego.
  2. Jest PR czekający na audyt → nie zaczynaj etapu, który od niego zależy.
  3. W innym razie weź pierwszy etap `do zrobienia`, którego wszystkie zależności są scalone.
- Najwyżej **dwa** otwarte PR-y z etykietą `v2` naraz.
- Nie łącz etapów i nie dziel etapu na kilka PR-ów bez zgody właściciela.

### 3.2 Git i PR

- Obowiązują zasady z Twojego SOUL (gałąź od aktualnego `origin/main`, nigdy push do `main`, bez merge,
  bez force-push). Nazwa gałęzi: `hermes/v2-eNN-<krótki-opis>`.
- `/srv/repo/pdf2md` jest współdzielone. Nie przełączaj tam gałęzi — pracuj w osobnym drzewie roboczym
  (`git worktree add <katalog z prawem zapisu> -b hermes/v2-eNN-… origin/main`) i przed każdym commitem
  sprawdź, na jakiej gałęzi jesteś.
- Poprawki po audycie to nowe commity na tej samej gałęzi (audytor ma widzieć różnicę).
- Opis PR według szablonu z dodatku A. Etykiety: `v2`, `v2-eNN`, `audyt-oczekuje`.
- Zlecając kod Claude Code (skill `claude-code`), przekaż mu treść etapu i sekcję 3 w całości. Jedno
  zlecenie naraz. Wynik sprawdzasz sam (diff, testy), zanim otworzysz PR.

### 3.3 Zakres

- Robisz tylko to, co jest w sekcji „Zakres” etapu. Błąd znaleziony poza zakresem → zgłoszenie
  (`gh issue create`, etykieta `v2`), nie poprawka w tym PR.
- Każdy PR aktualizuje `CHANGELOG.md` i dokumentację, której dotyczy (`docs/`, `src/pdf2md/help_docs/`).
- Zmiana nazwy klucza konfiguracji lub identyfikatora silnika: stara nazwa działa jako alias
  z ostrzeżeniem do wydania 2.0 włącznie.
- Nowa zależność: uzasadnienie i licencja w opisie PR, `uv.lock` zaktualizowany, `pip-audit` czysty.
  Wag modeli nie dodajesz do repo. Licencję wag wpisujesz do katalogu silników i `docs/ENGINES.md`.

### 3.4 Testy

- Przed pushem lokalnie: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src/`,
  `uv run pytest`. Wynik wklejasz do opisu PR. Jeden push na PR, o ile to możliwe.
- Testy jednostkowe nie używają sieci, GPU ani prawdziwych modeli. Serwer HTTP, binarkę CLI i silnik
  zastępuje atrapa. Testy z prawdziwym silnikiem mają znacznik `integration` albo `heavy`.
- Każdy nowy test ma nie przechodzić bez zmiany, którą sprawdza. W opisie PR wskaż, które testy to
  dowodzą.
- „Gotowe” znaczy: zielone CI na PR i spełniona „Definicja ukończenia” etapu, z dowodem w opisie PR.

### 3.5 Zasoby serwera

- Nie używasz kart graficznych: ani RTX, ani Radeona. Nie zmieniasz `llama-swap`, nie wyładowujesz
  modeli, nie instalujesz usług, nie używasz `sudo`.
- Próby z prawdziwym silnikiem („dowód wykonawczy” w etapie) tylko na CPU, w dzień, po sprawdzeniu, że
  kolejka ComfyUI jest pusta i nie trwa trening.
- Wieczorem i w nocy domyślnie żadnych modeli, pobierania dużych plików ani długich obliczeń. Próba
  w nocy jest możliwa tylko wtedy, gdy serwer nie jest zajęty **i** właściciel zgodził się na tę
  konkretną próbę (co, czym, jak długo). Zgoda nie przechodzi na kolejne noce ani kolejne próby.
- Środowiska próbne zakładasz poza repo i usuwasz po próbie.

### 3.6 Prywatność

- W repo, PR-ach i zgłoszeniach: żadnych adresów IP sieci domowej ani tailnetu, nazw hostów, tokenów,
  prywatnych nazw plików. Dokumenty właściciela nie trafiają do repo ani do usług zewnętrznych.
- Pliki testowe: tylko istniejące `tests/fixtures/` albo wygenerowane z nich.

### 3.7 Kiedy przerwać i zapytać właściciela

- Etap wymaga `sudo`, instalacji usługi, zmiany w Hermesie, llama-swap albo Tailscale.
- Treść etapu jest sprzeczna z kodem albo niewykonalna bez wyjścia poza zakres.
- Dwie próby naprawy tego samego błędu nie pomogły.
- CI jest czerwone z powodu niezwiązanego z etapem.
- Ustalenie z sekcji 2 nie pasuje do sytuacji albo chcesz zrobić próbę w nocy.

---

## 4. Niezależny audyt

- Audytowi podlega **każdy** PR z etykietą `v2`. Bez werdyktu `PASS` właściciel nie scala.
- Audytorem jest ChatGPT w osobnej sesji uruchamianej przez właściciela (D1). Audytor nie pisał kodu
  i nie zna Twojego toku pracy: dostaje ten plik i PR.
  Twój własny przegląd, przegląd Twoich subagentów albo profili nie jest audytem i nie wolno go tak
  nazywać.
- W opisie PR podajesz, kto pisał kod (Ty czy Claude Code na zlecenie). Zmiany większe niż kilka linii
  zlecasz Claude Code, zgodnie z SOUL — dzięki temu autor i audytor to różne modele.
- Po etapie E19 całość przechodzi audyt końcowy trzema modelami (etap E20).
- Po otwarciu PR i zielonym CI nadajesz etykietę `audyt-oczekuje` i kończysz pracę nad tym PR.
- Werdykt to komentarz w PR w postaci z dodatku B: `AUDYT eNN: PASS @<sha>` albo `FAIL @<sha>` z listą
  uwag (`blokująca`, `istotna`, `drobna`).
- `FAIL`: poprawiasz uwagi blokujące i istotne nowymi commitami, odpowiadasz na każdą uwagę (co
  zmienione albo dlaczego nie), przywracasz etykietę `audyt-oczekuje`. Uwagi drobne możesz przenieść do
  zgłoszenia.
- `PASS` dotyczy konkretnego commita. Każdy późniejszy push go unieważnia.
- Nie dyskutujesz z werdyktem przez zmianę testów tak, by przeszły. Jeśli uważasz uwagę za błędną,
  napisz to w PR i zostaw decyzję właścicielowi.

---

## 5. Etapy

### Tabela stanu

| Etap | Tytuł | Zależy od | Stan |
|---|---|---|---|
| E00 | Plan w repo, szablon PR, etykiety | — | zrobione (PR #114) |
| E01 | Instalacja bez Qt (dodatek `gui`) | E00 | zrobione (PR #119) |
| E02 | Tryb maszynowy CLI (`--json`), pusty wynik jako błąd | E01 | zrobione (PR #120) |
| E03 | Profile skanu: lokalność i ścisłe nazwy | E00 | zrobione (PR #121) |
| E04 | Pomiar jakości na polskim (`pdf2md bench`) | E02 | zrobione (PR #123) |
| E05 | Usunięcie olmOCR | E03 | zrobione (PR #124) |
| E06 | PyMuPDF 2.2 i lekki OCR | E04 | zrobione (PR #125) |
| E07 | Dostawca LLM zgodny z OpenAI (własny adres) | E03 | zrobione (PR #126) |
| E08 | Silnik „VLM-OCR przez endpoint” | E04 | zrobione (PR #131) |
| E09 | MinerU 4.x | E04 | zrobione (PR #133) |
| E10 | Silnik LiteParse (OCRia-nano) | E04 | zrobione (PR #134) |
| E11 | Docling: język OCR i aktualizacja | E04 | zrobione (PR #135) |
| E12 | Marker 2.x jako dodatek, usunięcie Surya 0.17 | E08 | zrobione (PR #136) |
| E13 | Wynik „PDF z warstwą tekstu” (OCRmyPDF) | E02 | zrobione (PR #139) |
| E14 | Warstwa usługowa: kolejka zadań | E02 | zaimplementowane, czeka na audyt (niescalone) |
| E15 | API HTTP (`pdf2md serve`) | E14 | do zrobienia |
| E16 | Aplikacja PWA | E15 | do zrobienia |
| E17 | Serwer MCP (`pdf2md mcp`) | E15 | do zrobienia |
| E18 | Pakiet wdrożeniowy i skill Hermesa | E16, E17 | do zrobienia |
| E19 | Przygotowanie wydania 2.0 | E00–E18 | do zrobienia |
| E20 | Audyt końcowy: Claude, ChatGPT, Grok | E19 | do zrobienia |

---

### Faza A — porządki

#### E00 — Plan w repo, szablon PR, etykiety

- **Zakres:** dodaj ten plik jako `docs/ROADMAP_V2.md` (bez zmian treści poza wierszem E00 w tabeli);
  dodaj `.github/pull_request_template.md` z dodatku A; utwórz etykiety `v2`, `v2-e00`…`v2-e20`,
  `audyt-oczekuje`; dopisz odnośnik w `README.md` i `docs/ROADMAP.md`.
- **Poza zakresem:** jakikolwiek kod.
- **Definicja ukończenia:** PR tylko z dokumentacją; etykiety istnieją (`gh label list` w opisie PR).
  Ten etap sprawdza całą ścieżkę: gałąź → PR → audyt → merge.

#### E01 — Instalacja bez Qt

- **Problem:** `PySide6` i `chodzkos-gui-kit[qt]` są w głównych `dependencies`, więc serwer instaluje Qt.
- **Zakres:** przenieś je do dodatku `gui`; `pdf2md-gui` bez dodatku kończy się czytelnym komunikatem
  z poleceniem instalacji; żaden moduł poza `pdf2md.gui` nie importuje Qt ani gui-kit; `uv sync` w CI
  dla testów GUI używa `--extra gui`; nowe zadanie CI „headless” (Ubuntu, bez dodatków) uruchamia
  `pdf2md --help`, `list-engines`, `doctor --plain` i sprawdza, że `PySide6` nie jest zainstalowane.
- **Dokumentacja:** `README.md`, `docs/INSTALL.md` (instalacja z GUI: `pdf2md[gui]`).
- **Definicja ukończenia:** rozszerzony `test_no_heavy_imports` (import `pdf2md.cli.main` przy
  zablokowanym `PySide6`); zadanie „headless” zielone.

#### E02 — Tryb maszynowy CLI

- **Problem:** `convert` wypisuje panele Rich; `--json` ma tylko `forms`. Silnik, który zwróci pusty
  Markdown, jest raportowany jako sukces.
- **Zakres:** opcja `--json` w `convert`, `scan`, `compare`, `list-engines`, `list-llm`,
  `list-profiles`, `doctor`. Przy `--json` na stdout trafia wyłącznie jeden dokument JSON, dzienniki
  idą na stderr. Schemat opisany w `docs/USAGE.md` i zamrożony testem. Kody wyjścia: 0 — wszystko
  udane, 1 — co najmniej jeden plik nieudany, 2 — błąd użycia. Pusty wynik (`markdown.strip() == ""`)
  jest błędem `empty_output`, chyba że podano `--allow-empty`. To samo w `Converter` (ostrzeżenie
  w wyniku) i w GUI (komunikat).
- **Definicja ukończenia:** test na `tests/fixtures/test_scan.pdf` z silnikiem bez OCR daje kod 1
  i `empty_output`; testy schematu JSON dla każdej komendy.

#### E03 — Profile skanu: lokalność i ścisłe nazwy

- **Problem (stan w `ce5c359`):**
  - `ScanPipelineEngine.is_available()` zależy wyłącznie od Surya;
  - `_find_engine_by_name` dopasowuje po prefiksie (profil `fast` podaje `paddleocr`);
  - silnik czyta z profilu tylko `dpi`, `batch_size`, `ocr`, `output` — sekcje `llm_cleanup`,
    `preprocess`, `postprocess`, `validation` są ignorowane;
  - bez podanego dostawcy LLM brany jest pierwszy dostępny, także chmurowy;
  - `skan-pl.yaml` wskazuje Claude, `premium.yaml` wskazuje olmOCR.
- **Zakres:** dostępność pipeline'u = dostępny dowolny silnik OCR z profilu albo zapasowy; dopasowanie
  silnika wyłącznie po kluczu katalogu (alias `paddleocr` → `paddleocr-vl` z ostrzeżeniem); korekta LLM
  sterowana przez `llm_cleanup` (wyłączona = brak korekty; dostawca niedostępny = brak korekty
  z ostrzeżeniem, nigdy inny dostawca); dostawca chmurowy tylko gdy profil albo flaga wskazuje go
  wprost; profile wbudowane wskazują wyłącznie silniki i dostawców lokalnych. Sekcje profilu, których
  silnik nadal nie obsługuje, wypisz w ostrzeżeniu przy starcie i w `docs/SCAN_PROFILES.md`.
- **Poza zakresem:** implementacja `preprocess`/`postprocess`/`validation` z profilu.
- **Definicja ukończenia:** testy: brak Surya + dostępny inny OCR → pipeline dostępny; ustawiony klucz
  API chmury + profil lokalny → żadne wywołanie dostawcy chmurowego (atrapa liczy wywołania);
  nieznana nazwa silnika → błąd z listą poprawnych.

#### E04 — Pomiar jakości na polskim

- **Zakres:** moduł `pdf2md.core.quality` (normalizacja tekstu, błąd znakowy, trafność polskich
  znaków — na podstawie `ocen.py` z dodatku C) i komenda `pdf2md bench <katalog> [--engine …] [--json]`.
  Korpus: plik + wzorzec `.txt`. Generator stron testowych z PDF z warstwą tekstu (wariant czysty
  i zepsuty, deterministyczny — na podstawie `przygotuj.py`) w `scripts/`. Mały korpus w
  `tests/fixtures/bench/` zbudowany wyłącznie z istniejących fixture'ów. Ścieżka do prywatnego korpusu
  właściciela podawana z zewnątrz, nigdy w repo. Wynik: tabela na silnik (błąd znakowy, polskie znaki,
  czas, liczba stron, błędy).
- **Zależność:** `rapidfuzz` jako dodatek `bench`.
- **Definicja ukończenia:** testy miar na przypadkach z ręcznie policzonym wynikiem; `bench` na
  wbudowanym korpusie dla `pymupdf4llm` w CI. **Dowód wykonawczy:** wynik `bench --json` w opisie PR.
- Od tego etapu każdy PR zmieniający silnik dołącza wynik `bench` przed i po zmianie.

---

### Faza B — silniki

#### E05 — Usunięcie olmOCR

- **Zakres:** usuń adapter, wpis katalogu, pola konfiguracji, ustawienia w GUI, testy i opisy. Stare
  klucze w `config.toml` są ignorowane z jednorazowym ostrzeżeniem. `default_engine = olmocr` →
  czytelny błąd ze wskazaniem zamiennika. `docs/ENGINES.md`: krótka notka, dlaczego usunięto.
- **Definicja ukończenia:** `git grep -il olmocr` wskazuje dokładnie cztery pliki: `CHANGELOG.md`,
  `docs/ENGINES.md`, `src/pdf2md/core/retired_engines.py` i `docs/ROADMAP_V2.md`. Jedyny wyjątek
  poza changelogiem, notką migracyjną i kodem aliasu dotyczy samego planu: nazwa olmOCR może w nim
  występować również w poleceniu kontrolnym.

#### E06 — PyMuPDF 2.2 i lekki OCR

- **Zakres:** `pymupdf4llm>=2.2`; adapter używa `Document.to_markdown()`; dodatek `ocr-lite`
  (`rapidocr`, `onnxruntime`) — gdy jest zainstalowany, silnik zgłasza `supports_ocr = True` i obsługuje
  strony bez warstwy tekstu. Zamknij PR Dependabota #109 odnośnikiem do swojego PR (komentarz, nie merge).
- **Uwaga:** licencja PyMuPDF to AGPL/komercyjna — zostaje dodatkiem, opis w katalogu bez zmian.
- **Definicja ukończenia:** wynik na `test_text*.pdf` nie krótszy niż przed zmianą o więcej niż 1%;
  z `ocr-lite` plik `test_scan.pdf` daje niepusty tekst (test `integration`). **Dowód wykonawczy:**
  `bench` przed i po.

#### E07 — Dostawca LLM zgodny z OpenAI

- **Problem:** dostawca Ollama używa natywnego API Ollamy, dostawca OpenAI nie ma własnego adresu.
  Modeli z llama-swap, llama.cpp ani vLLM nie da się użyć do korekty.
- **Zakres:** nowy dostawca `local` (`/v1/chat/completions`): adres, model, opcjonalny klucz, limit
  czasu; dostępność = odpowiedź `/v1/models`. Akceptowany w profilach i `--llm`. Domyślny model Ollamy
  w konfiguracji przestaje być zaszyty jako istniejący — `doctor` pokazuje, czy model jest na serwerze.
- **Definicja ukończenia:** testy na atrapie HTTP (sukces, błąd HTTP, limit czasu, pusty wynik).

#### E08 — Silnik „VLM-OCR przez endpoint”

- **Zakres:** uogólnij `PaddleOCRVLEngine` do silnika `vlm-endpoint` z nazwanymi ustawieniami modelu:
  adres, nazwa modelu, prompt, limit tokenów, sposób czyszczenia wyniku. Ustawienia wbudowane:
  - `paddleocr-vl` (prompt `OCR:`) — dotychczasowy silnik staje się aliasem;
  - `deepseek-ocr` (prompt `Free OCR.`);
  - `chandra` (wynik HTML z blokami → Markdown).
  Czyszczenie: znaczniki pozycji `<|det|>…<|/det|>`, puste `<think>…</think>`, HTML → Markdown.
  **Strażnik pętli:** strona, której wynik zawiera powtarzające się długie fragmenty albo osiąga limit
  tokenów, jest ponawiana raz, a potem oznaczana jako nieudana (ostrzeżenie z numerem strony) — nigdy
  po cichu doklejana. Postęp i anulowanie jak dotychczas.
- **Poza zakresem:** uruchamianie serwera modelu, pełny pipeline PaddleOCR, niezależny OCR wycinka i ocena prawdziwości tekstu.
- **Definicja ukończenia:** pętla po drugim niepowodzeniu nie trafia do wyniku. Przed czyszczeniem
  odpowiedzi silnik wiąże fragment z ramką o znanej skali. Gdy na obrazie w tej ramce wyraźnie
  brakuje śladów druku, wynik zawiera ostrzeżenie „brak potwierdzenia fragmentu w obrazie”
  z numerem strony (także w JSON). Jest to udana konwersja, bez usuwania tekstu i bez ponowienia.
  Brak ramki, nieznana skala lub niejednoznaczny pomiar nie są podstawą do ostrzeżenia. Decyzja
  nie zależy od alfabetu. Alias `paddleocr-vl` zachowuje stare klucze konfiguracji.
- **Weryfikacja:** wygenerowane strony kontrolne: prawie pusty margines, poprawnie obramowany druk
  (w tym CJK), przesunięta ramka. Lokalna próba z dodatku C uzupełnia testy; do repozytorium
  nie trafiają prywatne obrazy ani teksty. Odtworzenie odpowiedzi nie jest uruchomieniem modelu.

#### E09 — MinerU 4.x

- **Problem:** adapter woła `mineru -p … -o … -b …`, co w 4.x jest poprzednią składnią; `mineru parse`
  domyślnie przetwarza 10 pierwszych stron.
- **Zakres:** wykrycie wersji; dla 4.x wywołanie obejmujące cały dokument (`mineru-kit parse` albo
  `mineru parse --pages all` — potwierdź w dokumentacji zainstalowanej wersji); klucz `mineru_tier`
  (`basic` domyślnie, działa na CPU); stary `mineru_backend` jako alias; flaga „tylko Linux” zdjęta
  z poziomu `basic`; licencja w katalogu poprawiona (już nie AGPL). Obsługa 3.x zostaje, dopóki działa
  stara składnia.
- **Definicja ukończenia:** testy z atrapą binarki dla obu składni. **Dowód wykonawczy (CPU, D4):**
  `tests/fixtures/test_text.pdf` (99 stron) — w wyniku jest tekst z ostatniej strony; `bench`.

#### E10 — Silnik LiteParse (OCRia-nano)

- **Zakres:** adapter CLI `lit parse … --format markdown` jako silnik opcjonalny `liteparse`
  (`supports_ocr = True`, bez GPU). Dostępność: binarka `lit` oraz pobrany pakiet modeli. Katalog:
  kod Apache 2.0, wagi OCRia-nano na licencji producenta (bezpłatne do użytku osobistego i dla firm
  poniżej progu przychodu — przepisz dokładne brzmienie z karty modelu).
- **Definicja ukończenia:** testy z atrapą binarki. **Dowód wykonawczy (CPU, D4):** `bench` na korpusie
  wbudowanym. Wynik odniesienia z próby: czysta strona 0,0% błędu, zepsuta 0,9–1,9%, zdjęcie 9,4%.

#### E11 — Docling: język OCR i aktualizacja

- **Problem:** adapter ignoruje `lang` (`--lang pol+eng` nie trafia do OCR Doclinga). Lock: 2.97.0.
- **Zakres:** podbij Docling do bieżącej 2.x; przekaż język do wybranego silnika OCR Doclinga (mapowanie
  `pol+eng` na format silnika); klucz `docling_ocr_engine`; klucz `docling_pipeline`
  (`standard` domyślnie, `vlm` eksperymentalnie — tylko konfiguracja i testy z atrapą, bez dowodu
  wykonawczego). Zamknij PR Dependabota #111 odnośnikiem.
- **Definicja ukończenia:** test sprawdza, że opcje OCR przekazane do Doclinga zawierają polski;
  eksport obrazów działa jak przed zmianą (istniejące testy). **Dowód wykonawczy (CPU):** `bench`.

#### E12 — Marker 2.x jako dodatek, usunięcie Surya 0.17

- **Zakres:** usuń adapter Surya i jego użycia; Marker wychodzi z `engines-core` do dodatku `marker`
  (`marker-pdf>=2.2`), adapter przepisany na API 2.x z trybami `no_ocr`/`fast`/`balanced`; usuń
  obejścia, które przestały być potrzebne (`override-dependencies` dla pillow, pin `<2`) — każde
  z uzasadnieniem. Źródła `torch` w `[tool.uv.sources]` **nie zmieniaj** bez zgody właściciela (dotyczą
  Windows z GPU, czego tu nie sprawdzisz) — opisz w PR, czy są jeszcze potrzebne. Zaktualizuj zadanie
  CI „Engines smoke”. Zamknij PR Dependabota #110 odnośnikiem.
- **Definicja ukończenia:** `uv sync --extra engines-core` nie instaluje marker ani surya; smoke
  konwersji w CI przechodzi na silniku z `engines-core`; licencja wag Markera w katalogu.

#### E13 — Wynik „PDF z warstwą tekstu”

- **Zakres:** komenda `pdf2md ocr-pdf <wejście> -o <wyjście> [--lang pol+eng]` oparta na OCRmyPDF
  (dodatek `ocr-pdf`); oryginał nigdy nie jest nadpisywany; strony z poprawnym tekstem nie są
  rasteryzowane ponownie; `doctor` sprawdza Tesseract i pakiet języka polskiego. Wymagane programy
  systemowe instaluje właściciel — brak = czytelny komunikat, testy pomijane.
- **Poza zakresem:** GUI.
- **Definicja ukończenia:** test (pomijany bez Tesseracta; w CI osobne zadanie na Ubuntu z `apt`):
  po `ocr-pdf` na `test_scan.pdf` liczba stron bez zmian, a tekst wyciągnięty z wyniku zawiera
  frazę ze wzorca.

---

### Faza C — usługa, telefon, Hermes

#### E14 — Warstwa usługowa: kolejka zadań

- **Zakres:** pakiet `pdf2md.service` bez Qt i bez Click: model zadania (identyfikator, wejście, opcje,
  stan, postęp, ścieżki wyników, błąd), kolejka w SQLite, jeden wykonawca, anulowanie, wznowienie po
  restarcie (zadanie „w toku” → „przerwane”), czyszczenie starych zadań. **Bramka zasobów:** interfejs
  `ResourceGate` pytany przed startem zadania silnikiem oznaczonym w katalogu jako ciężki; implementacje:
  „zawsze wolno” (domyślna) i „polecenie zewnętrzne” (kod wyjścia 0 = wolno; inaczej zadanie czeka,
  z powodem widocznym w stanie).
- **Definicja ukończenia:** testy z atrapą silnika: kolejność, anulowanie, restart, bramka odmawia →
  zadanie czeka i rusza po zgodzie.
- **Stan:** zaimplementowane, czeka na audyt (niescalone). Opis: [SERVICE.md](SERVICE.md). Ustalenia
  ponad zakres: jeden wykonawca na bazę pilnowany blokadą pliku (znika ze śmiercią procesu); ciężkie
  zadanie czekające na bramkę nie wstrzymuje lekkich; spóźnione anulowanie przegrywa z ukończeniem;
  opcje zadania to zamknięta lista (`engine`, `lang`, `allow_empty`); `scan-pipeline` wyłączony do
  decyzji operatora; bez hasła do PDF i bez post-processingu LLM (do rozstrzygnięcia w E15).

#### E15 — API HTTP

- **Zakres:** `pdf2md serve` (dodatek `server`): wysłanie pliku i utworzenie zadania, lista zadań, stan,
  pobranie wyniku (MD, EPUB, PDF, ZIP z obrazami), anulowanie, lista silników z dostępnością, stan
  usługi. Domyślnie nasłuch tylko na adresie lokalnym; lista dozwolonych nazw hosta; opcjonalny token.
  Wysyłane pliki: limit rozmiaru, rozpoznanie typu po zawartości, nazwa pliku nigdy nie jest używana
  jako ścieżka, każde zadanie ma własny katalog. Brak CORS dla dowolnego pochodzenia. Schemat OpenAPI
  w `docs/`.
- **Definicja ukończenia:** testy klientem testowym i atrapą silnika, w tym: za duży plik, zły typ,
  nazwa z `../`, obcy nagłówek Host, brak tokenu.

#### E16 — Aplikacja PWA

- **Zakres:** statyczny interfejs serwowany przez `pdf2md serve`, bez kroku budowania albo z wynikiem
  budowania w repo: wysłanie pliku lub zdjęcia z aparatu, wybór silnika lub profilu (z opcją „auto” na
  podstawie `detection/pdf_type`), lista zadań z postępem, podgląd Markdown, pobranie wyniku, manifest
  i service worker, tryb ciemny, układ pod telefon. Podgląd Markdown jest oczyszczany — treść dokumentu
  nie może wykonać skryptu.
- **Definicja ukończenia:** testy API bez zmian; test, że złośliwy Markdown (`<script>`, `onerror`,
  `javascript:`) nie trafia do DOM w postaci wykonywalnej; zrzuty ekranu widoku telefonu w opisie PR.

#### E17 — Serwer MCP

- **Zakres:** `pdf2md mcp` (stdio, dodatek `mcp`) jako cienki klient API z E15 (adres i token
  z konfiguracji). Narzędzia: `inspect` (typ PDF, liczba stron, propozycja silnika), `list_engines`,
  `convert_start` (ścieżka lokalna czytelna dla procesu MCP → wysłanie do usługi → identyfikator),
  `job_status`, `job_result` (ścieżka wyniku + podgląd o ograniczonej długości), `job_cancel`. Każde
  wywołanie wraca w kilka sekund — konwersja nigdy nie blokuje narzędzia.
- **Definicja ukończenia:** testy z atrapą API; opisy narzędzi zrozumiałe bez znajomości repo;
  `job_result` nie zwraca więcej znaków, niż ustawiono.

#### E18 — Pakiet wdrożeniowy i skill Hermesa

- **Zakres (same pliki, bez wdrażania):** `deploy/`: wzór jednostki systemd, przykład pliku środowiska,
  przykładowy skrypt bramki zasobów (kolejka ComfyUI, okno nocne — bez adresów), `docs/SERVER.md`
  z listą kroków dla właściciela (konto i katalog danych, instalacja, usługa, udostępnienie w tailnecie,
  `hermes mcp add`, aktualizacja, cofnięcie), projekt skilla `deploy/hermes/pdf2md/SKILL.md` (kiedy
  który silnik, praca na zadaniach asynchronicznych, czego nie robić).
- **Definicja ukończenia:** instrukcja przechodzi „na sucho” w czystym katalogu tymczasowym do kroku
  wymagającego `sudo` (dowód w PR); skill przechodzi walidację Hermesa.

#### E19 — Przygotowanie wydania 2.0

- **Zakres:** przegląd dokumentacji pod kątem nieaktualnych opisów silników, `CHANGELOG.md` z sekcją
  2.0 i listą aliasów do usunięcia w 2.1, wersja w `pyproject.toml`, aktualny zrzut `list-engines`
  i `doctor` w README. Tag i publikację robi właściciel po etapie E20.
- **Definicja ukończenia:** `git grep` nie znajduje odwołań do usuniętych silników poza CHANGELOG;
  wszystkie zadania CI zielone.

#### E20 — Audyt końcowy: Claude, ChatGPT, Grok

- **Cel:** ocena całości v2, a nie pojedynczych PR-ów: spójność między etapami, bezpieczeństwo usługi,
  lokalność, jakość testów, zgodność dokumentacji z kodem.
- **Twoja część (jeden PR, sama dokumentacja):** `docs/AUDYT_V2.md` — pakiet dla audytorów: zakres
  (`ce5c359..main`), lista etapów z numerami PR i werdyktami, jak zainstalować i uruchomić każdą część
  (CLI, `bench`, `serve`, PWA, `mcp`), znane ograniczenia i otwarte zgłoszenia, lista pytań, na które
  audyt ma odpowiedzieć. Ten PR przechodzi zwykły audyt z sekcji 4.
- **Audyty:** trzy osobne sesje (Claude, ChatGPT, Grok) uruchamia właściciel. Każdy audytor pracuje
  samodzielnie, bez wglądu w ustalenia pozostałych, i oddaje raport w postaci z dodatku B (z `eNN`
  zastąpionym przez `V2`). Ty w nich nie uczestniczysz.
- **Po audytach:** każdą uwagę blokującą i istotną zamieniasz na zgłoszenie z etykietą `v2-e20`
  (jedno zgłoszenie na uwagę, ze wskazaniem, który audytor ją zgłosił i czy potwierdzili ją inni).
  Poprawki to osobne PR-y, po jednym na zgłoszenie albo grupę ściśle powiązanych, każdy ze zwykłym
  audytem z sekcji 4.
- **Definicja ukończenia:** wszystkie zgłoszenia `v2-e20` z uwag blokujących są zamknięte scalonym PR
  albo decyzją właściciela; tabela stanu pokazuje E20 jako zrobione. Dopiero wtedy właściciel wydaje 2.0.

---

## Dodatek A — szablon opisu PR

```markdown
## Etap
eNN — <tytuł> (docs/ROADMAP_V2.md)

## Kto pisał kod
Hermes / Claude Code na zlecenie Hermesa

## Co zrobione
- …

## Czego nie zrobiono i dlaczego
- …

## Odstępstwa od planu
- brak / …

## Jak sprawdzić
<polecenia do uruchomienia przez audytora>

## Wyniki lokalne
<ruff, mypy, pytest — końcówki wyjścia>

## Dowód ukończenia
<to, czego wymaga „Definicja ukończenia” i „Dowód wykonawczy” etapu>

## Testy, które nie przechodzą bez tej zmiany
- …

## Nowe zależności i licencje
- brak / …

## Ryzyka
- …
```

## Dodatek B — audyt

Lista kontrolna audytora:

1. Zakres: PR robi to, co etap, i nic ponad to; odstępstwa są opisane.
2. Dowód: „Definicja ukończenia” odtworzona samodzielnie, nie przepisana z opisu PR.
3. Testy: sprawdzają zachowanie, nie implementację; nie przechodzą bez zmiany; bez sieci, GPU i modeli.
4. Lokalność: żadna ścieżka nie wysyła treści dokumentu poza maszynę bez jawnego polecenia.
5. Zgodność wstecz: stare klucze i nazwy działają jako aliasy; `CHANGELOG.md` i dokumentacja zgodne z kodem.
6. Zależności: uzasadnione, licencje opisane, `pip-audit` czysty, `uv.lock` spójny.
7. Prywatność: brak adresów, nazw hostów, tokenów, prywatnych nazw plików.
8. Etapy E15–E17: walidacja wysyłanych plików, ścieżki, nasłuch, token, oczyszczanie podglądu,
   brak wstrzyknięć w wywołaniach podprocesów.

Postać werdyktu (komentarz w PR):

```text
AUDYT eNN: PASS @<pełny sha>
albo
AUDYT eNN: FAIL @<pełny sha>
1. [blokująca] <plik:linia> — <co jest źle> — <jak to odtworzyć>
2. [istotna] …
3. [drobna] …
```

## Dodatek C — próba OCR z 11.12.2026

Materiały: zestaw prób OCR przechowywany poza repozytorium (`skrypty/ocen.py`, `skrypty/przygotuj.py`, obrazy,
wzorce, surowe wyniki modeli — w tym przykłady pętli i zmyślonego tekstu do testów E08).

Trzy strony: czysta (polska książka, wzorzec z warstwy tekstu), zepsuta (ta sama, 110 DPI,
przekrzywienie, rozmycie, szum, JPEG), zdjęcie strony z telefonu. Błąd znakowy / trafność polskich znaków:

| Model | Czysta | Zepsuta | Zdjęcie | Czas na stronę (CPU) |
|---|---|---|---|---|
| PaddleOCR-VL-1.8 (GGUF) | 0,2% / 98,7% | 0,9% / 93,5% | 0,0% / 99,5% | 15–23 s |
| OCRia-nano-1.5 (LiteParse) | 0,0% / 99,7% | 0,9% / 93,8% | 9,4% / 87,2% | ok. 1 s |
| DeepSeek-OCR 1 | 0,8% / 99,7% | 2,1% / 94,8% | 0,1% / 99,0% | 14–23 s |
| Chandra 2 | 0,5% / 97,7% | 4,6% / 92,2% | 0,1% / 99,0% | 70–100 s |
| Granite Docling V2 2B | 0,5% / 96,8% | 2,1% / 86,7% | 0,9% / 100% | 7–10 min |
| Unlimited-OCR 1 | 0,6% / 98,1% | 9,0% / 90,3% | 0,3% / 97,4% | 14–30 s |
| DeepSeek-OCR 2 | 0,8% / 96,4% | 157% / 58,8% | 0,7% / 97,9% | 17–49 s |
| Xiaomi-OCR-0 | 1,5% / 91,9% | 7,1% / 48,7% | 0,3% / 98,5% | 26–38 s |
| GLM-OCR | 3,3% / 66,2% | 8,2% / 25,3% | 1,6% / 82,6% | 24–34 s |

Ograniczenia: trzy strony ciągłej prozy, bez tabel, kolumn i pisma odręcznego; czasy z CPU; część
modeli z nieoficjalnych konwersji GGUF. To punkt wyjścia do E04, nie ranking.
