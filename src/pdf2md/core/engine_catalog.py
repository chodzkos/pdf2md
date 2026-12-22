"""Katalog silników konwersji — neutralne dane współdzielone przez CLI i GUI.

Wydzielone z ``cli/main.py``, żeby GUI (np. ``widgets/engine_selector``) mogło czerpać metadane
silników (opis, hint instalacyjny, próg VRAM, flagi wykonalności) bez importowania modułu CLI.

Pole ``heavy`` (E14) jest wymagane w każdym wpisie: ``True`` oznacza silnik, przed którego
startem warstwa usługowa pyta bramkę zasobów (``pdf2md.service.ResourceGate``) — lokalne duże
modele albo serwer inferencji współdzielony z innymi usługami. ``False`` to lekkie silniki CPU.
"""

from __future__ import annotations

ENGINE_CATALOG: tuple[dict[str, object], ...] = (
    {
        "key": "pymupdf4llm",
        "heavy": False,  # CPU, bez dużych modeli
        "name": "PyMuPDF4LLM",
        "package": "pymupdf4llm",
        "scope": "Core",
        # Stałe: nie jest silnikiem OCR profilu skanu. Efektywne OCR (RapidOCR, gdy są
        # rapidocr i onnxruntime) pokazują list-engines/doctor z PyMuPDF4LLMEngine.supports_ocr.
        "ocr": False,
        "llm": False,
        "license": "AGPL/kom.",
        "hint": "uv sync --extra pymupdf (skany: --extra ocr-lite)",
        "min_vram_gb": 0,  # CPU — zawsze wykonalny
        "description": (
            "Szybki ekstraktor tekstu z natywnych PDF-ów. Z ocr-lite skany przez RapidOCR "
            "(wagi PaddleOCR: Apache-2.0)."
        ),
    },
    {
        "key": "marker",
        "heavy": True,
        "name": "Marker",
        "package": "marker-pdf",
        # Dodatek `marker` (E12), poza engines-core. Dostępność: marker-pdf >= 2.2.
        "scope": "Opc.",
        "ocr": True,
        "llm": True,
        "gpu": False,
        # Kod Apache-2.0. Wagi Datalab (Indra ONNX, Surya 2.5) — zmodyfikowana AI Pubs
        # OpenRAIL-M: bezpłatnie do badań, użytku osobistego i dla firm do 5 mln USD
        # przychodu/finansowania; szczegóły w docs/ENGINES.md. pdf2md wag nie rozprowadza.
        "license": (
            "Apache-2.0 (kod); wagi Indra: mod. AI Pubs OpenRAIL-M — progi 5 mln USD "
            "oraz odrębne ograniczenie dla dostawców konkurencyjnych produktów lub usług. "
            "Warunki: https://huggingface.co/datalab-to/indra-ocr/blob/main/LICENSE"
        ),
        "hint": "uv sync --extra marker",
        # Domyślny tryb `fast` (i `no_ocr`) działa na CPU; `balanced` potrzebuje serwera
        # inferencji Surya (vLLM na GPU albo llama.cpp na CPU) — zob. docs/ENGINES.md.
        "min_vram_gb": 0,
        "description": (
            "Marker 2.x: tryby no_ocr / fast (CPU, domyślny) / balanced (VLM Surya przez "
            "lokalny serwer inferencji)."
        ),
    },
    {
        "key": "docling",
        "heavy": True,
        "name": "Docling",
        "package": "docling",
        "scope": "Core",
        "ocr": True,
        "llm": False,
        # Eksperymentalny docling_pipeline = vlm: wagi ibm-granite/granite-docling-v2-500m
        # (Apache-2.0 wg karty modelu), pobiera je sam Docling — zob. ENGINES.md.
        "license": "MIT; wagi VLM Apache-2.0",
        "hint": "uv pip install docling",
        "min_vram_gb": 2,  # przybliżone; działa też na CPU (wolno)
        "description": "Enterprise parser dokumentów, tabele, RAG.",
    },
    {
        "key": "mineru",
        "heavy": True,
        "name": "MinerU",
        "package": "mineru",
        "scope": "Opc.",
        "ocr": True,
        "llm": False,
        # MinerU 4.x: LicenseRef-MinerU-Open-Source-License (Apache-2.0 + dodatkowe warunki;
        # wcześniej AGPL). Wagi pobiera samo MinerU — licencje wg kart modeli, zob. ENGINES.md.
        "license": "MinerU OSL (Apache-2.0 + warunki); wagi wg modelu",
        "hint": "uv tool install mineru",
        # Poziom `basic` (domyślny) działa na CPU, także pod Windows; wykonalność ocenia
        # katalog dla domyślnego poziomu. Cięższe poziomy/backendy (np. vlm w 3.x) — zob. docs.
        "min_vram_gb": 0,
        "description": (
            "Dokumenty naukowe, layout, CJK. MinerU 4.x: poziom basic (CPU, domyślny); "
            "MinerU 3.x: backend pipeline lub vlm."
        ),
    },
    {
        "key": "vlm-endpoint",
        "heavy": True,  # serwer inferencji bywa współdzielony (GPU)
        "name": "VLM Endpoint",
        "package": "",
        "scope": "Opc.",
        "ocr": True,
        "llm": False,
        # Obliczenia po stronie serwera (vLLM na GPU albo llama.cpp na CPU).
        "gpu": False,
        "server_backed": True,
        "license": "Apache-2.0 (klient); wagi wg modelu",
        "hint": (
            "Uruchom serwer modelu zgodny z OpenAI i ustaw adres: pdf2md config set "
            "vlm_endpoint_url http://localhost:8080/v1 (ustawienia modelu: vlm_endpoint_preset "
            "= paddleocr-vl | deepseek-ocr | chandra; zob. docs/ENGINES.md)"
        ),
        "min_vram_gb": 0,  # zależy od serwera, nie od tego komputera
        "description": (
            "Klient serwera VLM-OCR zgodnego z OpenAI: PaddleOCR-VL, DeepSeek-OCR, Chandra. "
            "Strażnik pętli i limitu tokenów."
        ),
    },
    {
        "key": "paddleocr-vl",
        "heavy": True,
        "name": "PaddleOCR-VL",
        "package": "paddleocr",
        "scope": "Opc.",
        "ocr": True,
        "llm": False,
        "gpu": True,
        # Klient HTTP serwera vLLM — wykonalny też z Windows, gdy serwer stoi (WSL2).
        "server_backed": True,
        "license": "Apache-2.0",
        "hint": (
            "Uruchom serwer: VLLM_USE_FLASHINFER_SAMPLER=0 vllm serve "
            "PaddlePaddle/PaddleOCR-VL-1.6 --trust-remote-code --no-enable-prefix-caching "
            "(zob. INSTALL.md 7.3)"
        ),
        "min_vram_gb": 12,  # przybliżone (serwowany VLM)
        "description": "Serwer VLM (OpenAI-compatible): wielojęzyczny parser dokumentów.",
    },
    {
        "key": "liteparse",
        "heavy": False,  # mały model OCR na CPU
        "name": "LiteParse",
        # Bez pakietu Pythona: CLI `lit` z npm; dostępność zna tylko obiekt silnika.
        "package": "",
        "scope": "Opc.",
        "ocr": True,
        "llm": False,
        "gpu": False,
        # Kod LiteParse: Apache-2.0. Wagi OCRia-nano: licencja producenta (llamaindex) —
        # bezpłatnie do badań, użytku osobistego i dla firm poniżej progu $2M przychodu
        # i finansowania; dokładne brzmienie w docs/ENGINES.md. pdf2md wag nie rozprowadza.
        "license": "Apache-2.0 (kod); wagi OCRia-nano: licencja producenta (progi $2M)",
        "hint": "npm install -g @llamaindex/liteparse, potem: lit models pull ocria-nano",
        "min_vram_gb": 0,  # CPU
        "description": (
            "Lokalny parser LiteParse z OCR OCRia-nano (CPU). Tylko na jawny wybór; "
            "wymaga pobranego pakietu modeli."
        ),
    },
    {
        "key": "scan-pipeline",
        "heavy": True,
        "name": "Scan Pipeline (premium)",
        # Silnik zapasowy pipeline'u: Marker (dodatek `marker`).
        "package": "marker-pdf",
        "scope": "Opc.",
        "ocr": True,
        "llm": True,
        "gpu": False,
        "license": "różne (zależnie od silnika OCR)",
        "hint": (
            "silnik OCR z profilu albo zapasowy Marker: uv sync --extra marker --extra scan; "
            "zob. docs/SCAN_PROFILES.md"
        ),
        # Zależy od silnika z profilu; zapasowy Marker w trybie fast działa na CPU.
        "min_vram_gb": 0,
        "description": "Skan książki → VLM-OCR, korekta LLM, składanie, EPUB/Markdown.",
    },
)


