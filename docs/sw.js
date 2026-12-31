// The encoder needs a "cross-origin isolated" page, which takes two response headers that GitHub
// Pages can't send. This adds them to the site's own files. It caches nothing.
// Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.
addEventListener('install', () => skipWaiting());
addEventListener('activate', (event) => event.waitUntil(clients.claim()));
addEventListener('fetch', (event) => {
  const { request } = event;
  if (new URL(request.url).origin !== location.origin) return;
  event.respondWith(fetch(request).then((response) => {
    if (!response.status) return response;
    const headers = new Headers(response.headers);
    headers.set('Cross-Origin-Opener-Policy', 'same-origin');
    headers.set('Cross-Origin-Embedder-Policy', 'require-corp');
    return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
  }));
});
