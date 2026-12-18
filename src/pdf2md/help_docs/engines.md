# Silniki konwersji

| Silnik | Typ dokumentu | OCR | Grupa |
| --- | --- | --- | --- |
| PyMuPDF4LLM | Natywne PDF; z dodatkiem `ocr-lite` również skany na CPU (RapidOCR) | Tylko z `ocr-lite` | główne |
| Marker | Skany, dokumenty mieszane, trudniejszy layout; opcjonalny LLM | Tak (CPU) | główne |
| Docling | Tabele, dokumenty biznesowe, struktura, RAG | Tak | główne |
| Surya | Layout + OCR + reading order, GPU, in-process | Tak | GPU (też Windows) |
| MinerU | Artykuły naukowe, CJK, wielokolumnowe układy | Tak | izolowany — Linux/WSL |
| PaddleOCR-VL | Wielojęzyczny VLM-OCR (serwer vLLM); alias `vlm-endpoint` | Tak | izolowany — Linux/WSL |
| VLM Endpoint (`vlm-endpoint`) | Klient własnego serwera VLM-OCR zgodnego z OpenAI (PaddleOCR-VL, DeepSeek-OCR, Chandra) | Tak | silnik-usługa |

**VLM Endpoint** jest domyślnie wyłączony: pusty `vlm_endpoint_url` = żadnych połączeń. Każda
strona przechodzi przez strażnika: strona z pętlą powtórzeń albo uciętą limitem tokenów jest
ponawiana raz, a potem oznaczana jako nieudana (ostrzeżenie `Strona N: …`) i pomijana w wyniku.
Przy ramce o znanej skali silnik może ostrzec o braku potwierdzenia fragmentu w obrazie.
Ostrzeżenie zawiera numer strony, także w `--json`; tekst zostaje w wyniku. To nie jest
weryfikacja treści przez drugi OCR. Szczegóły: `docs/ENGINES.md`.

Silniki dzielą się na trzy grupy: **główne** (PyMuPDF4LLM / Marker / Docling — działają
wszędzie), **Surya** (GPU, ale dzieli środowisko projektu — działa też pod Windows) oraz
**izolowane usługi VLM-OCR** (MinerU / PaddleOCR-VL) oparte na vLLM. Tu liczy się tryb:
**proces lokalny** (MinerU) uruchamia vLLM u siebie i **działa tylko pod Linux/WSL**;
**silnik-usługa / klient HTTP** (PaddleOCR-VL) **działa też spod Windows**, gdy serwer stoi
w WSL2/Linux. Dla skanów po polsku użyj PaddleOCR-VL lub Surya.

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
PaddleOCR-VL.
