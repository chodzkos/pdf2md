# API HTTP — `pdf2md serve`

Serwer przyjmuje plik, zwraca identyfikator zadania i wykonuje konwersję w tle. Korzysta
z [kolejki SQLite](SERVICE.md). Nie wymaga Qt. [Schemat OpenAPI](openapi.json).

## Uruchomienie lokalne

Z katalogu projektu, dla PDF z warstwą tekstu:

```sh
uv sync --extra server --extra pymupdf
uv run --no-sync pdf2md serve --data-dir ./dane
```

`server` instaluje FastAPI i uvicorn, nie silniki. Dodaj do tego samego `uv sync` dodatki
potrzebne do konwersji, np. `--extra ocr-lite` zamiast `--extra pymupdf` do skanów.
`--data-dir` jest wymagany. Użyj osobnego, prywatnego katalogu na lokalnym dysku.

W drugim terminalu (przykład bez tokenu):

```sh
api=http://127.0.0.1:8642/api
curl -fsS "$api/health"
curl -fsS "$api/engines"
curl -fsS -H 'Content-Type: application/octet-stream' --data-binary @tests/fixtures/test_text_1page.pdf \
  "$api/jobs?engine=pymupdf4llm&format=md"
# Wstaw wartość pola id z odpowiedzi 201:
id='<id>'
curl -fsS "$api/jobs/$id"
# Gdy state = done:
curl -fsS "$api/jobs/$id/result" -o wynik.md
```

## Aplikacja w przeglądarce (PWA)

Ten sam serwer podaje pod `/` (ten sam adres i port co API) aplikację do obsługi kolejki,
ułożoną pod telefon (od 360 px szerokości), z jasnym i ciemnym motywem według ustawień
systemu. Nie ma kroku budowania ani zależności: to kilka plików statycznych z pakietu
(`src/pdf2md/server/static/`).

- **Wysłanie:** „Wybierz plik” (PDF, JPEG, PNG, TIFF) albo „Zrób zdjęcie” (aparat telefonu).
  Do wyboru format wyniku, silnik i opcjonalnie język OCR. Nazwa pliku nie jest wysyłana.
