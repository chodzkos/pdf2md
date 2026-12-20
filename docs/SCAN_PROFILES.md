# Profile skanowania (Scan Pipeline)

Profil to jeden plik YAML opisujący cały przebieg premium scan pipeline: DPI renderowania,
preprocessing obrazu, silnik(i) VLM-OCR, korektę LLM, post-processing składania i format
wyjścia. Wybierasz profil zamiast ręcznie ustawiać kilkanaście flag.

```bash
pdf2md list-profiles
pdf2md scan ksiazka.pdf --profile balanced -o output/
```

## Profile wbudowane

Profile wbudowane wskazują **wyłącznie lokalne** silniki OCR i lokalnego dostawcę korekty
(Ollama). Żaden nie wysyła treści dokumentu do chmury.

| Profil | DPI | OCR | Korekta LLM | Wyjście | Kiedy używać |
|---|---|---|---|---|---|
| **fast** | 300 | paddleocr-vl | Ollama, qwen3:14b (per strona) | MD + EPUB | Czyste, współczesne druki; szybki zrzut do edycji. |
| **balanced** | 400 | paddleocr-vl | Ollama, qwen3:14b (per strona) | MD + EPUB + raport | Domyślny wybór dla większości skanów książek. |
| **premium** | 400 | paddleocr-vl, potem marker | Ollama, qwen3:14b (per strona) | MD + EPUB + raport | Trudne/stare skany. |
| **skan-pl** | 400 | marker | Ollama, qwen3:14b (per strona) | MD | Przede wszystkim preset `convert --profile skan-pl` (Marker + OCR po polsku, post-processing Ollamą). |