def _normalize(name: str) -> str:
    return name.lower().replace(" ", "").replace("-", "").replace("_", "")


def catalog_entry(engine_name: str) -> dict[str, object] | None:
    """Wpis katalogu dla nazwy silnika (dopasowanie po znormalizowanej nazwie albo kluczu)."""
    wanted = _normalize(engine_name)
    for item in ENGINE_CATALOG:
        if _normalize(str(item["name"])) == wanted or str(item["key"]) == wanted:
            return item
    return None


def catalog_key(engine_name: str) -> str | None:
    """Kanoniczny klucz katalogu dla nazwy albo klucza silnika w dowolnym zapisie.

    W odróżnieniu od :func:`catalog_entry` porównuje także znormalizowany klucz, więc
    rozpoznaje ``scan-pipeline``, ``vlm_endpoint`` i ``VLM Endpoint``.
    """
    wanted = _normalize(engine_name)
    for item in ENGINE_CATALOG:
        if wanted in (_normalize(str(item["key"])), _normalize(str(item["name"]))):
            return str(item["key"])
    return None


def is_heavy_engine(engine_name: str) -> bool:
    """Czy silnik jest „ciężki” (pole ``heavy`` katalogu) — o takie pyta bramka zasobów (E14).

    Ciężki = zajmuje zasób współdzielony z innymi usługami (GPU, duże modele w pamięci,
    serwer inferencji). Silnik spoza katalogu jest traktowany jako ciężki: przy nieznanej
    nazwie bezpieczniej zapytać bramkę, niż ją pominąć.
    """
    key = catalog_key(engine_name)
    if key is None:
        return True
    return any(item["key"] == key and item["heavy"] is not False for item in ENGINE_CATALOG)


def hint_for_engine(engine_name: str) -> str | None:
    """Hint instalacyjny/uruchomieniowy silnika z katalogu (np. serwer vLLM dla PaddleOCR-VL)."""
    entry = catalog_entry(engine_name)
    return str(entry["hint"]) if entry is not None else None
