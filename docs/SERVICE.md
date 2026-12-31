# Warstwa usługowa: kolejka zadań (E14)

Pakiet `pdf2md.service` pozwala zlecać konwersje jako zadania w trwałej kolejce i wykonywać je po
kolei w procesie bez okna i bez terminala. To biblioteka bez Qt i Click. Z tej samej kolejki korzysta
[`pdf2md serve` — API HTTP](API.md); poniższe przykłady dotyczą bezpośredniego użycia biblioteki.

## Najkrótszy przykład

Proces usługi (jeden na bazę zadań):

```python
import signal
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta

from pdf2md.service import CommandGate, ConversionRunner, JobStore, Worker

store = JobStore("/var/lib/pdf2md/jobs.sqlite3")
runner = ConversionRunner("/var/lib/pdf2md/wyniki")
worker = Worker(
    store,
    runner,
    engine_of=runner.engine_key,  # silnik zadania bez opcji `engine`
    gate=CommandGate(["/usr/local/bin/gpu-wolne"]),  # opcjonalnie
    retention=timedelta(days=14),  # opcjonalnie
)
stopping = False


def request_stop(*_):
    global stopping
    stopping = True


signal.signal(signal.SIGTERM, request_stop)
with worker, ThreadPoolExecutor(max_workers=1) as pool:
    loop = pool.submit(worker.run)
    try:
        while not stopping and not loop.done():
            wait([loop], timeout=0.1)
    finally:
        worker.stop()
    loop.result()  # przekaż błąd kolejki do wątku głównego
```

Klient (dowolny inny proces albo wątek):

```python
from pdf2md.service import JobStore

store = JobStore("/var/lib/pdf2md/jobs.sqlite3")
job = store.enqueue("/dane/raport.pdf", {"engine": "docling", "lang": "pol+eng"})

store.get(job.id)  # bieżący stan: state, progress, output_paths, warnings, error, wait_reason
store.list()  # wszystkie zadania w kolejności dodania
store.cancel(job.id)  # anulowanie
```

Ścieżka bazy jest zawsze podawana jawnie — nie ma lokalizacji domyślnej. Każdy odczyt sięga do bazy,
więc `get()` i `list()` zawsze pokazują stan aktualny, także z innego procesu.

Ścieżki względne są zamieniane na bezwzględne tam, gdzie je podano: wejście w `enqueue()` (katalog
roboczy klienta), katalog wyników w `ConversionRunner(...)` (katalog roboczy z chwili utworzenia).
Katalog roboczy wykonawcy nie ma znaczenia, a `input_path` i `output_paths` z bazy można otwierać
z dowolnego procesu. Zadanie ze ścieżką względną zapisaną w bazie przez wcześniejszą wersję kończy
się w `ConversionRunner` błędem — dodaj je ponownie.

## Stany zadania

| Stan | Znaczenie |
|---|---|
| `queued` | czeka w kolejce; `wait_reason` mówi dlaczego, jeśli wstrzymała je bramka zasobów |
| `running` | w toku; `progress` od 0.0 do 1.0 |
| `done` | zakończone; pliki w `output_paths` |
| `failed` | zakończone błędem; opis w `error` |
| `cancelled` | anulowane |
| `interrupted` | było w toku, gdy wykonawca zniknął (restart, awaria); nie jest wznawiane samo |

Zadania ruszają w kolejności dodania, jedno naraz. Identyfikator zadania nie zmienia się przez całe
jego życie. Zadania przerwanego nie da się wznowić — dodaj je ponownie (dostanie nowy identyfikator).

## Jeden wykonawca na bazę

`Worker.start()` (albo `with worker:`) zajmuje wyłączną własność bazy. Drugi wykonawca tej samej
bazy — inny obiekt albo inny proces — dostaje od razu `WorkerAlreadyRunningError` i niczego w bazie
nie zmienia. Własność to blokada pliku `<baza>.worker-lock` trzymana przez system operacyjny: znika
sama, gdy proces ginie (także po `kill -9`), więc po awarii wystarczy uruchomić usługę ponownie.
Plik blokady jest pusty i zostaje na dysku; nie usuwaj go przy działającej usłudze.

Dopiero po zajęciu własności wykonawca zamienia zadania pozostawione „w toku” na „przerwane”.
Samo otwarcie `JobStore` i odczyty nigdy tego nie robią.

Bazę trzymaj na dysku lokalnym: blokady plików na NFS/SMB bywają zawodne.

