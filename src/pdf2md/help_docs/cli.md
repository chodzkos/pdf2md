# CLI — komendy i funkcje

Te same konwersje co w GUI wykonasz z linii poleceń. Wszystkie komendy:

| Komenda | Co robi |
| --- | --- |
| `pdf2md convert` | Konwersja PDF/obrazów do Markdown lub EPUB (jeden plik lub batch) |
| `pdf2md scan` | Składanie skanowanej książki wg profilu (Scan Pipeline) → Markdown/EPUB |
| `pdf2md compare` | Konwersja jednego pliku wszystkimi dostępnymi silnikami + tabela metryk |
| `pdf2md bench` | Pomiar jakości silników na korpusie (błąd znakowy, polskie znaki, czas, strony, błędy) |
| `pdf2md forms` | Ekstrakcja pól formularza PDF → JSON / CSV / tabela Markdown |
| `pdf2md history` | Historia konwersji (filtr po silniku, eksport CSV, czyszczenie) |
| `pdf2md list-engines` | Katalog silników: status, OCR, wymóg GPU |
| `pdf2md list-llm` | Status dostawców LLM i modele domyślne |
| `pdf2md list-profiles` | Profile/presety (wbudowane + użytkownika) |
| `pdf2md doctor` | Diagnostyka środowiska (GPU/CUDA, Ollama, narzędzia, klucze API) |
| `pdf2md config` | `show` / `set` / `edit` — zarządzanie `config.toml` |
| `pdf2md serve` | API HTTP z kolejką zadań (dodatek `server`, domyślnie tylko lokalnie) |
| `pdf2md mcp` | Serwer MCP przez stdio, klient API HTTP (dodatek `mcp`) |

## serve — API HTTP z kolejką

`uv sync --extra server --extra pymupdf` instaluje serwer i przykładowy silnik do PDF z tekstem.
`uv run --no-sync pdf2md serve --data-dir ./dane` uruchamia usługę na pętli zwrotnej (port 8642).
Wyślij plik jako ciało `POST /api/jobs`, sprawdzaj `GET /api/jobs/{id}` i po przejściu do
`done` pobierz `GET /api/jobs/{id}/result`. Format wybierz przy wysyłaniu: `?format=md`,
`zip`, `epub` (dodatek `scan`) albo `pdf` (dodatek `ocr-pdf` i Tesseract).
Wszyscy klienci mają dostęp do wszystkich wyników. Token ustawia się przez `PDF2MD_SERVE_TOKEN`.
Pod adresem usługi (`/`) działa aplikacja w przeglądarce, także na telefonie:
wysłanie pliku lub zdjęcia, lista zadań, podgląd Markdown i pobranie wyniku. `?engine=auto`
(w aplikacji „Automatycznie”) dobiera lokalny silnik do dokumentu.
Opcje: `pdf2md serve --help`. Szczegóły: `docs/API.md` w repozytorium.
Instrukcja wdrożenia usługi pod systemd i podłączenia Hermesa: `docs/SERVER.md`.

## mcp — narzędzia dla klienta MCP

Po `uv sync --extra mcp` klient MCP uruchamia `pdf2md mcp` przez stdio. Usługa `pdf2md serve`
musi działać osobno. Adres i opcjonalny token podaj w `PDF2MD_API_URL` i `PDF2MD_API_TOKEN`
albo w sekcji `[mcp]` konfiguracji (`pdf2md_api_url`, `pdf2md_api_token`).

`inspect` bada dokument lokalnie, a `list_engines` sprawdza silniki usługi. `convert_start`
wysyła plik czytelny dla procesu MCP i zwraca identyfikator zadania. `job_status` sprawdza postęp,
`job_cancel` prosi o anulowanie. Po ukończeniu `job_result` pobiera pełny plik i zwraca jego
ścieżkę oraz podgląd Markdownu. Ustaw `mcp_preview_chars = 0`, aby nie przekazywać treści
do klienta. Szczegóły: `docs/MCP.md` w repozytorium.

## convert — konwersja

```
pdf2md convert dokument.pdf --engine pymupdf4llm
pdf2md convert "pdfy/*.pdf" --engine docling --output-dir ./markdown
pdf2md convert dokument.pdf --engine marker --llm ollama --llm-mode by_heading
pdf2md convert dokument.pdf --dry-run        # plan bez konwersji
```

