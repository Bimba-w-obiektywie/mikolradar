/* Minimalny service worker: pozwala zainstalować stronę jako aplikację (PWA).
   Niczego nie zapisuje w pamięci i nie działa offline, dane zawsze idą prosto z sieci. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
