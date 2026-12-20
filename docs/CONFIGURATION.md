# Konfiguracja pdf2md

Źródłem prawdy jest plik `~/.config/pdf2md/config.toml`. Plik tworzony jest automatycznie przy pierwszym uruchomieniu z wartościami domyślnymi. Plik `.env` w katalogu roboczym jest override **deweloperskim** i jest ładowany **tylko w trybie dev** — gdy ustawisz zmienną `PDF2MD_DEV=1`. Produkcyjnie `.env` jest **ignorowany** (żeby cudzy `.env` w katalogu uruchomienia nie nadpisał po cichu ustawień, np. kluczy API czy providera LLM). Fakt załadowania lub pominięcia `.env` jest logowany na poziomie INFO wraz z pełną ścieżką.

Edytuj konfigurację przez CLI:

```bash
pdf2md config show
pdf2md config set conversion.default_engine docling
pdf2md config edit
```

lub bezpośrednio w edytorze — plik to zwykły TOML.

### Typy wartości i walidacja

`config set` rzutuje wartość na typ pola z modelu ustawień, więc podajesz zwykły tekst:

- **bool** (np. `llm.enabled`): `true/false`, `1/0`, `yes/no`, `tak/nie`, `on/off`;
- **int** (np. `marker.marker_workers`, `marker_max_pages`): liczba całkowita;
- **float** (np. `paddleocr_vl_timeout`): liczba zmiennoprzecinkowa, np. `0.85`;
- **string** (reszta): wartość dosłowna.

Błędne wejście kończy się czytelnym komunikatem, a **plik configu pozostaje nietknięty** —
np. `config set paddleocr_vl_timeout abc` → „musi być liczbą zmiennoprzecinkową",
a wartość spoza dozwolonego zbioru (walidatory pól) → „Nieprawidłowa wartość dla `<pole>`: …"
(np. `config set theme purple` wypisze dozwolone `auto, light albo dark`).

### Klucze i silniki usunięte

Klucze silnika usuniętego z pdf2md (jego sekcja w `config.toml` i jego klucze w dowolnej sekcji)
są **ignorowane**: przy pierwszym odczycie w procesie pojawia się jedno ostrzeżenie z nazwami
kluczy (bez ich wartości). Odczyt nie zmienia pliku — klucze znikają dopiero, gdy sam je usuniesz
albo zapiszesz konfigurację (`pdf2md config set …`, okno Ustawienia). `config set` takiego klucza
kończy się błędem z wyjaśnieniem.

Gdy `default_engine` wskazuje usunięty silnik, pdf2md **nie podstawia** po cichu innego:
`convert` kończy się błędem `retired_engine` (kod wyjścia 2, także w `--json`) z zamiennikiem
i naprawą, a GUI wymaga ręcznego wyboru silnika przed konwersją. Naprawa:

```bash
pdf2md config set default_engine paddleocr-vl   # albo surya, marker, docling…
pdf2md convert plik.pdf --engine paddleocr-vl   # jednorazowo, bez zmiany configu
```

