# -*- coding: utf-8 -*-
"""
dashboard/pwa.py — Self-Hosted Progressive Web App (PWA) Assets for Dashboard v3.

Feature 5.2: Progressive Web App (PWA) Offline-First Architecture
  - /manifest.json : Web App Manifest for desktop & mobile home-screen installation
  - /sw.js         : Offline-first Service Worker (cache-first shell, network-fallback API)
  - /icon.svg      : Self-hosted inline vector app icon (zero external assets)
"""

from __future__ import annotations

import json

PWA_MANIFEST_DICT = {
    "name": "Music Bot V3 — Offline Studio Dashboard",
    "short_name": "MusicBot V3",
    "description": "100% Offline Native Discord Music Bot Studio, 3D WebGL Visualizers, Dual-Deck DJ Mixer & Broadcast Telemetry",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#0d1117",
    "theme_color": "#7c5cbf",
    "icons": [
        {
            "src": "/icon.svg",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any maskable",
        }
    ],
}

PWA_MANIFEST_JSON = json.dumps(PWA_MANIFEST_DICT, indent=2)

PWA_ICON_SVG = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#7c5cbf"/>
      <stop offset="100%" stop-color="#5865f2"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="28" fill="url(#bg)"/>
  <circle cx="64" cy="64" r="38" fill="none" stroke="#ffffff" stroke-width="6" opacity="0.9"/>
  <polygon points="54,44 90,64 54,84" fill="#ffffff"/>
</svg>
"""

PWA_SERVICE_WORKER_JS = """\
/* Music Bot V3 — Self-Hosted Offline-First Service Worker (Feature 5.2) */
const CACHE_NAME = 'musicbot-v3-pwa-v1';
const SHELL_ASSETS = [
  '/',
  '/dashboard',
  '/manifest.json',
  '/icon.svg'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting())
      .catch(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  // Network-first for live API endpoints; never cache WebSockets
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/ws/') || url.pathname.startsWith('/stream/')) {
    event.respondWith(
      fetch(req).catch(() =>
        new Response(JSON.stringify({ offline: true, error: 'offline_mode' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' }
        })
      )
    );
    return;
  }

  // Cache-first for offline app shell & static assets
  event.respondWith(
    caches.match(req).then((cached) => {
      const networkFetch = fetch(req).then((resp) => {
        if (resp && resp.ok && url.origin === self.location.origin) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, clone)).catch(() => {});
        }
        return resp;
      }).catch(() => cached);
      return cached || networkFetch;
    })
  );
});
"""
