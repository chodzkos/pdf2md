// Atrapa przeglądarki dla testów prawdziwego app.mjs (E16) — bez pakietów npm.
// Użycie: node pwa_app_dom.mjs <ścieżka do app.mjs> <scenariusz>. Wypisuje JSON z tym, co
// aplikacja zrobiła; ocenę robi test w Pythonie. Response, strumienie, AbortController
// i TextDecoder są prawdziwe (z Node); atrapami są tylko DOM, zegar, fetch i XMLHttpRequest.
import { pathToFileURL } from "node:url";

const [appPath, scenario] = process.argv.slice(2);
const encoder = new TextEncoder();
const settle = () => new Promise((resolve) => setImmediate(resolve));
const start = () => import(pathToFileURL(appPath).href);

// ── DOM: tylko operacje używane przez app.mjs i markdown.mjs ────────────────────────────

const classList = { add() {}, remove() {}, toggle() {} }; // wygląd nie jest sprawdzany

class Node {
  constructor(tag) {
    Object.assign(this, { tagName: tag, children: [], parentNode: null, dataset: {} });
    Object.assign(this, { listeners: {}, classList, textContent: "", open: false });
  }
  get firstChild() { return this.children[0] ?? null; }
  get nextSibling() {
    const siblings = this.parentNode.children;
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  get childElementCount() { return this.children.length; }
  get text() { return this.textContent + this.children.map((child) => child.text).join(""); }
  insertBefore(node, before) {
    for (const item of node.tagName === "#fragment" ? [...node.children] : [node]) {
      item.remove();
      const at = before ? this.children.indexOf(before) : this.children.length;
      this.children.splice(at, 0, item);
      item.parentNode = this;
    }
    return node;
  }
  appendChild(node) { return this.insertBefore(node, null); }
  append(...nodes) { nodes.forEach((node) => this.appendChild(node)); }
  remove() {
    const siblings = this.parentNode?.children ?? [];
    if (siblings.includes(this)) siblings.splice(siblings.indexOf(this), 1);
    this.parentNode = null;
  }
  contains(node) { return node === this || this.children.some((child) => child.contains(node)); }
  replaceWith(node) {
    this.parentNode?.insertBefore(node, this);
    this.remove();
  }
  replaceChildren(...nodes) {
    [...this.children].forEach((child) => child.remove());
    this.append(...nodes);
  }
  addEventListener(type, listener) { this.listeners[type] = listener; }
  showModal() {
    this.open = true;
    this.shown = (this.shown ?? 0) + 1; // ile razy okno otwarto
  }
  close() {
    this.open = false;
    this.listeners.close?.(); // tu od razu; spóźnione zdarzenie wywołuje scenariusz „next”
  }
}

const elements = new Map();
const ui = (id) => elements.get(id) ?? elements.set(id, new Node(id)).get(id);
globalThis.document = {
  hidden: false,
  getElementById: ui,
  createElement: (tag) => new Node(tag),
  createTextNode: (value) => Object.assign(new Node("#text"), { textContent: String(value) }),
  createDocumentFragment: () => new Node("#fragment"),
  addEventListener() {},
};
ui("format").options = ["md", "zip", "pdf"].map((value) =>
  Object.assign(new Node("option"), { value, textContent: value }),
);
const ENGINE_HINT = "Podpowiedź silnika";
Object.assign(ui("format"), { value: "md" });
Object.assign(ui("engine"), { value: "auto" });
Object.assign(ui("lang"), { value: "" });
ui("engine-hint").textContent = ENGINE_HINT;
globalThis.window = { addEventListener() {} };
Object.defineProperty(globalThis, "navigator", { value: {}, configurable: true });

// Zegar aplikacji tylko zapisuje; scenariusz sam uruchamia zaplanowane odświeżenie.
const timers = [];
globalThis.setTimeout = (callback, delay) => timers.push({ callback, delay });
globalThis.clearTimeout = () => {};

// ── sieć ────────────────────────────────────────────────────────────────────────────────

const out = { rejections: [] };
process.on("unhandledRejection", (reason) => void out.rejections.push(String(reason)));

const decoded = { max: 0, total: 0 }; // ile bajtów aplikacja dekoduje naraz i łącznie
globalThis.TextDecoder = class extends TextDecoder {
  decode(input, options) {
    decoded.max = Math.max(decoded.max, input?.byteLength ?? 0);
    decoded.total += input?.byteLength ?? 0;
    return super.decode(input, options);
  }
};

const jobId = (n) => n.toString(16).padStart(32, "0");
const job = (n) => (
  { id: jobId(n), state: "done", format: "md", created_at: `2026-01-01T00:00:${n}Z`, results: ["md"] }
);
const server = { jobs: [], health: { queued: 0, running: 0, formats: {} }, results: new Map() };
Object.assign(server, { token: null, hold: false }); // wymagany token; wstrzymanie odpowiedzi XHR
const authorized = (header) => !server.token || header === `Bearer ${server.token}`;
const urls = [];
const signals = []; // sygnały przerwania kolejnych żądań podglądu
globalThis.fetch = async (url, { signal, headers } = {}) => {
  urls.push(url);
  if (!authorized(headers?.Authorization)) return new Response(null, { status: 401 });
  const [, , section, id] = new URL(url, "http://pdf2md.test").pathname.split("/");
  if (!server.results.has(id)) return new Response(JSON.stringify(server[section] ?? []));
  signals.push(signal);
  return server.results.get(id)(signal);
};

// Wysyłka pliku: żądanie jest zapisywane, a odpowiedź (201 albo 401 według tokenu serwera)
// przychodzi od razu; przy `server.hold` dopiero wtedy, gdy scenariusz wywoła `reply`.
const uploads = [];
globalThis.XMLHttpRequest = class {
  upload = {};
  headers = {};
  open(method, url) { Object.assign(this, { method, url }); }
  setRequestHeader(name, value) { this.headers[name] = value; }
  send(body) {
    this.body = body;
    uploads.push(this);
    if (!server.hold) this.reply(authorized(this.headers.Authorization) ? 201 : 401);
  }
  reply(status) {
    Object.assign(this, { status, response: status === 201 ? job(1) : { detail: {} } });
    queueMicrotask(() => this.onload());
  }
};
const sent = () =>
  uploads.map(({ url, headers, body, status }) => (
    { url, auth: headers.Authorization ?? null, file: body.name, status: status ?? null }
  ));

// Odpowiedź ze strumieniem czytanym na żądanie (bez bufora): `watch.pulled` liczy porcje,
// o które klient poprosił, `cancelled` — anulowanie odczytu. Od porcji `hangAt` serwer
// milczy. Przerwanie żądania psuje strumień jak w fetch.
function streamed(chunks, watch, signal, hangAt = Infinity) {
  Object.assign(watch, { pulled: 0, cancelled: false });
  let control;
  const source = {
    start: (controller) => void (control = controller),
    pull(controller) {
      watch.pulled += 1;
      if (watch.pulled > hangAt) return new Promise(() => {});
      if (watch.pulled > chunks.length) return controller.close();
      controller.enqueue(chunks[watch.pulled - 1]);
    },
    cancel: () => void (watch.cancelled = true),
  };
  signal?.addEventListener("abort", () => control.error(signal.reason));
  return new Response(new ReadableStream(source, { highWaterMark: 0 }));
}

// Żądanie bez odpowiedzi aż do `gate.release()`; przerwanie odrzuca je jak fetch.
const deferred = (gate, signal) =>
  new Promise((resolve, reject) => {
    gate.release = resolve;
    signal?.addEventListener("abort", () => reject(signal.reason));
  });

const chunksOf = (text, size) => {
  const bytes = encoder.encode(text);
  const count = Math.ceil(bytes.length / size);
  return Array.from({ length: count }, (_, i) => bytes.subarray(i * size, (i + 1) * size));
};
const serve = (n, chunks, watch, hangAt) =>
  server.results.set(jobId(n), (signal) => streamed(chunks, watch, signal, hangAt));

// ── aplikacja ───────────────────────────────────────────────────────────────────────────

// Kliknięcie „Podgląd”; zwraca obietnicę obsługi kliknięcia.
const preview = (n) => {
  const button = { dataset: { action: "preview", id: jobId(n) } };
  return ui("jobs").listeners.click({ target: { closest: () => button } });
};
const view = () => ({
  note: ui("preview-note").textContent,
  text: ui("preview-body").text,
  open: ui("preview").open,
  service: ui("service").textContent, // tu aplikacja pokazałaby błąd obsługi kliknięcia
});
// Cały podgląd zadania `n`: notatka, długość i treść; okno zostaje zamknięte.
async function shown(n) {
  await preview(n);
  await settle();
  const { note, text } = view();
  ui("preview").close();
  return { note, length: text.length, text };
}

// Wybór pliku i „Wyślij”. Na koniec obsługi nikt nie czeka (patrz scenariusz „token”).
const send = (file, lang) => {
  ui("lang").value = lang;
  ui("file").listeners.change({ target: { files: [file] } });
  void ui("upload").listeners.submit({ preventDefault() {} });
};
// Użytkownik wpisuje token w otwartym oknie; bez okna nie ma gdzie (zwraca false).
const typeToken = (value) => {
  if (!ui("token-dialog").open) return false;
  ui("token").value = value;
  ui("token-form").listeners.submit({ preventDefault() {} });
  return true;
};
const tokenDialog = () => ({
  open: ui("token-dialog").open,
  prompts: ui("token-dialog").shown ?? 0,
  message: ui("token-message").textContent,
});
// Zmiana formatu przez użytkownika i stan zależnych od niej pól formularza.
const pick = (format) => {
  ui("format").value = format;
  ui("format").listeners.change({ target: ui("format") });
};
const formatView = () => ({
  format: ui("format").value,
  engineOff: Boolean(ui("engine").disabled),
  hint: ui("engine-hint").textContent,
});

const LIMIT = 300_000;
const scenarios = {
  // Jedna wysyłka, trzy próby: 401 bez tokenu prosi o token; odpowiedź na próbę ze starym
  // tokenem jest wstrzymana, a w tym czasie token usługi się zmienia — o nowy prosi 401
  // odświeżenia. Spóźnione 401 wysyłki nie może już pytać: ma ją ponowić z nowym tokenem.
  // Na obsługę „Wyślij” scenariusz nie czeka (przy regresji zawisa ona na oknie tokenu).
  async token() {
    await start(); // usługa jeszcze bez tokenu
    server.token = "stary";
    ui("engine").value = "docling";
    send({ name: "skan.pdf", size: 2048 }, "pol+eng");
    await settle();
    out.first = tokenDialog();
    server.hold = true;
    out.typed = [typeToken("stary")];
    await settle(); // druga próba czeka na odpowiedź
    Object.assign(server, { token: "nowy", hold: false });
    const refreshed = timers.at(-1).callback(); // odświeżenie dostaje 401 jako pierwsze
    await settle();
    out.second = tokenDialog();
    out.typed.push(typeToken("nowy"));
    await refreshed;
    uploads[1].reply(401); // spóźniona odmowa dla starego tokenu
    await settle();
    Object.assign(out, { end: tokenDialog(), uploads: sent() });
    out.form = ui("form-message").textContent;
    out.sendOff = Boolean(ui("send").disabled);
  },

  // Format PDF wybrany, zanim /api/health zgłosi jego brak; dostępny wybór przeżywa odświeżenie.
  async format() {
    const refreshed = () => timers.at(-1).callback();
    await start(); // health jeszcze bez informacji o formatach
    pick("pdf");
    out.before = formatView();
    server.health.formats = { pdf: false };
    await refreshed();
    const pdf = ui("format").options[2];
    out.after = formatView();
    out.pdf = { disabled: pdf.disabled, text: pdf.textContent };
    out.kept = [];
    for (const [format, formats] of [["zip", { pdf: false }], ["pdf", {}]]) {
      server.health.formats = formats;
      await refreshed(); // dostępność znana przed wyborem
      pick(format);
      await refreshed();
      out.kept.push(formatView());
    }
  },

  // Lista: 30 najnowszych z serwera, a tempo odświeżania według liczników /api/health.
  async refresh() {
    server.jobs = Array.from({ length: 30 }, (_, i) => job(i + 10)); // same zakończone
    out.rounds = [];
    for (const [queued, running] of [[0, 1], [1, 0], [0, 0]]) {
      Object.assign(server.health, { queued, running }); // aktywne są poza pobraną listą
      urls.length = 0;
      await (timers.length ? timers.at(-1).callback() : start()); // zaplanowane odświeżenie
      const service = ui("service").textContent;
      out.rounds.push({ urls: [...urls], delay: timers.at(-1).delay, service });
    }
    out.order = ui("jobs").children.map((card) => card.children[0].children[2].dateTime);
    out.hint = { hidden: ui("jobs-empty").hidden, text: ui("jobs-empty").textContent };
    server.jobs = [job(11), job(12)];
    await timers.at(-1).callback();
    out.few = { hidden: ui("jobs-empty").hidden, cards: ui("jobs").children.length };
  },

  // Ostrzeżenia zakończonego zadania: lista z samym tekstem; brak pola (starsza usługa),
  // pusta lista i zadanie w toku nie dają listy. Po odświeżeniu karta pokazuje nowy stan.
  async warnings() {
    const texts = [
      "image_pages_without_text: bez OCR nie odczytano tekstu z obrazów (strony: 2–41, 58, 60–61 … i jeszcze 312 stron). Użyj silnika z OCR albo zainstaluj dodatek ocr-lite.",
      '<img src=x onerror="alert(1)"> **nie** [znacznik](javascript:alert(2))',
    ];
    const cards = () =>
      ui("jobs").children.map((card) =>
        card.children
          .filter((child) => child.className === "job-warnings")
          .map((list) => ({
            tag: list.tagName,
            items: list.children.map((item) => (
              { tag: item.tagName, text: item.textContent, children: item.children.length }
            )),
          })),
      );
    const running = { ...job(14), state: "running", results: [], warnings: texts };
    server.jobs = [{ ...job(11), warnings: texts }, { ...job(12), warnings: [] }, job(13), running];
    await start();
    out.texts = texts;
    out.cards = cards(); // najnowsze na górze: 14, 13, 12, 11
    server.jobs[3] = { ...job(14), warnings: texts.slice(0, 1) };
    await timers.at(-1).callback();
    out.finished = cards()[0];
    out.service = ui("service").textContent; // tu aplikacja pokazałaby błąd odświeżenia
  },

  // Dokładnie limit znaków, jeden znak więcej i długi dokument, którego reszta zostaje na serwerze.
  async limits() {
    const long = Array.from({ length: 100 }, () => encoder.encode("a".repeat(10_000)));
    const documents = { exact: "b".repeat(LIMIT), over: "c".repeat(LIMIT + 1) };
    await start();
    for (const name of ["exact", "over", "long"]) {
      const watch = {};
      serve(1, name === "long" ? long : chunksOf(documents[name], 7_000), watch);
      const { note, length } = await shown(1);
      out[name] = { note, length, pulled: watch.pulled, cancelled: watch.cancelled };
    }
  },

  // Znaki wielobajtowe podzielone między porcje i wewnątrz jednej ogromnej porcji.
  async utf8() {
    const sample = "Zażółć gęślą jaźń — 🙂 € 漢字";
    const big = "a" + "ż".repeat(2_000_000); // 4 MB, znaki na nieparzystych bajtach
    const watch = {};
    serve(1, chunksOf(sample, 1), {}); // każdy bajt osobno
    serve(2, [encoder.encode(big)], watch);
    await start();
    const split = await shown(1);
    out.split = { note: split.note, same: split.text === sample };
    Object.assign(decoded, { max: 0, total: 0 });
    const { note, length, text } = await shown(2);
    const intact = big.startsWith(text) && !text.includes("�");
    out.huge = { note, length, intact, pulled: watch.pulled, cancelled: watch.cancelled };
    Object.assign(out.huge, { decodeMax: decoded.max, decodeTotal: decoded.total });
  },

  // Zamknięcie okna (także Esc) w trakcie odczytu i przed odpowiedzią serwera.
  async close() {
    serve(1, chunksOf("początek dokumentu", 4), {}, 2);
    server.results.set(jobId(2), (signal) => deferred({}, signal));
    await start();
    for (const [n, name] of [[1, "reading"], [2, "waiting"]]) {
      const click = preview(n);
      await settle();
      const before = view();
      ui("preview").close();
      await click; // obsługa kliknięcia kończy się, choć serwer milczy
      await settle();
      out[name] = { before, after: view(), aborted: signals.at(-1).aborted };
    }
  },

  // Kolejny podgląd przerywa poprzedni, a spóźnione „close” poprzedniego otwarcia okna
  // (zdarzenie jest asynchroniczne) nie przerywa nowego.
  async next() {
    const gate = {};
    serve(1, chunksOf("pierwszy dokument", 4), {}, 2);
    const reply = (signal) => streamed(chunksOf("drugi dokument", 4), {}, signal);
    server.results.set(jobId(2), (signal) => deferred(gate, signal).then(() => reply(signal)));
    await start();
    const stale = preview(1);
    await settle();
    const fresh = preview(2);
    await settle();
    ui("preview").listeners.close(); // okno jest już ponownie otwarte
    gate.release();
    await Promise.all([stale, fresh]);
    await settle();
    const [first, second] = signals;
    Object.assign(out, { firstAborted: first.aborted, lateCloseAborted: second.aborted, ...view() });
  },
};

await scenarios[scenario]();
await settle();
process.stdout.write(JSON.stringify(out));