Jeśli istnieje plik `r[1].pdf`, `pdf2md convert "r[1].pdf"` wybiera go zamiast `r1.pdf`.
Jeśli w poleceniu `pdf2md convert r1.pdf "z/*.pdf"` nie można odczytać listy plików w `z`,
program zwraca `io_error` przed konwersją `r1.pdf`. Sam brak katalogu lub dopasowań nie jest błędem.
Jeśli część katalogowa zawiera `*` lub `?` (np. `z/*/x.pdf`) i nie ma dopasowań,
odmowa dostępu lub pętla dowiązań nie przerywa polecenia.

Najważniejsze flagi:

- `--engine` / `-e` — silnik (bez opcji: `conversion.default_engine`).
- `--output` / `-o`, `--output-dir` — plik `.md`/`.epub` albo katalog batcha.
  Jeśli dwa wejścia wskazują ten sam wynik (np. `x/r.pdf` i `y/r.pdf` przy `-o out`),
  `convert` wymienia oba pliki i kończy się kodem 2 przed pierwszą konwersją.
  Ponowna konwersja pojedynczego pliku nadal zastępuje jego poprzedni wynik.
- `--llm`, `--llm-model`, `--llm-mode` — post-processing LLM (patrz zakładka LLM). `--llm local`
  = własny serwer zgodny z OpenAI z sekcji `[local_llm]` configu.
- `--lang` — język OCR (domyślnie `pol+eng`).
- `--profile` / `-p` — **preset konwersji** (YAML): nazwany zestaw silnik/język/LLM.
- `--epub-backend` — backend EPUB `pandoc` | `native` | `calibre` (patrz „Profile skanowania”).
- `--extract-images` — wyciąga obrazy z PDF do `<output>_images/` i wstawia referencje `![]()`
  w Markdownie; `--image-min-size` filtruje drobne ikony (domyślnie 100 px). Znaki `#`, `?`,
  `%` i `:` z nazwy pliku są w odnośniku kodowane (`Raport #1.md` → `Raport %231_images/…`).
- `--password` — hasło do **zaszyfrowanego PDF**; bez hasła zaszyfrowany plik kończy się
  czytelnym błędem z podpowiedzią.
- `--allow-empty` — dopuszcza pusty wynik (domyślnie pusty Markdown to błąd `empty_output`).
- `--json` — tryb maszynowy (patrz „Tryb maszynowy i kody wyjścia”).
- `--dry-run`, `--verbose`.

**Pusty wynik:** gdy silnik zwróci pusty Markdown (np. skan bez warstwy tekstowej i silnik bez
OCR), plik jest **nieudany** — błąd `empty_output`, kod wyjścia 1, wynik nie jest zapisywany.
`--allow-empty` zapisuje pusty plik i traktuje go jako sukces.

**Wejścia obrazkowe:** `convert` przyjmuje też zdjęcia dokumentów (JPG/PNG/TIFF, w tym
wielostronicowy TIFF) — trafiają tą samą ścieżką OCR co skany PDF (wymaga silnika OCR).

**Ekstrakcja obrazów:** Docling osadza obrazy **in-place** automatycznie. Marker może pominąć część ilustracji.
Użyj `--extract-images`, aby dodatkowo wydobyć obrazy osadzone w PDF. Obrazy wykryte
przez obie metody mogą się powtórzyć.

## scan — skanowana książka

```
pdf2md scan skan.pdf --profile premium       # pipeline skanu książki → Markdown/EPUB
pdf2md scan skan.pdf --llm none              # bez korekty LLM, niezależnie od profilu
```

Korektą LLM steruje sekcja `llm_cleanup` profilu; `--llm` / `--llm-model` ją nadpisują
(`--llm none` wyłącza korektę). Dostawca chmurowy jest używany tylko wskazany wprost — w profilu
albo flagą; gdy wskazany dostawca jest niedostępny, korekta jest pomijana z ostrzeżeniem (bez
przełączania na innego). Nieznany silnik OCR w profilu to błąd z listą poprawnych kluczy.

To samo dotyczy `pdf2md convert -e scan-pipeline -p <profil>`. Jego `--dry-run` pokazuje dostawcę
korekty wskazanego przez profil albo flagę oraz dostępność liczoną dla tego profilu. Plan (tekst
i `--json`) nie wysyła stron do żadnego dostawcy i nie łączy się z dostawcami chmurowymi;
niezależnie od wskazanego dostawcy wykonuje ogólne lokalne zapytanie diagnostyczne
`GET /api/tags` do Ollamy (wiersz `Ollama` / `plan.tools.ollama`). Dla profilu `balanced` sprawdza
też dostępność PaddleOCR-VL przez `GET /v1/models`. Oba zapytania są bez treści dokumentu.
Wynik `--json` podaje w `llm`
dostawcę faktycznie użytego, czyli takiego, u którego korekta strony została rzeczywiście
wywołana — także gdy plik skończył się potem błędem (`null`, gdy żadna strona nie została
wysłana, np. korekta pominięta albo błąd przed pierwszym wywołaniem). Gdy nie działa ani silnik OCR z profilu, ani zapasowy Marker (dodatek `marker`), konwersja nie
startuje (`engine_unavailable`).

