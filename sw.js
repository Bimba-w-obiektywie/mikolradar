/* Service worker: tryb offline dla strony „Pociągi na żywo”.
   Zasady:
   - strona (index.html) i biblioteka mapy: zapisywane, żeby aplikacja uruchamiała się bez internetu,
   - dane z bazy (zgłoszenia, galeria, miejscówki, ogłoszenia): najpierw sieć, a gdy jej brak – ostatnia kopia,
   - kafelki map: zapisywane tylko te, które użytkownik już oglądał (bez pobierania „na zapas”), z limitem ilości,
   - logowanie, zapisy i wszystko inne: zawsze przez sieć,
   - powiadomienia push (opóźnienie, zmiana peronu, „wysiadasz na następnej”): odbierane i pokazywane także przy zamkniętej stronie. */
const V = "v1";
const SHELL = "shell-" + V, TILES = "tiles-" + V, DATA = "data-" + V, MAX_TILES = 400;
const PRECACHE = [
  "./", "index.html", "favicon-48x48.png", "favicon-96x96.png", "icon-192.png", "apple-touch-icon.png",
  "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css",
  "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"
];

self.addEventListener("install", e => {
  e.waitUntil(
    caches.open(SHELL)
      .then(c => Promise.all(PRECACHE.map(u => c.add(u).catch(() => {}))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => ![SHELL, TILES, DATA].includes(k)).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

const isTile = h => h === "tile.openstreetmap.org" || h.endsWith(".tile.openstreetmap.org") || h === "tiles.openrailwaymap.org";
const isData = h => h.endsWith("firebasedatabase.app") || h.endsWith("firebaseio.com");

self.addEventListener("fetch", e => {
  const r = e.request;
  if (r.method !== "GET") return;
  const u = new URL(r.url);

  // Dane z bazy: sieć, a przy braku internetu ostatnia kopia (bez adresów z tokenem logowania)
  if (isData(u.hostname)) {
    if (u.search.includes("auth=")) return;
    e.respondWith(
      fetch(r).then(res => {
        if (res.ok) { const copy = res.clone(); caches.open(DATA).then(c => c.put(r, copy)); }
        return res;
      }).catch(() => caches.match(r).then(m => m || new Response("null", {status: 200, headers: {"Content-Type": "application/json"}})))
    );
    return;
  }

  // Kafelki map: najpierw zapis, potem sieć; zapisujemy tylko pełne odpowiedzi (bez „opaque”)
  if (isTile(u.hostname)) {
    e.respondWith(
      caches.open(TILES).then(c => c.match(r).then(hit => {
        if (hit) return hit;
        return fetch(new Request(r.url, {mode: "cors", credentials: "omit"})).catch(() => fetch(r)).then(res => {
          if (res && res.ok && res.type !== "opaque") {
            c.put(r, res.clone());
            c.keys().then(ks => { if (ks.length > MAX_TILES) c.delete(ks[0]); });
          }
          return res;
        });
      }))
    );
    return;
  }

  // Strona: najpierw sieć (żeby aktualizacje były widoczne), a offline – zapisana kopia
  if (r.mode === "navigate") {
    e.respondWith(
      fetch(r).then(res => {
        if (res.ok) { const copy = res.clone(); caches.open(SHELL).then(c => c.put("index.html", copy)); }
        return res;
      }).catch(() => caches.match("index.html").then(m => m || caches.match("./")))
    );
    return;
  }

  // Ikony strony i biblioteka mapy: z zapisu, a jeśli brak – z sieci
  if (u.origin === location.origin || u.hostname === "cdnjs.cloudflare.com") {
    e.respondWith(
      caches.match(r).then(hit => hit || fetch(r).then(res => {
        if (res.ok) { const copy = res.clone(); caches.open(SHELL).then(c => c.put(r, copy)); }
        return res;
      }))
    );
  }
});

/* ---- powiadomienia push ----
   Serwer (skrypt w GitHub Actions) wysyła JSON, np.:
   {"title":"IC 5303: opóźnienie 12 min","body":"Peron zmieniony na 3.","tag":"kurs-IC5303","tid":"20261225_1_113","url":"./"}
   Pola: title, body (tekst), tag (ten sam tag podmienia starsze powiadomienie o tym kursie), tid (pociąg do otwarcia po kliknięciu), url. */
self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (x) { d = { body: e.data ? e.data.text() : "" }; }
  const title = d.title || "Pociągi na żywo";
  const opt = {
    body: d.body || "",
    icon: "icon-192.png",
    badge: "favicon-96x96.png",
    tag: d.tag || "pociagi",
    renotify: true,
    data: { tid: d.tid || "", url: d.url || "./" }
  };
  e.waitUntil(self.registration.showNotification(title, opt));
});

self.addEventListener("notificationclick", e => {
  e.notification.close();
  const d = e.notification.data || {};
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(list => {
      for (const c of list) {
        if ("focus" in c) { c.postMessage({ type: "openTrain", tid: d.tid }); return c.focus(); }
      }
      return self.clients.openWindow((d.url || "./") + (d.tid ? ((d.url || "./").includes("?") ? "&" : "?") + "tid=" + encodeURIComponent(d.tid) : ""));
    })
  );
});

// Gdy przeglądarka odnowi lub unieważni subskrypcję, strona dostaje sygnał i zapisuje się ponownie
self.addEventListener("pushsubscriptionchange", e => {
  e.waitUntil(self.clients.matchAll({ includeUncontrolled: true }).then(list => list.forEach(c => c.postMessage({ type: "resubscribe" }))));
});
