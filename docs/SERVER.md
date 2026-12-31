# pdf2md na serwerze — kroki dla właściciela (E18)

Instrukcja uruchomienia [`pdf2md serve`](API.md) jako usługi systemd z [kolejką](SERVICE.md),
aplikacją w przeglądarce i [serwerem MCP](MCP.md) dla Hermesa. Pliki są w `deploy/`:

| Plik | Do czego |
|---|---|
| `deploy/pdf2md.service` | wzór jednostki systemd |
| `deploy/pdf2md.env.example` | przykład pliku środowiska (token, adres ComfyUI dla bramki) |
| `deploy/resource_gate.py` | przykładowa bramka zasobów: okno nocne i kolejka ComfyUI |
| `deploy/hermes/pdf2md/SKILL.md` | projekt skilla Hermesa |

To pakiet plików, nie wdrożenie. Kroki 2–9 wykonuje właściciel; większość wymaga `sudo`.
Wszystkie wartości w nawiasach `<…>` podajesz sam i nie zapisujesz ich w repozytorium.

## Układ

| Co | Gdzie | Właściciel i uprawnienia |
|---|---|---|
| kod i środowisko wydania | `/opt/pdf2md/releases/<wersja>/` | root, do odczytu dla wszystkich |
| bieżące wydanie | `/opt/pdf2md/current` (dowiązanie) | root |
| token i adres ComfyUI | `/etc/pdf2md/pdf2md.env` | root, `0600` |
| dane: baza, przesyłki, wyniki | `/var/lib/pdf2md/data/` | konto `pdf2md`, prywatny katalog nadrzędny `0700` |
| token dla serwera MCP | `~/.config/pdf2md/config.toml` konta Hermesa | to konto, `0600` |

- Usługa słucha tylko na `127.0.0.1:8642` i wymaga tokenu (co najmniej 32 znaki). Token jest
  w pliku środowiska, nigdy w argumentach polecenia ani w jednostce.
- Środowisko (`.venv`) powstaje w katalogu, w którym zostaje. **Nie przenoś go ani nie
  kopiuj** — zawiera bezwzględne ścieżki. Nowa wersja to nowy katalog wydania.
- Jednostka ma `ProtectHome=yes`, więc interpreter aplikacji musi być poza katalogami
  domowymi. W kroku 3 uv instaluje Pythona 3.12 w katalogu wydania. Do sprawdzania tokenu
  i uruchamiania bramki służy `/usr/bin/python3` (3.11 lub nowszy, bez dodatków).