`--keep-work` zachowuje katalog roboczy `work/` (debug) — także po anulowaniu albo błędzie;
bez flagi katalog roboczy jest wtedy usuwany. Profile: patrz „Profile skanowania”.
Pusty wynik to błąd `empty_output` (kod 1), chyba że podasz `--allow-empty`; `--json` daje wynik
maszynowy.

`scan` publikuje `book.md`, `report.html`, `book.epub` i `images/` razem: gdy się nie da (np.
`images` jest plikiem albo pod nazwą ilustracji jest katalog), kończy się błędem `io_error`
z komunikatem, co usunąć lub przenieść, a poprzednie wyniki zostają bez zmian — tak samo przy
błędzie zapisu `book.epub` (brak opcjonalnego ebooklib tylko pomija EPUB).
`convert -e scan-pipeline` zapisuje tylko plik `-o` i jego ilustracje w `<nazwa>_images/`
obok niego (nazwy z treści, więc dwa dokumenty w jednym katalogu ich sobie nie nadpiszą) —
bez `book.md`, EPUB-u i raportu w bieżącym katalogu.

## compare — porównywarka silników

```
pdf2md compare dokument.pdf --output-dir ./porownanie
```

Konwertuje plik wszystkimi dostępnymi silnikami, zapisuje wynik per silnik
(`<plik>_<silnik>.md`) i wypisuje tabelę metryk (czas, długość tekstu, liczba nagłówków, liczba
tabel). Niedostępne silniki są pomijane z adnotacją; błąd jednego nie przerywa reszty. Scan
Pipeline działa tu bez profilu, więc jest pomijany, gdy nie działa jego zapasowy silnik Marker.
Opcjonalna ocena jakości przez LLM: `--llm-score` (domyślnie wyłączona). Silnik, który zwrócił
pusty Markdown, liczy się jako błąd `empty_output` (chyba że `--allow-empty`); `--json` daje wynik
maszynowy.

## bench — pomiar jakości na polskim

```
pdf2md bench /ścieżka/do/korpusu --engine pymupdf4llm --json
```

Korpus to katalog, w którym każdy dokument (PDF/JPG/PNG/TIFF) ma obok wzorzec `.txt` (UTF-8)
o tej samej nazwie. Wynik na silnik: błąd znakowy (odległość Levenshteina / długość wzorca, po
normalizacji tekstu), trafność polskich znaków (`ąćęłńóśźż`), czas, liczba stron i błędy.
Bez `--engine` mierzony jest tylko lokalny `pymupdf4llm`; inne silniki (także serwerowe) tylko na
jawne `--engine`, które można powtarzać. Obraz dla silnika bez OCR jest pomijany. W katalogu
korpusu nic nie jest zapisywane — `bench` loguje tylko na stderr, bez pliku `logs/pdf2md.log`.
Marker jest mierzony na całym dokumencie (bez limitu `marker_max_pages`). Wymaga dodatku `bench`
(`uv sync --extra bench`); bez niego błąd `missing_dependency`. Katalog bez par dokument + wzorzec to błąd użycia `empty_corpus`. Mały
korpus wbudowany: `tests/fixtures/bench/`; własny zrobisz generatorem
`scripts/przygotuj_bench.py` (wariant czysty i zepsuty strony PDF z warstwą tekstu).

## Tryb maszynowy i kody wyjścia

```
pdf2md convert skan.pdf --json > wynik.json 2> dziennik.log
pdf2md list-engines --json
pdf2md doctor --json
```

Opcję `--json` mają: `convert`, `scan`, `compare`, `bench`, `list-engines`, `list-llm`, `list-profiles`,
`doctor`. Na **stdout** trafia wtedy wyłącznie **jeden dokument JSON** (także przy błędzie
użycia i przerwaniu), w czystym ASCII (`\uXXXX`), a dzienniki, komunikaty błędów oraz wszystko,
co silnik wypisze na stdout (także `os.write(1, …)` i procesy potomne) idzie na **stderr**.
Komendy `forms`, `history` i `config` nie mają `--json` i działają jak dotąd. Wartość
`--password` i klucze API są maskowane (`***`, bez progu długości) w komunikatach JSON, na
stderr, w dzienniku i w historii. Każdy dokument ma klucze
`schema_version`, `pdf2md_version`, `command`, `ok`, `exit_code`, `error` (`code` + `message`)
i `data`. Pełny schemat i lista kodów: `docs/USAGE.md`, sekcja „Tryb maszynowy”.