Sekcje `preprocess`, `layout`, `postprocess` i `validation` w profilach wbudowanych opisują
docelowy przebieg, ale silnik ich jeszcze nie czyta — zob.
[Czego silnik jeszcze nie obsługuje](#czego-silnik-jeszcze-nie-obsługuje).

## Wybór silnika OCR

- Nazwa silnika w `ocr.engine` / `ocr.primary` / `ocr.secondary` to **klucz katalogu silników**:
  silniki z OCR z `pdf2md list-engines`, np. `marker`, `docling`, `mineru`, `paddleocr-vl`,
  `vlm-endpoint`. Usunięty w E12 `surya` daje błąd z zamiennikiem. Dopasowanie jest ścisłe —
  bez prefiksów i nazw wyświetlanych.
- Nieznana nazwa to błąd z listą poprawnych kluczy (`pdf2md scan`/`convert`: kod wyjścia 2,
  `invalid_profile`); nic nie jest uruchamiane ani zapisywane. Silnik usunięty z pdf2md daje ten
  sam błąd z nazwą zamiennika (zob. [ENGINES.md](ENGINES.md#silniki-usuniete)) — profil nie
  przełącza się po cichu na inny silnik.
- Stara nazwa `paddleocr` działa jako alias `paddleocr-vl` z ostrzeżeniem — do wydania 2.0
  włącznie.
- Kolejność prób: `ocr.engine` (albo `ocr.primary`) → `ocr.secondary` → silnik zapasowy
  **Marker** (dodatek `marker`; tryb z `marker_mode`, domyślnie `fast` na CPU, bez serwera;
  do E12 była nim Surya 0.17). Użycie innego silnika niż pierwszy z profilu jest zgłaszane ostrzeżeniem.
  Marker konwertuje strona po stronie (wiersz raportu i osobna korekta LLM na każdą stronę,
  anulowanie przed każdą stroną), a jego ilustracje trafiają do `images/` obok `book.md` i do
  `book.epub` — zob. [ENGINES.md](ENGINES.md#marker).
- **Dostępność pipeline'u** jest liczona dla profilu konkretnego wywołania: `pdf2md scan` i
  `pdf2md convert -e scan-pipeline` działają, gdy dostępny jest którykolwiek silnik OCR
  z wybranego profilu albo zapasowy; gdy żaden — błąd `engine_unavailable` i nic nie jest
  uruchamiane. `convert … --dry-run` pokazuje to samo w `engine_available`. Wywołanie bez profilu
  (`convert -e scan-pipeline` bez `--profile`, `pdf2md compare`) ma jednego kandydata — zapasowy
  Marker; gdy nie działa, `convert` kończy się `engine_unavailable`, a `compare` pomija pipeline
  (`skipped`) i nie liczy go jako błędu.
- Miejsca, które nie znają profilu (`list-engines`, `doctor`, lista silników w GUI), pokazują
  pipeline jako dostępny, gdy dostępny jest dowolny silnik OCR z katalogu; brak silnika dla
  konkretnego profilu wychodzi wtedy przy uruchomieniu, z listą sprawdzonych silników.

## Korekta LLM i lokalność

Korektą steruje wyłącznie sekcja `llm_cleanup` profilu albo jawna flaga:

| Sytuacja | Zachowanie |
|---|---|
| `llm_cleanup.enabled: false`, brak sekcji albo brak profilu | Brak korekty (surowy OCR). |
| `enabled: true`, dostawca dostępny | Korekta dostawcą `llm_cleanup.provider`, modelem `llm_cleanup.model` (pusty → model z konfiguracji). |
| `enabled: true`, dostawca **niedostępny** | Brak korekty + ostrzeżenie. **Nigdy** nie jest używany inny dostawca. |
| Nieznana nazwa dostawcy | Błąd z listą poprawnych nazw. |

- Poprawne nazwy dostawców: `ollama` (lokalny) oraz chmurowe `anthropic`/`claude`,
  `openai`/`gpt`, `gemini`/`google` — dokładna nazwa, bez prefiksów.
- **Dostawca chmurowy jest używany tylko wtedy, gdy wskażesz go wprost**: w
  `llm_cleanup.provider` własnego profilu albo flagą `--llm`. Ustawiony klucz API (np.
  `ANTHROPIC_API_KEY`) sam niczego nie włącza — pipeline nie wybiera „pierwszego dostępnego"
  dostawcy.
- Flagi `pdf2md scan … --llm <dostawca> [--llm-model <model>]` oraz
  `pdf2md convert -e scan-pipeline -p <profil> --llm <dostawca>` nadpisują `llm_cleanup`;
  `--llm none` wyłącza korektę. Flaga niepodana niczego nie nadpisuje. Model z profilu dotyczy
  dostawcy z profilu — nie przechodzi na dostawcę wskazanego flagą.
- Dla silnika Scan Pipeline `convert` i GUI nie uruchamiają generycznego post-processingu LLM
  (`conversion.llm`, `--llm-mode`, wybór LLM w GUI) — o LLM decyduje wyłącznie
  `llm_cleanup`/`--llm`.
- **Co widać w planie i w wyniku.** `pdf2md convert -e scan-pipeline … --dry-run` pokazuje
  dostawcę korekty *wskazanego* przez profil albo flagę (wiersz `LLM`, w `--json` pole `llm`).
  Żaden z formatów planu (tekst ani `--json`) nie wysyła stron ani innej treści dokumentu do
  żadnego dostawcy, a z dostawcami chmurowymi w ogóle się nie łączy. Oba formaty wykonują
  natomiast — niezależnie od silnika i wskazanego dostawcy — ogólne lokalne zapytanie
  diagnostyczne `GET http://localhost:11434/api/tags`; z niego pochodzi wiersz `Ollama` /
  `plan.tools.ollama` (czy lokalna Ollama odpowiada). Gdy wskazanym dostawcą jest Ollama,
  zapytanie to trafia więc do tego samego lokalnego serwera, ale pozostaje diagnostyką
  narzędzi: nie przesyła stron i nie decyduje o tym, czy korekta się odbędzie. Dla profilu
  `balanced` podgląd sprawdza też dostępność PaddleOCR-VL przez `GET /v1/models`. Żadne z tych
  dwóch zapytań nie zawiera treści dokumentu.
- **Wynik konwersji.** `--json` podaje w `llm` dostawcę *faktycznie użytego*, czyli tego,
  u którego korekta choć jednej strony została rzeczywiście wywołana. `null` oznacza, że
  żadna strona nie została wysłana: korekta wyłączona, dostawca niedostępny, same puste strony
  (nie są wysyłane) albo błąd przed pierwszym wywołaniem modelu. Gdy plik kończy się błędem
  już po rozpoczęciu korekty (np. `io_error` przy zapisie `book.md`), `llm` nadal wskazuje
  dostawcę, do którego strony trafiły.

## Czego silnik jeszcze nie obsługuje

Silnik czyta z profilu: `dpi`, `ocr.engine`/`primary`/`secondary`, `llm_cleanup.enabled`/
`provider`/`model`, `output.epub`, `output.quality_report`/`html_report`. Pozostałe ustawienia
przechodzą walidację YAML, ale są **ignorowane**; gdy profil je ustawia, pipeline wypisuje przy
starcie ostrzeżenie `unsupported_profile_settings: …` (trafia też do `warnings` w `--json`):

| Ustawienie | Stan | Kiedy ostrzeżenie |
|---|---|---|
| `preprocess` (deskew, denoise, dewarp, crop) | Ignorowane — strony są renderowane bez tych kroków. | Gdy którykolwiek krok jest włączony (`true`/`auto`). Same `false` zgadzają się z działaniem pipeline'u. |
| `layout` | Ignorowane. | Gdy sekcja jest podana. |
| `postprocess` | Ignorowane — składanie zawsze usuwa powtarzalne nagłówki/stopki, łączy akapity i dzielenia wyrazów; przypisy i detekcja TOC nie są sterowane profilem. | Gdy sekcja jest podana — **także z samymi `false`** (np. `postprocess: {fix_hyphenation: false}` nie wyłącza łączenia dzielonych wyrazów). |
| `validation` | Ignorowane — ocena jakości stron jest liczona zawsze, ponowny OCR słabych stron nie jest uruchamiany. | Gdy sekcja jest podana — także z samymi `false`. |
| `ocr.compare_outputs` | Ignorowane — `secondary` to tylko następny kandydat, wyniki nie są porównywane. | Gdy `true`. |
| `ocr.gpu: false` | Ignorowane — o urządzeniu decyduje silnik OCR. | Gdy `false`. |
| `llm_cleanup.chunk` inne niż `page` | Ignorowane — korekta zawsze strona po stronie. | Przy włączonej korekcie. |
| `llm_cleanup.mode` inne niż `conservative` | Ignorowane — korekta zawsze konserwatywna. | Przy włączonej korekcie. |
| `output.markdown: false` | Ignorowane — `book.md` powstaje zawsze. | Gdy `false`. |
| `output.epub_backend` | Nie dotyczy `book.epub` z pipeline'u (zawsze wbudowany builder); używane przez eksport EPUB w GUI. | Bez ostrzeżenia. |

Sekcja, której profil **nie podaje**, nie jest zgłaszana: wartości domyślne (np. `dpi: 400`,
`output.epub: false`) dalej obowiązują, ale nie są traktowane jak ustawienia użytkownika.

## Sekwencja VRAM
Pipeline ładuje model VLM, OCR-uje WSZYSTKIE strony, **zwalnia VRAM** (`unload_model()`), a dopiero
potem uruchamia korektę LLM (po niej `keep_alive=0` zwalnia model korekty). Dwa duże modele nigdy
nie są w pamięci jednocześnie — kluczowe na 24 GB VRAM. Zwalniany jest dokładnie ten model Ollamy,
którym szła korekta (także niedomyślny z `llm_cleanup.model` / `--llm-model`), również wtedy, gdy
silnik OCR nie zapisał stron do plików i korekta szła w pamięci.

## Struktura profilu (YAML)

```yaml
name: balanced
dpi: 400
preprocess: {deskew: true, denoise: true, dewarp: auto, crop: auto}
layout: {engine: marker}                 # opcjonalne (na razie ignorowane)
ocr: {engine: paddleocr-vl, gpu: true}   # albo: {primary: paddleocr-vl, secondary: marker}
llm_cleanup: {enabled: true, provider: ollama, model: qwen3:14b, chunk: page, mode: conservative}
postprocess: {remove_headers_footers: true, merge_paragraphs: true, fix_hyphenation: true,
              footnotes: true, toc_detection: true}
validation: {detect_low_confidence_pages: true, rerun_bad_pages: true}
output: {markdown: true, epub: true, quality_report: true, html_report: true}
```

Nieznane klucze są odrzucane przy walidacji (literówka w YAML → czytelny błąd, nie ciche zignorowanie).

## Własny profil

1. Skopiuj wbudowany profil jako bazę i zmień, co trzeba:
   ```bash
   pdf2md list-profiles        # zobacz dostępne
   ```
2. Utwórz `~/.config/pdf2md/profiles/moj.yaml` (ta sama struktura co wyżej). Pojawi się
   automatycznie na liście i użyjesz go: `pdf2md scan ksiazka.pdf --profile moj`.
3. Z GUI: wybierz silnik **Scan Pipeline (premium)**, kliknij **Edytuj profil**, ustaw DPI/wyjście
   i zapisz pod własną nazwą (trafi do `~/.config/pdf2md/profiles/`).

Profile użytkownika mają pierwszeństwo nad wbudowanymi o tej samej nazwie.
