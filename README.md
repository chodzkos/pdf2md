# pdf2md

[![CI](https://github.com/chodzkos/pdf2md/actions/workflows/ci.yml/badge.svg)](https://github.com/chodzkos/pdf2md/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11--3.12-blue.svg)](pyproject.toml)

pdf2md konwertuje pliki PDF do Markdown przez kilka wymiennych silnikow: szybkie ekstraktory tekstu, OCR i parsery dokumentow z tabelami. Aplikacja ma CLI, GUI oraz opcjonalny post-processing LLM dla czyszczenia i strukturyzowania wyniku.

## ✨ Funkcje

- Konwersja pojedynczych PDF-ow i batchy do Markdown.
- GUI w PySide6 (dodatek `gui`) oraz CLI oparte o Click — instalacja bazowa jest bez Qt (serwer/headless).
- [API HTTP](docs/API.md) z kolejką zadań: `pdf2md serve` (dodatek `server`), domyślnie tylko lokalnie.
  Pod tym samym adresem [aplikacja w przeglądarce](docs/API.md#aplikacja-w-przeglądarce-pwa) na telefon (PWA).
- [Serwer MCP](docs/MCP.md) dla klientów stdio: `pdf2md mcp` (dodatek `mcp`) zleca konwersje przez API HTTP.
- Silniki: PyMuPDF4LLM, Docling (rdzeniowe) oraz Marker 2.x (dodatek `marker`), MinerU, PaddleOCR-VL, `vlm-endpoint`, LiteParse (opcjonalne, w tym VLM-OCR dla skanów).
- OCR dla skanow, dokumentow wielokolumnowych, tabel i materialow naukowych.
- Opcjonalne LLM: Ollama, Anthropic Claude, OpenAI i Google Gemini.
- Eksport do Markdown i EPUB przez Pandoc.
- `pdf2md doctor` do diagnozy Tesseracta, Pandoca, Ollamy, PyTorch/CUDA i zainstalowanych silnikow.
- Wspolny `config.toml` dla CLI i GUI.

## 🔧 Silniki konwersji

| Silnik | Typ dokumentu | OCR | Czym doinstalować |
|---|---|---:|---|
| PyMuPDF4LLM | Natywne PDF-y z warstwa tekstowa; skany z dodatkiem `ocr-lite` | Opcjonalnie (RapidOCR) | `uv sync --extra pymupdf` (z OCR: `uv sync --extra ocr-lite`) |
| Marker 2.x | Skanowane i mieszane PDF-y, OCR, layout; tryby `no_ocr` / `fast` (CPU, domyślny) / `balanced` | Tak | `uv sync --extra marker` |
| Docling | Tabele, dokumenty biznesowe, RAG | Tak | `uv pip install docling` |
| MinerU | Artykuly naukowe, CJK, wielokolumnowe uklady | Tak | `uv tool install mineru` |
| PaddleOCR-VL | Wielojęzyczny VLM-OCR (serwer vLLM, izolowany) | Tak | serwer vLLM — zob. [INSTALL.md](INSTALL.md) |
| LiteParse (`liteparse`) | Lokalny parser `lit` z OCR OCRia-nano (CPU) | Tak | `npm install -g @llamaindex/liteparse` + `lit models pull ocria-nano` |

Pakiet `pdf2md` jest orkiestratorem MIT. Silniki, zwlaszcza copyleft albo bardzo ciezkie, instaluje u siebie uzytkownik; `pdf2md doctor` pokazuje, czego brakuje.

## 📦 Instalacja

### Wymagania wstępne (systemowe)

- Python 3.11 lub 3.12 (3.13+ nie jest obsługiwany — ekosystem ML nie nadąża).
- `uv` do instalacji i uruchamiania projektu.
- Tesseract OCR dla workflow OCR.
- Poppler, gdy silnik lub narzedzie pomocnicze wymaga narzedzi PDF z systemu.
- Pandoc, jesli eksportujesz do EPUB.
- Opcjonalnie Ollama dla lokalnego LLM.
- Opcjonalnie CUDA/PyTorch dla silnikow GPU; `pdf2md doctor` sprawdza tez realna uzywalnosc CUDA.

### Instalacja aplikacji

```bash
uv tool install pdf2md
pdf2md doctor
```

Jesli pracujesz w aktywnym virtualenv zamiast `uv tool`:

```bash
uv pip install pdf2md
```

### GUI (dodatek `gui`)

Pakiet bazowy to samo CLI, bez Qt. Interfejs graficzny (PySide6 + `chodzkos-gui-kit`) instalujesz jako `pdf2md[gui]`:

```bash
uv tool install "pdf2md[gui] @ git+https://github.com/chodzkos/pdf2md"
```

`chodzkos-gui-kit` i `chodzkos-detection` pobierają się z GitHuba według przypiętych SHA w `[tool.uv.sources]` — uv honoruje je przy instalacji z adresu git i z klonu repozytorium. Bez dodatku `pdf2md-gui` kończy się komunikatem z poleceniem instalacji. Szczegóły: [docs/INSTALL.md](docs/INSTALL.md#2a-gui--dodatek-gui).

Do pracy z repozytorium:

```bash
git clone https://github.com/chodzkos/pdf2md
cd pdf2md
uv sync --extra gui   # bez --extra gui: środowisko headless (CLI, bez Qt)
```

### Instalacja silników (opcjonalnie)

```bash
uv pip install pymupdf4llm
uv pip install "marker-pdf>=2.2,<3"   # w klonie repozytorium: uv sync --extra marker
uv pip install docling
```

LLM:

```bash
uv pip install anthropic
uv pip install openai
uv pip install google-genai
```

Jesli instalujesz `pdf2md` jako izolowane narzedzie `uv tool`, mozesz od razu dolaczyc zaleznosci do tego samego srodowiska:

```bash
uv tool install pdf2md --with pymupdf4llm --with docling
```

MinerU:

```bash
uv tool install mineru
mineru --help
```

## 🚀 Użycie

### GUI

![GUI pdf2md](docs/assets/gui-screenshot.svg)

Uruchom (wymaga dodatku `gui`, zob. wyżej):

```bash
pdf2md-gui
```

Mozesz tez przekazac pliki startowe:

```bash
pdf2md-gui dokument.pdf skan.pdf
```

W GUI dodajesz pliki PDF, wybierasz silnik, opcjonalnie dostawce LLM, folder wynikowy i uruchamiasz konwersje. Panel logow pokazuje postep i bledy, a zakladka podgladu pokazuje ostatnio utworzony Markdown.

### CLI

Lista silnikow:

```bash
$ pdf2md list-engines
Silniki konwersji
PyMuPDF4LLM  Dostępny/Niezainstalowany  Core
Marker       Dostępny/Niezainstalowany  Opc.
Docling      Dostępny/Niezainstalowany  Core
MinerU       Dostępny/Niezainstalowany  Opc.
PaddleOCR-VL Dostępny/Niezainstalowany  Opc.
LiteParse    Dostępny/Niezainstalowany  Opc.
```

Konwersja pojedynczego pliku:

```bash
$ pdf2md convert dokument.pdf --engine pymupdf4llm
Raport końcowy
Pliki: 1/1
Silnik: PyMuPDF4LLM
```

Batch do katalogu:

```bash
pdf2md convert "pdfy/*.pdf" --engine docling --output-dir ./markdown
```

Plan bez konwersji:

```bash
pdf2md convert dokument.pdf --dry-run
```

Konwersja z LLM:

```bash
pdf2md convert dokument.pdf --engine marker --llm ollama --llm-mode by_heading
```

Diagnoza srodowiska:

```bash
pdf2md doctor
```

Konfiguracja:

```bash
pdf2md config show
pdf2md config set conversion.default_engine docling
pdf2md config set docling.docling_device auto
pdf2md config edit
```

## ⚙️ Konfiguracja

Zrodlem prawdy jest:

```text
~/.config/pdf2md/config.toml
```

Plik `.env` jest traktowany jako override deweloperski i moze nadpisac wartosci lokalnie. Nie jest docelowym miejscem konfiguracji produkcyjnej.

Najwazniejsze ustawienia:

| Klucz | Znaczenie |
|---|---|
| `conversion.default_engine` | Domyslny silnik: `pymupdf4llm`, `marker`, `docling`, `mineru`, `paddleocr-vl`, `vlm-endpoint`, `liteparse` (usunięte `surya` i `olmocr` dają błąd `retired_engine`) |
| `conversion.default_output_dir` | Domyslny katalog wynikowy |
| `conversion.default_language` | Jezyk OCR, np. `pol+eng` |
| `marker.marker_mode` | Tryb Markera 2.x: `fast` (domyślny, CPU), `no_ocr` albo `balanced` (serwer inferencji Surya) |
| `marker.marker_device` | `auto`, `cpu` albo `cuda` |
| `marker.marker_workers` | Liczba workerow Markera |
| `marker.marker_max_pages` | Limit stron dla Markera, `0` oznacza brak limitu |
| `docling.docling_device` | `auto`, `cpu` albo `cuda`; `auto` uzywa smoke testu CUDA |
| `mineru.mineru_tier` | Poziom MinerU 4.x: `basic` (domyslny, CPU); dla MinerU 3.x `basic` = `pipeline`, `vlm` = backend vLLM. Stara nazwa `mineru_backend` dziala jako alias do 2.0 |
| `llm.provider` | `none`, `ollama`, `local`, `claude`, `openai`, `gemini` |
| `llm.mode` | `none`, `whole_document`, `by_page`, `by_chunk`, `by_heading` |

Zmienne i klucze LLM:

- `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`
- `ANTHROPIC_MODEL`, `OPENAI_MODEL`, `GEMINI_MODEL`, `OLLAMA_MODEL`
- `OLLAMA_URL`

Domyslny lokalny model Ollama to `qwen3:14b`.

## 🤝 Współtworzenie

Etapy E00–E20 i ich stan opisuje [plan rozwoju v2](docs/ROADMAP_V2.md). Wcześniejszy plan jest w [docs/ROADMAP.md](docs/ROADMAP.md). Szczegóły użycia w [docs/USAGE.md](docs/USAGE.md), pełna dokumentacja konfiguracji w [docs/CONFIGURATION.md](docs/CONFIGURATION.md). Kolejkę zadań do pracy jako usługa (biblioteka `pdf2md.service`) opisuje [docs/SERVICE.md](docs/SERVICE.md).

Przed PR-em uruchom:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src/
uv run pytest --cov=pdf2md
```

Testy integracyjne i heavy uruchamiaj swiadomie, z odpowiednimi zaleznosciami i zasobami.

## License

MIT © 2025 Marcin
