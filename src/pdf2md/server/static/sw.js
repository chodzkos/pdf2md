// Service worker pdf2md: przechowuje wyłącznie pliki aplikacji z listy poniżej.
// Żądania do usługi (zadania, wyniki, token) idą zawsze prosto do sieci i nie są zapisywane.
const CACHE = "pdf2md-static-v1";
const STATIC = [
  "/",
  "/app.css",
  "/app.mjs",
  "/markdown.mjs",
  "/sw.js",
  "/manifest.webmanifest",
  "/icon.svg",
  "/icon-192.png",
  "/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      // Odpowiedź po przekierowaniu (np. strona logowania pośrednika) nie jest plikiem aplikacji.
      .then((cache) => cache.addAll(STATIC.map((path) => new Request(path, { redirect: "error" }))))
      .then(() => self.skipWaiting()),
  );
});

// Inne cache tego samego pochodzenia nie są nasze: nie są usuwane ani przeszukiwane.
self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  const ours = url.origin === self.location.origin && !url.search && STATIC.includes(url.pathname);
  // Bez pośrednictwa (przeglądarka pyta sieć): wszystko spoza listy i żądania z tokenem.
  if (request.method !== "GET" || !ours || request.headers.has("Authorization")) return;
  // Najpierw sieć (świeża wersja), kopia tylko wtedy, gdy usługa jest nieosiągalna.
  event.respondWith(
    fetch(request)
      .then((response) => {
        if (response.ok && !response.redirected) {
          const copy = response.clone();
          event.waitUntil(caches.open(CACHE).then((cache) => cache.put(url.pathname, copy)));
        }
        return response;
      })
      .catch(async () => (await (await caches.open(CACHE)).match(url.pathname)) ?? Response.error()),
  );
});
