# Instalacja silników

## Silniki rdzeniowe

```
uv sync --extra engines-core --extra gui
```

Instaluje PyMuPDF4LLM i Docling. torch z CUDA (`cu130`) wchodzi automatycznie.
`--extra gui` zostawia GUI (PySide6) — `uv sync` bez niego usuwa Qt ze środowiska (instalacja
headless, samo CLI).

## Marker 2.x (dodatek `marker`)

```
uv sync --extra engines-core --extra marker --extra gui
```

Marker nie należy do `engines-core`. Domyślny tryb `fast` liczy na CPU, bez serwera. Wagi
modeli Marker pobiera przy pierwszej konwersji; mają zmodyfikowaną licencję AI Pubs OpenRAIL-M
(szczegóły: `docs/ENGINES.md`). Samodzielny silnik Surya 0.17 został usunięty.

## Narzędzia systemowe

- **Tesseract** (+ język **pol**) — OCR skanów w Doclingu (`tesseract_cli`)
- **Poppler** (`pdftoppm`) — PDF → obraz

Oba muszą być w PATH.

**Windows:** Tesseract — instalator UB Mannheim (zaznacz Polish); Poppler — rozpakuj ZIP i
dodaj `C:\poppler\Library\bin` do PATH.

```
# WSL / Ubuntu:
sudo apt install tesseract-ocr tesseract-ocr-pol poppler-utils
```

## GPU / CUDA

torch instaluje się jako `+cu130` (CUDA 13) przy `uv sync` (Windows i WSL) — jeden, testowany
toolkit. Do pracy na GPU potrzebny jest **aktualny sterownik NVIDIA wspierający CUDA 13**. Bez
aktualnego sterownika aplikacja działa na CPU (nie schodzimy z `+cu130`).

**VRAM decyduje, które silniki ruszą:** skromna karta (np. 8 GB) → Docling na GPU (Marker
w trybie `fast` i tak liczy na CPU), ale bez ciężkich serwowanych VLM-ów; serwowane VLM-y (PaddleOCR-VL, MinerU `vlm`) od ~12 GB.

Sprawdź `pdf2md doctor` — pokaże, co Twój konkretny sprzęt uciągnie (✅ / ⚠️ / ❌ per silnik) i
czy sterownik jest wystarczająco nowy (karta wykryta, ale za stary sterownik → komunikat o
aktualizacji). Pełna tabela sprzętowa: **INSTALL.md** sekcja 12.

Jeśli CUDA jest niedostępna albo torch wszedł jako `+cpu`:

```
uv lock --upgrade-package torch --upgrade-package torchvision
uv sync --extra engines-core --extra gui
```

## Silniki-usługi (zaawansowane)

MinerU i PaddleOCR-VL są izolowane w osobnych środowiskach. MinerU 4.x w domyślnym poziomie
`basic` działa na CPU, także pod Windows (`uv tool install mineru`). Tryby
oparte na vLLM (PaddleOCR-VL, MinerU 3.x `vlm`) działają **tylko w WSL/Linux** — vLLM nie
wspiera natywnego Windows. Szczegóły w INSTALL.md.

## LiteParse (opcjonalny CLI, CPU)

```
npm install -g @llamaindex/liteparse
lit models pull ocria-nano
lit models list
```

`lit models list` musi pokazać wiersz `ocria-nano@<wersja>`. Potem: `pdf2md convert plik.pdf
--engine liteparse`. Silnik nie wymaga GPU ani pakietów Pythona; modele pobierasz sam.

Pełna instrukcja krok po kroku: **INSTALL.md** w repozytorium (przycisk „Strona projektu” w
oknie **O programie**).