- **Silnik „Automatycznie”** to [`engine=auto`](#zlecenia-i-wyniki) — dobór po stronie usługi.
  Lista zawiera poza tym silniki dozwolone w usłudze; niedostępne są wyszarzone.
- **Zadania:** najwyżej 30 najnowszych (`GET /api/jobs?limit=30`), najnowsze na górze, ze
  stanem i postępem. Lista odświeża się co 2 s, gdy `/api/health` zgłasza zadania w kolejce
  lub w toku — także starsze, spoza listy — a inaczej co 15 s; w tle wcale.
  Przy gotowym zadaniu widać też ostrzeżenia silnika. Możesz anulować zadanie w toku,
  wyświetlić podgląd Markdownu i pobrać wynik w każdym dostępnym formacie.
  Kolejka jest wspólna — widać zadania wszystkich klientów.
- **Podgląd Markdown** jest uproszczony i bezpieczny: nagłówki, akapity, listy, cytaty, kod,
  tabele, pogrubienie i kursywa powstają jako elementy strony z samym tekstem. Nie ma
  odnośników, obrazów ani HTML z dokumentu (znaczniki widać jako tekst), więc treść dokumentu
  nie może uruchomić skryptu. Podgląd pokazuje najwyżej 300 000 znaków: aplikacja czyta
  odpowiedź porcjami i po przekroczeniu limitu przerywa pobieranie, więc długi dokument nie
  jest ściągany w całości. Zamknięcie podglądu albo otwarcie kolejnego przerywa pobieranie
  w toku. Całość jest w pobranym pliku. W tabeli kreska po backslashu (`\|`) i kreska
  w kodzie `` `a|b` `` należą do komórki.
- **„Pobierz”**, inaczej niż podgląd, wczytuje cały wynik do pamięci przeglądarki (Blob)
  i dopiero wtedy zapisuje plik. Duży wynik, np. ZIP z obrazami, może obciążyć pamięć telefonu.
- **Token:** gdy usługa go wymaga, aplikacja pyta o niego i trzyma wyłącznie w pamięci karty.
  Nie zapisuje go w przeglądarce — po odświeżeniu strony podaje się go ponownie.
- **Instalacja na ekranie głównym i praca bez sieci:** manifest i service worker. Service
  worker przechowuje tylko pliki aplikacji, we własnym cache (innych nie czyta i nie usuwa);
  żądania `/api/` (zadania, wyniki) zawsze idą do sieci i nie są zapisywane, podobnie jak
  odpowiedzi po przekierowaniu i na żądania z nagłówkiem `Authorization`. Bez połączenia
  otworzy się sama aplikacja z informacją o braku usługi. Przeglądarki rejestrują service
  worker tylko pod adresem pętli zwrotnej albo przez HTTPS.

Pliki aplikacji to zamknięta lista adresów: `/`, `/app.css`, `/app.mjs`, `/markdown.mjs`,
`/sw.js`, `/manifest.webmanifest`, `/icon.svg`, `/icon-192.png`, `/icon-512.png`. Tylko one,
i tylko metodą `GET`, są dostępne bez tokenu (przeglądarka pobiera manifest i service worker bez nagłówka `Authorization`);
nie zawierają żadnych danych. Kontrola `Host` i `Origin` obowiązuje je tak samo jak API.
Odpowiedzi mają nagłówek `Content-Security-Policy`: skrypty i style wyłącznie z tego serwera,
bez kodu w treści strony, bez obcych adresów i ramek. Schemat OpenAPI ich nie obejmuje.

## Zlecenia i wyniki

`POST /api/jobs` przyjmuje jeden plik jako **surowe bajty**, nie formularz. Limit to domyślnie
200 MiB (`--max-upload-mb`), sprawdzany także w trakcie odbioru bez `Content-Length`.
O typie decyduje sygnatura na początku pliku (PDF, JPEG, PNG, TIFF), nie nazwa ani nagłówek
`Content-Type`. To rozpoznanie typu, nie pełna kontrola poprawności dokumentu. Obraz wymaga
silnika z OCR. `201` oznacza przyjęcie do kolejki, nie sukces konwersji.

Opcje w adresie żądania:

- `format=md` (domyślnie), `zip`, `epub` lub `pdf`. Format wybierz przy wysyłaniu.
- `engine` — klucz z `/api/engines`; bez niego obowiązuje domyślny silnik operatora.
  Wybierz silnik z `allowed` i `available` równymi `true`. Niedostępny silnik może dać
  `failed` dopiero w kolejce. Usługa nie wybiera zamiennika.
- `engine=auto` — usługa dobiera silnik po odebraniu i rozpoznaniu pliku, a wybrany klucz
  widać w polu `engine` zadania. Kandydaci to wyłącznie lokalne `pymupdf4llm`, `docling`
  i `mineru` (w tej kolejności), o ile są dozwolone i dostępne. PDF z tekstem na każdej
  stronie dostaje pierwszy z nich; skan, PDF mieszany i obraz — pierwszy z OCR (`pymupdf4llm`
  tylko z dodatkiem `ocr-lite`). Strona, na której widoczne obrazy zakrywają łącznie co
  najmniej połowę powierzchni (części wspólne liczą się raz), a tekst jest znikomy, liczy
  się jak skan. Znikomy tekst to najwyżej 100 znaków (bez białych znaków) w dowolnym
  miejscu strony albo dłuższy tekst w całości w stopce (dolne 10% strony). Dłuższy tekst
  poza stopką zostaje tekstem, a krótki tekst bez takich obrazów wystarcza do konwersji
  bez OCR. Gdy cały tekst takiej strony leży w stopce i jest niewidoczny, `pymupdf4llm`
  z OCR i tak rozpoznaje jej obraz. Tak samo traktuje sam numer strony u góry — to
  heurystyka: jedyny tekst strony leży w górnych 10% i jest krótkim numerem (`7`, `- 7 -`,
  `7/120`, `Strona 7`). Inny niewidoczny tekst poza stopką — pełna warstwa albo krótki
  tytuł, także u góry — zostaje bez zmian.
  Docling skonfigurowany z `docling_pipeline = vlm` nie używa
  OCR, więc dla skanów i obrazów jest pomijany (w `/api/engines` ma wtedy `ocr: false`);
  jawne `engine=docling` działa bez zmian. Silniki łączące się z serwerem modelu (`vlm-endpoint`,
  `paddleocr-vl`), `liteparse` i `marker` nie są dobierane automatycznie — można je wskazać
  tylko jawnie. `scan-pipeline` jest w usłudze wyłączony: nie jest dobierany i nie da się go
  wskazać. Typ PDF sprawdza osobny, krótki proces z limitem 20 s;
  gdy się nie powiedzie, dokument jest traktowany jak skan. Brak pasującego silnika to
  `400` (`auto_unavailable`), a przesłany plik jest usuwany. Odpowiedź na `POST` może przez
  to przyjść kilka sekund po zakończeniu wysyłania.
- `lang` — język OCR, np. `pol%2Beng` (plus w adresie zakoduj jako `%2B`).
- `allow_empty=true` — zezwala na pusty Markdown. Inne opcje, w tym hasło do PDF, adres
  serwera modelu i post-processing LLM, nie są przyjmowane. `scan-pipeline` jest wyłączony.

| Format | Co można pobrać |
|---|---|
| `md` | Markdown |
| `zip` | Markdown wraz z obrazami rastrowymi; osobno także Markdown. Archiwum pomija dowiązania, pliki ukryte i nietypowe nazwy (dozwolone litery ASCII, cyfry, `_`, kropka, spacja i łącznik; początek od litery, cyfry lub `_`). |
| `epub` | EPUB z tekstu Markdown oraz osobno Markdown. Serwer nie otwiera plików ani adresów wskazanych w tekście, nie osadza ilustracji. Wymaga np. `--extra scan` (natywny eksporter). |
| `pdf` | PDF z warstwą tekstu. Tylko wejście PDF i opcja `lang` (domyślnie `pol+eng`), bez `engine`. Wymaga `--extra ocr-pdf` i [programów systemowych](USAGE.md#pdf-z-warstwą-tekstu-cli). |

Przy `format=zip` usługa najpierw korzysta z obrazów zapisanych przez silnik. Jeśli nie ma
żadnego do spakowania, a wejściem jest PDF, usługa wyciąga obrazy narysowane na stronach,
także inline, i dopisuje względne odnośniki do kopii Markdownu w archiwum.
Osobny wynik `?format=md` pozostaje bez zmian. Usługa ocenia każde umieszczenie obrazu
osobno: pomija te, które zajmują co najmniej 90% powierzchni strony (skany), oraz obrazy
mniejsze niż 100 pikseli w którymkolwiek wymiarze. Dla obrazu obróconego liczy się pole
samego obrazu w granicach strony, nie jego prostokąt otaczający. Gdy PDF przycina obraz
prostokątną ramką równoległą do osi strony, liczy się pole widoczne w tej ramce. Dla ramki
obróconej filtr używa prostokąta, który ją otacza, więc może pominąć widoczną ilustrację.
PNG w archiwum to zawsze pełny obraz źródłowy, nie wycinek. Obraz użyty jako skan strony
i jako mniejsza rycina trafia do archiwum raz. Serwer zachowuje przezroczystość ilustracji
z osobnej maski PDF (także półprzezroczystość). Gdy nie ma ilustracji, ZIP zawiera tylko
`document.md`.

Wyciąganie obrazów może się nie udać, np. gdy na serwerze brakuje PyMuPDF albo gdy obrazy na
jednej stronie mają łącznie ponad 256 MiB (suma rozmiarów zgłoszonych przez PyMuPDF, z każdym
narysowaniem liczonym osobno). Zadanie nadal kończy się wtedy stanem `done` i można pobrać tekst.
W `warnings` pojawia się komunikat
`image_extraction_failed: Nie udało się dołączyć obrazów z PDF.` Widać go także w MCP
w odpowiedziach `job_status` i `job_result`.

| Żądanie | Wynik |
|---|---|
| `GET /api/health` | Stan wykonawcy (`worker_running`), wersja, liczba oczekujących i trwających zadań, limit i formaty. `formats` sprawdza dodatki Python, nie programy systemowe ani silniki. `503`, gdy wykonawca nie działa. |
| `GET /api/engines` | Katalog z dostępnością, dopuszczeniem, obsługą OCR w bieżącej konfiguracji i oznaczeniem ciężkich silników |
| `GET /api/jobs` | Lista w kolejności dodania; opcjonalny filtr `?state=queued` itp. Opcjonalne `?limit=N` (liczba całkowita od 1) zwraca tylko `N` najnowszych zadań — po filtrze stanu, nadal w kolejności dodania. Bez `limit` wraca pełna lista. |
| `GET /api/jobs/{id}` | [Stan](SERVICE.md#stany-zadania), postęp od 0 do 1, ewentualny błąd lub oczekiwanie na zasoby i gotowe formaty `results` |
| `POST /api/jobs/{id}/cancel` | Anulowanie w kolejce lub prośba o przerwanie trwającej pracy. Jeśli silnik zdąży skończyć, wynik pozostaje dostępny. |
| `GET /api/jobs/{id}/result` | Załącznik w zamówionym formacie, zawsze pod nazwą `document.<format>`. `?format=md` wybiera Markdown z `results`, nie uruchamia nowej konwersji. Działa też dla zadań dodanych do tej samej kolejki poza API. |

`GET /api/jobs/{id}` i każdy element listy `GET /api/jobs` zawierają `warnings` — listę
komunikatów tekstowych (`[]`, gdy nie ma ostrzeżeń). Sprawdź ją także przy `state: "done"`
i `error: null`. Na przykład `image_pages_without_text` podaje numery stron (od 1),
z których PyMuPDF4LLM bez OCR nie odczytał tekstu z obrazów. Dotyczy to też skanów
z samą stopką lub numerem u góry. Ostrzeżenia nie zmieniają kodu HTTP ani treści pliku.
Zamiast nieznanych komunikatów silnika klient dostaje ogólny opis, bez ścieżek i sekretów.

Błędy: `400` — niedozwolony Host, opcja, silnik, niedostępny format albo brak silnika dla
`engine=auto`; `401` — brak
poprawnego tokenu; `403` — obce pochodzenie; `404` — brak zadania lub formatu wyniku;
`409` — zadanie nie ma jeszcze wyniku albo zakończyło się bez niego; `413` — przekroczony
limit; `415` — nierozpoznana lub niedozwolona zawartość; `422` — nieprawidłowy parametr;
`503` (`worker_unavailable`) — wykonawca kolejki nie działa albo usługa kończy pracę:
`POST /api/jobs` nie przyjmuje pliku, `GET /api/health` zgłasza awarię. Odczyt stanu
i pobieranie gotowych wyników działają dalej; operator powinien uruchomić usługę ponownie.
Tekst błędu silnika i komunikat bramki mogą zawierać dane prywatne. Szczegóły pozostają
w bazie operatora, a klient widzi tylko ogólny opis.

## Dostęp i przechowywanie

- Domyślny nasłuch to `127.0.0.1:8642` (`--host`, `--port`). `--allowed-host` można powtarzać.
  Zastępuje domyślną listę lokalną; podaj dokładną wartość nagłówka `Host`, z portem, jeśli
  klient go wysyła. Nie ma wzorców ani otwartego CORS. Przeglądarka powinna używać tego samego
  pochodzenia co API.
- Aby wymagać tokenu dla wszystkich żądań API, ustaw przed startem `PDF2MD_SERVE_TOKEN`
  na losowy sekret (bez tokenu dostępne są tylko
  [pliki aplikacji](#aplikacja-w-przeglądarce-pwa)). Klient podaje go w nagłówku `Authorization` ze schematem `Bearer`,
  nigdy w adresie. Nasłuch poza pętlą zwrotną wymaga tokenu i jawnego `--allowed-host`.
  HTTP nie szyfruje danych. Nie wystawiaj serwera publicznie. Użytkownicy mają wspólną
  kolejkę i dostęp do wszystkich wyników. Bez tokenu dotyczy to też innych procesów lokalnych.
- Używaj zaufanych silników i dokumentów. Serwer nie izoluje konwerterów w piaskownicy.
  Silniki korzystające z serwera modelu wysyłają dane do adresu skonfigurowanego przez operatora.
  Przed włączeniem usługi sprawdź konfigurację tych silników.
- Jeden wykonawca na `jobs.sqlite3`. Opcjonalne `--gate-command` wskazuje polecenie
  [bramki zasobów](SERVICE.md#bramka-zasobów) dla ciężkich silników i OCRmyPDF.
  W Windows ukośniki wsteczne w poleceniu są zwykłymi znakami; ścieżkę ze spacjami ujmij
  w cudzysłów. Wykonawca rusza dopiero po otwarciu portu: zajęty port niczego w kolejce
  nie zmienia. SIGTERM i Ctrl+C kończą zadanie w toku, nie pobierają kolejnego i dopiero
  potem zamykają proces. Drugie Ctrl+C pomija tylko czekanie na otwarte połączenia HTTP.
  Po awarii zadania w toku stają się `interrupted`.
- Nazwa od klienta nie jest używana: wejście trafia do osobnego podkatalogu `uploads/`,
  wyniki do `results/{id}/`. Po wykonaniu lub anulowaniu serwer usuwa przesłany plik i jego
  podkatalog, jeśli jest pusty; plików zadań dodanych do kolejki poza API nie rusza. Po awarii
  mogą pozostać niedokończone przesyłki. `--retention-days` usuwa tylko wpisy zakończonych
  zadań z bazy. Operator odpowiada za wolne miejsce, pozostałości przesyłek i usuwanie wyników.

## Aktualizacja schematu

Z dodatkiem `server`, bez uruchamiania serwera:

```sh
uv run --no-sync python -c 'import json; from pathlib import Path; from pdf2md.server.app import openapi_schema; Path("docs/openapi.json").write_text(json.dumps(openapi_schema(), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")'
```