## Pętla i zatrzymanie

- `worker.run()` — wykonuje zadania do wywołania `stop()`. Gdy nie ma nic do zrobienia, czeka
  `poll_seconds` (domyślnie 1 s).
- `worker.stop()` — z innego wątku. W obsłudze sygnału ustaw tylko flagę, jak w przykładzie powyżej:
  `stop()` używa blokady, którą przerwany wątek może już trzymać. Czekanie przerywa od razu; trwające zadanie
  jest kończone. Zadanie, które jeszcze nie ruszyło, zostaje w kolejce — także wtedy, gdy `stop()`
  przyszło w trakcie pytania bramki, a bramka potem pozwoliła. `stop()` nie przerywa samego pytania:
  pętla kończy się, gdy bramka odpowie. Po `stop()` pętla `run()` tego obiektu już nie ruszy. Jeśli sam wywołujesz
  `run_once()`, to Twoja pętla decyduje, kiedy przestać pobierać zadania. `close()` wywołaj
  poza funkcją wykonującą zadanie, ponieważ czeka na zakończenie jej pracy.
- `worker.run_once()` — najwyżej jedno zadanie; do własnych pętli i testów.
- Jeśli zapis stanu końcowego (`finish()`) zgłosi wyjątek, przerwij własną pętlę i zamknij wykonawcę
  (`close()` lub wyjście z `with`). Po usunięciu przyczyny uruchom nowego `Worker`. Samo `start()`
  na nadal działającym obiekcie nic nie robi: zadanie „w toku” blokuje następne, a `run_once()`
  może zwracać `None` mimo niepustej kolejki.
- Zabicie procesu w trakcie zadania zostawia je „w toku”; następny start oznaczy je jako „przerwane”.
  Jeśli `KeyboardInterrupt` lub `SystemExit` przerwie samą funkcję wykonującą zadanie, wykonawca
  oznaczy je tak od razu. W przykładzie powyżej Ctrl+C trafia do wątku głównego, więc bieżące
  zadanie może się dokończyć.

## Anulowanie

- Zadanie w kolejce: `cancel()` od razu ustawia `cancelled`; zadanie nigdy nie ruszy.
- Zadanie w toku: `cancel()` ustawia `cancel_requested`, a stan zmienia się na `cancelled`, gdy
  wykonanie to zauważy. Silniki VLM i Marker sprawdzają prośbę między stronami. Scan Pipeline
  przekazuje ją do OCR i sprawdza ponownie przed korektą. Pozostałe silniki kończą bieżący dokument.
- Prośba spóźniona: jeśli wykonanie skończyło się wcześniej, zadanie zostaje `done` z wynikami
  (i z `cancel_requested = True`). Gotowe pliki nie są ukrywane ani usuwane.
- Anulowanie zadania zakończonego niczego nie zmienia.

## Bramka zasobów

Przed startem zadania **ciężkim** silnikiem wykonawca pyta bramkę, czy wolno. Ciężkie silniki
wskazuje pole `heavy` w katalogu silników (`pdf2md/core/engine_catalog.py`):

| Ciężkie (pytają bramkę) | Lekkie (bez bramki) |
|---|---|
| `marker`, `docling`, `mineru`, `vlm-endpoint`, `paddleocr-vl`, `scan-pipeline` | `pymupdf4llm`, `liteparse` |

Silnik spoza katalogu jest traktowany jak ciężki.

- `AlwaysAllowGate` — domyślna: zawsze wolno.
- `CommandGate(argv, timeout_seconds=10)` — polecenie operatora. Kod wyjścia 0 = wolno. Każdy inny
  kod, błąd uruchomienia albo przekroczenie czasu = zadanie czeka; pierwszy wiersz wyjścia polecenia
  trafia do `wait_reason`.
- Własna bramka: obiekt z metodą `check(job) -> GateDecision`. Wyjątek z bramki to odmowa.

Po odmowie zadanie zostaje w kolejce z tym samym identyfikatorem. Bramka jest pytana ponownie
najwcześniej po `gate_retry_seconds` (domyślnie 30 s). Czekające ciężkie zadanie nie wstrzymuje
lekkich zadań za nim; kolejne ciężkie go nie wyprzedzają.