Kody wyjścia (`convert`, `scan`, `compare`, `bench`, listy, `doctor` — także bez `--json`):

| Kod | Znaczenie |
| --- | --- |
| `0` | wszystko udane |
| `1` | co najmniej jeden plik lub silnik nieudany (w tym `empty_output`), silnik/LLM niedostępny albo przerwanie |
| `2` | błąd użycia (zła opcja, brak pliku, nieznany silnik lub profil, brak hasła) |

Kody błędów pliku: `empty_output`, `conversion_error`, `engine_error`, `io_error`,
`internal_error`. Kody błędów komendy: `usage_error`, `file_not_found`, `no_input_files`,
`unsupported_input`, `unknown_engine`, `retired_engine` (silnik usunięty z pdf2md — komunikat
podaje zamiennik), `invalid_profile`, `unknown_llm`, `password_required`,
`ocr_required`, `empty_corpus`, `engine_unavailable`, `llm_unavailable`, `missing_dependency`,
`io_error` (w `convert` brak dostępu przy sprawdzaniu zwykłej ścieżki, np. `z/q.pdf`,
błąd przy sprawdzaniu dosłownej ścieżki ze znakami wzorca,
zerwane dowiązanie pod tą nazwą lub błąd listowania katalogu podanego bez znaków wzorca),
`conversion_failed`, `internal_error`, `interrupted`.

`compare` kończy się kodem `1`, gdy co najmniej jeden uruchomiony silnik zakończył się błędem
(udane wyniki zostają zapisane); silnik pominięty jako niedostępny nie jest błędem. `scan` przy
`empty_output` niczego nie zapisuje i nie nadpisuje istniejącego `book.md`.

## forms — pola formularza PDF

```
pdf2md forms formularz.pdf --format json --output pola.json
```

Wyciąga pola formularza (nazwa + wartość + typ) do `md` (domyślnie) / `json` / `csv`; bez
`--output` wynik idzie na stdout. Obsługuje formularze wielostronicowe; PDF bez pól → komunikat.

## history — historia konwersji

```
pdf2md history                       # ostatnie wpisy
pdf2md history --engine marker       # filtr po silniku
pdf2md history --csv historia.csv    # eksport do CSV
pdf2md history --clear               # wyczyść (z potwierdzeniem)
```

Każda konwersja (sukces i błąd) trafia do lokalnej bazy SQLite obok configu.

## Diagnostyka i konfiguracja

```
pdf2md list-engines          # silniki + wymóg GPU
pdf2md list-llm              # dostawcy LLM
pdf2md list-profiles         # profile skanowania i presety
pdf2md doctor                # diagnostyka środowiska

pdf2md config show                  # pokaż konfigurację
pdf2md config set KLUCZ WARTOŚĆ     # ustaw wartość (np. epub_backend calibre)
pdf2md config edit                  # otwórz config.toml w edytorze
```

## W GUI

To samo z poziomu okna:

- **Silnik / LLM / profil** — selektory nad przyciskiem KONWERTUJ.
- **Ekstrahuj obrazy z PDF** — checkbox per-sesja (wyszarzony dla Doclinga, który robi to
  in-place; dla Markera dostępny, bo automatyczne wykrywanie może pominąć część ilustracji).
- **Folder wyjściowy** — pole ze ścieżką (puste = obok pliku źródłowego).
- **Zaszyfrowany PDF** — przy starcie konwersji pojawia się dialog hasła (maskowane echo,
  ponawianie przy złym haśle).
- **Pusty wynik** — plik, dla którego silnik nie zwrócił tekstu, trafia do błędów z komunikatem
  „Pusty wynik konwersji (empty_output)…” i nie jest zapisywany (dla skanów wybierz silnik z OCR).
- **Anuluj** — przerywa konwersję na najbliższej granicy strony/pliku (ukończone pliki zostają).
- **Eksport do EPUB** — po konwersji okno podsumowania oferuje eksport wyniku do EPUB (backend
  wg profilu: pandoc | native | calibre; gdy niedostępny — pierwszy dostępny w tej kolejności,
  patrz „Profile skanowania”).
- **Ustawienia** (⚙) — klucze API, ustawienia domyślne, Ollama (przycisk „Wykryj modele”).
