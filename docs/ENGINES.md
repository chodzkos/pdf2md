# Silniki konwersji PDF -> Markdown

pdf2md rejestruje wszystkie znane silniki, ale traktuje je jako zaleznosci opcjonalne.
`is_available()` nie importuje ciezkich bibliotek ML i ma zwracac `False`, gdy pakiet lub CLI
nie sa zainstalowane.

## Pomiar jakosci silnika (`pdf2md bench`)

Jakosc silnika na polskim tekscie mierzy `pdf2md bench KATALOG --engine <silnik>` (blad znakowy,
trafnosc polskich znakow, czas, strony, bledy; opis miar i korpusu: [USAGE.md](USAGE.md#pdf2md-bench)).
Kazdy PR zmieniajacy silnik dolacza wynik `bench` przed zmiana i po niej — co najmniej na
wbudowanym korpusie `tests/fixtures/bench/`. Wyniki z prywatnego korpusu wlasciciela podaje sie
bez nazw plikow i tresci. Punkt wyjscia (trzy strony prozy, CPU) opisuje dodatek C w
[ROADMAP_V2.md](ROADMAP_V2.md); to nie jest ranking.

## Silnik-usluga (klient serwera VLM) vs proces lokalny

Silniki oparte na vLLM dziela sie na dwie kategorie — co wprost przeklada sie na kolumne
„Wykonalnosc" w `pdf2md doctor`:

- **Silnik-usluga (klient HTTP serwera zgodnego z OpenAI):** VLM Endpoint (`vlm-endpoint`)
  i jego alias PaddleOCR-VL (`paddleocr-vl`). `pdf2md` jest tylko klientem
  HTTP — nie importuje modelu i **nie wymaga lokalnego GPU**. Serwer stoi w Linux/WSL2, a klient
  dziala rowniez spod natywnego Windows. `doctor` pokazuje `✅ serwer osiagalny`, gdy serwer
  odpowiada, albo `⚠️ wymaga serwera vLLM (Linux/WSL2)`, gdy jest wylaczony — niezaleznie od
  systemu. `vlm-endpoint` bez adresu (domyslnie) pokazuje `⚠️ nieskonfigurowany` i **nie laczy
  sie z niczym**.
- **Proces lokalny (spawn):** MinerU uruchamia sie jako osobny proces CLI. Domyslny poziom
  `basic` (MinerU 4.x) dziala na CPU, takze pod natywnym Windows — `doctor` pokazuje `✅ CPU`.
  Ciezsze tryby (np. backend `vlm` MinerU 3.x przez vLLM) nadal wymagaja Linuksa/WSL2 i GPU;
  katalog ocenia wykonalnosc dla domyslnego poziomu.
  LiteParse (`liteparse`) tez jest osobnym procesem CLI (`lit`) i dziala na CPU — `✅ CPU`.

## PyMuPDF4LLM

**Opis i mocne strony:** szybki ekstraktor tekstu dla natywnych PDF-ow. Dobrze sprawdza sie
w dokumentach, ktore maja warstwe tekstowa i prosty uklad.

**Kiedy uzywac:** pierwszy wybor dla cyfrowych PDF-ow: raporty, instrukcje, dokumentacja,
faktury bez potrzeby OCR.

**Instalacja:**

```bash
uv sync --extra pymupdf                    # natywne PDF-y, OCR wyłączony
uv sync --extra pymupdf --extra ocr-lite   # także skany, na CPU
```

Dla instalacji developerskiej z repozytorium:

```bash
uv sync --extra engines-core --extra gui   # --extra gui: zachowuje GUI (bez niego uv usuwa Qt)
```

PyMuPDF 2.2 udostępnia `Document.to_markdown()`. Adapter używa OCR tylko wtedy, gdy
w środowisku są zgodne wersje RapidOCR i ONNX Runtime, również gdy zainstalował je
Docling z `engines-core`. Sam Tesseract nie włącza OCR. Strony są przetwarzane lokalnie;
`pol+eng` nie oznacza wyboru osobnego polskiego modelu.

PyMuPDF oraz dołączone modele Artifex do analizy układu i wyboru stron do OCR pozostają
opcjonalne (AGPLv3 lub licencja komercyjna). RapidOCR zawiera domyślne wagi PaddleOCR
(Apache-2.0; osobne informacje o autorstwie, fontach i słownikach w `MODEL_LICENSES.md`
pakietu RapidOCR). ONNX Runtime jest na licencji MIT.

---

## Marker

**Opis i mocne strony:** Marker 2.x (`marker-pdf` 2.2 lub nowszy, poniżej 3) — konwerter
z układem strony, kolejnością czytania, tabelami i wzorami. Od E12 jest **osobnym dodatkiem
`marker`**, poza `engines-core`. Adapter udostępnia trzy tryby (`marker_mode`):

| Tryb | Co robi | Sprzęt | Usługi |
|---|---|---|---|
| `fast` (domyślny) | układ strony i OCR modelami Indra ONNX w procesie | CPU | brak |
| `no_ocr` | tylko warstwa tekstu PDF + układ strony (Indra ONNX), bez OCR | CPU | brak |
| `balanced` | jak `fast`, ale tabele, wzory, pismo niełacińskie i skany idą do VLM Surya 2.5 | GPU zalecane | lokalny serwer inferencji |

W trybie `balanced` Marker przy pierwszym trudnym fragmencie **sam uruchamia lokalny serwer
inferencji Surya**: vLLM w Dockerze (GPU NVIDIA, wymaga Dockera i NVIDIA Container Toolkit)
albo `llama-server` z llama.cpp (CPU). Zamiast tego można wskazać już działający serwer
zmienną `SURYA_INFERENCE_URL` (ustawianą poza pdf2md; adres nie trafia do logów). Po konwersji
adapter zatrzymuje serwer, jeśli uruchomił go ten proces. Trybu `vllm` Markera (pełny VLM na
każdej stronie) adapter nie udostępnia.

**Kiedy używać:** cyfrowe PDF-y z kolumnami, tabelami i wzorami (`fast`/`no_ocr`, CPU); skany
i dokumenty mieszane (`fast`, a przy dostępnym GPU `balanced`). Marker jest też silnikiem
zapasowym Scan Pipeline (zob. [SCAN_PROFILES.md](SCAN_PROFILES.md)).

**Obrazy:** w `convert` Marker zapisuje rozpoznane ilustracje jako PNG obok pliku `.md`,
także w trybie `no_ocr`. Nie gwarantuje wykrycia wszystkich obrazów. Aby dodatkowo wydobyć
obrazy osadzone w PDF, użyj `--extract-images` (w GUI „Ekstrahuj obrazy z PDF”). Obraz
wykryty przez obie metody może pojawić się dwa razy.

**W Scan Pipeline** Marker konwertuje każdą stronę osobnym przebiegiem z tymi samymi modelami
(ładowanymi raz), więc pipeline zna granice stron, także pustych: `report.html` ma wiersz na
stronę, a korekta LLM dostaje strony osobno. Anulowanie działa przed załadowaniem modeli i przed
każdą stroną; modele są zwalniane także po anulowaniu i błędzie. `marker_max_pages` i
`page_range` obowiązują. Ilustracje trafiają do `images/` obok `book.md` (odnośnik
`images/<nazwa>.png`) i do `book.epub`. Przebiegi po stronie wyłączają obróbkę Markera między
stronami (łączenie tabel i akapitów przez granicę strony) — w pipeline składa strony pdf2md.

**Instalacja:**

```bash
uv sync --extra marker --extra gui   # --extra gui: zachowuje GUI (bez niego uv usuwa Qt)
pdf2md config set marker_mode fast   # albo no_ocr / balanced
```

`uv sync --extra engines-core` **nie** instaluje Markera. Dostępność silnika jest sprawdzana po
metadanych pakietu (bez importu): Marker 1.x jest zgłaszany jako niedostępny, a próba konwersji
podaje znalezioną wersję i polecenie instalacji.

**Bez cichej chmury:** opcja Markera `use_llm` domyślnie woła chmurowe Gemini. Adapter włącza ją
tylko z jawnie podaną usługą (`llm_service`, np. `marker.services.ollama.OllamaService`); samo
`use_llm` daje konwersję bez LLM z ostrzeżeniem. pdf2md nie przekazuje Markerowi `use_llm`
z CLI ani GUI. Opcja `--lang` nie trafia do Markera 2.x (nie ma odpowiednika — VLM Surya jest
wielojęzyczny, Indra działa bez wyboru języka).

**Licencja:** kod Markera — Apache-2.0. Wagi modeli Datalab (Indra ONNX, Surya 2.5) — według
Datalab zmodyfikowana licencja AI Pubs OpenRAIL-M. Dla domyślnych wag Indra próg 5 mln USD
odnosi się osobno do przychodu brutto w poprzednim roku i do łącznego pozyskanego finansowania.
Wyjątek dla badań i użytku osobistego dotyczy tych progów. **Niezależnie od kwoty** licencja
nie zezwala na użycie wag, jeśli użytkownik, jego pracodawca lub podmiot, z którym jest związany,
oferuje produkt lub usługę konkurującą z ofertą Datalab lub jego podmiotów powiązanych.
Zob. [pełne warunki dla wag Indra](https://huggingface.co/datalab-to/indra-ocr/blob/main/LICENSE)
i [kartę modelu](https://huggingface.co/datalab-to/indra-ocr).
Wagi pobiera sam Marker przy pierwszym użyciu (z Hugging Face / serwerów Datalab) do
`~/.cache`; pdf2md ich nie rozprowadza.

**Zależności przechodnie:** Marker 2.x ciągnie `surya-ocr` 0.24 (klient serwera inferencji)
i `indra-ocr` — to zależności Markera, a nie usunięty silnik `surya` (zob. niżej).

**Ustawienia Markera 1.x:** klucze `marker_recognition_batch_size`,
`marker_detector_batch_size`, `marker_layout_batch_size` i `marker_table_rec_batch_size`
dotyczyły modeli Surya 0.17 i Marker 2.x ich nie czyta. Adapter ostrzega, gdy są różne od `0`
(zob. [CONFIGURATION.md](CONFIGURATION.md#sekcja-marker)).

**Znane ograniczenia:** adapter wymusza konserwatywne ustawienia workerów i respektuje
`TORCH_DEVICE`. Tryb `balanced` uruchamia proces serwera (Docker albo `llama-server`) — używaj
go świadomie.

## Docling

**Opis i mocne strony:** enterprise-grade parser dokumentow rozwijany przez IBM Research.
Mocny w tabelach, strukturze dokumentu i zastosowaniach RAG.

**Kiedy uzywac:** raporty, dokumenty biznesowe, techniczne PDF-y z tabelami i sytuacje,
w ktorych wazna jest struktura wyjsciowa.

**Instalacja:**

```bash
uv pip install docling
```

Dla instalacji developerskiej z repozytorium:

```bash
uv sync --extra engines-core --extra gui   # --extra gui: zachowuje GUI (bez niego uv usuwa Qt)
```

**Znane ograniczenia:** import Docling moze ladowac ciezsze zaleznosci, dlatego adapter sprawdza
dostepnosc przez metadata i importuje biblioteke dopiero w `convert()`. Adapter domyslnie
uruchamia Docling na CPU; mozna to nadpisac przez `docling_device`, `DOCLING_DEVICE` albo
`TORCH_DEVICE`.

**Język OCR i silnik OCR (E11, Docling 2.159+):** `--lang` (domyślnie `pol+eng`) trafia do OCR
Doclinga w formacie silnika wybranego kluczem `docling_ocr_engine`:

| `docling_ocr_engine` | Silnik OCR Doclinga | `pol+eng` jako | Uwagi |
|---|---|---|---|
| `auto` (domyślny) | jeden język: wybiera Docling; kilka: adapter, dla całego zestawu (niżej) | `rapidocr` z `latin` (jeden język: `iso:pl`) | Kilku języków nigdy nie obcina do pierwszego: `pol+eng` i `eng+pol` dają ten sam model łaciński. |
| `rapidocr` | RapidOCR (instalowany z Doclingiem) | `latin` | Jeden model naraz: jeden język → tag `iso:`, kilka języków jednego pisma → model pisma (`latin`, `cyrillic`), pisma mieszane → błąd. Backend Doclinga to `onnxruntime` (np. dodatek `ocr-lite`). |
| `easyocr` | EasyOCR (osobny pakiet `easyocr`) | `pl`, `en` | Cyrylicę można łączyć tylko z angielskim. |
| `tesseract_cli` | program `tesseract` | `pol`, `eng` | Wymaga `tesseract` w PATH i plików traineddata (`pol`, `eng`); nieznana nazwa (własny traineddata, `script/Latin`) przechodzi dokładnie tak, jak ją zapisano (z wielkością liter), znane kody są normalizowane (`PL` → `pol`), a brak pliku zgłasza Docling. |
| `tesserocr` | wiązania `tesserocr` | `pol`, `eng` | Jak wyżej, przez pakiet `tesserocr`. |

Język spoza listy adaptera (np. `xyz`) albo kombinacja, której silnik nie przeczyta, kończy
konwersję błędem: język nie jest pomijany po cichu. Obsługiwane kody: `pol`, `eng`, `deu`, `fra`,
`spa`, `ita`, `por`, `nld`, `ces`, `slk`, `hun`, `ron`, `lit`, `lav`, `est`, `swe`, `dan`, `nor`,
`hrv`, `slv`, `tur`, `rus`, `ukr`, `bel`, `bul` (także jako dwuliterowe kody ISO 639-1, np. `pl+en`).
Bez `lang` (bezpośrednie wywołanie adaptera) zostają ustawienia domyślne Doclinga.

**`auto` z kilkoma językami.** Docling w trybie auto bierze pierwszy dostępny silnik, a RapidOCR
czyta jeden język i resztę pomija (tylko ostrzeżenie w dzienniku). Dlatego przy kilku językach
silnik wybiera adapter — taki, który czyta cały zestaw naraz, w kolejności kandydatów Doclinga:

1. RapidOCR (`onnxruntime`) — zestaw jednego pisma, jednym modelem pisma (`latin`, `cyrillic`);
2. EasyOCR — gdy pakiet `easyocr` jest zainstalowany, a zestaw zgodny (cyrylica tylko z `eng`);
3. RapidOCR (`torch`) — jak 1.;
4. Tesseract CLI — gdy `tesseract --list-langs` ma wszystkie języki (np. `pol+rus`).

Gdy żaden nie pasuje, konwersja kończy się błędem z powodem dla każdego kandydata, np.
`tesseract_cli: brak danych języka: rus`. Adapter sprawdza tylko, co jest zainstalowane
(`find_spec`, `tesseract --list-langs`) i nie dodaje nowych źródeł pobierania: RapidOCR i EasyOCR
przy pierwszym użyciu pobierają swoje modele tak samo jak w trybie auto Doclinga. Nemotron
i ocrmac (kandydaci Doclinga zależni od GPU/macOS) nie są brani pod uwagę przy kilku językach.

**Bez OCR.** `do_ocr = False` (np. `engine_options={"do_ocr": False}`) pomija całą konfigurację
OCR: bez walidacji języka, sprawdzania programu `tesseract` i sond silników.

**Tekst OCR w obrazach.** Gdy układ Doclinga uzna stronę skanu (albo jej część) za obraz, tekst
rozpoznany przez OCR wewnątrz obrazu Docling trzyma jako dzieci `PictureItem`, a jego eksport
Markdown domyślnie je pomija. Jeśli OCR rozpoznał tekst w którymś obrazie, adapter eksportuje
z `traverse_pictures=True`: tekst stoi zaraz po odnośniku do obrazu, na tej samej stronie, a
podpisy i przypisy nie powtarzają się. PDF bez tekstu z OCR w obrazach (np. etykiety wykresu
z warstwy tekstu) eksportuje się jak dotąd.

**Pipeline VLM (eksperymentalny):** `docling_pipeline = "vlm"` przełącza Docling na `VlmPipeline`
z presetem `granite_docling_v2_500m` i lokalnym silnikiem `AUTO_INLINE` (Transformers/MLX/vLLM),
z `enable_remote_services = false`. Model pobiera Docling przy pierwszym użyciu (wagi
`ibm-granite/granite-docling-v2-500m`, licencja według karty modelu: Apache-2.0). Pipeline VLM czyta strony modelem bez osobnego OCR, więc `--lang`
i `docling_ocr_engine` nie mają w nim zastosowania; opcje tylko pipeline'u standard (np. `do_ocr`)
kończą się błędem. Tryb nie ma jeszcze pomiaru na prawdziwym modelu.

## MinerU

**Opis i mocne strony:** silnik nastawiony na dokumenty naukowe, wielokolumnowe uklady i CJK.
Adapter wola zewnetrzne CLI MinerU (osobny proces) i obsluguje dwie skladnie:

| Wersja MinerU | Wywolanie | Klucz `mineru_tier` |
|---|---|---|
| 4.x | `mineru-kit parse <PDF> -o <katalog> --tier <poziom> --pages all` | poziom 4.x, domyslnie `basic` (CPU) |
| 3.x (stara skladnia) | `mineru -p <PDF> -o <katalog> -b <backend>` | `basic` → backend `pipeline`; `vlm…`/`hybrid…` → przekazane jako `-b` |

Wersje rozpoznaje `mineru --version`. Polecenie `mineru-kit` jest tylko w 4.x (w tej samej
dystrybucji co `mineru`), wiec przy nieczytelnej wersji jego obecnosc rozstrzyga o skladni 4.x.
`mineru-kit parse` domyślnie czyta całość; adapter podaje `--pages all` jawnie. Limit 10 stron
dotyczy innego polecenia: `mineru parse`. Skladnia 4.x nie ma opcji jezyka — adapter go nie przekazuje.

**Kiedy uzywac:** artykuly naukowe, preprinty, materialy z wieloma wzorami, kolumnami albo
jezykami CJK.

**Instalacja:**

```bash
uv tool install mineru
```

MinerU jest instalowany izolowanie, poza srodowiskiem projektu — ze wzgledu na wlasny, ciezki
stos (torch/transformers, w trybach VLM takze vLLM/flashinfer), nie z powodu pillow (wspolne
srodowisko pracuje na `pillow>=12.2` po override — zob. PROJEKT.md). Po instalacji sprawdz, czy
`mineru` (i w 4.x `mineru-kit`) jest widoczne w `PATH`. Stara komenda `magic-pdf` dotyczy
wersji 1.x i nie jest uzywana przez adapter.

**Poziom (`mineru.mineru_tier`)** w `config.toml`, zmienna `MINERU_TIER`:
- `basic` (domyslny) — MinerU 4.x na CPU, bez GPU; takze pod natywnym Windows. Dla MinerU 3.x
  oznacza backend `pipeline`.
- inne poziomy 4.x — nazwa przekazywana do `--tier` bez zmian; dostepne poziomy podaje
  `mineru-kit parse --help` zainstalowanej wersji (pdf2md sprawdza tylko ksztalt nazwy).
- nazwy backendow 3.x (`vlm`, `vlm-…`, `hybrid-…`) — tylko dla MinerU 3.x; przy `vlm…`
  adapter ustawia `VLLM_USE_FLASHINFER_SAMPLER=0`. Z MinerU 4.x taka wartosc daje czytelny
  blad przed uruchomieniem (zamiast zgadywania poziomu). Odwrotnie: poziom inny niz `basic`
  z MinerU 3.x tez jest bledem.

Stary klucz `mineru_backend` (i zmienna `MINERU_BACKEND`) dziala jako alias do wydania 2.0
wlacznie, z ostrzezeniem: `pipeline` → `basic`, inne wartosci bez zmian. W obrebie jednego
zrodla (plik, `.env`, zmienne srodowiskowe) wygrywa `mineru_tier`; miedzy zrodlami obowiazuje
zwykla kolejnosc (zmienna srodowiskowa > `.env` > `config.toml`), takze dla starej nazwy.
Zapis konfiguracji (`pdf2md config set …`) przenosi wartosc pod `mineru_tier`.

**Wynik i katalog wyjsciowy:** MinerU zawsze pisze do swiezego katalogu przebiegu
(`mineru-<nazwa>-<losowe>` wewnatrz katalogu podanego przez wywolujacego albo katalog
tymczasowy, usuwany po konwersji). Markdown jest brany tylko stamtad: plik `<nazwa PDF>.md`,
a gdy go nie ma — jedyny plik `.md`. Stary lub obcy `.md` w katalogu uzywanym ponownie nigdy nie
trafia do wyniku; brak Markdownu albo kilka kandydatow to blad. `metadata` wyniku podaje
`mineru_version`, `mineru_cli` (`mineru-kit` / `mineru`), `mineru_tier` i `mineru_output_dir`.

**Licencja:** od 4.x kod MinerU jest na `LicenseRef-MinerU-Open-Source-License` — Apache-2.0
z dodatkowymi warunkami (wczesniej AGPL-3.0). Przed uzyciem komercyjnym przeczytaj dodatkowe
warunki w pliku licencji zainstalowanej wersji. Wagi modeli pobiera samo MinerU przy pierwszym
uruchomieniu (pdf2md ich nie dolacza); ich licencje sa w kartach modeli — sprawdz je dla
uzywanego poziomu. [Karta wag ONNX dla basic](https://huggingface.co/opendatalab/MinerU-4_models_onnx)
pozostawia poszczególne modele na ich oryginalnych licencjach.

**Znane ograniczenia:** adapter uruchamia zewnetrzny proces; sonda wersji to dodatkowe krotkie
wywolanie `--version` przy kazdej konwersji. Na Windows binarka jest szukana przez
`shutil.which()`, bo nazwa moze miec rozszerzenie `.exe`, `.cmd` albo podobne.

## VLM Endpoint (`vlm-endpoint`)

**Opis:** klient HTTP dowolnego serwera VLM-OCR zgodnego z OpenAI (`/v1/chat/completions`):
vLLM, llama.cpp (`llama-server`), llama-swap. `pdf2md` nie uruchamia serwera ani nie pobiera wag.
Strona PDF jest renderowana do PNG i wysylana jako obraz z promptem z wybranych ustawien modelu.

**Wlaczenie:** domyslnie wylaczony — pusty `vlm_endpoint_url` oznacza zero polaczen (takze
w `list-engines`/`doctor`). Po ustawieniu adresu `is_available()` pinguje `GET {url}/models`.

```bash
pdf2md config set vlm_endpoint_url http://localhost:8080/v1
pdf2md config set vlm_endpoint_preset deepseek-ocr
pdf2md convert skan.pdf --engine vlm-endpoint
```

**Ustawienia modelu (`vlm_endpoint_preset`):**

| Ustawienia | Model (domyslna nazwa) | Prompt | Czyszczenie wyniku |
|---|---|---|---|
| `paddleocr-vl` | `PaddlePaddle/PaddleOCR-VL-1.6` | `OCR:` | `text` |
| `deepseek-ocr` | `deepseek-ai/DeepSeek-OCR` | `Free OCR.` | `text` |
| `chandra` | `datalab-to/chandra` | prosba o blokowy HTML (prompt pdf2md, nie oficjalny prompt Chandry) | `html` |

Nadpisania: `vlm_endpoint_model`, `vlm_endpoint_prompt`, `vlm_endpoint_max_tokens`,
`vlm_endpoint_cleanup` (puste / 0 = wartosc z ustawien modelu), `vlm_endpoint_timeout`. Nazwa
modelu musi odpowiadac nazwie, pod ktora serwer go udostepnia (`GET /models`).

Czyszczenie: `text` usuwa znaczniki pozycji `<|ref|>…<|/ref|><|det|>…<|/det|>` i puste
`<think></think>`; `html` dodatkowo zamienia HTML na Markdown (bez tagow, atrybutow, skryptow,
adresow obrazow i linkow); `none` zostawia surowy wynik. W trybach `text` i `html` kod w
backtickach i ogrodzonych blokach Markdown pozostaje doslowny (np. `kopia <zrodlo> <cel>`).
Tryb `html` zamienia `<pre>` na blok kodu z zachowaniem wciec i podzialu wierszy; znaczniki
pozycji i puste `<think></think>` wewnatrz `<pre>` zostaja doslowne. W komorce tabeli, elemencie
listy lub naglowku kod (z `<pre>` albo ogrodzonego bloku Markdown) jest zapisywany w jednym
wierszu, bez ogrodzen i nazwy jezyka. Kod w backtickach otwiera i zamyka tylko backtick
w widocznym tekscie; taki kod nie obejmuje komentarza, tagu z atrybutem ani `<script>`.
Ogrodzony blok musi otwierac sie w widocznym tekscie, a jego wnetrze nie jest czytane jako HTML:
`<script>` lub komentarz w kodzie (np. `const tag = "<script>";`) nie ukrywa zamykajacego
ogrodzenia ani tekstu za blokiem.

`max_tokens` domyslnie **nie jest wysylany** (limit serwera): wartosc wieksza niz pozwala
`--max-model-len` serwera konczy sie w vLLM bledem HTTP 400. Uciecie i tak jest wykrywane przez
`finish_reason=length`.

### VLM-endpoint: straznik strony

Kazda strona przechodzi kontrole, zanim trafi do wyniku:

1. **Odpowiedz:** `finish_reason=length` albo `usage.completion_tokens >= max_tokens` (limit
   tokenow), inny niz `stop` (uciecie), `content_filter`, zly JSON.
2. **Petla:** ten sam fragment (do 64 slow albo 64 znakow w ciagu bez spacji) powtorzony co
   najmniej 3 razy z rzedu, lacznie >= 300 znakow, z literami/cyframi (kropki spisu tresci,
   puste tabele i linie formularza nie sa petla).

Strona odrzucona za petle, limit tokenow albo uciecie jest **ponawiana raz** (temperatura 0,3
zamiast 0 — przy 0 serwer zwykle zwraca te sama petle). Druga porazka, filtr tresci albo zly
JSON → strona **nieudana**: ostrzezenie `Strona N: odrzucona przez straznika (…)`, podsumowanie
z numerami stron, `metadata["failed_pages"]`. Odrzucona tresc **nigdy** nie trafia do wyniku ani
do `md_pages/`. Gdy wszystkie strony sa nieudane, wynik jest pusty i obowiazuje zwykla obsluga
pustego wyniku (`--allow-empty`). Blad sieci/HTTP przerywa caly plik (jak w v1). Anulowanie
(GUI) dziala na granicy strony i przed ponowieniem; postep raportuje dziennik (`strona N…`).

**Ramka fragmentu a obraz.** Przed usunięciem znaczników `<|det|>` silnik wiąże tekst z ramką.
Przy znanej skali porównuje obszar z obrazem wysłanym do endpointu. Jeżeli długiemu fragmentowi
odpowiada niemal pusty, jasny obszar, pojawia się „Strona N: brak potwierdzenia fragmentu w obrazie”
(także w `data.files[].warnings` w `--json`). Tekst zostaje w Markdownie; ostrzeżenie samo w sobie
nie powoduje ponowienia, dopisania strony do `failed_pages` ani niepowodzenia konwersji.

To kontrola położenia, nie odczyt znaków. Przesunięta ramka może wskazać pusty margines nawet dla
poprawnego tekstu. Alfabet nie wpływa na decyzję. Brak ramki, nieznana skala lub niejednoznaczny
pomiar nie powodują ostrzeżenia. Kod nie wykonuje niezależnego OCR wycinka. Diagnostyka ramki
i pętli nie cytuje tekstu strony.

Testy z atrapą HTTP używają publicznych lub wygenerowanych stron, w tym druku CJK. Nie wymagają
serwera modelu; przypadki renderowania używają PyMuPDF.

## PaddleOCR-VL (alias `vlm-endpoint`)

Od v2 (E08) to alias silnika `vlm-endpoint` z ustawieniami `paddleocr-vl`. Klucz silnika,
nazwa i klucze `[paddleocr_vl]` (`paddleocr_vl_url`, `_model`, `_prompt`, `_timeout`) dzialaja
bez zmian; klucze `vlm_endpoint_*` go nie dotycza. Nowe: kazda strona przechodzi przez
straznika i czyszczenie `text` (patrz wyzej).

**Opis i mocne strony:** wielojezyczny parser dokumentow jako **serwer VLM** (OpenAI-compatible),
serwowany przez vLLM. Dobre wyniki na dokumentach wielojezycznych, w tym polskich.

**Kiedy uzywac:** skany i dokumenty wielojezyczne, gdy zalezy ci na wysokiej jakosci VLM-OCR
i mozesz postawic lokalny serwer.

**Instalacja i uruchomienie:** silnik-usluga — `is_available()` pinguje serwer. Serwer stawiasz
w izolowanym srodowisku (vLLM), `pdf2md` jest jego klientem HTTP:

```bash
VLLM_USE_FLASHINFER_SAMPLER=0 vllm serve PaddlePaddle/PaddleOCR-VL \
  --trust-remote-code --no-enable-prefix-caching
```

Szczegoly (izolowany venv, nightly-vLLM na Blackwell) w INSTALL.md.

**Znane ograniczenia:** wymaga dzialajacego serwera vLLM (GPU) po stronie Linux/WSL2. Sam
**serwer** nie ruszy pod natywnym Windows, ale **klient (`pdf2md`) tak** — wystarczy
`paddleocr_vl_url` wskazujacy serwer w WSL2/Linux. `doctor` sprawdza osiagalnosc serwera
(GET /models), nie lokalne GPU — dlatego silnik jest wykonalny takze spod Windows.

## LiteParse (`liteparse`, OCR OCRia-nano)

**Opis:** adapter zewnętrznego CLI `lit` z pakietu LiteParse. Przetwarza PDF lokalnie, na CPU,
z OCR OCRia-nano; nie wymaga GPU ani serwera. Silnik opcjonalny: używany tylko na jawny wybór
(`--engine liteparse`, `default_engine`, `ocr_engines` w profilu skanu, wybór w GUI). Nie jest
domyślnym silnikiem `bench`, nie jest zapasowym silnikiem Scan Pipeline, a w GUI stoi na liście za
dotychczasowymi silnikami, więc wybór „pierwszy dostępny” go nie preferuje. Bez zależności
Pythona.

**Instalacja (poza pdf2md):**

```bash
npm install -g @llamaindex/liteparse   # CLI lit
lit models pull ocria-nano             # pakiet modeli — pobierasz sam, pdf2md niczego nie pobiera
lit models list                        # ocria-nano@<wersja>  <rozmiar>  <katalog>
```

**Dostępność** (`list-engines`, `doctor`, GUI, przed każdą konwersją):

1. `lit` jest w `PATH` (`shutil.which`, także `lit.cmd`/`lit.exe` pod Windows);
2. `lit --version` kończy się kodem 0 i podaje wersję (np. `2.26.0`); wynik z „LLVM” jest
   odrzucany;
3. `lit models list` kończy się kodem 0 i ma rekord pakietu na początku wiersza:
   `ocria-nano@<wersja>  <rozmiar>  <katalog>`. Komunikat
   ``No model packages installed (try `lit models pull ocria-nano`).``, rekord innego pakietu
   (np. `ocria-nano-large@…`) albo rekord częściowo pobranego pakietu zakończony
   `(incomplete: pull again)` oznacza „niedostępny”.

`lit` z LLVM (narzędzie testowe, instalowane np. z PyTorch/Triton) ma podobne `--version`
(`lit 18.1.8`), ale nie ma podkomendy `models`, więc nie przejdzie kroku 3 i nigdy nie zostanie
uruchomione do konwersji.

**Wywołanie:**

```text
lit parse <PDF> --format markdown --ocr-backend ocria-nano --image-mode off --max-pages <liczba stron> -o <świeży plik .md>
```

- `--ocr-backend ocria-nano` — jawnie; brak pakietu to błąd z podpowiedzią
  `lit models pull ocria-nano`, a nie ciche przejście na inny OCR ani pobieranie.
- `--max-pages` — liczba stron PDF (z `pypdf`); domyślny limit `lit parse` to 1000 stron,
  a pdf2md zawsze konwertuje cały dokument.
- `--image-mode off` — bez odnośników do obrazów, których pdf2md nie zachowuje.
- `-o` — plik w nowym katalogu tymczasowym, usuwanym po odczycie. Brak pliku po kodzie 0 jest
  błędem; stary `.md` obok PDF-a albo w katalogu wyjściowym nigdy nie trafia do wyniku.

Niezerowy kod wyjścia → błąd z końcówką stderr. Opcja `--lang` nie jest przekazywana.

**Granice stron.** `lit` łączy strony ciągiem `\n\n-----\n\n`. PDF z jedną stroną to zawsze
jedna strona. Przy wielu stronach adapter dzieli wynik po tym ciągu; gdy części jest inaczej niż
stron (ten sam ciąg w treści strony), parsuje każdą stronę osobno (`--target-pages N`, każda do
świeżego pliku; błąd przerywa konwersję). Scan Pipeline dostaje listę stron
(`ConversionResult.page_markdowns`), więc `report.html` ma wiersz na każdą stronę PDF. Same puste
strony dają błąd `empty_output`; z `--allow-empty` — pusty plik.

`metadata` wyniku podaje `liteparse_version`, `ocr_backend` (`ocria-nano`)
i `ocria_nano_version` (z rekordu `lit models list`) — do raportu `bench`.

**Licencje — osobno kod i wagi.**

- Kod LiteParse (CLI `lit`): Apache-2.0.
- Wagi OCRia-nano: licencja producenta,
  [karta modelu](https://huggingface.co/llamaindex/OCRia-nano) i
  [LICENSE](https://huggingface.co/llamaindex/OCRia-nano/blob/main/LICENSE). Brzmienie z karty
  modelu:
  > Free for research: academic and non-profit research, teaching, evaluation and benchmarking
  > by anyone (including publishing the results), and internal R&D that does not reach a product
  > or production workflow.
  >
  > Free for personal use, and for commercial use by organizations under $2M in annual revenue
  > and under $2M in total funding.
  >
  > Commercial license needed above those thresholds, and for any use in a document parsing,
  > OCR or extraction product or service that competes with LlamaParse or LlamaCloud, whatever
  > your size.

pdf2md nie dołącza ani nie rozprowadza wag OCRia-nano; pobiera je użytkownik poleceniem
`lit models pull ocria-nano`. Sprawdź, czy Twoje użycie mieści się w powyższych warunkach.

**Znane ograniczenia:** sprawdzenie dostępności to dwa krótkie wywołania `lit` (wersja i lista
modeli), także przed każdą konwersją. Wynik nie zawiera obrazów.

## Silniki usuniete

### olmOCR — usuniety w v2 (E05)

Adapter olmOCR (VLM 7B do skanow, serwowany przez vLLM) byl od dawna zaparkowany i zostal
usuniety razem z wpisem katalogu, polami konfiguracji i ustawieniami. Powody:

- zajmowal **~cala karte 24 GB** (model + KV-cache + grafy CUDA), wiec nie wspolistnial
  z modelem korekty LLM w pipelinie skanow;
- **start serwera 90–150 s** na kazde wywolanie w trybie lokalnym, a w trybie spawn-per-plik
  serwer potrafil w ogole nie wstac pod aktualnym stosem vLLM/transformers;
- model jest **anglocentryczny** — na polskich dokumentach PaddleOCR-VL i Surya daja lepsze
  wyniki i juz dzialaja.

**Zamiennik:** `paddleocr-vl` (PaddleOCR-VL przez serwer vLLM) albo `marker` (lokalnie,
Marker 2.x z dodatku `marker`). Do E12 zamiennikiem lokalnym był silnik `surya` — usunięty,
zob. niżej.

**Migracja:** stare klucze `config.toml` (sekcja silnika i jego klucze w innych sekcjach) sa
ignorowane z jednym ostrzezeniem — bez logowania ich wartosci i bez przepisywania pliku przy
odczycie. Uzycie usunietego silnika konczy sie czytelnym bledem ze wskazaniem zamiennika
i kodem wyjscia 2; pdf2md nigdy nie podstawia po cichu innego silnika:

| Wywolanie | Kod bledu w `--json` | Kod wyjscia |
|---|---|---|
| `pdf2md scan --json` z profilem `ocr.engine: olmocr` | `invalid_profile` | 2 |
| `pdf2md convert` przy starym `default_engine = "olmocr"` | `retired_engine` | 2 |
| `pdf2md bench -e olmocr` | `retired_engine` | 2 |

Naprawa: `pdf2md config set default_engine paddleocr-vl` albo jawne `--engine <silnik>`;
w profilu skanu zmien `ocr.engine`. W GUI wystarczy recznie wybrac silnik z listy albo zapisac
inny silnik domyslny w Ustawieniach (OK albo Zastosuj).

### Surya 0.17 — usunięta w v2 (E12)

Samodzielny silnik `surya` (predyktorowy `surya-ocr` 0.17, in-process na GPU) został usunięty
razem z adapterem, wpisem katalogu i odwołaniami w profilach, CLI, GUI i dokumentacji. Powody:

- istniał tylko dlatego, że `surya-ocr` 0.17 przychodziła z Markerem 1.x; Marker 2.x
  przeszedł na `surya-ocr` 0.24 z innym API (VLM przez serwer inferencji), więc stary adapter
  przestał mieć na czym działać;
- wymagał GPU i `transformers>=4.56.1`, a jego rolę lokalnego OCR przejął Marker 2.x
  (`fast` na CPU, `balanced` z VLM Surya 2.5);
- jego przypięcie wymuszało obejścia w zależnościach (`marker-pdf<2`, nadpisanie `pillow<11`).

**Uwaga:** `surya-ocr` nadal może być zainstalowana — jako zależność Markera 2.x z dodatku
`marker`. To nie jest silnik pdf2md i nie da się go wybrać jako `surya`.

**Zamiennik:** `marker` (Marker 2.x, `uv sync --extra marker`); do skanów przez serwer:
`paddleocr-vl` albo `vlm-endpoint`. Zapasowym silnikiem Scan Pipeline jest teraz Marker.

**Migracja:** samodzielna Surya nie miała własnych kluczy `config.toml`. Użycie usuniętego
silnika kończy się czytelnym błędem ze wskazaniem zamiennika; pdf2md nie podstawia Markera po
cichu:

| Wywolanie | Kod bledu w `--json` | Kod wyjscia |
|---|---|---|
| `pdf2md scan --json` z profilem `ocr.engine: surya` (także `primary`/`secondary`) | `invalid_profile` | 2 |
| `pdf2md convert` przy starym `default_engine = "surya"` albo z `--engine surya` | `retired_engine` | 2 |
| `pdf2md bench -e surya` | `retired_engine` | 2 |

Naprawa: `pdf2md config set default_engine marker` (po `uv sync --extra marker`) albo jawne
`--engine <silnik>`; w profilu skanu zmień `ocr.engine`/`ocr.secondary`. Sekcja `layout` profilu
jest ignorowana, więc `layout: {engine: surya}` nie blokuje konwersji, ale warto ją zmienić.

## pdf-craft — WYKLUCZONY (trwale)

pdf-craft jest **trwale wykluczony** z powodu nieusuwalnego konfliktu zaleznosci: wymaga
`transformers<4.48` (symbol `LlamaFlashAttention2`, usuniety w 4.48), a Marker 1.10.x ciagnie
`surya-ocr 0.17.1` wymagajaca `transformers>=4.56.1` — wspolnej wersji nie ma (przepasc wieksza
niz samo `>=4.48`). Feralny import siedzi w zdalnym kodzie modelu DeepSeek-OCR (`trust_remote_code`),
nie w samym pdf-craft, wiec forka sie nie oplaca.

Faza 2 **nie** przywrocila pdf-craft — jego scenariusz (skanowane ksiazki) pokrywaja Marker,
MinerU (backend `vlm`), PaddleOCR-VL i (do E12) Surya. Gdyby kiedys byl konieczny, jedyna droga to izolacja
jak MinerU (subprocess + wlasne srodowisko z `transformers<4.48`).

Nie instaluj `pdf-craft` w srodowisku z `marker-pdf` lub `docling` — wymusi downgrade
`transformers` i crash tych silnikow.

## Eksport EPUB — backendy

Silniki wyzej daja Markdown. Eksport do EPUB to osobny etap z wymiennym backendem, wybieranym przez
`[conversion].epub_backend` (config) albo `convert --epub-backend` (CLI). Domyslnie `pandoc`.

| Backend | Czym jest | Wymaga | Uwagi |
|---|---|---|---|
| `pandoc` | Konwersja przez Pandoc (subprocess) | `pandoc` w PATH | Domyslny. |
| `native` | Wbudowany builder przez `ebooklib` | `ebooklib` (w `engines-core`) | Bez Pandoca. TOC z naglowkow, osadzone obrazy, CSS, metadane, opcjonalna okladka. Builder izolowany (`src/pdf2md/exporters/epub/`, zero importow z `pdf2md`) — pod przyszle wspoldzielenie z EpubForge. |
| `calibre` | Konwersja przez `ebook-convert` | Calibre (`ebook-convert`) | Gdy Calibre poza PATH/niedostepny, eksport wraca do Pandoca. Detekcja w `doctor`. |

Backend `native` (PR #94) nie zalezy od zewnetrznych narzedzi — dziala od reki po instalacji
`engines-core`. Referencje obrazow `![](...)` z Markdown sa osadzane w EPUB-ie.