Polecenie bramki podaje operator jako listę argumentów. Jest uruchamiane bez powłoki, z limitem czasu
(najwyżej 300 s). Dane zadania — ścieżka, opcje — nie trafiają do argumentów ani środowiska polecenia.
Po przekroczeniu limitu na Linuksie i macOS wykonawca kończy całą grupę procesów polecenia.
Na Windows próbuje zakończyć drzewo przez `taskkill /T /F` (do 2 s dodatkowo), a gdy to się nie uda,
kończy sam proces bramki. Skrypt nie powinien odłączać potomków ani zostawiać ich w tle.

Przykład skryptu bramki („wolno tylko w nocy”):

```sh
#!/bin/sh
h=$(date +%H)
[ "$h" -ge 22 ] || [ "$h" -lt 6 ] && exit 0
echo "ciężkie zadania tylko 22:00-6:00"
exit 1
```

## Konwersja: `ConversionRunner`

Wykonuje zadanie tym samym `Converter`, którego używają CLI i GUI.

- **Wynik:** `<katalog wyników>/<id zadania>/<nazwa wejścia>.md`, obok pliki towarzyszące silnika
  (np. obrazy). Wszystkie trafiają do `output_paths`, dokument Markdown pierwszy.
- **Opcje zadania — zamknięta lista:** `engine` (klucz z katalogu), `lang` (język OCR), `allow_empty`
  (czy pusty wynik jest dopuszczalny). Każda inna opcja kończy zadanie błędem. Zadanie nie może wskazać
  polecenia, ścieżki wyniku ani dowolnego parametru silnika. `runner.validate_options(opcje)` pozwala
  odrzucić zadanie jeszcze przed dodaniem do kolejki.
- **Domyślny silnik i język:** `default_engine` i `default_language` z konfiguracji pdf2md albo
  argumenty `default_engine=` i `default_lang=`.
- **Nic do chmury bez decyzji operatora:** post-processing LLM nie jest używany. Kolejka nie włącza
  też `use_llm` Markera. Osobno, w trybie `balanced`, Marker może korzystać z serwera VLM Surya
  wskazanego przez operatora w `SURYA_INFERENCE_URL`. Silnik
  `scan-pipeline` (może wołać LLM z profilu) jest wyłączony, dopóki operator nie poda go
  w `allowed_engines=`. Silniki serwerowe łączą się tylko z adresem z konfiguracji operatora.
- **Zaszyfrowany PDF:** hasło nie jest przyjmowane (opcje leżą w bazie jawnym tekstem); zadanie kończy
  się błędem.
- **Postęp:** silniki nie raportują stron, więc zadanie pokazuje 0.05 po starcie i 1.0 po zakończeniu.
  Własne wykonanie może raportować dokładniej przez `ctx.report_progress()`.
- **Ostrzeżenia:** wykonawca zapisuje `warnings` w SQLite razem ze stanem `done` i ścieżkami
  wyników. Odczytasz je także po restarcie w `Job.warnings`. Przykład: `image_pages_without_text`
  wskazuje strony z obrazami, których tekstu nie odczytano bez OCR. Plik jest dostępny,
  ale może w nim brakować treści. Własny `runner` zgłasza ostrzeżenia przez
  `ctx.add_warnings(komunikaty)`. Szczegóły pozostają w bazie operatora; API i MCP
  przekazują tylko znane komunikaty, a pozostałe zastępują jednym ogólnym ostrzeżeniem.
- Historia konwersji użytkownika (GUI/CLI) nie jest uzupełniana.

Zamiast `ConversionRunner` można podać dowolną funkcję `runner(job, ctx)`, która zwraca ścieżki
wyników. Wyjątek oznacza `failed`, `JobCancelled` — `cancelled`.

## Czyszczenie

`store.purge_finished(granica)` usuwa z bazy zadania **zakończone** przed podaną chwilą (ze strefą
czasową). Liczy się czas zakończenia, nie utworzenia; zadania oczekujące i w toku nigdy nie są usuwane.
`Worker(retention=timedelta(days=14))` robi to sam: przy starcie pętli i potem co godzinę.

Czyszczenie usuwa wyłącznie wiersze bazy. Plików wejściowych i katalogów wyników pdf2md nie kasuje —
sprzątanie katalogu wyników należy do operatora.

## Baza z wcześniejszej wersji

Przy otwarciu starszej bazy `JobStore` dodaje brakujące kolumny, w tym `warnings`.
Zadania i ich kolejność zostają bez zmian. Dawne zadania mają pustą listę ostrzeżeń (`[]`);
usługa nie wykonuje konwersji ponownie.
