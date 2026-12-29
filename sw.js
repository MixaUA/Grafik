const CACHE_NAME = 'mykolaivka-app-cache-v0.7';
const API_CACHE_NAME = 'mykolaivka-api-cache-v2';

const urlsToCache = [
  './',
  './style.css',
  './script.js',
  './ico/android-chrome-192x192.png',
  './ico/android-chrome-512x512.png',
  './ico/apple-touch-icon.png',
  './ico/favicon-16x16.png',
  './ico/favicon-32x32.png',
  './ico/favicon.ico',
  './site.webmanifest'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      // Обходимо HTTP-кеш браузера, щоб у новий кеш не потрапили старі файли
      return Promise.all(
        urlsToCache.map((url) =>
          fetch(new Request(url, { cache: 'reload' })).then((response) => {
            if (!response.ok) throw new Error(`Failed to fetch ${url}: ${response.status}`);
            return cache.put(url, response);
          })
        )
      );
    })
  );
});

self.addEventListener('message', (event) => {
  if (event.data && event.data.action === 'skipWaiting') {
    self.skipWaiting();
  }
});

self.addEventListener('fetch', (event) => {
  // Не перехоплюємо HEAD та інші не-GET запити (Cache API підтримує лише GET)
  if (event.request.method !== 'GET') return;

  const url = new URL(event.request.url);

  // Навігація (index.html): завжди спершу мережа, офлайн — кеш
  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request, { cache: 'no-cache' })
        .then((response) => {
          if (response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put('./', copy));
          }
          return response;
        })
        .catch(() => caches.match('./'))
    );
    return;
  }

  // Дані графіка (database.json): спершу мережа, один спільний ключ без ?t=...
  if (url.hostname === 'raw.githubusercontent.com' || url.pathname.endsWith('/database.json') || url.pathname === '/database.json') {
    event.respondWith(
      caches.open(API_CACHE_NAME).then((cache) => {
        return fetch(event.request, { cache: 'no-store' })
          .then((networkResponse) => {
            if (networkResponse.ok) {
              cache.put('./database.json', networkResponse.clone());
            }
            return networkResponse;
          })
          .catch(() => cache.match('./database.json'));
      })
    );
    return;
  }

  // Код інтерфейсу (script.js / style.css): спершу мережа, офлайн — кеш
  const isSameOrigin = url.origin === self.location.origin;
  const isAppAsset = isSameOrigin && (url.pathname.endsWith('/script.js') || url.pathname.endsWith('/style.css') || url.pathname === '/script.js' || url.pathname === '/style.css');
  if (isAppAsset) {
    event.respondWith(
      caches.open(CACHE_NAME).then((cache) => {
        return fetch(event.request, { cache: 'no-cache' })
          .then((networkResponse) => {
            if (networkResponse.ok) {
              const cleanKey = url.pathname.endsWith('script.js') ? './script.js' : './style.css';
              cache.put(cleanKey, networkResponse.clone());
            }
            return networkResponse;
          })
          .catch(() => cache.match(event.request, { ignoreSearch: true }));
      })
    );
    return;
  }

  // Іконки, маніфест та інша статика: спершу кеш
  event.respondWith(
    caches.match(event.request, { ignoreSearch: true }).then((response) => {
      return response || fetch(event.request);
    })
  );
});

self.addEventListener('activate', (event) => {
  const cacheWhitelist = [CACHE_NAME, API_CACHE_NAME];
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames.map((cacheName) => {
          if (!cacheWhitelist.includes(cacheName)) {
            return caches.delete(cacheName);
          }
        })
      );
    }).then(() => self.clients.claim())
  );
});
