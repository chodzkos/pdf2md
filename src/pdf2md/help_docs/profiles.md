# Profile skanowania

Profile sterują skanowaniem książek (silnik **Scan Pipeline**): DPI, korekta LLM, wyjścia.
Wbudowane: **fast** / **balanced** / **premium** (domyślny **balanced**).

| Profil | Co robi / kiedy |
| --- | --- |
| fast | Niższy DPI (300), PaddleOCR-VL — szybki podgląd, gdy jakość mniej istotna |
| balanced | DPI 400, PaddleOCR-VL, raport jakości — domyślny, dobry do większości skanów |
| premium | DPI 400, PaddleOCR-VL z Markerem jako następnym kandydatem, raport — trudne skany |

Własny profil zapiszesz przez **Edytuj profil** (DPI, wyjścia EPUB / raport jakości, backend
EPUB); trafia do `~/.config/pdf2md/profiles/`. Użycie z CLI: `pdf2md scan skan.pdf --profile premium`.

## Silnik OCR i korekta LLM — tylko to, co wskazuje profil

- **Profile wbudowane są w całości lokalne**: lokalne silniki OCR i korekta przez Ollamę.
- Silnik OCR w profilu podajesz **kluczem katalogu** (np. `paddleocr-vl`, `vlm-endpoint`, `marker`,
  `docling`, `mineru`). Nieznana nazwa to błąd z listą poprawnych kluczy, a silnik usunięty
  z pdf2md (np. `surya`) — błąd z nazwą zamiennika; stara nazwa `paddleocr` działa jako alias
  z ostrzeżeniem. Gdy silnik z profilu jest niedostępny, pipeline używa następnego kandydata,
  a na końcu zapasowego **Markera** (dodatek `marker`, tryb z `marker_mode`, domyślnie `fast`
  na CPU) i zgłasza to ostrzeżeniem.
- Korektą LLM steruje sekcja `llm_cleanup` profilu: wyłączona → brak korekty; dostawca
  niedostępny → brak korekty z ostrzeżeniem, **nigdy inny dostawca**.
- **Chmura (Claude / OpenAI / Gemini) tylko na jawne polecenie**: gdy wpiszesz ją w
  `llm_cleanup.provider` własnego profilu albo podasz flagę `pdf2md scan --llm …`. Sam klucz API
  niczego nie włącza. Dla Scan Pipeline wybór LLM w oknie głównym nie ma zastosowania.
- Własny serwer zgodny z OpenAI (llama.cpp, llama-swap, vLLM) wskażesz jako
  `llm_cleanup.provider: local` (model w `llm_cleanup.model` albo `local_llm_model` w configu).
  Też tylko wprost — wbudowane profile go nie używają.
- Sekcje `preprocess`, `layout`, `postprocess` i `validation` są na razie ignorowane — pipeline
  wypisuje o tym ostrzeżenie przy starcie (pełna lista: `docs/SCAN_PROFILES.md`). Dotyczy to też
  wartości `false`: np. `postprocess: {fix_hyphenation: false}` nie wyłącza łączenia dzielonych
  wyrazów. Sekcje, których profil nie podaje, nie są zgłaszane.
- Pipeline jest dostępny, gdy działa silnik OCR z wybranego profilu albo zapasowy Marker — inne
  zainstalowane silniki OCR tego nie zmieniają.

## Profile skanu a presety konwersji — to dwie różne rzeczy

- **Profile skanowania** (tu) dotyczą silnika **Scan Pipeline** (książki, `pdf2md scan`).
- **Presety konwersji** to nazwane zestawy ustawień zwykłej konwersji (silnik / język / LLM)
  dla `pdf2md convert --profile <nazwa>` (YAML). Pozwalają zapisać np. „artykuł-naukowy” albo
  „skan-pl” i wołać jedną flagą zamiast wielu opcji.

## Backendy eksportu EPUB

Eksport do EPUB (w Scan Pipeline i przy eksporcie po konwersji) ma trzy wymienne backendy:

| Backend | Czym jest | Uwagi |
| --- | --- | --- |
| `pandoc` | Konwersja przez Pandoc | domyślny; wymaga Pandoca w PATH |
| `native` | Wbudowany builder `ebooklib` | bez Pandoca; TOC, obrazy, CSS, metadane, okładka |
| `calibre` | Konwersja przez `ebook-convert` | wymaga Calibre; gdy niedostępny — fallback na Pandoc |

Backend wybierzesz w **Edytuj profil** (GUI), kluczem `[conversion].epub_backend` w configu albo
flagą `pdf2md convert --epub-backend`. Dostępność Pandoca/Calibre pokazuje `pdf2md doctor`.

### Wybór backendu w GUI

Lista w **Edytuj profil** i eksport z okna podsumowania konwersji korzystają z tego samego
wykrywania, więc uwzględniają tylko backendy, które działają w tym środowisku:

- `pandoc` — gdy Pandoc jest w PATH,
- `native` — gdy można załadować wbudowany eksporter; wymaga m.in. `ebooklib`, którego nie
  instaluje sam dodatek `gui` (jest w dodatkach `scan` i `engines-core`),
- `calibre` — gdy wykryto `ebook-convert`.

Jeśli backend z profilu jest dostępny, GUI zawsze go używa. Jeśli nie, przy eksporcie pokazuje
ostrzeżenie i wybiera pierwszy dostępny w kolejności **Pandoc → Native → Calibre**. Przykład:
bez Pandoca i bez `ebooklib` eksport idzie przez Calibre; bez Pandoca, ale z `ebooklib` — przez
Native, chyba że profil wskazuje Calibre. Gdy nie ma żadnego backendu, eksport nie jest
wykonywany, a lista w edytorze pokazuje „Brak dostępnych backendów”.

Edytor zachowuje niedostępny backend z profilu, dopóki nie wybierzesz innego z listy.

Ta kolejność dotyczy tylko GUI — `pdf2md convert --epub-backend` działa jak dotąd.