`config set default_engine` nie przyjmuje usuniętego silnika. Lista usuniętych silników
i powody: [ENGINES.md](ENGINES.md#silniki-usuniete).

---

## Pełny plik domyślny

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
epub_backend = "pandoc"

[marker]
marker_mode = "fast"
marker_device = "cpu"
marker_workers = 1
marker_max_pages = 0
marker_torch_device = ""
marker_recognition_batch_size = 0
marker_detector_batch_size = 0
marker_layout_batch_size = 0
marker_table_rec_batch_size = 0

[docling]
docling_device = "auto"
docling_ocr_engine = "auto"
docling_pipeline = "standard"

[mineru]
mineru_tier = "basic"

[paddleocr_vl]
paddleocr_vl_url = "http://localhost:8000/v1"
paddleocr_vl_model = "PaddlePaddle/PaddleOCR-VL-1.6"
paddleocr_vl_prompt = "OCR:"
paddleocr_vl_timeout = 120.0

[vlm_endpoint]
vlm_endpoint_url = ""
vlm_endpoint_preset = "paddleocr-vl"
vlm_endpoint_model = ""
vlm_endpoint_prompt = ""
vlm_endpoint_max_tokens = 0
vlm_endpoint_cleanup = ""
vlm_endpoint_det_boxes = ""
vlm_endpoint_timeout = 120.0

[api_keys]
anthropic_api_key = ""
openai_api_key = ""
gemini_api_key = ""
local_llm_api_key = ""
```

---

## Sekcja `[llm]`

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `enabled` | bool | `false` | Włącza post-processing LLM. |
| `provider` | str | `"none"` | Dostawca: `none`, `ollama`, `local`, `claude`, `openai`, `gemini`. |
| `mode` | str | `"none"` | Tryb chunkowania: `none`, `whole_document`, `by_page`, `by_chunk`, `by_heading`. |
| `anthropic_model` | str | `""` | Model Claude, np. `claude-sonnet-4-6`. Puste = fallback providera. |
| `openai_model` | str | `""` | Model OpenAI, np. `gpt-4.1-mini`. Puste = fallback providera. |
| `gemini_model` | str | `""` | Model Gemini, np. `gemini-2.5-flash`. Puste = fallback providera. |
| `ollama_model` | str | `"qwen3:14b"` | Model Ollama — **sugestia, nie gwarancja**: wartość domyślna nie oznacza, że model jest pobrany. `pdf2md doctor` pokazuje, czy model jest na serwerze (`ollama pull <model>`, gdy go brak). |
| `ollama_url` | str | `"http://localhost:11434"` | Adres usługi Ollama. |

---

## Sekcja `[local_llm]`

Dostawca `local`: własny serwer zgodny z API OpenAI (`/v1/chat/completions`), np. llama.cpp
(`llama-server`), llama-swap albo vLLM. Klient działa na bibliotece standardowej — nie wymaga
pakietu `openai`.

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `local_llm_url` | str | `""` | Adres API, np. `http://localhost:8080/v1` (brakujące `/v1` jest dopisywane). Pusty = dostawca wyłączony, żadnych połączeń. Tylko `http`/`https`; adres z danymi logowania (`user:hasło@`) jest odrzucany — klucz podaj w `local_llm_api_key`. |
| `local_llm_model` | str | `""` | Nazwa modelu wysyłana w żądaniu. Brak wartości wbudowanej — ustaw tu albo podaj `--llm-model` / `llm_cleanup.model` w profilu. |
| `local_llm_timeout` | float | `120.0` | Limit czasu odpowiedzi modelu w sekundach (> 0). Sonda dostępności (`GET /v1/models`) ma limit min(5 s, ta wartość). |
| `local_llm_api_key` | str | `""` | Sekcja `[api_keys]`. Opcjonalny klucz wysyłany jako `Authorization: Bearer …`. Osobny — **nigdy** nie jest brany z `openai_api_key`. |

Zasady:

- dostawca jest używany tylko wskazany wprost (`--llm local`, `conversion.llm: local`,
  `llm_cleanup.provider: local`) — nigdy jako zapasowy ani „pierwszy dostępny”;
- dostępność = odpowiedź na `GET /v1/models`; model spoza tej listy nie blokuje użycia
  (llama.cpp przyjmuje dowolną nazwę), ale `doctor` pokazuje rozbieżność;
- `doctor` i `list-llm` same sondują tylko adres tego komputera (`localhost`, `127.0.0.0/8`,
  `::1`); adres w sieci — dopiero `pdf2md doctor --probe-remote` albo przy faktycznym użyciu;
- przekierowania HTTP nie są wykonywane (klucz nie trafi pod inny adres), a zmienne `HTTP(S)_PROXY`
  są ignorowane — treść idzie wprost pod wskazany adres;
- pusta, ucięta limitem tokenów (`finish_reason: length`), przerwana filtrem treści
  (`finish_reason: content_filter`, nawet z niepustym tekstem) albo zniekształcona odpowiedź
  modelu (część tekstowa z `text: null` lub innym typem niż napis) jest błędem — plik jest
  nieudany, a istniejący wynik nie jest nadpisywany ani nowy nie powstaje; poprawna treść
  wieloczęściowa (lista części `{"type": "text", "text": …}`) jest sklejana bez zmian;
- klucz jest maskowany w komunikatach, `--json` i dziennikach.

```toml
[local_llm]
local_llm_url = "http://localhost:8080/v1"
local_llm_model = "bielik-11b-v2.6-instruct"
local_llm_timeout = 300
```

```bash
pdf2md convert dokument.pdf --llm local --llm-mode by_heading
pdf2md scan skan.pdf --llm local --llm-model qwen3-14b
```

### Tryby chunkowania LLM

| Tryb | Kiedy używać |
|---|---|
| `none` | Bez post-processingu LLM. |
| `whole_document` | Cały Markdown jako jeden prompt. Działa tylko dla krótkich dokumentów. |
| `by_page` | Jeden prompt na stronę. Dobry dla raportów stronicowanych. |
| `by_chunk` | Dzieli tekst na fragmenty o maksymalnej liczbie tokenów. Bezpieczny dla długich dokumentów. |
| `by_heading` | Dzieli po nagłówkach Markdown. Dobry dla dokumentów ze strukturą rozdziałów. |

---

## Sekcja `[conversion]`

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `default_engine` | str | `"pymupdf4llm"` | Domyślny silnik: `pymupdf4llm`, `marker`, `docling`, `mineru`. |
| `default_output_dir` | str | `""` | Domyślny katalog wynikowy. Puste = obok pliku źródłowego. |
| `default_language` | str | `"pol+eng"` | Język OCR w formacie Tesseracta, np. `pol+eng`, `deu`, `chi_sim`. |
| `epub_backend` | str | `"pandoc"` | Backend eksportu EPUB: `pandoc` (domyślny), `native` (wbudowany builder `ebooklib` — TOC, obrazy, CSS, metadane, okładka; bez Pandoca) lub `calibre` (`ebook-convert`; gdy niedostępny, fallback na Pandoc). |

---

## Sekcja `[marker]`

Marker 2.x to dodatek `marker` (`uv sync --extra marker`) — zob. [ENGINES.md](ENGINES.md#marker).

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `marker_mode` | str | `"fast"` | Tryb Markera 2.x: `fast` (Indra ONNX, CPU, bez serwera), `no_ocr` (tylko warstwa tekstu, CPU) albo `balanced` (VLM Surya 2.5 przez lokalny serwer inferencji uruchamiany przez Markera). Inne tryby Markera (`vllm`) są odrzucane. |
| `marker_device` | str | `"cpu"` | Urządzenie dla Markera: `auto`, `cpu`, `cuda`. |
| `marker_workers` | int | `1` | Liczba workerów CPU (pdftext). Wartość ≥1. |
| `marker_max_pages` | int | `0` | Limit stron na konwersję. `0` = brak limitu. |
| `marker_torch_device` | str | `""` | Explicit override dla `TORCH_DEVICE`. Puste = użyj `marker_device`. |
| `marker_recognition_batch_size` | int | `0` | Marker 1.x (Surya 0.17): batch rozpoznawania. Marker 2.x go nie czyta — zostaw `0`. |
| `marker_detector_batch_size` | int | `0` | Marker 1.x: batch detekcji. Nieużywany przez Marker 2.x. |
| `marker_layout_batch_size` | int | `0` | Marker 1.x: batch układu strony. Nieużywany przez Marker 2.x. |
| `marker_table_rec_batch_size` | int | `0` | Marker 1.x: batch tabel. Nieużywany przez Marker 2.x. |

```bash
pdf2md config set marker_mode no_ocr   # także: marker.marker_mode
```

### Batche GPU Markera 1.x

Cztery klucze `marker_*_batch_size` stroiły modele Surya 0.17 z Markera 1.x. Marker 2.x liczy
układ strony i tabele modelami Indra ONNX, a VLM — w serwerze inferencji, więc tych kluczy nie
czyta. Wartość różna od `0` daje ostrzeżenie przy konwersji; klucze zostają w pliku, żeby stare
konfiguracje nadal się wczytywały.

---

## Sekcja `[docling]`

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `docling_device` | str | `"auto"` | Urządzenie dla Doclinga: `auto`, `cpu`, `cuda`. Tryb `auto` wykonuje smoke test CUDA. |
| `docling_ocr_engine` | str | `"auto"` | Silnik OCR Doclinga: `auto` (jeden język wybiera Docling, kilka — adapter, dla całego zestawu), `rapidocr`, `easyocr`, `tesseract_cli` (program `tesseract`), `tesserocr`. Język `--lang` (np. `pol+eng`) jest przekładany na format silnika; język albo kombinacja, której silnik nie przeczyta, to błąd. Szczegóły: [ENGINES.md](ENGINES.md#docling). |
| `docling_pipeline` | str | `"standard"` | `standard` (układ + OCR + tabele) albo `vlm` — eksperymentalny pipeline VLM z lokalnym modelem `granite_docling_v2_500m`, bez usług zdalnych i bez osobnego OCR. |

---

## Sekcja `[mineru]`

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `mineru_tier` | str | `"basic"` | Poziom MinerU 4.x (`--tier`); `basic` działa na CPU, także pod Windows. Dla MinerU 3.x `basic` = backend `pipeline`, a nazwy backendów 3.x (`vlm`, `vlm-…`, `hybrid-…`) są przekazywane jako `-b`. Dozwolone: małe litery, cyfry, `.`, `_`, `-`. |

**Alias `mineru_backend` (przestarzały, działa do wydania 2.0 włącznie).** Stara nazwa jest czytana z ostrzeżeniem: `pipeline` → `basic`, inne wartości bez zmian (np. `vlm` dla MinerU 3.x). W jednym źródle wygrywa `mineru_tier` (alias jest wtedy ignorowany z ostrzeżeniem); między źródłami obowiązuje zwykły priorytet — np. `MINERU_BACKEND` w środowisku nadpisuje `mineru_tier` z pliku. Odczyt nie zmienia pliku; zapis (`pdf2md config set …`) zapisuje już tylko `mineru_tier`. `pdf2md config set mineru_backend pipeline` zapisuje `mineru_tier = "basic"`.

Z MinerU 4.x nazwa backendu 3.x (np. `vlm`) jest błędem zgłaszanym przed uruchomieniem — ustaw poziom 4.x. Z MinerU 3.x poziom inny niż `basic`, który nie jest nazwą backendu 3.x, też jest błędem. Przy backendzie `vlm…` (3.x) adapter ustawia `VLLM_USE_FLASHINFER_SAMPLER=0`. Szczegóły wywołania: [ENGINES.md](ENGINES.md#mineru).

---

## Sekcje `[vlm_endpoint]` i `[paddleocr_vl]`

Silnik `vlm-endpoint`: klient własnego serwera VLM-OCR zgodnego z OpenAI (szczegóły, strażnik
strony i stan sprawdzenia: [ENGINES.md](ENGINES.md#vlm-endpoint-vlm-endpoint)).

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `vlm_endpoint_url` | str | `""` | Adres API, np. `http://localhost:8080/v1`. Pusty = silnik wyłączony, żadnych połączeń (także w `list-engines`/`doctor`). Tylko `http`/`https`, bez danych logowania i parametrów. |
| `vlm_endpoint_preset` | str | `"paddleocr-vl"` | Ustawienia modelu: `paddleocr-vl` (prompt `OCR:`), `deepseek-ocr` (prompt `Free OCR.`), `chandra` (HTML → Markdown). |
| `vlm_endpoint_model` | str | `""` | Nazwa modelu na serwerze; pusta = z ustawień modelu. |
| `vlm_endpoint_prompt` | str | `""` | Prompt; pusty = z ustawień modelu. |
| `vlm_endpoint_max_tokens` | int | `0` | `max_tokens` w żądaniu; 0 = nie wysyłaj (limit serwera). Ucięcie i tak jest wykrywane. |
| `vlm_endpoint_cleanup` | str | `""` | Czyszczenie wyniku: puste (z ustawień modelu), `none`, `text`, `html`. |
| `vlm_endpoint_det_boxes` | str | `""` | Konwencja ramek: puste = z modelu (bez kontroli przy nieznanej skali), `off` = bez kontroli, `norm1000` = współrzędne 0–1000 względem strony. Ustaw `norm1000` tylko wtedy, gdy znasz konwencję endpointu. |
| `vlm_endpoint_timeout` | float | `120.0` | Limit czasu odpowiedzi na stronę w sekundach (> 0). |

`[paddleocr_vl]` to klucze aliasu `paddleocr-vl` (bez zmian względem v1): `paddleocr_vl_url`
(domyślnie `http://localhost:8000/v1`), `paddleocr_vl_model`, `paddleocr_vl_prompt`,
`paddleocr_vl_timeout`. Alias nie czyta kluczy `vlm_endpoint_*`, a `vlm-endpoint` nie czyta
`paddleocr_vl_*` — stary config działa jak dotąd i nie włącza nowych połączeń.

---

## Sekcja `[api_keys]`

| Klucz | Typ | Domyślnie | Opis |
|---|---|---|---|
| `anthropic_api_key` | str | `""` | Klucz API Anthropic. Można też ustawić przez `ANTHROPIC_API_KEY`. |
| `openai_api_key` | str | `""` | Klucz API OpenAI. Można też ustawić przez `OPENAI_API_KEY`. |
| `gemini_api_key` | str | `""` | Klucz API Google Gemini. Można też ustawić przez `GEMINI_API_KEY`. |
| `local_llm_api_key` | str | `""` | Opcjonalny klucz serwera `local` (`LOCAL_LLM_API_KEY`). Niezależny od `openai_api_key`. |

Klucze przechowywane w `config.toml` są plaintext. Bezpieczniej trzymać je w `.env` lub zmiennych środowiskowych.

---

## Zmienne środowiskowe

Wszystkie pola konfiguracji można nadpisać zmienną środowiskową o nazwie odpowiadającej polu (uppercase). Zmienne środowiskowe i `.env` mają wyższy priorytet niż `config.toml`.

| Zmienna | Odpowiada polu |
|---|---|
| `ANTHROPIC_API_KEY` | `api_keys.anthropic_api_key` |
| `OPENAI_API_KEY` | `api_keys.openai_api_key` |
| `GEMINI_API_KEY` | `api_keys.gemini_api_key` |
| `ANTHROPIC_MODEL` | `llm.anthropic_model` |
| `OPENAI_MODEL` | `llm.openai_model` |
| `GEMINI_MODEL` | `llm.gemini_model` |
| `OLLAMA_MODEL` | `llm.ollama_model` |
| `OLLAMA_URL` | `llm.ollama_url` |
| `LOCAL_LLM_URL` | `local_llm.local_llm_url` |
| `LOCAL_LLM_MODEL` | `local_llm.local_llm_model` |
| `LOCAL_LLM_TIMEOUT` | `local_llm.local_llm_timeout` |
| `LOCAL_LLM_API_KEY` | `api_keys.local_llm_api_key` |
| `LLM_PROVIDER` | `llm.provider` |
| `LLM_MODE` | `llm.mode` |
| `DEFAULT_ENGINE` | `conversion.default_engine` |
| `EPUB_BACKEND` | `conversion.epub_backend` |
| `MINERU_TIER` | `mineru.mineru_tier` |
| `MINERU_BACKEND` | alias `mineru.mineru_tier` (przestarzały, do 2.0) |

---

## Priorytet ładowania

```
zmienne środowiskowe / .env  (najwyższy)
        ↓
  config.toml
        ↓
  wartości domyślne  (najniższy)
```
