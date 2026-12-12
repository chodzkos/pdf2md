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
| **premium** | 400 | paddleocr-vl, potem surya | Ollama, qwen3:14b (per strona) | MD + EPUB + raport | Trudne/stare skany. |
| **skan-pl** | 400 | marker | Ollama, qwen3:14b (per strona) | MD | Przede wszystkim preset `convert --profile skan-pl` (Marker + OCR po polsku, post-processing Ollamą). |

Sekcje `preprocess`, `layout`, `postprocess` i `validation` w profilach wbudowanych opisują
docelowy przebieg, ale silnik ich jeszcze nie czyta — zob.
[Czego silnik jeszcze nie obsługuje](#czego-silnik-jeszcze-nie-obsługuje).

## Wybór silnika OCR

- Nazwa silnika w `ocr.engine` / `ocr.primary` / `ocr.secondary` to **klucz katalogu silników**:
  `marker`, `docling`, `mineru`, `olmocr`, `paddleocr-vl`, `surya`. Dopasowanie jest ścisłe —
  bez prefiksów i nazw wyświetlanych.
- Nieznana nazwa to błąd z listą poprawnych kluczy (`pdf2md scan`/`convert`: kod wyjścia 2,
  `invalid_profile`); nic nie jest uruchamiane ani zapisywane.
- Stara nazwa `paddleocr` działa jako alias `paddleocr-vl` z ostrzeżeniem — do wydania 2.0
  włącznie.
- Kolejność prób: `ocr.engine` (albo `ocr.primary`) → `ocr.secondary` → silnik zapasowy
  **Surya**. Użycie innego silnika niż pierwszy z profilu jest zgłaszane ostrzeżeniem.
- **Dostępność pipeline'u:** `pdf2md scan` działa, gdy dostępny jest którykolwiek silnik OCR
  z wybranego profilu albo zapasowy; gdy żaden — błąd `engine_unavailable`. Miejsca, które nie
  znają profilu (`list-engines`, `doctor`, lista silników w GUI), pokazują pipeline jako dostępny,
  gdy dostępny jest dowolny silnik OCR z katalogu; brak silnika dla konkretnego profilu wychodzi
  wtedy przy uruchomieniu, z listą sprawdzonych silników.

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

## Czego silnik jeszcze nie obsługuje

Silnik czyta z profilu: `dpi`, `ocr.engine`/`primary`/`secondary`, `llm_cleanup.enabled`/
`provider`/`model`, `output.epub`, `output.quality_report`/`html_report`. Pozostałe ustawienia
przechodzą walidację YAML, ale są **ignorowane**; gdy profil je ustawia, pipeline wypisuje przy
starcie ostrzeżenie `unsupported_profile_settings: …` (trafia też do `warnings` w `--json`):

| Ustawienie | Stan |
|---|---|
| `preprocess` (deskew, denoise, dewarp, crop) | Ignorowane — strony są renderowane bez tych kroków. |
| `layout` | Ignorowane. |
| `postprocess` | Ignorowane — składanie zawsze usuwa powtarzalne nagłówki/stopki, łączy akapity i dzielenia wyrazów; przypisy i detekcja TOC nie są sterowane profilem. |
| `validation` | Ignorowane — ocena jakości stron jest liczona zawsze, ponowny OCR słabych stron nie jest uruchamiany. |
| `ocr.compare_outputs` | Ignorowane — `secondary` to tylko następny kandydat, wyniki nie są porównywane. |
| `ocr.gpu: false` | Ignorowane — o urządzeniu decyduje silnik OCR. |
| `llm_cleanup.chunk` inne niż `page` | Ignorowane — korekta zawsze strona po stronie. |
| `llm_cleanup.mode` inne niż `conservative` | Ignorowane — korekta zawsze konserwatywna. |
| `output.markdown: false` | Ignorowane — `book.md` powstaje zawsze. |
| `output.epub_backend` | Nie dotyczy `book.epub` z pipeline'u (zawsze wbudowany builder); używane przez eksport EPUB w GUI. Bez ostrzeżenia. |

## Sekwencja VRAM
Pipeline ładuje model VLM, OCR-uje WSZYSTKIE strony, **zwalnia VRAM** (`unload_model()`), a dopiero
potem uruchamia korektę LLM (po niej `keep_alive=0` zwalnia model korekty). Dwa duże modele nigdy
nie są w pamięci jednocześnie — kluczowe na 24 GB VRAM.

## Struktura profilu (YAML)

```yaml
name: balanced
dpi: 400
preprocess: {deskew: true, denoise: true, dewarp: auto, crop: auto}
layout: {engine: surya}                  # opcjonalne
ocr: {engine: paddleocr-vl, gpu: true}   # albo: {primary: paddleocr-vl, secondary: surya}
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
