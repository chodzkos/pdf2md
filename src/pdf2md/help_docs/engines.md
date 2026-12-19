# Silniki konwersji

| Silnik | Typ dokumentu | OCR | Grupa |
| --- | --- | --- | --- |
| PyMuPDF4LLM | Natywne PDF; z dodatkiem `ocr-lite` również skany na CPU (RapidOCR) | Tylko z `ocr-lite` | główne |
| Marker | Skany, dokumenty mieszane, trudniejszy layout; opcjonalny LLM | Tak (CPU) | główne |
| Docling | Tabele, dokumenty biznesowe, struktura, RAG | Tak | główne |
| Surya | Layout + OCR + reading order, GPU, in-process | Tak | GPU (też Windows) |
| MinerU | Artykuły naukowe, CJK, wielokolumnowe układy | Tak | izolowany; poziom `basic` na CPU (też Windows) |
| PaddleOCR-VL | Wielojęzyczny VLM-OCR (serwer vLLM); alias `vlm-endpoint` | Tak | izolowany — Linux/WSL |
| VLM Endpoint (`vlm-endpoint`) | Klient własnego serwera VLM-OCR zgodnego z OpenAI (PaddleOCR-VL, DeepSeek-OCR, Chandra) | Tak | silnik-usługa |
| LiteParse (`liteparse`) | Lokalny parser `lit` z OCR OCRia-nano, CPU | Tak | opcjonalny CLI, tylko na jawny wybór |

**LiteParse** wymaga CLI `lit` (`npm install -g @llamaindex/liteparse`) i pakietu modeli
pobranego przez Ciebie: `lit models pull ocria-nano`. Bez pakietu silnik jest niedostępny —
pdf2md niczego nie pobiera i nie przechodzi na inny OCR. Konwertowany jest cały PDF, bez obrazów.
Strony rozdziela separator `-----` z `lit`: same puste strony to błąd `empty_output`, a w `scan`
raport ma wiersz na każdą stronę PDF.
Kod LiteParse: Apache-2.0. Wagi OCRia-nano mają licencję producenta: bezpłatnie do badań,
do użytku osobistego i komercyjnie dla organizacji poniżej $2M rocznego przychodu i poniżej $2M
łącznego finansowania; powyżej progów i w produktach konkurujących z LlamaParse/LlamaCloud
potrzebna jest licencja komercyjna. Dokładne brzmienie: `docs/ENGINES.md` i
https://huggingface.co/llamaindex/OCRia-nano.

**Docling** przekazuje język OCR (`--lang`, domyślnie `pol+eng`) do swojego OCR. Silnik OCR
wybierasz kluczem `docling_ocr_engine`: `auto` (domyślnie), `rapidocr`, `easyocr`,
`tesseract_cli` (wymaga programu `tesseract` z językami `pol` i `eng`) albo `tesserocr`.
W `auto` kilka języków czyta jeden silnik naraz: `pol+eng` → model łaciński RapidOCR, a pisma
mieszane (`pol+rus`) → Tesseract, jeśli ma oba języki. Język, którego wybrany silnik nie
przeczyta, kończy konwersję błędem: nie jest pomijany po cichu. Tekst rozpoznany na stronie
skanu, którą Docling uznał za obraz, trafia do Markdown zaraz po obrazie.
`docling_pipeline = vlm` to eksperymentalny tryb z lokalnym modelem VLM (granite-docling,
Apache-2.0), bez usług zdalnych i bez osobnego OCR. Szczegóły: `docs/ENGINES.md`.

**VLM Endpoint** jest domyślnie wyłączony: pusty `vlm_endpoint_url` = żadnych połączeń. Każda
strona przechodzi przez strażnika: strona z pętlą powtórzeń albo uciętą limitem tokenów jest
ponawiana raz, a potem oznaczana jako nieudana (ostrzeżenie `Strona N: …`) i pomijana w wyniku.
Przy ramce o znanej skali silnik może ostrzec o braku potwierdzenia fragmentu w obrazie.
Ostrzeżenie zawiera numer strony, także w `--json`; tekst zostaje w wyniku. To nie jest
weryfikacja treści przez drugi OCR. Szczegóły: `docs/ENGINES.md`.

Silniki dzielą się na trzy grupy: **główne** (PyMuPDF4LLM / Marker / Docling — działają
wszędzie), **Surya** (GPU, ale dzieli środowisko projektu — działa też pod Windows) oraz
**izolowane** (MinerU / PaddleOCR-VL — osobne środowiska). MinerU 4.x w domyślnym poziomie
`basic` (`mineru_tier`) działa na CPU, także pod Windows; jego ciężkie tryby z vLLM (np. backend
`vlm` w MinerU 3.x) wymagają Linux/WSL. **Silnik-usługa / klient HTTP** (PaddleOCR-VL)
**działa też spod Windows**, gdy serwer stoi w WSL2/Linux. Dla skanów po polsku użyj PaddleOCR-VL lub Surya.

**Silnik usunięty z pdf2md** (wpisany jeszcze jako domyślny w starym `config.toml`) nie jest
podmieniany po cichu: okno główne pokazuje ostrzeżenie z zamiennikiem i nie konwertuje, dopóki
nie wybierzesz silnika z listy ręcznie. Domyślny silnik zmienisz w Ustawieniach albo komendą
`pdf2md config set default_engine paddleocr-vl`.

**Scan Pipeline** to nie osobny model, tylko meta-silnik do skanowanych książek: prowadzi
dokument przez preprocessing → OCR (VLM) → korektę LLM → walidację → składanie → Markdown/EPUB
wg wybranego profilu (patrz zakładka „Profile skanowania”, komenda `pdf2md scan`).

Co jest zainstalowane i dostępne w **Twoim** środowisku — wraz ze statusem GPU/CUDA, Ollamy,
narzędzi i kluczy API — sprawdzisz komendą `pdf2md doctor`.

**Kiedy który:** natywny tekst → PyMuPDF4LLM; skan / mieszane → Marker; tabele / biznes →
Docling; kontrola layoutu → Surya; nauka / CJK / wielokolumnowe → MinerU; wielojęzyczny VLM →
PaddleOCR-VL; lekki lokalny OCR na CPU poza Pythonem → LiteParse.
