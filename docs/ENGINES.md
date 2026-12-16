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

- **Silnik-usluga (klient HTTP serwera vLLM):** PaddleOCR-VL. `pdf2md` jest tylko klientem
  HTTP — nie importuje modelu i **nie wymaga lokalnego GPU**. Serwer stoi w Linux/WSL2, a klient
  dziala rowniez spod natywnego Windows. `doctor` pokazuje `✅ serwer osiagalny`, gdy serwer
  odpowiada, albo `⚠️ wymaga serwera vLLM (Linux/WSL2)`, gdy jest wylaczony — niezaleznie od
  systemu.
- **Proces lokalny (spawn):** MinerU uruchamia vLLM we wlasnym procesie i wymaga Linuksa/WSL2
  (oraz GPU). Pod natywnym Windows `doctor` pokazuje
  `❌ wymaga Linux/WSL`.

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

**Opis i mocne strony:** uniwersalny konwerter z OCR, obsluga kolumn, tabel i opcjonalnym
post-processingiem LLM. Ma duze mozliwosci, ale potrafi byc zasobozerny.

**Kiedy uzywac:** skany, dokumenty mieszane, PDF-y z trudniejszym ukladem, gdy jakosc
Markdown jest wazniejsza niz czas konwersji.

**Instalacja:**

```bash
uv pip install marker-pdf
```

Dla instalacji developerskiej z repozytorium:

```bash
uv sync --extra engines-core --extra gui   # --extra gui: zachowuje GUI (bez niego uv usuwa Qt)
```

**Strojenie GPU:** Rozmiary batchy surya (`marker_recognition_batch_size`,
`marker_detector_batch_size`, `marker_layout_batch_size`, `marker_table_rec_batch_size`) mozna
ustawiac w `config.toml`. Domyslnie `0` oznacza auto-doborow surya. Szczegoły w
[CONFIGURATION.md](CONFIGURATION.md#sekcja-marker).

**Znane ograniczenia:** laduje modele ML i domyslnie moze uruchamiac wiele workerow. W pdf2md
adapter wymusza konserwatywne ustawienia workerow i respektuje `TORCH_DEVICE`, ale realne
konwersje nadal warto uruchamiac swiadomie na slabszym sprzecie.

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

## MinerU

**Opis i mocne strony:** silnik nastawiony na dokumenty naukowe, wielokolumnowe uklady i CJK.
W pdf2md adapter korzysta z CLI `mineru`.

**Kiedy uzywac:** artykuly naukowe, preprinty, materialy z wieloma wzorami, kolumnami albo
jezykami CJK.

**Instalacja:**

```bash
uv tool install mineru --with mineru[all]
```

MinerU jest instalowany izolowanie, poza srodowiskiem projektu — ze wzgledu na ciezki,
kolidujacy stos vLLM/flashinfer/nvcc i wlasny torch/transformers, nie z powodu pillow
(wspolne srodowisko pracuje na `pillow>=12.2` po override — zob. PROJEKT.md; MinerU dziala
w osobnym env). Po instalacji sprawdz, czy `mineru` jest widoczne w `PATH`.
Stara komenda `magic-pdf` dotyczy wersji 1.x i nie jest uzywana przez adapter.

**Backend:** konfigurowalne przez `mineru.mineru_backend` w `config.toml`:
- `pipeline` (domyslny) — dziala na GPU przez PyTorch bez vLLM/nvcc; bezpieczny na nowym GPU.
- `vlm` — maksymalna jakosc skanow; wymaga vLLM + flashinfer. Adapter automatycznie ustawia
  `VLLM_USE_FLASHINFER_SAMPLER=0`, zeby ominac JIT-kompilacje nvcc na nowych architekturach.

**Znane ograniczenia:** adapter uruchamia zewnetrzny proces i szuka wygenerowanego pliku `.md`.
Na Windows lokalizacja binarki musi przechodzic przez `shutil.which()`, bo nazwa moze miec
rozszerzenie `.exe`, `.cmd` albo podobne.

## Surya

**Opis i mocne strony:** layout + OCR + reading order (predyktorowy `surya-ocr 0.17.x`), dziala
**in-process** na GPU. Ciagnie go marker-pdf 1.10.x, wiec w srodowisku z Markerem jest od razu
dostepny.

**Kiedy uzywac:** skany i dokumenty, gdzie wazna jest kontrola ukladu i kolejnosci czytania;
kontrola jakosci / fallback obok Markera.

**Instalacja:**

```bash
uv pip install surya-ocr
# albo w ramach repo:
uv sync --extra engines-core --extra gui   # --extra gui: zachowuje GUI (bez niego uv usuwa Qt)
```

Wymaga GPU (CUDA). Na Windows torch musi byc wariantem `+cu130` (zob. INSTALL.md, sekcja Windows).

**Znane ograniczenia:** to predyktorowy `surya-ocr 0.17.x`, **nie** serwowany VLM „Surya 2.0"
(ten jest osobnym, odlozonym pomyslem — zob. FEATURES F19). Wymaga `transformers>=4.56.1`.

## PaddleOCR-VL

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

**Zamiennik:** `paddleocr-vl` (PaddleOCR-VL przez serwer vLLM) albo `surya` (lokalnie, GPU).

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

## pdf-craft — WYKLUCZONY (trwale)

pdf-craft jest **trwale wykluczony** z powodu nieusuwalnego konfliktu zaleznosci: wymaga
`transformers<4.48` (symbol `LlamaFlashAttention2`, usuniety w 4.48), a Marker 1.10.x ciagnie
`surya-ocr 0.17.1` wymagajaca `transformers>=4.56.1` — wspolnej wersji nie ma (przepasc wieksza
niz samo `>=4.48`). Feralny import siedzi w zdalnym kodzie modelu DeepSeek-OCR (`trust_remote_code`),
nie w samym pdf-craft, wiec forka sie nie oplaca.

Faza 2 **nie** przywrocila pdf-craft — jego scenariusz (skanowane ksiazki) pokrywaja Marker,
MinerU (backend `vlm`), PaddleOCR-VL i Surya. Gdyby kiedys byl konieczny, jedyna droga to izolacja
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
