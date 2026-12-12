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

- **Silnik-usluga (klient HTTP serwera vLLM):** PaddleOCR-VL zawsze; olmOCR, gdy ustawisz
  `olmocr_server_url`. `pdf2md` jest wtedy tylko klientem HTTP — nie importuje modelu i **nie
  wymaga lokalnego GPU**. Serwer stoi w Linux/WSL2, a klient dziala rowniez spod natywnego
  Windows. `doctor` pokazuje `✅ serwer osiagalny`, gdy serwer odpowiada, albo
  `⚠️ wymaga serwera vLLM (Linux/WSL2)`, gdy jest wylaczony — niezaleznie od systemu.
- **Proces lokalny (spawn):** MinerU oraz olmOCR bez `olmocr_server_url` uruchamiaja vLLM we
  wlasnym procesie i wymagaja Linuksa/WSL2 (oraz GPU). Pod natywnym Windows `doctor` pokazuje
  `❌ wymaga Linux/WSL`.

## PyMuPDF4LLM

**Opis i mocne strony:** szybki ekstraktor tekstu dla natywnych PDF-ow. Dobrze sprawdza sie
w dokumentach, ktore maja warstwe tekstowa i prosty uklad.

**Kiedy uzywac:** pierwszy wybor dla cyfrowych PDF-ow: raporty, instrukcje, dokumentacja,
faktury bez potrzeby OCR.

**Instalacja:**

```bash
uv pip install pymupdf4llm
```

Dla instalacji developerskiej z repozytorium:

```bash
uv sync --extra engines-core --extra gui   # --extra gui: zachowuje GUI (bez niego uv usuwa Qt)
```

**Znane ograniczenia:** nie rozpoznaje skanow bez warstwy tekstowej. Przy bardzo zlozonym
layoucie tabele i kolumny moga wymagac silnika OCR/layout.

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

## olmOCR — ZAPARKOWANY (adapter gotowy)

**Opis:** olmOCR-2-7B FP8 (`allenai/olmOCR-2-7B-1025-FP8`) — VLM 7B do skanow (czysty Markdown,
rownania, tabele), serwowany przez vLLM.

**Status:** adapter jest **gotowy i poprawny** (uruchamia wlasciwa komende, przekazuje
`--max_model_len 16384 --gpu_memory_utilization 0.90`, obsluguje tryb `--server`), a model
**serwuje** na 24 GB. Mimo to silnik jest **zaparkowany**:

- zajmuje **~cala karte** (model ~9.5 GB + KV ~9.3 GB + grafy ≈ 24 GB) → **nie wspolistnieje
  z modelem korekty LLM** w pipelinie;
- **start serwera 90–150 s** na wywolanie (ladowanie + kompilacja + capture grafow CUDA);
- jest **anglocentryczny** — dla dokumentow PL Paddle/Surya daja lepsze wyniki i juz dzialaja;
- w trybie spawn-per-plik serwer-dziecko olmocr nie wstaje pod nightly-vLLM/transformers 5.x.

**Kiedy rozwazyc:** wylacznie tryb **external-server** (`--server` / pole `olmocr_server_url`) —
wlasny, raz wystartowany serwer, gdybys potrzebowal olmOCR „na zadanie". Dla typowego uzycia:
Surya lub PaddleOCR-VL.

W trybie external-server olmOCR jest **silnikiem-usluga**: inferencja zyje na serwerze, wiec
`is_available()` **nie wymaga lokalnego GPU** — wystarczy python izolowanego venv (CLI olmocr
odpalamy przez niego) plus osiagalny serwer. Dzieki temu tryb produkcyjny dziala rowniez spod
Windows z serwerem w WSL2. Bez `olmocr_server_url` (tryb spawn) olmOCR sam wstaje jako serwer
vLLM i wymaga GPU oraz bina `vllm` w venv — czyli Linuksa/WSL2.

**Instalacja (gdy naprawde potrzebny):** izolowany venv + nightly-vLLM — zob. INSTALL.md.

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
