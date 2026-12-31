// Aplikacja pdf2md: wysyłanie plików, lista zadań, podgląd i pobieranie wyników.
// Token (jeśli usługa go wymaga) żyje wyłącznie w zmiennej poniżej — nie jest nigdzie zapisywany.
// Treść z serwera i z dokumentów trafia do strony tylko przez textContent.
import { renderMarkdown } from "./markdown.mjs";

const STATES = {
  queued: "W kolejce",
  running: "W toku",
  done: "Gotowe",
  failed: "Błąd",
  cancelled: "Anulowane",
  interrupted: "Przerwane",
};
const FORMATS = { md: "Markdown", zip: "ZIP", epub: "EPUB", pdf: "PDF" };
const JOB_ID = /^[0-9a-f]{32}$/;
const LANG = /^[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*$/;
const MAX_JOBS = 30;
const PREVIEW_LIMIT = 300_000; // znaków; dłuższy dokument jest w podglądzie ucinany
const DECODE_STEP = 64 * 1024; // bajtów dekodowanych naraz — duża porcja nie jest dekodowana w całości
const OFFLINE = "Brak połączenia z usługą.";

const $ = (id) => document.getElementById(id);
const ui = Object.fromEntries(
  ["service", "upload", "file", "camera", "chosen", "format", "engine", "engine-hint", "lang",
   "send", "sending", "form-message", "jobs", "jobs-empty", "preview", "preview-close",
   "preview-note", "preview-body", "token-dialog", "token-form", "token", "token-message",
   "download"].map((id) => [id, $(id)]),
);
const ENGINE_HINT = ui["engine-hint"].textContent;
const FORMAT_LABELS = new Map([...ui.format.options].map((option) => [option.value, option.textContent]));

let token = null;
let tokenPrompt = null; // obietnica otwartego okna tokenu — jedna dla wszystkich żądań
let acceptToken = null;
let chosen = null; // wybrany plik (File)
let health = null;
let timer = 0;
let enginesLoad = null; // obietnica wczytania listy silników; null = spróbuj przy następnej okazji
let previewing = null; // AbortController wczytywanego podglądu
const cards = new Map(); // id zadania → { key, node }

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

// ── API ─────────────────────────────────────────────────────────────────────────────────

function askToken(rejected) {
  tokenPrompt ??= new Promise((resolve) => {
    acceptToken = resolve;
    ui["token-message"].textContent = rejected ? "Token nie został przyjęty. Podaj go ponownie." : "";
    ui.token.value = "";
    if (!ui["token-dialog"].open) ui["token-dialog"].showModal();
  });
  return tokenPrompt;
}

async function errorOf(status, read) {
  let message = status === 422 ? "Nieprawidłowa wartość opcji." : `Usługa odpowiedziała błędem ${status}.`;
  try {
    const { detail } = await read();
    if (typeof detail?.message === "string") message = detail.message;
  } catch { /* odpowiedź bez opisu błędu */ }
  return Object.assign(new Error(message), { status });
}

async function api(path, options = {}) {
  for (;;) {
    const used = token;
    const headers = used ? { Authorization: `Bearer ${used}` } : {};
    let response;
    try {
      response = await fetch(`/api${path}`, { ...options, headers, cache: "no-store" });
    } catch {
      throw new Error(OFFLINE);
    }
    if (response.ok) return response;
    if (response.status !== 401) throw await errorOf(response.status, () => response.json());
    if (used === token) await askToken(used !== null);
  }
}

function upload(file, query) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/jobs?${query}`);
    xhr.responseType = "json";
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      ui.sending.value = event.loaded / event.total;
      if (event.loaded === event.total) say("Plik wysłany. Usługa sprawdza dokument…");
    };
    xhr.onload = () => resolve(xhr);
    xhr.onerror = () => reject(new Error(OFFLINE));
    xhr.send(file);
  });
}

// ── formularz ───────────────────────────────────────────────────────────────────────────

function say(text, isError = false) {
  ui["form-message"].textContent = text;
  ui["form-message"].classList.toggle("error", isError);
}

function size(bytes) {
  return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function choose(event) {
  const [file] = event.target.files;
  event.target.value = ""; // to samo zdjęcie można wybrać ponownie
  if (!file || ui.send.disabled) return; // w czasie wysyłania plik się nie zmienia
  chosen = file;
  ui.chosen.textContent = `Wybrano: ${file.name} (${size(file.size)})`;
  say("");
}

function syncFormat() {
  const pdf = ui.format.value === "pdf";
  ui.engine.disabled = pdf;
  ui["engine-hint"].textContent = pdf
    ? "PDF z warstwą tekstu tworzy OCRmyPDF — silnika się nie wybiera. Wymaga pliku PDF."
    : ENGINE_HINT;
}

async function submit(event) {
  event.preventDefault();
  if (ui.send.disabled) return;
  const file = chosen; // ten sam plik do końca wysyłania, także przy ponowieniu po 401
  const lang = ui.lang.value.trim();
  if (!file) return say("Najpierw wybierz plik albo zrób zdjęcie.", true);
  if (lang && !LANG.test(lang)) return say("Język OCR: kody połączone plusem, np. pol+eng.", true);
  if (health && file.size > health.max_upload_bytes) {
    return say(`Plik jest za duży. Limit usługi to ${size(health.max_upload_bytes)}.`, true);
  }
  const query = new URLSearchParams({ format: ui.format.value });
  if (ui.format.value !== "pdf") query.set("engine", ui.engine.value);
  if (lang) query.set("lang", lang);

  ui.send.disabled = ui.file.disabled = ui.camera.disabled = true;
  ui.sending.hidden = false;
  ui.sending.value = 0;
  say("Wysyłanie…");
  try {
    let xhr;
    for (;;) {
      const used = token; // jak w api(): o token pyta tylko próba wysłana z bieżącym
      xhr = await upload(file, query);
      if (xhr.status !== 401) break;
      if (used === token) await askToken(used !== null);
    }
    if (xhr.status !== 201) throw await errorOf(xhr.status, async () => xhr.response);
    chosen = null;
    ui.chosen.textContent = "Nie wybrano pliku. Przyjmowane: PDF, JPEG, PNG, TIFF.";
    say("Dodano do kolejki.");
    refresh();
  } catch (error) {
    say(error.message, true);
  } finally {
    ui.send.disabled = ui.file.disabled = ui.camera.disabled = false;
    ui.sending.hidden = true;
  }
}

async function loadEngines() {
  const engines = await (await api("/engines")).json();
  const options = engines
    .filter((engine) => engine.allowed)
    .map((engine) =>
      el("option", {
        value: engine.key,
        disabled: !engine.available,
        textContent: `${engine.name}${engine.ocr ? " (OCR)" : ""}${engine.available ? "" : " — niedostępny"}`,
      }),
    );
  ui.engine.replaceChildren(el("option", { value: "auto", textContent: "Automatycznie" }), ...options);
}

// ── zadania ─────────────────────────────────────────────────────────────────────────────

function when(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("pl-PL", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function action(label, name, job, format) {
  const button = el("button", { type: "button", className: "button small", textContent: label });
  Object.assign(button.dataset, { action: name, id: job.id, format: format ?? "" });
  return button;
}

function jobCard(job) {
  const state = STATES[job.state] ? job.state : "queued";
  const what = [FORMATS[job.format] ?? job.format, job.engine, job.lang].filter(Boolean).join(" · ");
  const card = el("li", { className: `job ${state}` },
    el("div", { className: "job-head" },
      el("span", { className: "badge", textContent: STATES[job.state] ?? job.state }),
      el("span", { className: "job-what", textContent: what }),
      el("time", { dateTime: job.created_at, textContent: when(job.created_at) }),
    ),
  );
  if (job.state === "running") {
    const bar = el("progress", { max: 1, ariaLabel: "Postęp konwersji" });
    if (job.progress > 0.05) bar.value = job.progress; // bez wartości: pasek „w toku”
    card.append(bar);
  }
  const note = job.cancel_requested && job.state === "running" ? "Trwa anulowanie…" : job.error ?? job.wait_reason;
  if (note) card.append(el("p", { className: "job-note", textContent: note }));
  // Ostrzeżenia konwersji (np. strony nieodczytane bez OCR); starsza usługa nie ma tego pola.
  const warnings = job.state === "done" && Array.isArray(job.warnings)
    ? job.warnings.filter((text) => typeof text === "string" && text)
    : [];
  if (warnings.length) {
    card.append(el("ul", { className: "job-warnings" },
      ...warnings.map((text) => el("li", { textContent: text }))));
  }

  const actions = el("div", { className: "actions" });
  const results = job.results.filter((format) => FORMATS[format]);
  if (results.includes("md")) actions.append(action("Podgląd", "preview", job));
  for (const format of results) actions.append(action(`Pobierz ${FORMATS[format]}`, "download", job, format));
  if ((job.state === "queued" || job.state === "running") && !job.cancel_requested) {
    actions.append(action("Anuluj", "cancel", job));
  }
  if (actions.childElementCount) card.append(actions);
  return card;
}

function renderJobs(jobs) {
  const shown = jobs.slice(-MAX_JOBS).reverse(); // najnowsze na górze
  const ids = new Set(shown.map((job) => job.id));
  for (const [id, card] of cards) {
    if (ids.has(id)) continue;
    card.node.remove();
    cards.delete(id);
  }
  let previous = null;
  for (const job of shown) {
    const key = JSON.stringify(job);
    let card = cards.get(job.id);
    if (card?.key !== key) {
      const node = jobCard(job);
      const focused = card?.node.contains(document.activeElement) ? document.activeElement.dataset : null;
      card?.node.replaceWith(node);
      card = { key, node };
      cards.set(job.id, card);
      if (focused) {
        const same = [...node.querySelectorAll("button")].find(
          (button) => button.dataset.action === focused.action && button.dataset.format === focused.format,
        );
        (same ?? node.querySelector("button"))?.focus();
      }
    }
    const expected = previous ? previous.nextSibling : ui.jobs.firstChild;
    if (card.node !== expected) ui.jobs.insertBefore(card.node, expected);
    previous = card.node;
  }
  // Usługa zwraca najwyżej MAX_JOBS zadań; ile jest wszystkich, aplikacja nie wie.
  ui["jobs-empty"].hidden = jobs.length > 0 && jobs.length < MAX_JOBS;
  ui["jobs-empty"].textContent = jobs.length
    ? `Lista pokazuje najwyżej ${MAX_JOBS} najnowszych zadań.`
    : "Brak zadań. Wyślij pierwszy dokument.";
}

function showHealth(info) {
  for (const option of ui.format.options) {
    const off = info.formats[option.value] === false;
    if (option.disabled === off) continue;
    option.disabled = off;
    option.textContent = FORMAT_LABELS.get(option.value) + (off ? " — niedostępny" : "");
  }
  if (info.formats[ui.format.value] === false) {
    ui.format.value = "md"; // Markdown usługa oferuje zawsze
    syncFormat();
  }
  health = info;
  ui.service.textContent = `Usługa działa · w kolejce: ${info.queued} · w toku: ${info.running}`;
  ui.service.classList.remove("error");
}

async function refresh() {
  clearTimeout(timer);
  let active = false;
  try {
    const jobs = await (await api(`/jobs?limit=${MAX_JOBS}`)).json();
    renderJobs(jobs);
    active = jobs.some((job) => job.state === "queued" || job.state === "running");
    const info = await (await api("/health")).json();
    showHealth(info);
    active = info.queued > 0 || info.running > 0; // także zadania spoza pobranej listy
    // Lista silników jest dodatkiem („Automatycznie” działa bez niej): po nieudanej próbie
    // kolejna następuje, gdy usługa znów odpowiada.
    enginesLoad ??= loadEngines().catch(() => {
      enginesLoad = null;
    });
  } catch (error) {
    ui.service.textContent = error.message;
    ui.service.classList.add("error");
  }
  clearTimeout(timer); // równoległe odświeżenie mogło już ustawić swój
  if (!document.hidden) timer = setTimeout(refresh, active ? 2000 : 15000);
}

function stopPreview() {
  previewing?.abort(); // przerywa żądanie i odczyt odpowiedzi
  previewing = null;
}

// Czyta początek odpowiedzi: po przekroczeniu PREVIEW_LIMIT znaków reszta nie jest pobierana.
// Dekoder strumieniowy składa znaki UTF-8 podzielone między porcje i kawałki.
async function readPreview(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let text = "";
  try {
    while (text.length <= PREVIEW_LIMIT) {
      const { done, value } = await reader.read();
      if (done) return text + decoder.decode();
      for (let at = 0; at < value.length && text.length <= PREVIEW_LIMIT; at += DECODE_STEP) {
        text += decoder.decode(value.subarray(at, at + DECODE_STEP), { stream: true });
      }
    }
    return text;
  } finally {
    reader.cancel().catch(() => {}); // po końcu strumienia nic nie robi
  }
}

async function preview(id) {
  stopPreview(); // poprzedni podgląd, jeśli jeszcze się wczytuje
  previewing = new AbortController();
  const signal = previewing.signal;
  ui["preview-body"].replaceChildren();
  ui["preview-note"].textContent = "Wczytywanie…";
  if (!ui.preview.open) ui.preview.showModal();
  try {
    const text = await readPreview(await api(`/jobs/${id}/result?format=md`, { signal }));
    if (signal.aborted) return; // podgląd zamknięty albo otwarty dla innego zadania
    const cut = text.length > PREVIEW_LIMIT;
    ui["preview-body"].replaceChildren(renderMarkdown(cut ? text.slice(0, PREVIEW_LIMIT) : text));
    ui["preview-note"].textContent = cut
      ? "Pokazano początek dokumentu. Całość jest w pobranym pliku."
      : "Podgląd uproszczony: bez obrazów i odnośników.";
  } catch (error) {
    if (!signal.aborted) ui["preview-note"].textContent = error.message;
  }
}

async function download(id, format) {
  const blob = await (await api(`/jobs/${id}/result?format=${format}`)).blob();
  const url = URL.createObjectURL(blob);
  Object.assign(ui.download, { href: url, download: `pdf2md-${id.slice(0, 8)}.${format}` }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

async function onJobAction(event) {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const { action: name, id, format } = button.dataset;
  if (!JOB_ID.test(id) || (name === "download" && !FORMATS[format])) return;
  button.disabled = true;
  try {
    if (name === "preview") await preview(id);
    else if (name === "download") await download(id, format);
    else if (name === "cancel") await api(`/jobs/${id}/cancel`, { method: "POST" });
    if (name === "cancel") await refresh();
  } catch (error) {
    ui.service.textContent = error.message;
    ui.service.classList.add("error");
  } finally {
    button.disabled = false;
  }
}

// ── start ───────────────────────────────────────────────────────────────────────────────

ui.file.addEventListener("change", choose);
ui.camera.addEventListener("change", choose);
ui.format.addEventListener("change", syncFormat);
ui.upload.addEventListener("submit", submit);
ui.jobs.addEventListener("click", onJobAction);
ui["preview-close"].addEventListener("click", () => ui.preview.close());
ui.preview.addEventListener("close", () => {
  // Także po Esc. Zdarzenie przychodzi z opóźnieniem: okno otwarte ponownie ma już nowy podgląd.
  if (!ui.preview.open) stopPreview();
});
ui["token-dialog"].addEventListener("cancel", (event) => event.preventDefault()); // bez tokenu nic nie zadziała
ui["token-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  const value = ui.token.value.trim();
  if (!/^[\x21-\x7e]+$/.test(value)) {
    ui["token-message"].textContent = "Token składa się ze znaków ASCII bez odstępów.";
    return;
  }
  token = value;
  ui.token.value = "";
  ui["token-dialog"].close();
  tokenPrompt = null;
  acceptToken();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
window.addEventListener("online", () => refresh()); // wróciła sieć: stan i lista silników

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
await refresh();