- Zestaw dodatków: `server` (API), `mcp` (serwer MCP) i `pymupdf` (PDF z warstwą tekstu).
  Skany wymagają dodatkowego silnika z OCR, np. `--extra ocr-lite` zamiast `--extra pymupdf`
  ([silniki](ENGINES.md)). EPUB wymaga np. `--extra scan`, a PDF z OCR — `--extra ocr-pdf`
  i [narzędzi systemowych](USAGE.md#pdf-z-warstwą-tekstu-cli). Wszystkie dodatki podaj
  w jednym `uv sync`. Przed pierwszym użyciem przygotuj wymagane modele lokalnie.

## 1. Próba na sucho (bez `sudo`, bez uruchamiania usługi)

Uruchom w Bashu w katalogu głównym repozytorium (potrzebne Git, tar, uv i systemowy
Python jak wyżej). Próba używa **commita HEAD**, nie plików roboczych. uv może pobrać
Pythona i zależności. Nie instaluje usługi ani nie zmienia konfiguracji pdf2md.

```bash
(
set -euo pipefail
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp/src" "$tmp/home"
git archive HEAD | tar -x -C "$tmp/src"
cd "$tmp/src"
unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV
uv sync --locked --no-dev --extra server --extra mcp --extra pymupdf --python 3.12

export HOME="$tmp/home"
.venv/bin/python -c 'import pdf2md.server.app, pdf2md.mcp_server.app, pymupdf'
.venv/bin/pdf2md --help
.venv/bin/pdf2md serve --help
.venv/bin/pdf2md mcp --help

# Bramka bez konfiguracji: odmowa bez połączenia z siecią.
rc=0
env -u PDF2MD_GATE_COMFYUI_URL /usr/bin/python3 -I -X utf8 deploy/resource_gate.py || rc=$?
printf 'Kod wyjścia bramki: %s\n' "$rc"
test "$rc" = 1
)
```

Oczekiwany wynik: trzy ekrany pomocy; bramka wypisuje jeden wiersz („Brak konfiguracji
bramki…”, a między 22:00 a 7:00 „Okno nocne…”) i kończy się kodem 1. Cały blok ma zwrócić 0.
Jeśli tak nie jest, zatrzymaj się przed krokiem 2.

## 2. Konto i katalog danych

```sh
sudo useradd --system --user-group --home-dir /var/lib/pdf2md --shell /usr/sbin/nologin pdf2md
```

Katalog `/var/lib/pdf2md` (`0700`) tworzy systemd przy pierwszym starcie (`StateDirectory`).
Trzymaj go na dysku lokalnym. Usługa sama nie usuwa wyników ani pozostałości przesyłek —
[sprzątanie](API.md#dostęp-i-przechowywanie) należy do Ciebie. `--retention-days 14`
usuwa tylko wpisy zakończonych zadań z bazy. Nie uruchamiaj dwóch usług na tej samej bazie.

## 3. Instalacja

W katalogu repozytorium, jako zaufany operator (nie konto usługi). Użyj sprawdzonego
commita i nowego katalogu. Zależności buduj bez praw administratora. Kopiowanie zamiast
twardych dowiązań zapobiega zmianie uprawnień plików w pamięci podręcznej uv.

```bash
(
set -euo pipefail
umask 022
wersja="$(git rev-parse --short=12 HEAD)"
cel="/opt/pdf2md/releases/$wersja"
sudo install -d -m 0755 /opt/pdf2md/releases
sudo mkdir "$cel"
sudo chown "$(id -u):$(id -g)" "$cel"
git archive HEAD | tar -x -C "$cel"
cd "$cel"
unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV
UV_PYTHON_INSTALL_DIR="$cel/python" uv sync --managed-python --python 3.12 --link-mode copy \
    --locked --no-dev --extra server --extra mcp --extra pymupdf
sudo chown -hR root:root "$cel"
sudo chmod -R a+rX,go-w "$cel"
sudo -u pdf2md "$cel/.venv/bin/pdf2md" --version
sudo ln -sfn "releases/$wersja" /opt/pdf2md/current
)
```

## 4. Token i plik środowiska

```sh
sudo install -d -m 0755 /etc/pdf2md
sudo install -m 0600 -o root -g root /opt/pdf2md/current/deploy/pdf2md.env.example /etc/pdf2md/pdf2md.env
sudoedit /etc/pdf2md/pdf2md.env
```

W menedżerze haseł wygeneruj losowy token (np. 64 cyfry szesnastkowe) i wpisz go w
`PDF2MD_SERVE_TOKEN`. Nie podawaj go jako argumentu polecenia (zostaje
w historii powłoki i na liście procesów). `PDF2MD_GATE_COMFYUI_URL` ustaw na adres ComfyUI
na pętli zwrotnej, bez końcowego `/queue`; puste oznacza, że ciężkie zadania zawsze czekają.
Nie nadpisuj pliku podczas aktualizacji. Środowisko dziedziczą też podprocesy usługi:
używaj zaufanych silników i dokumentów. Jednostka nie jest pełną izolacją konwerterów.
Ograniczenia ruchu do pętli zwrotnej przez `IPAddressDeny`/`IPAddressAllow` wymagają
obsługi cgroup BPF. Sprawdź dziennik i reguły sieciowe, zanim dopuścisz dokumenty.

## 5. Usługa

```sh
sudo install -m 0644 /opt/pdf2md/current/deploy/pdf2md.service /etc/systemd/system/pdf2md.service
systemd-analyze verify /etc/systemd/system/pdf2md.service
sudo systemctl daemon-reload
sudo systemctl enable --now pdf2md
systemctl status pdf2md
```

Sprawdzenie (Bash, bez śledzenia poleceń). Blok wymaga odpowiedzi z tokenem, w której
`worker_running` to `true`, oraz kodu `401` bez tokenu:

```bash
(
set -euo pipefail
set +x
read -rs -p 'Token API: ' sekret
printf 'Authorization: Bearer %s\n' "$sekret" \
    | curl -q --noproxy '*' -fsS -H @- http://127.0.0.1:8642/api/health \
    | /usr/bin/python3 -I -c 'import json, sys
sys.exit(0 if json.load(sys.stdin).get("worker_running") is True else 1)'
kod="$(curl -q --noproxy '*' -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8642/api/health)"
test "$kod" = 401
printf '\nUsługa działa: wykonawca pracuje, a żądanie bez tokenu dostaje 401.\n'
)
```

Każdy błąd przerywa blok z kodem różnym od zera; komunikat o powodzeniu pojawia się tylko
na końcu. Jeśli go nie ma, nie przechodź do kroku 6 — sprawdź dziennik i token.

Dziennik: `journalctl -u pdf2md`. Zmiany w jednostce rób przez `sudo systemctl edit pdf2md`
(osobny plik), nie w kopii wzoru.

### Bramka zasobów

Jednostka uruchamia `deploy/resource_gate.py` przed każdym zadaniem ciężkim silnikiem
i OCRmyPDF ([opis bramki](SERVICE.md#bramka-zasobów)). Skrypt odmawia: w nocy (22:00–7:00
czasu lokalnego), bez adresu ComfyUI, przy błędnym adresie, błędzie połączenia, przekierowaniu,
niepoprawnym JSON i niepustej kolejce ComfyUI. Łączy się tylko przez http(s), z limitem 3 s
na operację, bez proxy. Powód odmowy nie zawiera adresu ani treści odpowiedzi. Zadanie czeka
w kolejce i rusza samo, gdy bramka pozwoli; lekkie zadania (`pymupdf4llm`, `liteparse`) jej
nie pytają.

To przykład. Skrypt sprawdza tylko moment startu, nie przerywa pracy o 22:00. Nie widzi
treningu ani innego obciążenia poza kolejką ComfyUI — jeśli
tego potrzebujesz, dopisz własny warunek albo podaj inne polecenie w `--gate-command`.

## 6. Udostępnienie w tailnecie

Nie zmieniaj `--host`. Użyj Tailscale Serve z HTTPS tylko w tailnecie. Najpierw ogranicz
dostęp do zaufanych urządzeń w regułach tailnetu. Sprawdź `tailscale serve status` i
`tailscale serve --help`; nie zastępuj istniejącego wpisu. Przykład zakłada wolny port
HTTPS 443 i przekazanie całego `/` na port 8642 na pętli zwrotnej.

Usługa odrzuca nieznany nagłówek `Host`, więc dopisz nazwę, pod którą urządzenia widzą serwer.
`--allowed-host` zastępuje listę domyślną — zostaw też adresy lokalne dla serwera MCP:

```sh
sudo systemctl edit pdf2md
```

```ini
[Service]
ExecStart=
ExecStart=/opt/pdf2md/current/.venv/bin/pdf2md serve \
    --data-dir /var/lib/pdf2md/data --host 127.0.0.1 --port 8642 --retention-days 14 \
    --gate-command "/usr/bin/python3 -I -X utf8 /opt/pdf2md/current/deploy/resource_gate.py" \
    --allowed-host 127.0.0.1:8642 \
    --allowed-host <nazwa-serwera-w-tailnecie>
```

Podaj pełną nazwę bez schematu i ścieżki, z portem tylko jeśli klient go wysyła.

```sh
sudo systemctl restart pdf2md
sudo tailscale serve --bg 8642
tailscale serve status
```

Otwórz w telefonie `https://<nazwa-serwera-w-tailnecie>/` i podaj token. Przy `400` sprawdź
`Host`; przy `403` sprawdź, czy pośrednik zachowuje `Host` zgodny z `Origin`. Nie wyłączaj
kontroli pochodzenia. Sprawdź także lokalny dostęp MCP z kroku 7. Każdy,
kto ma token, widzi wspólną kolejkę i wszystkie wyniki. Nie używaj udostępniania publicznego
(Funnel).

## 7. Serwer MCP w Hermesie

Na koncie, na którym działa Hermes, w prywatnym katalogu z prawem zapisu (np. domowym).
Hermes przekazuje serwerom MCP przefiltrowane środowisko,
więc token podaj w prywatnym pliku konfiguracji pdf2md tego konta, nie w zmiennej:

```sh
install -d -m 0700 ~/.config/pdf2md
( umask 077; /opt/pdf2md/current/.venv/bin/pdf2md config show >/dev/null )
chmod 600 ~/.config/pdf2md/config.toml
/opt/pdf2md/current/.venv/bin/pdf2md config edit
```

W edytorze uzupełnij sekcję `[mcp]` (nie powielaj jej), wpisując ten sam token co w kroku 4:

```toml
[mcp]
pdf2md_api_url = "http://127.0.0.1:8642"
pdf2md_api_token = ""  # uzupełnij prywatnie
mcp_preview_chars = 0
```

Nie używaj `pdf2md config set pdf2md_api_token …` — token trafiłby do argumentów i historii.
`mcp_preview_chars = 0` wyłącza podgląd treści dokumentu w odpowiedziach narzędzi; podnieś
go tylko wtedy, gdy treść dokumentów może trafiać do modelu.

```sh
hermes mcp add pdf2md --command /opt/pdf2md/current/.venv/bin/pdf2md --args mcp
hermes mcp test pdf2md
```

Udostępnij narzędzia tylko zaufanym użytkownikom: proces MCP może czytać lokalne pliki
tego konta. W nowej sesji pojawią się `mcp_pdf2md_inspect`, `mcp_pdf2md_list_engines`,
`mcp_pdf2md_convert_start`, `mcp_pdf2md_job_status`, `mcp_pdf2md_job_result`
i `mcp_pdf2md_job_cancel`. Sprawdzenie: `mcp_pdf2md_list_engines` zwraca listę silników.

`deploy/hermes/pdf2md/SKILL.md` to projekt skilla. Jeśli po sprawdzeniu chcesz go dodać,
skopiuj katalog `pdf2md` z `deploy/hermes/` do `skills/` aktywnego profilu Hermesa, bez
nadpisywania istniejącego skilla. Sprawdź w nowej sesji, czy `skill_view` go odczytuje.

## 8. Aktualizacja

Wstrzymaj nowe zlecenia. Zanotuj cel `readlink /opt/pdf2md/current`, zachowaj poprzednie
wydanie i zabezpiecz prywatne kopie jednostki, jej nadpisań oraz pliku środowiska.

```sh
sudo systemctl stop pdf2md
sudo cp -aT /var/lib/pdf2md "/var/lib/pdf2md.kopia-$(date +%s)"   # baza bywa uzupełniana przy starcie
```

Powtórz krok 3 dla nowego commita (nowy katalog wydania, nowe środowisko, przestawienie
`current`). Uwzględnij zmiany we wzorach jednostki i środowiska, zachowując własne ustawienia
i sekret. Sprawdź też nadpisanie `ExecStart` z kroku 6. Potem:

```sh
sudo systemctl daemon-reload
sudo systemctl start pdf2md
```

Zatrzymanie czeka na zadanie w toku (do 5 minut); zadanie przerwane dostaje stan `interrupted`
i trzeba je wysłać ponownie. Hermes uruchamia `pdf2md mcp` z `current`, więc nową wersję
dostanie przy następnym starcie serwera MCP. Powtórz sprawdzenia z kroków 5–7.

## 9. Cofnięcie

Do poprzedniego wydania:

```sh
sudo systemctl stop pdf2md
sudo ln -sfn "releases/<poprzednia-wersja>" /opt/pdf2md/current
```

Usługa pozostaje zatrzymana. Przywróć poprzednią jednostkę, jej nadpisania i plik
środowiska, jeżeli się zmieniły. Jeśli starsza wersja nie obsługuje nowej bazy, **przed jej
uruchomieniem** odłóż obecny katalog `/var/lib/pdf2md` i przywróć w jego miejsce cały katalog
z kopii z kroku 8. Nie mieszaj baz i plików wyników. Zadania dodane po wykonaniu kopii nie
będą w niej widoczne. Dopiero potem:

```sh
sudo systemctl daemon-reload
sudo systemctl start pdf2md
```

Uruchom ponownie klienta MCP i sprawdź usługę jak w krokach 5–7.

Jeśli wycofujesz całe wdrożenie, usuń tylko własne przekierowanie Tailscale Serve (sprawdź
`tailscale serve status` i składnię `off` w `tailscale serve --help`), wykonaj
`hermes mcp remove pdf2md`, wycofaj dodany skill i sekret klienta oraz zatrzymaj usługę
przez `sudo systemctl disable --now pdf2md`. Zabezpiecz potrzebne dokumenty przed
usunięciem konta, katalogów, jednostki i kopii.
