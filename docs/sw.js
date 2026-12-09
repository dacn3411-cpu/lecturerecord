// 설치(웹앱) 조건을 맞추고, 오프라인에서도 마지막 화면을 보여주는 서비스 워커.
// 화면·데이터는 항상 네트워크 우선이라 새 버전이 바로 반영됩니다.
const CACHE = 'lecturerecord-shell-v12';
const SHELL = ['./', './index.html', './index.css', './app.js', './manifest.json', './icons/icon-192.png'];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET' || new URL(req.url).origin !== self.location.origin) return;
  event.respondWith(
    // 브라우저 HTTP 캐시(GitHub Pages는 10분)를 건너뛰고 항상 서버에 최신본을 확인합니다
    fetch(req, { cache: 'no-cache' })
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => {});
        return res;
      })
      .catch(() => caches.match(req).then((hit) => hit || caches.match('./index.html')))
  );
});
