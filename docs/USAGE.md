# Uzycie pdf2md

Ten dokument opisuje codzienna prace z GUI i CLI pdf2md. Konfiguracja jest wspolna dla obu interfejsow i jest zapisywana w `~/.config/pdf2md/config.toml`.

## API HTTP (`pdf2md serve`)

Dodatek `server` pozwala zlecać konwersje przez HTTP bez uruchamiania GUI. Serwer domyślnie
nasłuchuje tylko lokalnie. [Instalacja, przykłady żądań i zabezpieczenia](API.md).
Pod adresem usługi działa też [aplikacja w przeglądarce](API.md#aplikacja-w-przeglądarce-pwa),
przygotowana pod telefon.

## Serwer MCP (`pdf2md mcp`)

Klient MCP uruchamia `pdf2md mcp` przez stdio. Narzędzia pozwalają sprawdzić PDF, wybrać silnik,
wysłać dokument do kolejki i pobrać wynik bez czekania na konwersję w jednym wywołaniu.
Limit czasu w sekundach, długość podglądu i katalog wyników ustawisz odpowiednio przez
`PDF2MD_MCP_TIMEOUT`, `PDF2MD_MCP_PREVIEW_CHARS` i `PDF2MD_MCP_OUTPUT_DIR`.
Nazwy bez `PDF2MD_` są ignorowane. Błędne ustawienia MCP nie blokują konwersji z CLI.
Przy błędzie składni w `config.toml` polecenie `pdf2md mcp` zgłasza błąd i nie zmienia pliku.
[Konfiguracja i przykładowa kolejność wywołań](MCP.md).

## PDF z warstwą tekstu (CLI)

Jeśli wynikiem ma być przeszukiwalny PDF zamiast Markdownu, zainstaluj dodatek
`uv sync --extra ocr-pdf`. Potrzebne są także Tesseract z danymi językowymi
oraz Ghostscript. Dostępność Tesseracta i języka polskiego sprawdzisz przez `pdf2md doctor`.

```bash
pdf2md ocr-pdf skan.pdf -o skan-ocr.pdf --lang pol+eng
```

Podaj osobną ścieżkę wyniku. Polecenie nie nadpisuje oryginału, a strony, które
już mają tekst, pomija przy OCR. Domyślne języki to `pol+eng`.

## GUI krok po kroku

Uruchom aplikacje (wymaga dodatku `gui` — `pdf2md[gui]`, zob. [INSTALL.md](INSTALL.md#2a-gui--dodatek-gui)):

```bash
pdf2md-gui
```

Mozesz tez przekazac pliki startowe:

```bash
pdf2md-gui raport.pdf skan.pdf
```

### Elementy okna

| Element | Do czego sluzy |
|---|---|
| `Dodaj pliki...` | Otwiera wybor plikow PDF i dodaje je do listy konwersji. |
| `Wyczysc liste` | Usuwa wszystkie pliki z aktualnej kolejki. |
| Lista plikow | Pokazuje PDF-y, ktore zostana przetworzone. |
| `Silnik` | Wybiera engine konwersji. Niedostepne silniki sa wyszarzone. |
| `Wlacz post-processing LLM` | Uruchamia opcjonalne czyszczenie Markdown przez LLM. |
| `Dostawca` | Wybiera LLM: Ollama, Claude, OpenAI albo Gemini. |
| `Model` | Nadpisuje domyslny model tylko dla aktualnego uruchomienia. Puste pole oznacza fallback providera. |
| `Folder wynikowy` | Katalog dla plikow `.md`. Puste pole zapisuje wynik obok pliku zrodlowego. |
| Pasek postepu | Pokazuje aktualnie przetwarzany plik i procent wykonania. |
| `KONWERTUJ` | Startuje konwersje calej kolejki. |
| `Log` | Pokazuje start, sukcesy, bledy i podsumowanie. |
| `Podglad` | Pokazuje ostatni zapisany Markdown. |

### Typowy workflow

1. Kliknij `Dodaj pliki...` i wybierz jeden lub wiele PDF-ow.
2. Wybierz silnik. Dla prostych PDF-ow tekstowych zacznij od PyMuPDF4LLM, dla skanow od Markera albo Doclinga.
3. Opcjonalnie wlacz LLM i wybierz dostawce oraz model.
4. Ustaw folder wynikowy albo zostaw pole puste, zeby zapisac Markdown obok PDF-a.
5. Kliknij `KONWERTUJ`.
6. Sprawdz zakladke `Log`, a po sukcesie `Podglad`.
7. Po zakonczonej konwersji mozesz otworzyc folder wynikowy. Przycisk pojawia sie tylko wtedy, gdy co najmniej jeden plik zostal zapisany.
8. Jesli Pandoc jest dostepny, okno podsumowania moze zaoferowac eksport ostatnich wynikow do EPUB.

### Ustawienia GUI

Menu `Plik -> Ustawienia` albo skrot `Ctrl+,` otwiera wspolny dialog ustawien.

| Zakladka | Ustawienia |
|---|---|
| `Klucze API` | Anthropic, OpenAI i Gemini. Przyciski `Testuj` sprawdzaja, czy klucz jest wpisany i czy SDK jest dostepne. |
| `Domyslne ustawienia` | Domyslny silnik, domyslny folder wynikowy, jezyk OCR i `Docling device`. |
| `Ollama` | URL lokalnej Ollamy i wykrywanie zainstalowanych modeli. |

`Docling device` przyjmuje `auto`, `cpu` albo `cuda`. Tryb `auto` uzywa wspolnego smoke testu CUDA, wiec stare lub niekompatybilne GPU nie powinno powodowac crasha silnika.

### Diagnostyka GUI (log)

Na Windows `pdf2md-gui` jest gui-scriptem (exe bez okna konsoli), wiec komunikaty nie ida na stdout. Diagnostyke znajdziesz w pliku logu: `~/.config/pdf2md/logs/gui.log` (rotacja 5 MB, poziom INFO). Na wszystkich platformach dziala tez zakladka `Log` w oknie. Gdy zglaszasz problem z GUI, dolacz `gui.log`.

## CLI reference

Glowne polecenie:

```bash
pdf2md [OPTIONS] COMMAND [ARGS]...
```

Wersja:

```bash
pdf2md --version
```

### `pdf2md convert`

Konwertuje jeden lub wiele plikow PDF do Markdown albo EPUB.

```bash
pdf2md convert FILES... [OPTIONS]
```

| Opcja | Znaczenie |
|---|---|
| `--engine`, `-e` | Silnik konwersji, np. `pymupdf4llm`, `marker`, `docling`, `mineru`, `pdf-craft`. Bez opcji uzywa `conversion.default_engine`. |
| `--output`, `-o` | Plik wyjsciowy `.md`/`.epub` dla jednego pliku albo katalog dla wielu plikow. |
| `--output-dir` | Katalog wynikowy dla batcha. Nie lacz z `--output`. |
| `--epub-backend` | Backend eksportu EPUB: `pandoc`, `native`, `calibre`. Bez opcji uzywa `conversion.epub_backend` (domyslnie `pandoc`). Dziala tylko przy wyjsciu `.epub`. |
| `--llm` | Dostawca LLM: `none`, `ollama`, `local`, `claude`, `openai`, `gemini`. Domyslnie `none`. `local` = wlasny serwer zgodny z OpenAI z sekcji `[local_llm]` (zob. docs/CONFIGURATION.md). |
| `--llm-model` | Model LLM dla tego uruchomienia, np. `gpt-4.1-mini` albo `qwen2.5:14b`. |
| `--llm-mode` | Tryb LLM: `none`, `whole_document`, `by_page`, `by_chunk`, `by_heading`. |
| `--lang` | Jezyk OCR, domyslnie `pol+eng`. |
| `--password` | Haslo do zaszyfrowanych PDF-ow w tym uruchomieniu. Zaszyfrowany plik bez hasla → czytelny blad. W GUI haslo pyta osobny dialog. |
| `--dry-run` | Pokazuje plan konwersji bez zapisu plikow. |
| `--allow-empty` | Dopuszcza pusty wynik. Domyslnie pusty Markdown to blad `empty_output` (kod wyjscia 1, plik nie jest zapisywany). |
| `--json` | Tryb maszynowy: na stdout wylacznie jeden dokument JSON, dzienniki na stderr. Zob. [Tryb maszynowy](#tryb-maszynowy---json). |
| `--verbose`, `-v` | Wlacza bardziej szczegolowy output. |

Kody wyjscia: `0` — wszystkie pliki udane, `1` — co najmniej jeden plik nieudany (takze pusty
wynik), `2` — blad uzycia. Pelna lista kodow: [Kody wyjscia i kody bledow](#kody-wyjscia-i-kody-bledow).

**Kolizja nazw (`usage_error`).** Jesli dwa pliki mialyby ten sam wynik, np. `x/r.pdf` i `y/r.pdf`
przy `--output-dir out` lub `-o out`, albo `skan.pdf` i `skan.jpg` obok siebie, `convert` wymienia
oba pliki i konczy sie kodem `2` przed pierwsza konwersja. Zmien nazwe jednego z plikow albo
wybierz osobne katalogi wynikowe. Ponowienie konwersji jednego pliku nadal zastepuje jego wynik.

**Pusty wynik (`empty_output`).** Jesli silnik zwroci pusty Markdown (`markdown.strip() == ""`) —
typowo skan bez warstwy tekstowej przetwarzany silnikiem bez OCR — plik jest liczony jako
**nieudany**: wynik nie jest zapisywany (istniejacy plik wyjsciowy nie jest nadpisywany), obrazy
z `--extract-images` nie sa wyciagane, historia dostaje wpis bledu, a komenda konczy sie kodem `1`.
`--allow-empty` przywraca zapis pustego pliku i kod `0` (w JSON plik ma wtedy ostrzezenie
`empty_output: ...` w `warnings`). Pusty wynik silnika nie jest wysylany do LLM
(post-processing jest pomijany). Plik Markdown jest podmieniany atomowo (plik tymczasowy obok
celu + `os.replace`); nowy plik dostaje zwykle uprawnienia (0666 ograniczone umask, np. 0644
przy umask 022), istniejacy zachowuje swoje. Silnik Docling przygotowuje obrazy
(`<nazwa>_artifacts/`) w ukrytym katalogu tymczasowym `.pdf2md_stage_*` obok celu; do katalogu
wyniku trafiaja razem z ostatecznym dokumentem (takze po LLM i przy eksporcie przez CLI).
Przy pustym wyniku albo bledzie — rowniez bledzie koncowego zapisu dokumentu lub publikacji
ktoregos obrazu — zostaje poprzedni zestaw: podmienione obrazy wracaja, nowe pliki znikaja,
cudze pliki nie sa usuwane. Wycofanie dziala w obrebie procesu; nie chroni przed naglym
przerwaniem (np. zanik zasilania). To samo dotyczy `compare`, `scan`, biblioteki (`Converter`
dopisuje ostrzezenie `empty_output: ...` do `result.warnings` i nie zapisuje pliku) oraz GUI
(plik trafia do bledow z komunikatem „Pusty wynik konwersji (empty_output)…”).

Przyklady:

```bash
pdf2md convert dokument.pdf --engine pymupdf4llm
```

```text
Raport koncowy
Pliki: 1/1
Silnik: PyMuPDF4LLM
```

Batch z jawnym katalogiem wynikowym:

```bash
pdf2md convert "pdfy/*.pdf" --engine docling --output-dir ./markdown
```

Jesli istnieje plik `r[1].pdf`, `pdf2md convert "r[1].pdf"` wybiera go zamiast `r1.pdf`.
W poleceniu `pdf2md convert r1.pdf "z/*.pdf"` brak katalogu `z` lub dopasowan nie przeszkadza
w konwersji `r1.pdf`. Jesli jednak nie mozna odczytac listy plikow w `z`, program zwraca
`io_error` (kod 1) przed konwersja pierwszego pliku. Przy wzorcu `z/*/x.pdf` niedostepny
katalog `z` oznacza brak dopasowan, bo czesc katalogowa wzorca zawiera `*`.

Eksport EPUB:

```bash
pdf2md convert ksiazka.pdf --engine pymupdf4llm --output ksiazka.epub
```

Wybor backendu EPUB (`pandoc` domyslnie, `native` = wbudowany builder `ebooklib` bez Pandoca,
`calibre` = `ebook-convert` z fallbackiem na Pandoc):

```bash
pdf2md convert ksiazka.pdf --output ksiazka.epub --epub-backend native
```

Plan bez konwersji:

```bash
pdf2md convert dokument.pdf --engine marker --dry-run
```

LLM przez Ollama:

```bash
pdf2md convert dokument.pdf --engine marker --llm ollama --llm-mode by_heading --llm-model qwen2.5:14b
```

LLM przez API:

```bash
ANTHROPIC_API_KEY=... pdf2md convert raport.pdf --llm claude --llm-mode whole_document
```

### `pdf2md compare`

Konwertuje jeden plik **wszystkimi dostepnymi silnikami** i pokazuje metryki obok siebie —
przydatne, gdy nie wiesz, ktory silnik da najlepszy wynik dla danego dokumentu.

```bash
pdf2md compare FILE [OPTIONS]
```

| Opcja | Znaczenie |
|---|---|
| `--output-dir` | Katalog na wyniki per silnik. Domyslnie obok pliku zrodlowego. |
| `--lang` | Jezyk OCR dla silnikow OCR, domyslnie `pol+eng`. |
| `--llm-score` | Ocena jakosci kazdego wyniku przez LLM (0–100). Domyslnie wylaczone. |
| `--llm` | Dostawca LLM do `--llm-score` (domyslnie pierwszy dostepny). |
| `--llm-model` | Model LLM do `--llm-score`. |
| `--allow-empty` | Dopuszcza pusty wynik silnika (domyslnie: blad `empty_output`, plik nie powstaje). |
| `--json` | Tryb maszynowy — zob. [Tryb maszynowy](#tryb-maszynowy---json). |
| `--verbose`, `-v` | Szczegolowy output. |

Kazdy silnik zapisuje swoj wynik jako `<plik>_<silnik>.md`, a tabela pokazuje czas konwersji,
liczbe znakow, liczbe naglowkow i tabel. Silniki niedostepne (GPU/usluga) sa pomijane z adnotacja,
a blad jednego silnika nie przerywa calego porownania. Silnik, ktory zwrocil pusty Markdown, jest
liczony jako blad (`empty_output`). Kody wyjscia: `0` — kazdy uruchomiony silnik dal wynik,
`1` — co najmniej jeden uruchomiony silnik zakonczyl sie bledem (wyniki udanych silnikow zostaja
zapisane) albo brak dostepnych silnikow, `2` — blad uzycia. Silnik pominiety jako niedostepny
(`skipped`) sam w sobie nie jest bledem. Scan Pipeline jest w `compare` uruchamiany bez profilu,
wiec jego jedynym silnikiem OCR jest zapasowy Marker (dodatek `marker`) — gdy Marker nie dziala, pipeline trafia do
`skipped` (a nie do bledow), takze wtedy, gdy inne silniki OCR sa dostepne.

```bash
pdf2md compare dokument.pdf --output-dir ./porownanie
```

Z ocena jakosci przez LLM:

```bash
pdf2md compare dokument.pdf --llm-score --llm claude
```

### `pdf2md bench`

Mierzy jakosc rozpoznanego tekstu na polskim: dla kazdego silnika podaje blad znakowy, trafnosc
polskich znakow, czas, liczbe stron i liczbe bledow. Wymaga dodatku `bench` (`rapidfuzz`):
`uv sync --extra bench` albo `pip install 'pdf2md[bench]'`.

```bash
pdf2md bench KATALOG [--engine SILNIK ...] [--lang pol+eng] [--json]
```

| Opcja | Znaczenie |
|---|---|
| `--engine`, `-e` | Silnik do pomiaru; mozna powtarzac (kolejnosc wierszy = kolejnosc opcji). Domyslnie **tylko** `pymupdf4llm` — lokalny, bez polaczen sieciowych. Silnik serwerowy albo zdalny jest uruchamiany wylacznie wtedy, gdy wskazesz go jawnie. |
| `--lang` | Jezyk OCR dla silnikow OCR, domyslnie `pol+eng`. |
| `--json` | Tryb maszynowy — zob. [Tryb maszynowy](#tryb-maszynowy---json). |
| `--verbose`, `-v` | Szczegolowy output. |

Podaj pelna nazwe silnika, nie prefiks. Pole `lang` oznacza jezyk **zadany**, nie potwierdzony przez silnik. Adaptery bez obslugi jezyka OCR (m.in. Docling) moga go pominac.

**Korpus** to katalog (przeszukiwany rekurencyjnie): kazdy dokument (PDF/JPG/PNG/TIFF) ma obok
wzorzec `.txt` (UTF-8) o tej samej nazwie, np. `strona1.png` + `strona1.txt`. Dokument bez wzorca
(`missing_reference`), z pustym wzorcem (`empty_reference`) albo z wzorcem, ktorego nie da sie
odczytac jako UTF-8 (`unreadable_reference`), jest pomijany i wymieniony w wyniku. Obraz dla silnika
bez OCR jest pomijany dla tego silnika (`ocr_required`). W katalogu korpusu nic nie jest zapisywane
— wyniki silnikow trafiaja do katalogu tymczasowego, a `bench` loguje tylko na stderr (bez pliku
`logs/pdf2md.log` w katalogu roboczym, takze z `--verbose`). Marker jest mierzony na calym
dokumencie: `marker_max_pages` z configu jest pomijany tylko w tym pomiarze. Sciezke do
prywatnego korpusu podajesz w wywolaniu; nie trzymaj prywatnych dokumentow w repozytorium.

Wbudowany maly korpus: `tests/fixtures/bench/` — jedna strona polskiej prozy z
`tests/fixtures/test_text_1page.pdf` w trzech wariantach (strona PDF z warstwa tekstu, czysty
render PNG 150 DPI, zepsuty JPEG 110 DPI) z wzorcem z warstwy tekstu. Wlasny korpus z PDF-a z
warstwa tekstu zrobisz generatorem (renderowanie na CPU, wymaga `pymupdf` z dodatku `images`):

```bash
python scripts/przygotuj_bench.py ksiazka.pdf /sciezka/poza/repo/korpus --pages 10-12
pdf2md bench /sciezka/poza/repo/korpus --engine pymupdf4llm --engine docling
```

Generator jest deterministyczny (stale ziarno `--seed`, domyslnie `1112`): wariant zepsuty to
render w `--broken-dpi` (domyslnie 110), obrot o 1,2°, rozmycie Gaussa (promien 0,8), szum
z generatora pseudolosowego i JPEG o jakosci 35. Strona bez warstwy tekstu jest odrzucana (brak
wzorca), generator konczy sie wtedy kodem `2` i niczego nie zapisuje.

**Miary.** Przed porownaniem oba teksty sa normalizowane: Unicode NFC; cudzyslowy „ ” “ « » → `"`,
‚ ‘ ’ → `'`; polpauza, pauza, minus → `-`; wielokropek → `...`; ligatury (ﬁ, ﬂ…) → litery; twarde
i waskie spacje → spacja; konce wierszy CRLF/CR → LF; przeniesienie wyrazu (`wyra-` + nowy
wiersz + mala litera) i miekki dywiz na koncu wiersza scalone; pozostale miekkie dywizy i znaki
zerowej szerokosci usuniete; kazdy ciag bialych znakow → jedna spacja. Z wyniku
silnika (Markdown) zdejmowane sa ponadto znaczniki: naglowki `#`, cytaty `>`, wyroznienia `*`/`_`,
kod `` ` ``, odnosniki (zostaje ich tekst), obrazy, linie poziome i komentarze HTML. Wielkosc
liter i interpunkcja zostaja.

- *Blad znakowy* (`cer`) = odleglosc Levenshteina / liczba znakow wzorca. Moze przekroczyc 100%
  (np. gdy model dopisuje zmyslony tekst).
- *Trafnosc polskich znakow* (`polish_accuracy`) = odsetek znakow `ąćęłńóśźż` (takze wielkich)
  wzorca, ktore w wyrownaniu Levenshteina maja identyczny odpowiednik w wyniku; `null`, gdy wzorzec
  nie ma polskich znakow.
- Miary silnika sa liczone z sumy licznikow udanych pomiarow (srednia wazona dlugoscia wzorca, nie
  srednia procentow). Dokumenty z bledem (w tym `empty_output`) nie wchodza do miar — sprawdzaj
  kolumne bledow. Czas na strone liczony jest z udanych pomiarow.

Kody wyjscia: `0` — kazdy dokument zmierzony albo pominiety, `1` — blad dokumentu
(`conversion_failed`), niedostepny silnik (`engine_unavailable`) albo brak dodatku `bench`
(`missing_dependency`), `2` — blad uzycia (brak katalogu, nieznany silnik, korpus bez par:
`empty_corpus`).

### `pdf2md forms`

Wyciaga pola formularza PDF (nazwa + wartosc + typ) do JSON, CSV albo tabeli Markdown.

```bash
pdf2md forms FILE [OPTIONS]
```

| Opcja | Znaczenie |
|---|---|
| `--format` | Format wyjscia: `md` (domyslnie), `json`, `csv`. |
| `--output`, `-o` | Plik wyjsciowy. Bez opcji wynik idzie na stdout. |

Obsluguje formularze wielostronicowe (AcroForm). PDF bez pol → komunikat „Brak pol formularza"
i czyste zakonczenie (exit 0), zeby dobrze zachowywac sie w skryptach.

```bash
pdf2md forms formularz.pdf --format json --output pola.json
```

### `pdf2md scan`

Sklada skan ksiazki do Markdown/EPUB wedlug profilu (Scan Pipeline).

```bash
pdf2md scan FILE [OPTIONS]
```

| Opcja | Znaczenie |
|---|---|
| `--profile`, `-p` | Profil skanowania, domyslnie `balanced`. |
| `--output`, `-o` | Katalog wyjsciowy, domyslnie `output`. |
| `--llm` | Dostawca korekty LLM (`none`, `ollama`, `local`, `claude`, `openai`, `gemini`); nadpisuje `llm_cleanup` profilu, `none` wylacza korekte. Bez flagi decyduje profil. |
| `--llm-model` | Model korekty LLM; nadpisuje `llm_cleanup.model` profilu. |
| `--keep-work` | Zachowuje katalog roboczy `work/` (debug). |
| `--allow-empty` | Dopuszcza pusty wynik (domyslnie: blad `empty_output`, kod wyjscia 1). |
| `--json` | Tryb maszynowy — zob. [Tryb maszynowy](#tryb-maszynowy---json). |
| `--verbose`, `-v` | Szczegolowy output. |

Kody wyjscia: `0` — sukces, `1` — konwersja nieudana (takze pusty wynik) albo silnik niedostepny,
`2` — blad uzycia. Przy `empty_output` Scan Pipeline niczego nie eksportuje: `book.md`, EPUB
i raport nie powstaja, a pliki istniejace z wczesniejszego uruchomienia nie sa nadpisywane.

`book.md`, `report.html`, `book.epub` i ilustracje (`images/`) sa publikowane razem. Gdy
publikacja sie nie uda (np. `images` jest plikiem, pod nazwa ilustracji istnieje katalog,
dowiazanie prowadzi poza katalog wyniku albo zabraknie miejsca), komenda konczy sie bledem
`io_error` (kod 1; w `--json` komunikat wskazuje sciezke do usuniecia lub przeniesienia),
a poprzednie wyniki zostaja bajt w bajt. Tak samo konczy sie blad zapisu `book.epub`; brak
opcjonalnego ebooklib tylko pomija EPUB (poprzedni `book.epub` zostaje). Anulowanie albo blad
usuwa katalog roboczy, chyba ze podano `--keep-work`.

Silnik OCR i korekta LLM (szczegoly: [SCAN_PROFILES.md](SCAN_PROFILES.md)):

- silnik OCR z profilu jest dopasowywany wylacznie po kluczu katalogu; nieznana nazwa to blad
  uzycia (`invalid_profile`, kod 2) z lista poprawnych kluczy. Gdy silnik z profilu jest
  niedostepny, uzywany jest nastepny kandydat, a na koncu zapasowy Marker; gdy zaden — `engine_unavailable` (kod 1);
- korekta LLM dziala tylko dostawca wskazanym w `llm_cleanup` profilu albo flaga `--llm`.
  Dostawca niedostepny → brak korekty z ostrzezeniem, nigdy inny dostawca. Dostawca chmurowy
  jest uzywany wylacznie wtedy, gdy profil albo flaga wskazuje go wprost — sam klucz API nic
  nie wlacza. Profile wbudowane sa w calosci lokalne;
- ostrzezenia pipeline'u (alias `paddleocr`, silnik zapasowy, pominieta korekta, nieobslugiwane
  sekcje profilu) trafiaja na stderr oraz do `data.file.warnings` w `--json`.

To samo dotyczy `pdf2md convert --engine scan-pipeline --profile <profil>`: profil trafia do
silnika, `--llm`/`--llm-model` nadpisuja `llm_cleanup`, a generyczny post-processing
(`--llm-mode`, preset `conversion.llm`) nie jest dla tego silnika uruchamiany. Dodatkowo:

- `convert -e scan-pipeline` zapisuje tylko plik `-o` (`.md` albo `.epub`) i jego ilustracje
  w `<nazwa>_images/` obok niego, pod nazwami z tresci (`<sha256>.png`) — inny dokument
  w tym samym katalogu (takze `x.md` obok `x.epub`) ich nie nadpisze; nazwy ze spacjami
  dzialaja (odnosnik `![](<...>)`). Katalog roboczy powstaje obok
  pliku wyniku i jest usuwany. Do utworzenia zestawu `book.md`, `book.epub` i `report.html`
  sluzy `pdf2md scan`. `convert` nie zostawia w biezacym katalogu ksiazki ani ilustracji.
- API Pythona: `Converter().convert(pdf, ScanPipelineEngine(), output_path=...)` dziala jak
  `convert` wyzej; `engine_kwargs={"output_dir": None}` (albo `""`) znaczy to samo co brak
  klucza. Niepuste `output_dir` tworzy w nim pelny zestaw (`book.md`, raport, EPUB, `images/`),
  a `output_path` w innym katalogu dostaje ten sam Markdown z odnosnikami wskazujacymi
  ilustracje zestawu (wzglednie, np. `../ksiazka/images/...`; na innym dysku Windows sciezka
  bezwzgledna) — ilustracje nie sa kopiowane drugi raz, obce odnosniki zostaja bez zmian,
  a blad zapisu `output_path` wycofuje caly zestaw.
- Odnosniki do plikow generowane przez pdf2md (`--extract-images`, ilustracje skanu) koduja
  znaki o znaczeniu w URL: `%`, `#`, `?`, `:`, `&`, `<`, `>` — dokument `Raport #1.md`
  wskazuje `Raport %231_images/...`, czyli katalog `Raport #1_images/`.

- `convert -e scan-pipeline --dry-run` (tekst i `--json`) pokazuje dostawce korekty **wskazanego**
  przez profil albo flage (wiersz `LLM` / pole `llm`; `none` / `null`, gdy korekta jest
  wylaczona). Zaden z formatow planu nie wysyla stron ani innej tresci dokumentu do zadnego
  dostawcy, a z dostawcami chmurowymi w ogole sie nie laczy. Oba formaty wykonuja natomiast —
  niezaleznie od silnika i wskazanego dostawcy — ogolne lokalne zapytanie diagnostyczne
  `GET http://localhost:11434/api/tags`; stad wiersz `Ollama` / pole `plan.tools.ollama`
  (czy lokalna Ollama odpowiada). Gdy wskazanym dostawca jest Ollama, zapytanie trafia wiec do
  tego samego lokalnego serwera, ale pozostaje diagnostyka narzedzi: nie przesyla stron i nie
  decyduje o tym, czy korekta sie odbedzie. Dla profilu `balanced` podglad sprawdza tez
  dostepnosc silnika PaddleOCR-VL przez `GET /v1/models`. Oba zapytania sa bez tresci dokumentu;
- wynik `--json` zwyklej konwersji podaje w `llm` dostawce **faktycznie uzytego**, czyli tego,
  u ktorego korekta choc jednej strony zostala rzeczywiscie wywolana, a `null`, gdy zadna
  strona nie zostala wyslana (korekta wylaczona, dostawca niedostepny, same puste strony albo
  blad przed pierwszym wywolaniem modelu). Gdy przebieg konczy sie bledem juz po rozpoczeciu
  korekty (np. `io_error` przy zapisie `book.md`), `llm` nadal wskazuje dostawce, do ktorego
  strony trafily. `llm_mode` pozostaje `none`;
- dostepnosc (`plan.engine_available` i wiersz „Silnik dostepny”) jest liczona dla profilu tego
  wywolania: silnik OCR z profilu albo zapasowy Marker; bez `--profile` — tylko Marker. Gdy zaden
  z nich nie dziala, konwersja nie startuje (`engine_unavailable`, kod 1), nawet jesli inne
  silniki OCR sa zainstalowane.

### `pdf2md list-engines`

Pokazuje katalog znanych silnikow, status instalacji, OCR, LLM, licencje i podpowiedz instalacji.

```bash
pdf2md list-engines
pdf2md list-engines --json
```

### `pdf2md list-llm`

Pokazuje status dostawcow LLM, domyslne modele i wymagania kluczy API.

```bash
pdf2md list-llm
pdf2md list-llm --json
```

### `pdf2md list-profiles`

Pokazuje profile skanowania i presety konwersji (wbudowane + uzytkownika).

```bash
pdf2md list-profiles
pdf2md list-profiles --json
```

### `pdf2md doctor`

Diagnozuje srodowisko:

- system i Python,
- PyTorch, `torch.cuda.is_available()` i realny `cuda_usable()` smoke test,
- Tesseract i jezyki `pol`/`eng`,
- Poppler,
- Pandoc,
- Ollama i modele (oraz czy model z `ollama_model` jest na serwerze),
- dostawca `local` (serwer zgodny z OpenAI): adres, model, czy odpowiada na `/v1/models`,
- silniki konwersji,
- obecne klucze API.

```bash
pdf2md doctor
pdf2md doctor --probe-remote   # sprawdź też local_llm_url spoza tego komputera
```

Domyślnie `doctor` (i `list-llm`) łączy się z serwerem `local` tylko, gdy adres wskazuje ten
komputer (`localhost`, `127.0.0.0/8`, `::1`). Adres w sieci jest sprawdzany dopiero z
`--probe-remote` albo przy faktycznym użyciu (`--llm local`). Pusty `local_llm_url` = żadnych
połączeń.

To polecenie jest pierwszym miejscem do sprawdzenia problemow typu: CUDA jest widoczna dla PyTorcha, ale kernel dla danej karty nie istnieje i silnik musi przejsc na CPU.

`pdf2md doctor --json` zwraca ten sam raport jako JSON (ma pierwszenstwo przed `--plain`).
Klucze API sa w nim raportowane wylacznie jako `true`/`false` (ustawiony / brak) — bez maski sekretu.

### Tryb maszynowy (`--json`)

Opcje `--json` maja komendy: `convert`, `scan`, `compare`, `bench`, `list-engines`, `list-llm`,
`list-profiles`, `doctor`. Zasady:

- na **stdout** trafia **wylacznie jeden dokument JSON** (zakonczony znakiem nowej linii) —
  takze przy bledzie uzycia (np. brak argumentu, nieznana opcja, nieznana komenda), bledzie
  nieoczekiwanym i przerwaniu (Ctrl+C);
- dokument jest czystym ASCII: znaki spoza ASCII sa zapisane jako `\uXXXX`, wiec wynik nie zalezy
  od kodowania stdout (UTF-8, CP1252, ASCII);
- dzienniki, pasek postepu, komunikaty bledow (`Error: ...`, `Blad: <plik>: ...`) i wszystko, co
  silnik wypisze na stdout — `print`, bezposredni zapis na deskryptor 1 (`os.write(1, ...)`,
  biblioteki C) oraz wyjscie procesow potomnych — idzie na **stderr**; stderr nie jest wyciszany.
  Na czas komendy deskryptor 1 jest przekierowany na stderr i po niej przywracany (na Windows
  razem z uchwytem `STD_OUTPUT_HANDLE`); gdy stdout jest podmieniony przez program osadzajacy
  (np. `CliRunner`), przekierowanie dotyczy tylko `sys.stdout` Pythona;
- `--json` razem z `--help` wypisuje zwykla pomoc; liczy sie tylko `--json`/`--help` w roli
  opcji — wartosc innej opcji (np. `--llm-model --help`, `-o --json`) i argumenty po `--`
  nie wlaczaja ani nie wylaczaja trybu maszynowego;
- komendy spoza listy (`forms`, `history`, `config`) nie maja opcji `--json` i dzialaja jak dotad:
  jej uzycie to zwykly blad Clicka na stderr (kod 2), bez dokumentu JSON. `forms --format json`
  pozostaje bez zmian;
- bufor stdio biblioteki C (`printf`/`fputs` natywnych bibliotek silnikow) jest oprozniany
  (`fflush(NULL)`) przed przywroceniem deskryptora 1, wiec takze takie wyjscie trafia na
  stderr, a nie na stdout za dokumentem JSON;
- wartosc `--password` i klucze API sa maskowane (`***`) w polach `message` i `warnings`, a takze
  — niezaleznie od `--json` — w komunikatach na stderr, w dzienniku (konsola i `logs/pdf2md.log`)
  oraz w historii konwersji. Maskowanie nie ma progu dlugosci: krotkie haslo (np. `1`) zostanie
  zastapione wszedzie, gdzie wystapi w komunikacie, rowniez w sciezce cytowanej w tekscie bledu.
  Pola strukturalne (`input`, `output`) i tresc dokumentu pozostaja doslowne. To samo robi
  biblioteka: `Converter.convert(..., password=...)` czysci komunikat wyjatku (z przyczynami),
  ostrzezenia wyniku i wpis historii, zanim opuszcza metode.

```bash
pdf2md convert skan.pdf --engine pymupdf4llm --json > wynik.json 2> dziennik.log
echo $?   # 1, gdy skan nie ma warstwy tekstowej (empty_output)
```

#### Koperta (wspolna dla wszystkich komend)

Schemat ma wersje `schema_version: 1` i jest zamrozony testami (`tests/unit/test_cli_json.py`).
Kazdy dokument ma dokladnie te klucze:

| Klucz | Typ | Znaczenie |
|---|---|---|
| `schema_version` | int | Wersja schematu (`1`). Zmiana niekompatybilna podbija numer. |
| `pdf2md_version` | string | Wersja pdf2md. |
| `command` | string \| null | Nazwa komendy (`convert`, `list-engines`, ...); `null`, gdy komendy nie rozpoznano. |
| `ok` | bool | `true` wtedy i tylko wtedy, gdy `exit_code == 0`. |
| `exit_code` | int | Kod wyjscia procesu (`0`, `1`, `2`). |
| `error` | object \| null | `null` przy sukcesie; inaczej obiekt z kluczami `code` (string — kod z tabel ponizej) i `message` (string — komunikat dla czlowieka). |
| `data` | object \| null | Dane komendy (ponizej); `null`, gdy komenda nie doszla do wykonania (blad uzycia, silnik niedostepny, blad nieoczekiwany). |

Przyklad (skan + silnik bez OCR):

```json
{
  "schema_version": 1,
  "pdf2md_version": "1.0.0",
  "command": "convert",
  "ok": false,
  "exit_code": 1,
  "error": {"code": "conversion_failed", "message": "Nieudane: 1 z 1 plików."},
  "data": {
    "engine": "PyMuPDF4LLM",
    "llm": null,
    "llm_mode": "none",
    "dry_run": false,
    "allow_empty": false,
    "plan": null,
    "files": [
      {
        "input": "skan.pdf",
        "input_type": "pdf",
        "pdf_type": null,
        "status": "error",
        "output": null,
        "pages": 1,
        "chars": 0,
        "duration_s": 0.021,
        "warnings": ["empty_output: silnik 'PyMuPDF4LLM' zwrócił pusty Markdown — wynik nie został zapisany."],
        "error": {"code": "empty_output", "message": "Pusty wynik konwersji (empty_output): ..."}
      }
    ],
    "summary": {"total": 1, "ok": 0, "failed": 1, "duration_s": 0.022}
  }
}
```

Przyklad jest pokazany czytelnie; w rzeczywistym wyjsciu znaki spoza ASCII sa zapisane jako
`\uXXXX` (np. `zwrócił`) — kazdy parser JSON odczyta je tak samo.

#### Kody wyjscia i kody bledow

| Kod wyjscia | Znaczenie |
|---|---|
| `0` | Wszystko udane. |
| `1` | Co najmniej jeden plik nieudany (takze `empty_output`) albo blad srodowiska/wykonania (silnik lub LLM niedostepny, blad nieoczekiwany). |
| `2` | Blad uzycia — nic nie zostalo przetworzone. |

Kody wyjscia obowiazuja takze **bez** `--json` (zmiana: bledy uzycia `convert`/`scan`/`compare`
konczyly sie dotad kodem `1`). Komendy `forms`, `history` i `config` zachowuja dotychczasowe kody.

Kody w `error.code` na poziomie koperty:

| `error.code` | Kod wyjscia | Kiedy |
|---|---|---|
| `usage_error` | 2 | Brak argumentu, nieznana opcja/komenda, zla wartosc opcji, `--output` razem z `--output-dir` lub kolizja nazw wynikow `convert`. |
| `file_not_found` | 2 | Plik wejsciowy nie istnieje. |
| `no_input_files` | 2 | Wzorzec plikow nie pasuje do zadnego pliku. |
| `unsupported_input` | 2 | Format wejscia inny niz PDF/JPG/PNG/TIFF. |
| `unknown_engine` | 2 | Nieznany silnik (`--engine` albo z profilu/configu). |
| `retired_engine` | 2 | Wskazany silnik (`--engine` albo `default_engine` z configu; `convert`, `bench`) zostal usuniety z pdf2md. Komunikat podaje zamiennik oraz naprawe: jawne `--engine <silnik>` albo `pdf2md config set default_engine <silnik>`. Nic nie jest konwertowane — inny silnik nigdy nie jest podstawiany po cichu. |
| `invalid_profile` | 2 | Profil nie istnieje albo jego YAML jest bledny. |
| `unknown_llm` | 2 | Nieznany dostawca LLM (np. z profilu). |
| `password_required` | 2 | PDF zaszyfrowany, a nie podano `--password`. |
| `ocr_required` | 2 | Wejscie obrazowe z silnikiem bez OCR. |
| `empty_corpus` | 2 | `bench`: w katalogu nie ma zadnej pary dokument + wzorzec `.txt`. |
| `engine_unavailable` | 1 | Wybrany silnik nie jest zainstalowany/osiagalny (`convert`, `scan`, `bench` — w `bench` pozostale silniki sa mierzone, a `data` jest wypelnione) albo brak dostepnych silnikow (`compare`). |
| `llm_unavailable` | 1 | Wybrany dostawca LLM nie jest gotowy. |
| `missing_dependency` | 1 | `bench`: brak dodatku `bench` (`rapidfuzz`); komunikat podaje polecenie instalacji. |
| `io_error` | 1 | `convert`: brak dostepu przy sprawdzaniu zwyklej sciezki (np. `z/q.pdf`), blad przy sprawdzaniu doslownej sciezki ze znakami wzorca (`[`, `*`, `?`), zerwane dowiazanie pod ta nazwa lub blad listowania katalogu podanego bez znakow wzorca. Program przerywa cale polecenie przed konwersja. Wyjatek: gdy czesc katalogowa zawiera `*` lub `?` i nie ma dopasowan, odmowa dostepu lub petla dowiazan nie przerywa polecenia. |
| `conversion_failed` | 1 | Co najmniej jeden plik nieudany (`convert`, `scan`), co najmniej jeden uruchomiony silnik zakonczyl sie bledem (`compare`) albo co najmniej jeden dokument korpusu nieudany (`bench`; ma pierwszenstwo przed `engine_unavailable`); szczegoly w `data`. |
| `internal_error` | 1 | Nieoczekiwany wyjatek komendy (slad na stderr). |
| `interrupted` | 1 | Przerwanie komendy (Ctrl+C); na stderr `Aborted!`. |
| `error` | 1 | Inny blad zgloszony przez komende (rezerwa). |

Kody w `error.code` pojedynczego pliku (`convert.files[]`, `scan.file`, `bench.engines[].results[]`) i silnika (`compare.engines[]`):

| `error.code` | Kiedy |
|---|---|
| `empty_output` | Silnik zwrocil pusty Markdown, a nie podano `--allow-empty`. |
| `conversion_error` | Blad konwersji zgloszony przez pdf2md (`ConversionError`, np. zle haslo). |
| `engine_error` | Blad wykonania silnika (`RuntimeError`). |
| `io_error` | Blad wejscia/wyjscia (`OSError`, np. brak miejsca, brak uprawnien). |
| `internal_error` | Inny, nieoczekiwany wyjatek (slad na stderr); pozostale pliki sa przetwarzane dalej. |

#### `data` per komenda

**`convert`** — `engine` (string), `llm` (string \| null — nazwa dostawcy), `llm_mode` (string),
`dry_run` (bool), `allow_empty` (bool), `plan` (object \| null), `files` (lista), `summary`
(`total`, `ok`, `failed` — int; `duration_s` — float).

Wpis pliku (`files[]`, ten sam ksztalt ma `scan.file`):

| Klucz | Typ | Znaczenie |
|---|---|---|
| `input` | string | Sciezka wejsciowa (jak podana). |
| `input_type` | string | `pdf` albo `image`. |
| `pdf_type` | string \| null | Typ PDF z detekcji — tylko w `--dry-run`, inaczej `null`. |
| `status` | string | `ok`, `error` albo `planned` (`--dry-run`). |
| `output` | string \| null | Sciezka zapisanego wyniku; `null` przy bledzie. W `--dry-run` planowana sciezka. |
| `pages` | int \| null | Liczba stron; `null`, gdy silnik rzucil wyjatek. |
| `chars` | int \| null | Dlugosc Markdown w znakach (`0` przy `empty_output`); `null` przy wyjatku i w `--dry-run`. |
| `duration_s` | float | Czas przetwarzania pliku w sekundach. |
| `warnings` | lista string | Ostrzezenia wyniku (np. `empty_output: ...`). |
| `error` | object \| null | `{"code", "message"}` dla `status: "error"`, inaczej `null`. |

`plan` (tylko `--dry-run`): `engine_available` (bool), `tools` (`tesseract`, `pandoc`, `calibre`,
`ollama` — bool). W `--dry-run` `summary.ok` i `summary.failed` wynosza `0`. `tools.ollama`
pochodzi z lokalnego zapytania diagnostycznego `GET http://localhost:11434/api/tags`,
wykonywanego w obu formatach planu (tekst i `--json`). Dla profilu `balanced` sprawdzenie
`engine_available` obejmuje tez `GET /v1/models` do PaddleOCR-VL. Zadna z sond nie przesyla tresci dokumentu.

Dla silnika Scan Pipeline `llm` oznacza dostawce korekty: w `--dry-run` wskazanego przez
profil/flage (bez wysylania stron), w wyniku konwersji — faktycznie uzytego, takze gdy plik zakonczyl sie bledem po
rozpoczeciu korekty (`null`, gdy zadna strona nie zostala wyslana), a `plan.engine_available` jest liczone dla profilu tego wywolania. Dla
pozostalych silnikow `llm` w `--dry-run` jest `null`.

**`scan`** — `engine` (string), `profile` (string), `allow_empty` (bool), `file` (wpis pliku jak
wyzej; `output` = sciezka `book.md`), `chapters` (int \| null), `epub` (string \| null),
`report` (string \| null).

**`compare`** — `input` (string), `output_dir` (string), `allow_empty` (bool), `engines` (lista),
`skipped` (lista string — silniki pominiete jako niedostepne), `summary` (`total`, `ok`, `failed`
— int). Wpis silnika: `engine` (string), `status` (`ok` \| `error`), `output` (string \| null),
`duration_s` (float), `chars`, `headings`, `tables` (int \| null), `llm_score` (int \| null),
`error` (object \| null). `ok: true` (kod 0), gdy zaden uruchomiony silnik nie zakonczyl sie bledem
(`summary.failed == 0`); silniki z listy `skipped` nie sa liczone.

**`bench`** — `corpus` (string — katalog jak podany), `lang` (string), `items` (int — liczba par
dokument + wzorzec), `skipped` (lista obiektow `input` — sciezka wzgledem korpusu, `reason` —
`missing_reference` \| `empty_reference` \| `unreadable_reference`), `engines` (lista), `summary`
(`engines`, `ok`, `failed`, `unavailable` — int).

Wiersz silnika (`engines[]`, w kolejnosci `--engine`):

| Klucz | Typ | Znaczenie |
|---|---|---|
| `engine` | string | Nazwa silnika. |
| `status` | string | `ok` (brak bledow), `failed` (co najmniej jeden dokument nieudany) albo `unavailable` (silnik niedostepny — nic nie zmierzono). |
| `cer` | float \| null | Laczny blad znakowy (ulamek: `0.012` = 1,2%; moze byc > 1); `null`, gdy nic nie zmierzono. |
| `polish_accuracy` | float \| null | Laczna trafnosc polskich znakow (ulamek); `null`, gdy brak pomiarow albo polskich znakow we wzorcach. |
| `duration_s` | float | Laczny czas wszystkich dokumentow (takze nieudanych). |
| `seconds_per_page` | float \| null | Czas udanych pomiarow / ich liczba stron; `null`, gdy brak stron. |
| `pages` | int | Liczba stron udanych pomiarow. |
| `measured` | int | Liczba udanych pomiarow. |
| `errors` | int | Liczba dokumentow z bledem. |
| `skipped` | int | Liczba dokumentow pominietych dla tego silnika (`ocr_required`). |
| `error` | object \| null | `null` dla `ok`; `conversion_failed` dla `failed`; `engine_unavailable` dla `unavailable`. |
| `results` | lista | Wyniki dokumentow (pusta dla `unavailable`). |

Wynik dokumentu (`results[]`): `input` (string — sciezka wzgledem korpusu), `input_type` (`pdf` \|
`image`), `status` (`ok` \| `error` \| `skipped`), `reason` (`ocr_required` \| null), `pages`
(int \| null — `null` przy wyjatku silnika i przy pominieciu), `duration_s` (float), `ref_chars`
(int — dlugosc wzorca po normalizacji), `edit_distance` (int \| null), `polish_total` (int —
polskie znaki wzorca), `polish_correct` (int \| null), `cer`, `polish_accuracy` (float \| null),
`error` (object \| null — kody jak dla pliku, np. `empty_output`, `engine_error`). Pola miar sa
wypelnione tylko dla `status: "ok"`.

**`list-engines`** — `engines`: lista obiektow z kluczami `key`, `name` (string), `available`
(bool), `status` (`available` \| `not_installed` \| `server_unreachable` \| `requires_linux`),
`feasibility` (string — opis wykonalnosci na wykrytym sprzecie), `scope` (string), `ocr`, `gpu`,
`llm` (bool), `license` (string), `min_vram_gb` (liczba), `description`, `hint` (string).

**`list-llm`** — `providers`: lista obiektow z kluczami `key`, `name` (string), `available` (bool),
`status` (`ready` \| `missing_api_key` \| `unavailable` \| `not_configured` \| `not_checked`),
`model` (string), `requires_api_key` (bool), `description` (string). Statusy `not_configured`
(brak `local_llm_url` albo modelu — bez połączenia) i `not_checked` (adres spoza tego komputera —
bez domyślnej sondy) dotyczą dostawcy `local`.

**`list-profiles`** — `profiles`: lista obiektow z kluczami `name` (string), `valid` (bool),
`engine`, `lang`, `llm` (string \| null), `dpi` (int \| null), `ocr` (string \| null), `epub`
(bool \| null), `error` (string \| null). Profil z blednym YAML ma `valid: false`, opis w `error`
i pozostale pola `null`.

**`doctor`** — `system` (`os`, `python`, `platform` — string), `gpu` (`torch_available`,
`cuda_available`, `cuda_usable` — bool; `cuda_version`, `device` — string \| null; `vram_gb` —
liczba \| null; `state`, `summary` — string), `tools` (`tesseract`: `available` bool, `version`
string \| null, `languages` lista string; `poppler`, `pandoc`, `calibre` — bool), `ollama`
(`available` bool, `models` lista string, posortowana; `model` string \| null — model z configu;
`model_present` bool \| null — czy ten model jest na serwerze, `null` gdy serwer nie odpowiada),
`local_llm` (`configured`, `api_key`, `checked` — bool; `endpoint`, `model`, `error` — string \|
null; `available`, `model_present` — bool \| null; `models` lista string; adres bez danych
logowania, klucz tylko jako `true`/`false`), `engines` (jak w `list-engines`), `api_keys`
(`anthropic`, `openai`, `gemini`, `local_llm` — bool: czy klucz jest ustawiony).

### `pdf2md config`

Konfiguracja jest zapisywana w `~/.config/pdf2md/config.toml`.

```bash
pdf2md config show
```

```bash
pdf2md config set conversion.default_engine docling
pdf2md config set conversion.default_output_dir /home/user/markdown
pdf2md config set conversion.default_language pol+eng
pdf2md config set docling.docling_device auto
pdf2md config set llm.provider ollama
pdf2md config set llm.mode by_heading
```

Edycja w domyslnym edytorze:

```bash
EDITOR="code --wait" pdf2md config edit
```

Bez `EDITOR` uzywany jest `nano`.

## Konfiguracja

Zrodlem prawdy jest `config.toml`. Plik `.env` jest override deweloperskim i nadpisuje wartosci TOML oraz domyslne ustawienia.

Domyslny plik:

```toml
[llm]
enabled = false
provider = "none"
mode = "none"
anthropic_model = ""
openai_model = ""
gemini_model = ""
ollama_model = "qwen3:14b"
ollama_url = "http://localhost:11434"

[local_llm]
local_llm_url = ""
local_llm_model = ""
local_llm_timeout = 120.0

[conversion]
default_engine = "pymupdf4llm"
default_output_dir = ""
default_language = "pol+eng"

[marker]
marker_device = "cpu"
marker_workers = 1
marker_max_pages = 1
marker_torch_device = ""
marker_recognition_batch_size = 0
marker_detector_batch_size = 0
marker_layout_batch_size = 0
marker_table_rec_batch_size = 0

[docling]
docling_device = "auto"

[mineru]
mineru_tier = "basic"

[api_keys]
anthropic_api_key = ""
openai_api_key = ""
gemini_api_key = ""
```

Pełna dokumentacja wszystkich pól konfiguracji — zob. [docs/CONFIGURATION.md](CONFIGURATION.md).

Najczestsze zmienne srodowiskowe:

| Zmienna | Znaczenie |
|---|---|
| `ANTHROPIC_API_KEY` | Klucz API Anthropic Claude. |
| `OPENAI_API_KEY` | Klucz API OpenAI. |
| `GEMINI_API_KEY` | Klucz API Google Gemini. |
| `ANTHROPIC_MODEL` | Model Claude dla uruchomienia. |
| `OPENAI_MODEL` | Model OpenAI dla uruchomienia. |
| `GEMINI_MODEL` | Model Gemini dla uruchomienia. |
| `OLLAMA_MODEL` | Model Ollama, domyslnie `qwen3:14b` (sugestia — `doctor` pokazuje, czy jest pobrany). |
| `LOCAL_LLM_URL` / `LOCAL_LLM_MODEL` / `LOCAL_LLM_API_KEY` | Serwer `local` zgodny z OpenAI (zob. docs/CONFIGURATION.md). |
| `OLLAMA_URL` | URL Ollamy, domyslnie `http://localhost:11434`. |

## Ktory silnik wybrac?

| Sytuacja | Rekomendowany silnik | Dlaczego |
|---|---|---|
| PDF ma poprawna warstwe tekstowa i potrzebujesz szybkiego wyniku | PyMuPDF4LLM | Najmniejszy narzut, dobry start dla dokumentow cyfrowych. |
| PDF jest skanem albo ma slaba warstwe tekstowa | Marker | OCR i odtwarzanie ukladu sa glownym scenariuszem Markera. |
| Dokument ma tabele, formularze albo ma isc do RAG | Docling | Dobrze radzi sobie ze struktura dokumentow biznesowych i tabelami. |
| Artykul naukowy, wielokolumnowy layout, CJK | MinerU | Silnik celowany w publikacje naukowe i zlozony layout. |
| Skan na CPU bez ciezkiego srodowiska Pythona | LiteParse (`liteparse`) | CLI `lit` z lokalnym OCR OCRia-nano; tylko na jawny wybor, wagi z licencja producenta (zob. ENGINES.md). |
| Skanowana ksiazka albo natywny EPUB | pdf-craft | Ma workflow nastawiony na ksiazki i eksport EPUB/Markdown. |
| Masz starsze GPU albo niepewne CUDA | Docling/Marker na CPU | `cuda_usable()` wykrywa niekompatybilne GPU i pozwala uniknac crasha. |

## Instalacja silnikow

Silniki instaluj w tym samym srodowisku Pythona, w ktorym dziala `pdf2md`. Dla aktywnego virtualenv:

```bash
uv pip install pymupdf4llm
uv pip install marker-pdf
uv pip install docling
```

Silniki opcjonalne i CLI:

```bash
uv pip install pdf-craft
uv tool install mineru
npm install -g @llamaindex/liteparse && lit models pull ocria-nano   # silnik liteparse
```

LLM:

```bash
uv pip install anthropic
uv pip install openai
uv pip install google-genai
```

Jesli `pdf2md` jest zainstalowany przez `uv tool`, dolacz zaleznosci do izolowanego srodowiska narzedzia:

```bash
uv tool install pdf2md --with pymupdf4llm --with docling
```

W repozytorium developerskim:

```bash
uv sync --extra gui   # bez --extra gui: CLI bez Qt (headless)
uv run pdf2md doctor
```

## Testy developerskie

Domyslne uruchomienie omija testy integracyjne i heavy:

```bash
uv run pytest
```

Coverage:

```bash
uv run pytest --cov=pdf2md --cov-report=term-missing
```

Testy integracyjne uruchamiaj jawnie po zainstalowaniu zaleznosci:

```bash
uv run pytest -m integration
```

Ciezkie testy ML:

```bash
PDF2MD_RUN_MARKER_INTEGRATION=1 uv run pytest -m heavy
```

Kontrole przed PR-em:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src/
```
