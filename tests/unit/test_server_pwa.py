"""E16: aplikacja PWA w `pdf2md serve` — pliki statyczne, podgląd Markdown, ``engine=auto``.

Bez sieci i modeli. Podgląd jest sprawdzany przez prawdziwe wywołanie funkcji JS w Node
(atrapa DOM w ``pwa_markdown_dom.mjs``, bez pakietów npm).
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")

from pdf2md.core.engine_catalog import ENGINE_CATALOG
from pdf2md.detection.pdf_type import detect_pdf_type
from pdf2md.engines import docling_engine
from pdf2md.engines.base import ConversionEngine
from pdf2md.engines.docling_engine import DoclingEngine
from pdf2md.engines.pymupdf4llm_engine import PyMuPDF4LLMEngine
from pdf2md.server import auto as auto_module
from pdf2md.server.app import create_app, openapi_schema
from pdf2md.server.pwa import STATIC_FILES
from pdf2md.server.results import ResultRunner
from pdf2md.service import ConversionRunner, JobState, JobStore, Worker
from tests.unit.test_server_api import HOST, JPG, PDF, PNG, Client
from tests.unit.test_service_runner import FakeEngine

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TEXT_PDF = (FIXTURES / "test_text_1page.pdf").read_bytes()
SCAN_PDF = (FIXTURES / "test_scan.pdf").read_bytes()
STATIC = resources.files("pdf2md.server") / "static"
HARNESS = Path(__file__).with_name("pwa_markdown_dom.mjs")
APP_HARNESS = Path(__file__).with_name("pwa_app_dom.mjs")
NODE = shutil.which("node")


def _static(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


# ── pliki statyczne ───────────────────────────────────────────────────────────────────────


def _app(
    tmp_path: Path, *engines: ConversionEngine, **kwargs: Any
) -> tuple[Client, JobStore, Path]:
    root = tmp_path / "dane"
    store = JobStore(root / "jobs.sqlite3")
    conversion = ConversionRunner(
        root / "results",
        engines=lambda: list(engines),
        default_engine="pymupdf4llm",
        default_lang="pol+eng",
    )
    runner = ResultRunner(conversion, root / "uploads")
    kwargs.setdefault("max_upload_bytes", 2 * 1024 * 1024)
    return Client(create_app(store, runner, allowed_hosts=[HOST], **kwargs)), store, root


@pytest.fixture
def client(tmp_path: Path) -> Client:
    return _app(tmp_path)[0]


def test_lista_plikow_statycznych_jest_dokladna_i_zgodna_z_katalogiem() -> None:
    assert set(STATIC_FILES) == {
        "/",
        "/app.css",
        "/app.mjs",
        "/markdown.mjs",
        "/sw.js",
        "/manifest.webmanifest",
        "/icon.svg",
        "/icon-192.png",
        "/icon-512.png",
    }
    on_disk = {item.name for item in STATIC.iterdir() if item.is_file()}
    assert on_disk == {name for name, _ in STATIC_FILES.values()}


def test_strona_i_zasoby_sa_serwowane_z_csp(client: Client) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert '<html lang="pl">' in page.text
    for url, (name, media_type) in STATIC_FILES.items():
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.content == (STATIC / name).read_bytes()
        assert response.headers["content-type"].split(";")[0] == media_type
        assert response.headers["x-content-type-options"] == "nosniff"
        csp = response.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "script-src 'self'" in csp
        assert "unsafe" not in csp and "*" not in csp and "data:" not in csp
    assert client.get("/app.mjs").headers["content-type"].startswith("text/javascript")


def test_statyki_sa_publiczne_ale_tylko_get_z_dokladnej_listy(tmp_path: Path) -> None:
    token = secrets.token_urlsafe()
    client, _, _ = _app(tmp_path, token=token)
    for url in STATIC_FILES:
        assert client.get(url).status_code == 200, url
    # Wszystko poza listą nadal wymaga tokenu — także warianty zapisu ścieżek i inne metody.
    for url in ("/api/health", "/api/jobs", "/app.mjs/", "//app.mjs", "/static/app.mjs", "/x"):
        assert client.get(url).status_code == 401, url
    assert client.get("/APP.MJS").status_code == 401
    assert client.get("/%2e%2e/app.mjs").status_code == 401
    for method in ("POST", "PUT", "DELETE", "HEAD", "OPTIONS"):
        assert client.request(method, "/").status_code == 401, method
    ok = {"authorization": f"Bearer {token}"}
    assert client.get("/api/health", headers=ok).status_code == 200
    assert client.get("/x", headers=ok).status_code == 404
    assert client.get("/static/app.mjs", headers=ok).status_code == 404


def test_statyki_nadal_sprawdzaja_host_i_origin(client: Client) -> None:
    assert client.get("/", headers={"host": f"other.{HOST}"}).status_code == 400
    assert client.get("/sw.js", headers={"origin": f"https://other.{HOST}"}).status_code == 403
    assert client.get("/", headers={"origin": f"http://{HOST}"}).status_code == 200
    assert not [name for name in client.get("/").headers if name.startswith("access-control-")]


def test_statyki_nie_zmieniaja_schematu_openapi(client: Client) -> None:
    assert client.get("/").status_code == 200  # ta sama aplikacja podaje stronę…
    paths = client.app.openapi()["paths"]  # …a jej schemat zna tylko API
    assert paths and all(path.startswith("/api/") for path in paths)
    assert all(path.startswith("/api/") for path in openapi_schema()["paths"])


def test_strona_nie_ma_kodu_w_html_ani_obcych_adresow() -> None:
    html = _static("index.html")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)  # żadnego skryptu w treści strony
    assert not re.search(r"<style|\sstyle=|\son[a-z]+\s*=", html)
    assert 'capture="environment"' in html  # zdjęcie z aparatu
    for name in ("index.html", "app.css", "app.mjs", "markdown.mjs", "sw.js"):
        assert not re.search(r"https?://|//[a-z]", _static(name).replace("// ", "")), name


def test_skrypty_nie_wstawiaja_html_i_nie_zapisuja_tokenu() -> None:
    forbidden = re.compile(
        r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|eval\(|Function\("
        r"|localStorage|sessionStorage|indexedDB|document\.cookie|srcdoc"
    )
    for name in ("app.mjs", "markdown.mjs", "sw.js"):
        assert not forbidden.search(_static(name)), name
    # Podgląd nie tworzy odnośników, obrazów ani ramek — także poza modułem Markdown.
    assert not re.search(r"""createElement\(\s*["'](a|img|iframe|script|object|embed)["']""",
                         _static("app.mjs") + _static("markdown.mjs"))  # fmt: skip


@pytest.mark.parametrize("name", ["app.mjs", "markdown.mjs", "sw.js"])
def test_skrypty_maja_poprawna_skladnie(name: str) -> None:
    if NODE is None:
        pytest.skip("sprawdzenie składni wymaga programu node")
    done = subprocess.run(  # stałe polecenie, bez powłoki
        [NODE, "--check", str(STATIC / name)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_strona_ma_wszystkie_elementy_uzywane_przez_skrypt() -> None:
    html, script = _static("index.html"), _static("app.mjs")
    block = re.search(r"const ui = Object\.fromEntries\(\s*\[(.*?)\]\.map", script, re.S)
    assert block is not None
    ids = re.findall(r'"([a-z-]+)"', block.group(1))
    assert len(ids) > 15
    for element_id in ids:
        assert html.count(f'id="{element_id}"') == 1, element_id


def test_manifest_wskazuje_tylko_serwowane_zasoby() -> None:
    manifest = json.loads(_static("manifest.webmanifest"))
    assert manifest["start_url"] == "/" and manifest["scope"] == "/"
    assert manifest["display"] == "standalone" and manifest["lang"] == "pl"
    icons = {
        (icon["src"], icon["sizes"], icon["type"], icon["purpose"]) for icon in manifest["icons"]
    }
    assert {src for src, *_ in icons} <= set(STATIC_FILES)
    # Jeden cel na wpis (łączone „any maskable” bywa źle przycinane): PNG obu rozmiarów dla obu.
    assert {purpose for *_, purpose in icons} == {"any", "maskable"}
    for size in (192, 512):
        for purpose in ("any", "maskable"):
            assert (f"/icon-{size}.png", f"{size}x{size}", "image/png", purpose) in icons
    assert '<link rel="apple-touch-icon" href="/icon-192.png">' in _static("index.html")
    assert "<script" not in _static("icon.svg") and "href" not in _static("icon.svg")


# Uruchamia sw.js w Node z atrapami self, caches i fetch (bez pakietów npm).
# Argumenty: ścieżka do sw.js, pochodzenie. Wypisuje JSON; ocenę robi test w Pythonie.
SW_HARNESS = """
const fs = require("node:fs");
const vm = require("node:vm");

const [path, ORIGIN] = process.argv.slice(-2);
const FOREIGN = "inna-aplikacja";
const reply = (body, extra = {}) => ({
  ok: true, redirected: false, body, clone() { return this; }, ...extra,
});
const pathOf = (request) => {
  const url = new URL(typeof request === "string" ? request : request.url, ORIGIN);
  return url.pathname + url.search;
};

function boot() {
  const foreign = new Map([["/sw.js", reply("obca kopia")], ["/api/jobs", reply("obce dane")]]);
  const stores = new Map([[FOREIGN, foreign]]);
  const net = { offline: false, replies: new Map(), fetched: 0 };
  const listeners = {};
  const fetch = async (request) => {
    net.fetched += 1;
    if (net.offline) throw new TypeError("brak sieci");
    return net.replies.get(pathOf(request)) ?? reply(`sieć ${pathOf(request)}`);
  };
  const open = async (name) => {
    if (!stores.has(name)) stores.set(name, new Map());
    const store = stores.get(name);
    return {
      async addAll(requests) {
        for (const request of requests) {
          const response = await fetch(request);
          const refused = response.redirected && request.redirect === "error";
          if (!response.ok || refused) throw new TypeError("odrzucone");
          store.set(pathOf(request), response);
        }
      },
      put: async (key, response) => void store.set(pathOf(key), response),
      match: async (key) => store.get(pathOf(key)),
    };
  };
  const caches = {
    open,
    keys: async () => [...stores.keys()],
    delete: async (name) => stores.delete(name),
    // Jak w przeglądarce: szuka we wszystkich cache pochodzenia, w kolejności utworzenia.
    match: async (key) =>
      [...stores.values()].find((store) => store.has(pathOf(key)))?.get(pathOf(key)),
  };
  class Request {
    constructor(url, init = {}) {
      Object.assign(this, init, { url });
    }
  }
  const self = {
    addEventListener: (type, listener) => void (listeners[type] = listener),
    skipWaiting: async () => {},
    clients: { claim: async () => {} },
    location: { origin: ORIGIN },
  };
  const Response = { error: () => reply(null, { ok: false }) };
  const globals = { self, caches, fetch, URL, Request, Response };
  vm.runInNewContext(fs.readFileSync(path, "utf8"), globals);

  async function emit(type, request) {
    const waits = [];
    let answer;
    const waitUntil = (work) => void waits.push(work);
    listeners[type]({ request, waitUntil, respondWith: (work) => void (answer = work) });
    const response = await answer;
    await Promise.all(waits);
    return answer === undefined ? "bez pośrednictwa" : response.body;
  }
  const get = (url, init = {}) => {
    const request = { url: new URL(url, ORIGIN).href, method: "GET", headers: new Headers() };
    return emit("fetch", { ...request, ...init });
  };
  const entries = (map, value) =>
    Object.fromEntries([...map].map(([key, item]) => [key, value(item)]));
  const dump = () => entries(stores, (store) => entries(store, (response) => response.body));
  return { stores, net, emit, get, dump };
}

(async () => {
  const out = {};
  let sw = boot();
  await sw.emit("install");
  out.installed = sw.dump();
  await sw.emit("activate");
  out.activated = sw.dump();

  sw.net.replies.set("/app.mjs", reply("nowa wersja"));
  sw.net.replies.set("/", reply("po przekierowaniu", { redirected: true }));
  sw.net.replies.set("/app.css", reply("błąd serwera", { ok: false }));
  sw.net.replies.set("/markdown.mjs", reply("odpowiedź z tokenem"));
  out.online = [await sw.get("/app.mjs"), await sw.get("/"), await sw.get("/app.css")];
  await sw.get("/markdown.mjs", { headers: new Headers({ Authorization: "" }) });
  const before = sw.net.fetched;
  out.direct = [
    await sw.get("/api/jobs"),
    await sw.get("/api/jobs/0/result?format=md"),
    await sw.get("/?x=1"),
    await sw.get("/app.mjs", { method: "POST" }),
    await sw.get(ORIGIN.replace("http:", "https:") + "/app.mjs"),
  ];
  out.direct_fetches = sw.net.fetched - before;
  out.updated = sw.dump();

  // Bez sieci; własnej kopii /sw.js brak, cudza istnieje.
  for (const [name, store] of sw.stores) if (name !== FOREIGN) store.delete("/sw.js");
  sw.net.offline = true;
  out.offline = [await sw.get("/"), await sw.get("/app.mjs"), await sw.get("/sw.js")];

  sw = boot(); // instalacja, w której jeden plik aplikacji przychodzi po przekierowaniu
  sw.net.replies.set("/app.css", reply("po przekierowaniu", { redirected: true }));
  await sw.emit("install").catch(() => {});
  out.redirected_install = sw.dump();
  process.stdout.write(JSON.stringify(out));
})();
"""


def test_service_worker_buforuje_tylko_statyki_we_wlasnym_cache() -> None:
    if NODE is None:
        pytest.skip("test service workera wymaga programu node")
    done = subprocess.run(  # stałe polecenie, bez powłoki
        [NODE, "-e", SW_HARNESS, str(STATIC / "sw.js"), f"http://{HOST}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    foreign = {"/sw.js": "obca kopia", "/api/jobs": "obce dane"}
    fresh = {url: f"sieć {url}" for url in STATIC_FILES}
    # Instalacja zakłada jeden własny cache z dokładną listą statyków; cudzy zostaje nietknięty.
    (own,) = set(out["installed"]) - {"inna-aplikacja"}
    assert out["installed"] == {"inna-aplikacja": foreign, own: fresh}
    assert out["activated"] == out["installed"]  # aktywacja nie usuwa cudzych cache
    # Odpowiedź z sieci wraca zawsze, ale zapisywana jest tylko udana i bez przekierowania;
    # żądanie z nagłówkiem Authorization niczego nie zapisuje.
    assert out["online"] == ["nowa wersja", "po przekierowaniu", "błąd serwera"]
    updated = fresh | {"/app.mjs": "nowa wersja"}
    assert out["updated"] == {"inna-aplikacja": foreign, own: updated}
    # API, adres z parametrami, inna metoda i obce pochodzenie: worker w ogóle nie pośredniczy.
    assert out["direct"] == ["bez pośrednictwa"] * 5 and out["direct_fetches"] == 0
    # Bez sieci: tylko własna kopia; cudzej kopii /sw.js worker nie szuka.
    assert out["offline"] == ["sieć /", "nowa wersja", None]
    stored = [body for store in out["redirected_install"].values() for body in store.values()]
    assert "po przekierowaniu" not in stored


# ── podgląd Markdown: prawdziwe wywołanie funkcji JS na atrapie DOM ───────────────────────

ALLOWED_TAGS = {
    "#fragment", "#text", "h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "li",
    "blockquote", "pre", "code", "hr", "table", "thead", "tbody", "tr", "th", "td",
    "strong", "em",
}  # fmt: skip

MALICIOUS = """# Tytuł <script>alert(1)</script>

<script>alert(document.cookie)</script>

<img src=x onerror="alert(2)"> i <svg onload=alert(3)> oraz <iframe src="javascript:alert(4)">

[kliknij](javascript:alert(5)) ![obraz](x" onerror="alert(6)) <javascript:alert(7)>

[a]: javascript:alert(8)

- punkt <b onmouseover=alert(9)>x</b>
- **gruby <script>alert(10)</script>** i *pochylony* oraz `kod <script>`

> cytat <a href="javascript:alert(11)">odnośnik</a>

| kolumna | <script>alert(12)</script> |
|---|---|
| [x](javascript:alert(13)) | <img onerror=alert(14) src=x> |

```html
<script>alert(15)</script>
```

<details open ontoggle=alert(16)>tekst</details>
"""


def _render(markdown: str) -> dict[str, Any]:
    if NODE is None:
        pytest.skip("test podglądu Markdown wymaga programu node")
    done = subprocess.run(  # stałe polecenie, bez powłoki
        [NODE, str(HARNESS), str(STATIC / "markdown.mjs")],
        input=markdown,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    tree: dict[str, Any] = json.loads(done.stdout)
    return tree


def _walk(tree: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield tree
    for child in tree["children"]:
        yield from _walk(child)


def _text(tree: dict[str, Any]) -> str:
    return "".join(node["props"].get("textContent", "") for node in _walk(tree))


def _tags(tree: dict[str, Any]) -> list[str]:
    return [node["tag"] for node in _walk(tree)]


def test_zlosliwy_markdown_nie_trafia_do_dom_w_postaci_wykonywalnej() -> None:
    tree = _render(MALICIOUS)
    nodes = list(_walk(tree))
    assert len(nodes) > 20
    for node in nodes:
        assert node["tag"] in ALLOWED_TAGS, node
        assert node["attrs"] == {}, node  # żadnych atrybutów: ani onerror, ani href, ani src
        assert set(node["props"]) <= {"textContent"}, node  # nigdy innerHTML ani on*
    # Treść nie ginie: znaczniki z dokumentu są widoczne jako zwykły tekst.
    text = _text(tree)
    assert "<script>alert(1)</script>" in text
    assert '<img src=x onerror="alert(2)">' in text
    assert "<script>alert(15)</script>" in text
    assert "kliknij" in text
    # Adres odnośnika i obrazu nie jest nigdzie używany — zostaje najwyżej jako tekst.
    assert "javascript:alert(5)" not in text and "alert(13)" not in text


def test_podstawowe_bloki_markdown_sa_elementami_dom() -> None:
    tree = _render(
        "# Tytuł\n\nPierwszy akapit\nw dwóch wierszach z **grubym**, *pochylonym* i `kodem`.\n\n"
        "## Lista\n\n- raz\n- dwa\n\n1. jeden\n2. dwa\n\n> cytat\n\n---\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n```\nx = 1\n  y = 2\n```\n\nsnake_case_name i 2 * 3 * 4\n"
    )
    tags = _tags(tree)
    for tag in ("h1", "h2", "p", "ul", "ol", "li", "blockquote", "hr", "table", "th", "td", "pre"):
        assert tag in tags, tag
    assert tags.count("li") == 4 and tags.count("strong") == 1 and tags.count("em") == 1
    text = _text(tree)
    assert "Pierwszy akapit w dwóch wierszach" in text
    assert "x = 1\n  y = 2" in text  # blok kodu zachowuje wiersze i wcięcia
    assert "snake_case_name i 2 * 3 * 4" in text
    assert "**" not in text and "```" not in text


def test_naglowek_zachowuje_krzyzyk_w_tytule_i_wytrzymuje_dlugie_odstepy() -> None:
    gap = " " * 50_000  # dawne wyrażenie nagłówka miało tu koszt sześcienny
    tree = _render(
        "# C#\n\n## F# i C# ##\n\n### Tytuł   ###   \n\n#### #hasz # w środku\n\n"
        f"# a{gap}b\n\n"
        "| a | b |\n  | :--- | ---: |  \n| 1 | 2 |\n\n"
        f"| x |\n{gap}y\n"
    )
    titles = [_text(node) for node in _walk(tree) if node["tag"] in ("h1", "h2", "h3", "h4")]
    assert titles == ["C#", "F# i C#", "Tytuł", "#hasz # w środku", f"a{gap}b"]
    assert _tags(tree).count("table") == 1  # sama linia odstępów nie jest linią tabeli


def test_tabela_nie_dzieli_komorki_na_kresce_po_backslashu_ani_w_kodzie() -> None:
    tree = _render(
        "| x | y |\n|---|---|\n| a\\|b | `c|d` |\n| e | f\\|\n| C:\\tmp\\a | g\\\\| h\\\\\\|i |\n"
    )
    nodes = list(_walk(tree))
    assert [node["tag"] for node in nodes].count("table") == 1
    rows = [node for node in nodes if node["tag"] == "tr"]
    cells = [[_text(cell) for cell in row["children"]] for row in rows]
    # Końcowe „\|” to treść ostatniej komórki, nie zewnętrzna kreska wiersza.
    assert cells[:3] == [["x", "y"], ["a|b", "c|d"], ["e", "f|"]]
    # Para backslashy nie ucieka kreski („g\\|” kończy komórkę), trzy — tak; ścieżka bez zmian.
    assert cells[3:] == [["C:\\tmp\\a", "g\\\\", "h\\\\|i"]]
    assert [_text(node) for node in nodes if node["tag"] == "code"] == ["c|d"]
    assert "`" not in _text(tree)


def _rows(tree: dict[str, Any]) -> list[list[str]]:
    return [
        [_text(cell) for cell in node["children"]] for node in _walk(tree) if node["tag"] == "tr"
    ]


@pytest.mark.parametrize(
    "markdown",
    [
        "A | B\n---\n\nreszta\n",  # linia pozioma po akapicie z kreską
        "A | B\n- - -\n",
        "a\\|b\n---\n",
        "| a | b |\n|---|\n| 1 | 2 |\n",  # separator ma mniej komórek niż nagłówek
        "a | b\n|---|---|---|\n1 | 2\n",  # …albo więcej
        "| a | b |\n|---|x|\n",  # komórka separatora nie jest kreskami
    ],
    ids=["hr", "hr-ze-spacjami", "hr-po-ucieczce", "za-malo", "za-duzo", "nie-kreski"],
)
def test_linia_z_kreska_bez_pasujacego_separatora_nie_tworzy_tabeli(markdown: str) -> None:
    tree = _render(markdown)
    tags = _tags(tree)
    assert not {"table", "thead", "tbody", "tr", "th", "td"} & set(tags), tags
    first = markdown.splitlines()[0]
    assert first.replace("\\|", "|") in _text(tree).replace("\\|", "|")  # treść nie ginie
    if markdown.startswith(("A | B", "a\\|b")):
        assert tags.count("hr") == 1 and tags.count("p") >= 1


def test_tabela_wymaga_kreski_w_separatorze_i_zgodnej_liczby_komorek() -> None:
    tree = _render(
        "a | b\n--- | ---\n1 | 2\n\n"  # bez zewnętrznych kresek
        "| x |\n|---|\n| 3 |\n\n"  # jedna kolumna
        "| p\\|q | r |\n| :-- | --: |\n| `s|t` | u\\|\n\n"  # ucieczki liczą się jak w cells
        "A | B\n---\n"
    )
    assert _tags(tree).count("table") == 3 and _tags(tree).count("hr") == 1
    assert _rows(tree) == [
        ["a", "b"], ["1", "2"],
        ["x"], ["3"],
        ["p|q", "r"], ["s|t", "u|"],
    ]  # fmt: skip
    assert [_text(node) for node in _walk(tree) if node["tag"] == "p"] == ["A | B"]


def test_podglad_wytrzymuje_dlugie_i_niedomkniete_wejscie() -> None:
    tree = _render("**a " * 60_000 + "\n\n```\nniedomknięty <script>" + "\n" + "> " * 5_000 + "x")
    assert all(node["tag"] in ALLOWED_TAGS and not node["attrs"] for node in _walk(tree))
    assert "niedomknięty <script>" in _text(tree)


# ── prawdziwy app.mjs w Node: podgląd strumieniowy i odświeżanie listy ────────────────────

PREVIEW_LIMIT = 300_000
FULL_NOTE = "Podgląd uproszczony: bez obrazów i odnośników."
CUT_NOTE = "Pokazano początek dokumentu. Całość jest w pobranym pliku."
LOADING_NOTE = "Wczytywanie…"


def _app_run(scenario: str) -> dict[str, Any]:
    """Uruchamia ``app.mjs`` na atrapie przeglądarki (``pwa_app_dom.mjs``) w jednym scenariuszu."""
    if NODE is None:
        pytest.skip("test aplikacji wymaga programu node")
    done = subprocess.run(  # stałe polecenie, bez powłoki
        [NODE, str(APP_HARNESS), str(STATIC / "app.mjs"), scenario],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    # Kod 13 to obietnica, która nigdy się nie rozstrzygnęła (obsługa kliknięcia zawisła).
    assert done.returncode == 0, f"kod {done.returncode}: {done.stderr}"
    out: dict[str, Any] = json.loads(done.stdout)
    assert out.pop("rejections") == []  # żadnych nieobsłużonych błędów anulowania
    return out


def test_podglad_przerywa_odczyt_po_limicie_i_nie_pobiera_reszty() -> None:
    out = _app_run("limits")["long"]  # 100 porcji po 10 000 znaków
    # 30 porcji to dokładnie limit; 31. go przekracza i kończy odczyt (text() wziąłby 101).
    assert out["pulled"] == 31 and out["cancelled"] is True
    assert out["note"] == CUT_NOTE and out["length"] == PREVIEW_LIMIT


def test_podglad_nie_skraca_dokumentu_dokladnie_na_granicy() -> None:
    out = _app_run("limits")  # porcje po 7000 znaków: 43 porcje w obu przypadkach
    exact, over = out["exact"], out["over"]
    assert exact["note"] == FULL_NOTE and exact["length"] == PREVIEW_LIMIT
    assert exact["pulled"] == 44 and exact["cancelled"] is False  # doczytany do końca
    assert over["note"] == CUT_NOTE and over["length"] == PREVIEW_LIMIT
    assert over["pulled"] == 43 and over["cancelled"] is True


def test_podglad_sklada_znaki_utf8_podzielone_miedzy_porcje() -> None:
    out = _app_run("utf8")
    assert out["split"] == {"note": FULL_NOTE, "same": True}
    huge = out["huge"]  # 4 MB w jednej porcji
    assert huge["note"] == CUT_NOTE and huge["length"] == PREVIEW_LIMIT
    assert huge["intact"] is True and huge["pulled"] == 1 and huge["cancelled"] is True
    # Ogromna porcja nie jest dekodowana w całości: małe kawałki, tylko do limitu.
    assert huge["decodeMax"] <= 256 * 1024 and huge["decodeTotal"] < 1_000_000


@pytest.mark.parametrize("moment", ["reading", "waiting"])
def test_zamkniecie_podgladu_przerywa_pobieranie_bez_zmian_widoku(moment: str) -> None:
    out = _app_run("close")[moment]  # obsługa kliknięcia kończy się mimo milczenia serwera
    assert out["before"]["note"] == LOADING_NOTE and out["before"]["open"] is True
    assert out["aborted"] is True
    after = out["after"]
    assert after["open"] is False and after["text"] == "" and after["note"] == LOADING_NOTE
    assert after["service"].startswith("Usługa działa")  # bez błędu anulowania


def test_kolejny_podglad_przerywa_poprzedni_a_spoznione_close_nie_przerywa_nowego() -> None:
    out = _app_run("next")
    assert out["firstAborted"] is True and out["lateCloseAborted"] is False
    assert out["text"] == "drugi dokument" and out["note"] == FULL_NOTE
    assert out["open"] is True and out["service"].startswith("Usługa działa")


def test_lista_pobiera_30_najnowszych_a_tempo_odswiezania_wynika_z_health() -> None:
    out = _app_run("refresh")
    # Aktywne zadania są poza pobraną trzydziestką — wie o nich tylko /api/health.
    for entry in out["rounds"]:
        assert entry["urls"][:2] == ["/api/jobs?limit=30", "/api/health"]
    assert [entry["delay"] for entry in out["rounds"]] == [2000, 2000, 15000]
    counters = ["w kolejce: 0 · w toku: 1", "w kolejce: 1 · w toku: 0", "w kolejce: 0 · w toku: 0"]
    for entry, counter in zip(out["rounds"], counters, strict=True):
        assert counter in entry["service"]
    newest_first = [f"2026-01-01T00:00:{n}Z" for n in range(39, 9, -1)]
    assert out["order"] == newest_first
    # Pełna trzydziestka: informacja o obcięciu listy, ale bez zmyślonej liczby wszystkich zadań.
    assert out["hint"]["hidden"] is False
    assert re.findall(r"\d+", out["hint"]["text"]) == ["30"]
    assert out["few"] == {"hidden": True, "cards": 2}


def test_ostrzezenia_zakonczonego_zadania_sa_pokazywane_jako_tekst() -> None:
    out = _app_run("warnings")
    first, markup = out["texts"]

    def shown(*texts: str) -> list[dict[str, Any]]:
        items = [{"tag": "li", "text": text, "children": 0} for text in texts]
        return [{"tag": "ul", "items": items}]

    # Zadanie w toku, brak pola (starsza usługa) i pusta lista: bez listy ostrzeżeń.
    assert out["cards"] == [[], [], [], shown(first, markup)]
    # Znaczniki i Markdown z ostrzeżenia zostają zwykłym tekstem — bez elementów potomnych.
    assert "<img" in markup and "javascript:" in markup
    assert out["finished"] == shown(first)  # po zakończeniu zadania karta pokazuje ostrzeżenie
    assert out["service"].startswith("Usługa działa")


def test_spoznione_401_wysylki_po_zmianie_tokenu_ponawia_ja_bez_ponownego_pytania() -> None:
    out = _app_run("token")  # scenariusz nie czeka na obsługę wysyłki, więc nie zawisa
    # 401 bez tokenu otwiera okno; o nowy token prosi potem odświeżenie, nie wysyłka.
    assert out["first"] == {"open": True, "prompts": 1, "message": ""}
    second = out["second"]
    assert second["open"] is True and second["prompts"] == 2
    assert second["message"].startswith("Token nie został przyjęty")
    assert out["typed"] == [True, True]
    # Spóźnione 401 dotyczy starego tokenu: bez trzeciego okna, od razu ponowienie z nowym
    # nagłówkiem, tym samym plikiem i tymi samymi parametrami.
    assert out["end"]["open"] is False and out["end"]["prompts"] == 2
    url = "/api/jobs?format=md&engine=docling&lang=pol%2Beng"
    attempts = [(None, 401), ("Bearer stary", 401), ("Bearer nowy", 201)]
    assert out["uploads"] == [
        {"url": url, "auth": auth, "file": "skan.pdf", "status": status}
        for auth, status in attempts
    ]
    assert out["form"] == "Dodano do kolejki." and out["sendOff"] is False


def test_format_pdf_wybrany_przed_health_wraca_do_md_gdy_usluga_go_nie_oferuje() -> None:
    out = _app_run("format")
    hint = "Podpowiedź silnika"
    md = {"format": "md", "engineOff": False, "hint": hint}
    before = out["before"]  # PDF wybrany, zanim health zgłosił jego brak
    assert before["format"] == "pdf" and before["engineOff"] is True
    assert "OCRmyPDF" in before["hint"]
    assert out["pdf"] == {"disabled": True, "text": "pdf — niedostępny"}
    # Niedostępny format nie zostaje wybrany: wraca Markdown, a z nim wybór silnika i podpowiedź.
    assert out["after"] == md
    # Dostępny wybór przeżywa odświeżenie — także PDF, gdy usługa znów go oferuje.
    assert out["kept"] == [md | {"format": "zip"}, before]


# ── engine=auto ───────────────────────────────────────────────────────────────────────────


def _engines(**available: bool) -> list[FakeEngine]:
    """Atrapy: lekki silnik bez OCR, Docling z OCR i silnik serwerowy (endpoint)."""
    return [
        FakeEngine("PyMuPDF4LLM", available=available.get("pymupdf", True)),
        FakeEngine("Docling", supports_ocr=True, available=available.get("docling", True)),
        FakeEngine("VLM Endpoint", supports_ocr=True),
        FakeEngine("PaddleOCR-VL", supports_ocr=True),
        FakeEngine("LiteParse", supports_ocr=True),
        FakeEngine("Marker", supports_ocr=True),
    ]


def _auto(client: Client, content: bytes, query: str = "") -> Any:
    return client.post(f"/api/jobs?engine=auto{query}", content=content)


def test_auto_wybiera_lekki_silnik_dla_pdf_z_tekstem(tmp_path: Path) -> None:
    pytest.importorskip("pymupdf")
    client, store, _ = _app(tmp_path, *_engines())
    response = _auto(client, TEXT_PDF)
    assert response.status_code == 201, response.text
    assert response.json()["engine"] == "pymupdf4llm"
    assert store.list()[0].options == {"format": "md", "engine": "pymupdf4llm"}


@pytest.mark.parametrize("content", [SCAN_PDF, PNG, JPG], ids=["skan", "png", "jpg"])
def test_auto_wybiera_ocr_dla_skanow_i_zdjec(tmp_path: Path, content: bytes) -> None:
    client, _, _ = _app(tmp_path, *_engines())
    response = _auto(client, content, "&format=zip&lang=pol")
    assert response.status_code == 201, response.text
    assert response.json()["engine"] == "docling"


def test_auto_dla_pdf_mieszanego_wybiera_ocr(tmp_path: Path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    mixed = pymupdf.open(stream=TEXT_PDF, filetype="pdf")
    mixed.new_page()  # strona bez tekstu
    client, _, _ = _app(tmp_path, *_engines())
    assert _auto(client, mixed.tobytes()).json()["engine"] == "docling"


def _scan_with_footer(pymupdf: Any) -> bytes:
    """Skan, którego jedynym tekstem jest numer strony dopisany na dole."""
    with pymupdf.open(stream=SCAN_PDF, filetype="pdf") as scan:
        for number, page in enumerate(scan, start=1):
            page.insert_text((page.rect.width / 2, page.rect.height - 20), str(number), fontsize=9)
        content: bytes = scan.tobytes()
    with pymupdf.open(stream=content, filetype="pdf") as pages:
        texts = [page.get_text().strip() for page in pages]
    assert texts and texts == [str(number) for number in range(1, len(texts) + 1)]
    return content


def _detected(tmp_path: Path, content: bytes) -> dict[str, Any]:
    """Wynik detektora wprost, bez usługi: ``unknown`` też dałby w ``auto`` wybór OCR."""
    path = tmp_path / "wprost.pdf"
    path.write_bytes(content)
    return detect_pdf_type(str(path))


Box = tuple[int, int, int, int]
PAGE_BOX: Box = (0, 0, 600, 800)
PAGE_NUMBER = ((300, 780), "1")
LONG_FOOTER = ((40, 780), "1234567890" * 12)  # 120 znaków bez spacji, w jednym wierszu
# Ta sama stopka dla strony obróconej o 180°: współrzędne treści są sprzed obrotu, więc dół
# wyświetlanej strony to ich góra, a tekst jest wstawiany do góry nogami.
LONG_FOOTER_180 = ((560, 20), LONG_FOOTER[1])


def _page_pdf(
    pymupdf: Any,
    images: list[Box],
    texts: list[tuple[tuple[int, int], str]],
    rotation: int = 0,
) -> bytes:
    """Prawdziwy PDF w pamięci: strona 600 x 800 z rozciągniętymi obrazami i podanym tekstem."""
    assert rotation in (0, 180)
    with pymupdf.open() as doc:
        page = doc.new_page(width=PAGE_BOX[2], height=PAGE_BOX[3])
        for shade, box in enumerate(images, start=1):  # różne obrazy, nie kopie jednego
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8))
            pixmap.clear_with(60 * shade)
            page.insert_image(pymupdf.Rect(*box), pixmap=pixmap, keep_proportion=False)
        for point, text in texts:
            page.insert_text(point, text, fontsize=7, rotate=rotation)
        if rotation:
            page.set_rotation(rotation)
        content: bytes = doc.tobytes()
    with pymupdf.open(stream=content, filetype="pdf") as doc:
        (page,) = doc
        assert (page.rect.width, page.rect.height, page.rotation) == (*PAGE_BOX[2:], rotation)
        assert page.get_text().split() == " ".join(text for _, text in texts).split()
        boxes = [tuple(round(value) for value in info["bbox"]) for info in page.get_image_info()]
        assert sorted(boxes) == sorted(images)
        if rotation:
            blocks = [block for block in page.get_text("blocks") if block[6] == 0]
            assert blocks and all(block[3] <= 0.1 * page.rect.height for block in blocks)
    return content


FOOTER_SCANS = [
    pytest.param(_scan_with_footer, id="prawdziwy-skan"),
    # Dwa rozłączne pasy po 40% strony; jedynym tekstem jest numer strony.
    pytest.param(
        lambda pymupdf: _page_pdf(pymupdf, [(0, 0, 600, 320), (0, 400, 600, 720)], [PAGE_NUMBER]),
        id="dwa-pasy",
    ),
    # Obraz na całą stronę; jedynym tekstem jest długa stopka (ponad 100 znaków).
    pytest.param(lambda pymupdf: _page_pdf(pymupdf, [PAGE_BOX], [LONG_FOOTER]), id="dluga-stopka"),
    pytest.param(
        lambda pymupdf: _page_pdf(pymupdf, [PAGE_BOX], [LONG_FOOTER_180], rotation=180),
        id="dluga-stopka-180",
    ),
]


@pytest.mark.parametrize("make", FOOTER_SCANS)
def test_detektor_uznaje_skan_z_sama_stopka_za_skan_a_nie_za_blad(
    tmp_path: Path, make: Callable[[Any], bytes]
) -> None:
    content = make(pytest.importorskip("pymupdf"))
    result = _detected(tmp_path, content)
    assert result["reason"] == "" and result["pages"] > 0
    assert (result["type"], result["text_pages"]) == ("scanned", 0)
    assert result["scan_pages"] == result["pages"]


@pytest.mark.parametrize("make", FOOTER_SCANS)
def test_auto_dla_skanu_z_sama_stopka_wybiera_ocr(
    tmp_path: Path, make: Callable[[Any], bytes]
) -> None:
    content = make(pytest.importorskip("pymupdf"))
    client, store, _ = _app(tmp_path, *_engines())
    response = _auto(client, content)
    assert response.status_code == 201, response.text
    assert response.json()["engine"] == "docling"
    assert [job.options["engine"] for job in store.list()] == ["docling"]


@pytest.mark.parametrize("make", FOOTER_SCANS)
def test_auto_dla_skanu_z_sama_stopka_bez_ocr_odmawia(
    tmp_path: Path, make: Callable[[Any], bytes]
) -> None:
    content = make(pytest.importorskip("pymupdf"))
    client, store, root = _app(tmp_path, *_engines(docling=False))
    response = _auto(client, content)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "auto_unavailable"
    assert store.list() == []
    assert [path for path in (root / "uploads").rglob("*") if path.is_file()] == []


OCR_LINE = "Tresc skanu odczytana przez OCR"
LAYER_LINES = [f"Pelna warstwa tekstowa drugiej strony, wiersz {n} bez zmian." for n in (1, 2, 3)]
SHORT_TITLE = "Zalacznik nr 2"  # kilkanaście znaków poza stopką: dla detektora nadal skan


def _raster(pymupdf: Any, texts: list[tuple[tuple[int, int], str]]) -> Any:
    """Obraz strony z widocznymi wierszami: rasteryzacja PyMuPDF, bez modeli."""
    with pymupdf.open() as drawn:
        sheet = drawn.new_page(width=PAGE_BOX[2], height=PAGE_BOX[3])
        for point, text in texts:
            sheet.insert_text(point, text, fontsize=7)
        pixmap = sheet.get_pixmap(colorspace=pymupdf.csGRAY)  # szary: mały plik
    assert len(set(pixmap.samples)) > 1  # wiersze są na obrazie
    return pixmap


def _hidden_footer_scan(pymupdf: Any, lines: list[str]) -> bytes:
    """Strona 1: skan z samą niewidoczną stopką; strona 2: skan z niewidocznymi wierszami.

    Obraz każdej strony pokazuje jej treść: pierwszej ``OCR_LINE`` i numer, drugiej wiersze.
    """
    layer = [((72, 200 + 40 * row), line) for row, line in enumerate(lines)]
    scans = [
        ([((72, 100), OCR_LINE), PAGE_NUMBER], [PAGE_NUMBER]),
        (layer, layer),
    ]
    with pymupdf.open() as doc:
        for drawn, hidden in scans:
            page = doc.new_page(width=PAGE_BOX[2], height=PAGE_BOX[3])
            page.insert_image(
                pymupdf.Rect(*PAGE_BOX), pixmap=_raster(pymupdf, drawn), keep_proportion=False
            )
            for point, text in hidden:
                page.insert_text(point, text, fontsize=7, render_mode=3)  # tekst niewidoczny
        content: bytes = doc.tobytes()
    return content


@pytest.mark.parametrize(
    ("lines", "detected_as"),
    [
        (LAYER_LINES, ("mixed", 1, 1)),
        # Krótki poprawny tytuł poza stopką: strona liczy się jak skan, ale OCR jej nie dotyczy.
        ([SHORT_TITLE], ("scanned", 2, 0)),
    ],
    ids=["pelna-warstwa", "krotki-tytul"],
)
def test_auto_dla_skanu_z_niewidoczna_stopka_oddaje_tresc_z_ocr_a_nie_sama_stopke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lines: list[str],
    detected_as: tuple[str, int, int],
) -> None:
    """POST auto → wykonawca → GET result prawdziwym adapterem PyMuPDF4LLM, z atrapą OCR.

    Obie strony mają początkowo tylko tekst niewidoczny, więc PyMuPDF 2.2 w ``SELECT_KEEP_OLD``
    nie rozpoznałby żadnej: atrapa ``to_markdown`` oddaje sam tekst kolejnych stron. Brak
    drugiego OCR tej samej strony sprawdza ``test_pymupdf4llm_engine``.
    """
    pymupdf = pytest.importorskip("pymupdf")
    ocr_modes = pytest.importorskip("pymupdf4llm.ocr")
    pytest.importorskip("pymupdf4llm.ocr.analyze_page")
    engine = PyMuPDF4LLMEngine()
    if not engine.is_available():
        pytest.skip("PyMuPDF >= 2.2 nie jest zainstalowany")
    content = _hidden_footer_scan(pymupdf, lines)
    detected = _detected(tmp_path, content)
    assert (detected["type"], detected["scan_pages"], detected["text_pages"]) == detected_as

    ocr_calls: list[tuple[int, int, object, object, object]] = []

    def exec_ocr(page: Any, dpi: int = 0, language: object = None, **rest: object) -> None:
        ocr_calls.append((page.number, page.rotation, dpi, language, rest.get("keep_ocr_text")))
        page.add_redact_annot(page.rect)  # jak RapidOCR: stara warstwa znika, wchodzi nowa
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
        page.insert_text((72, 100), OCR_LINE, fontsize=11)

    def to_markdown(doc: Any, **options: Any) -> str:
        assert options["use_ocr"] is ocr_modes.OCRMode.SELECT_KEEP_OLD
        return "\n\n".join(page.get_text().strip() for page in doc) + "\n"

    monkeypatch.setattr(PyMuPDF4LLMEngine, "supports_ocr", property(lambda self: True))
    monkeypatch.setitem(
        sys.modules, "pymupdf4llm.ocr.rapidocr_api", SimpleNamespace(exec_ocr=exec_ocr)
    )
    monkeypatch.setattr(pymupdf.Document, "to_markdown", to_markdown, raising=False)

    root = tmp_path / "dane"
    store = JobStore(root / "jobs.sqlite3")
    runner = ResultRunner(
        ConversionRunner(
            root / "results",
            engines=lambda: [engine],
            default_engine="pymupdf4llm",
            default_lang="pol+eng",
        ),
        root / "uploads",
    )
    client = Client(create_app(store, runner, allowed_hosts=[HOST], max_upload_bytes=2**21))

    response = _auto(client, content)
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["engine"] == "pymupdf4llm"
    with Worker(store, runner, engine_of=runner.engine_key) as worker:
        finished = worker.run_once()
    assert finished is not None and finished.state is JobState.DONE, finished

    result = client.get(f"/api/jobs/{job['id']}/result")
    assert result.status_code == 200
    text = " ".join(result.text.split())
    assert OCR_LINE in text, text  # treść skanu, nie sama stopka
    assert text.count(OCR_LINE) == 1
    # Tylko strona ze stopką, raz, po zdjęciu obrotu, z ustawieniami biblioteki.
    assert ocr_calls == [(0, 0, 150, "eng", False)]
    # Niewidoczna warstwa drugiej strony — pełna albo sam krótki tytuł — zostaje nietknięta
    # i po treści pierwszej.
    for line in lines:
        assert text.count(line) == 1, text
    assert text.index(OCR_LINE) < text.index(lines[0])


@pytest.mark.parametrize(
    ("images", "texts"),
    [
        # Suma pól 60% strony, ale obrazy się nakładają: razem zakrywają 35%.
        ([(0, 0, 600, 240), (0, 40, 600, 280)], [PAGE_NUMBER]),
        # Ta sama długa stopka na tle obrazu, lecz tekst jest też w środku strony.
        ([PAGE_BOX], [((72, 400), "Tekst w srodku strony"), LONG_FOOTER]),
    ],
    ids=["nakladajace-sie-obrazy", "tekst-w-srodku"],
)
def test_detektor_nie_uznaje_za_skan_strony_z_malym_pokryciem_lub_tekstem_w_srodku(
    tmp_path: Path, images: list[Box], texts: list[tuple[tuple[int, int], str]]
) -> None:
    content = _page_pdf(pytest.importorskip("pymupdf"), images, texts)
    result = _detected(tmp_path, content)
    assert (result["type"], result["reason"]) == ("native", "")
    assert (result["pages"], result["text_pages"], result["scan_pages"]) == (1, 1, 0)


@pytest.mark.parametrize("logo", [False, True], ids=["sam-tekst", "male-logo"])
def test_auto_dla_krotkiego_pdf_tekstowego_bez_ocr_wybiera_lekki_silnik(
    tmp_path: Path, logo: bool
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as short:
        page = short.new_page()
        page.insert_text((72, 72), "Ala")  # kilka znaków
        if logo:  # mały obrazek nie robi ze strony skanu
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 16))
            pixmap.clear_with(128)
            page.insert_image(pymupdf.Rect(72, 100, 120, 148), pixmap=pixmap)
        assert page.get_text().strip() == "Ala" and bool(page.get_images()) is logo
        content: bytes = short.tobytes()
    detected = _detected(tmp_path, content)
    assert (detected["type"], detected["reason"]) == ("native", "")
    client, store, _ = _app(tmp_path, *_engines(docling=False))
    response = _auto(client, content)
    assert response.status_code == 201, response.text
    assert response.json()["engine"] == "pymupdf4llm"
    assert [job.options["engine"] for job in store.list()] == ["pymupdf4llm"]


def test_auto_wykrywa_typ_w_osobnym_procesie_z_limitem_czasu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pymupdf")
    calls: list[list[str]] = []
    real_run = subprocess.run

    def run(command: list[str], **kwargs: Any) -> Any:
        calls.append(command)
        assert kwargs.get("shell", False) is False and kwargs["timeout"] > 0
        assert not [name for name in kwargs["env"] if name.startswith("PDF2MD_SERVE_")]
        return real_run(command, **kwargs)

    def in_process(path: str) -> dict[str, Any]:
        raise AssertionError("PyMuPDF nie może być wołany w procesie serwera")

    monkeypatch.setenv("PDF2MD_SERVE_TOKEN", secrets.token_urlsafe())
    monkeypatch.setattr(auto_module.subprocess, "run", run)
    monkeypatch.setattr("pdf2md.detection.pdf_type.detect_pdf_type", in_process)
    client, _, root = _app(tmp_path, *_engines())
    assert _auto(client, TEXT_PDF).json()["engine"] == "pymupdf4llm"
    assert len(calls) == 1 and calls[0][0] == sys.executable
    assert Path(calls[0][-1]).parent.parent == root / "uploads"
    # Obraz nie wymaga detekcji — żadnego procesu.
    assert _auto(client, PNG).status_code == 201 and len(calls) == 1


def test_auto_po_przekroczeniu_limitu_czasu_detekcji_wybiera_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auto_module, "DETECT_TIMEOUT_S", 0.3)
    monkeypatch.setattr(auto_module, "_CHILD", "import time; time.sleep(60)")
    client, _, _ = _app(tmp_path, *_engines())
    assert _auto(client, TEXT_PDF).json()["engine"] == "docling"


def test_auto_po_bledzie_detekcji_wybiera_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auto_module, "_CHILD", "print('\"native\"'); raise SystemExit(3)")
    client, _, _ = _app(tmp_path, *_engines())
    assert _auto(client, TEXT_PDF).json()["engine"] == "docling"
    monkeypatch.setattr(auto_module, "_CHILD", "print('cokolwiek')")
    assert _auto(client, TEXT_PDF).json()["engine"] == "docling"


def test_auto_nigdy_nie_wybiera_endpointu_i_sprzata_plik(tmp_path: Path) -> None:
    # Jedyne dostępne silniki z OCR to serwerowe, LiteParse i Marker — auto ich nie bierze.
    client, store, root = _app(tmp_path, *_engines(docling=False))
    response = _auto(client, SCAN_PDF)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "auto_unavailable"
    assert store.list() == []
    assert [path for path in (root / "uploads").rglob("*") if path.is_file()] == []
    # Jawny wybór działa jak w E15.
    assert client.post("/api/jobs?engine=vlm-endpoint", content=SCAN_PDF).status_code == 201


def _docling(monkeypatch: pytest.MonkeyPatch, pipeline: str) -> DoclingEngine:
    """Prawdziwy adapter Docling: „zainstalowany”, z podstawioną konfiguracją pipeline'u."""
    settings = SimpleNamespace(docling_ocr_engine="auto", docling_pipeline=pipeline)
    monkeypatch.setattr(docling_engine, "get_settings", lambda: settings)
    monkeypatch.setattr(DoclingEngine, "is_available", lambda self: True)
    return DoclingEngine()


def _ocr_flags(client: Client) -> dict[str, bool]:
    return {row["key"]: row["ocr"] for row in client.get("/api/engines").json()}


@pytest.mark.parametrize("content", [SCAN_PDF, PNG], ids=["skan", "png"])
def test_auto_wybiera_doclinga_ze_standardowym_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    docling = _docling(monkeypatch, "standard")
    assert docling.supports_ocr is True and docling.ocr_enabled is True
    mineru = FakeEngine("MinerU", supports_ocr=True)
    client, _, _ = _app(tmp_path, FakeEngine("PyMuPDF4LLM"), docling, mineru)
    assert _auto(client, content).json()["engine"] == "docling"
    assert _ocr_flags(client)["docling"] is True


@pytest.mark.parametrize("content", [SCAN_PDF, PNG], ids=["skan", "png"])
def test_auto_pomija_doclinga_z_pipeline_vlm_dla_skanow_i_obrazow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    docling = _docling(monkeypatch, "vlm")  # pipeline VLM nie używa OCR
    assert docling.supports_ocr is True and docling.ocr_enabled is False
    mineru = FakeEngine("MinerU", supports_ocr=True)
    client, store, _ = _app(tmp_path, FakeEngine("PyMuPDF4LLM"), docling, mineru)
    response = _auto(client, content)
    assert response.status_code == 201, response.text
    assert response.json()["engine"] == "mineru"  # kolejny silnik z OCR
    flags = _ocr_flags(client)
    assert flags["docling"] is False and flags["mineru"] is True
    assert flags["pymupdf4llm"] is False
    # Jawny wybór Doclinga działa jak dotąd.
    explicit = client.post("/api/jobs?engine=docling", content=content)
    assert explicit.status_code == 201 and explicit.json()["engine"] == "docling"
    assert [job.options["engine"] for job in store.list()] == ["mineru", "docling"]


def test_auto_bez_innego_ocr_niz_docling_vlm_odmawia(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engines = (
        FakeEngine("PyMuPDF4LLM"),
        _docling(monkeypatch, "vlm"),
        FakeEngine("MinerU", supports_ocr=True, available=False),
    )
    client, store, root = _app(tmp_path, *engines)
    response = _auto(client, SCAN_PDF)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "auto_unavailable"
    assert store.list() == []
    assert [path for path in (root / "uploads").rglob("*") if path.is_file()] == []


def test_blad_sondy_ocr_jednego_silnika_nie_psuje_doboru(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docling = _docling(monkeypatch, "zepsute")  # błąd konfiguracji: ocr_enabled zgłasza wyjątek
    with pytest.raises(ValueError, match="docling_pipeline"):
        _ = docling.ocr_enabled
    light = FakeEngine("PyMuPDF4LLM")
    light.ocr_enabled = True  # type: ignore[attr-defined]  # nie znosi supports_ocr = False
    client, _, _ = _app(tmp_path, light, docling, FakeEngine("MinerU", supports_ocr=True))
    response = _auto(client, PNG)
    assert response.status_code == 201, response.text
    assert response.json()["engine"] == "mineru"  # rezerwowy silnik z OCR
    rows = {row["key"]: row for row in client.get("/api/engines").json()}
    assert (rows["docling"]["available"], rows["docling"]["ocr"]) == (False, False)
    assert (rows["mineru"]["available"], rows["mineru"]["ocr"]) == (True, True)
    assert rows["pymupdf4llm"]["ocr"] is False


def test_do_ocr_nie_jest_opcja_zadania(tmp_path: Path) -> None:
    client, store, root = _app(tmp_path, *_engines())
    # Opcje silnika (np. do_ocr Doclinga) nie przechodzą ani przez API, ani przez wykonanie.
    response = client.post("/api/jobs?engine=docling&do_ocr=false", content=SCAN_PDF)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unknown_option"
    assert store.list() == []
    conversion = ConversionRunner(root / "results")
    with pytest.raises(ValueError, match="do_ocr"):
        conversion.validate_options({"engine": "docling", "do_ocr": False})


def test_auto_nie_sprawdza_dostepnosci_silnikow_spoza_swojej_listy(tmp_path: Path) -> None:
    probes: list[str] = []

    class Probed(FakeEngine):
        def is_available(self) -> bool:
            probes.append(self.name)  # wyjątek zostałby połknięty przy opisie silników
            return True

    engines = [*_engines()[:2], Probed("VLM Endpoint", supports_ocr=True)]
    client, _, _ = _app(tmp_path, *engines)
    assert _auto(client, PNG).json()["engine"] == "docling"
    assert probes == []  # auto nie sonduje serwera modelu


def test_auto_szanuje_liste_dozwolonych_silnikow(tmp_path: Path) -> None:
    root = tmp_path / "dane"
    conversion = ConversionRunner(
        root / "results", engines=_engines, allowed_engines=["pymupdf4llm", "vlm-endpoint"]
    )
    app = create_app(
        JobStore(root / "jobs.sqlite3"),
        ResultRunner(conversion, root / "uploads"),
        allowed_hosts=[HOST],
    )
    assert _auto(Client(app), PNG).json()["detail"]["code"] == "auto_unavailable"


def test_auto_tylko_lokalne_silniki_z_katalogu() -> None:
    catalog = {str(item["key"]): item for item in ENGINE_CATALOG}
    assert auto_module.AUTO_ENGINES
    for key in auto_module.AUTO_ENGINES:
        assert not catalog[key].get("server_backed"), key
        assert key not in ("scan-pipeline", "vlm-endpoint", "paddleocr-vl")


def test_auto_jest_sprawdzane_przed_odbiorem_pliku(tmp_path: Path) -> None:
    client, store, root = _app(tmp_path, *_engines())
    assert _auto(client, PDF, "&format=pdf").status_code == 400  # pdf nie przyjmuje silnika
    assert _auto(client, b"to nie jest plik PDF").status_code == 415
    assert client.post("/api/jobs?engine=AUTO", content=PDF).status_code == 400
    assert store.list() == [] and not list((root / "uploads").rglob("*.pdf"))
