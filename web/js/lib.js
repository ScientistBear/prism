import { h, render, Fragment, createContext } from 'preact';
import { useState, useEffect, useRef, useMemo, useCallback, useLayoutEffect, useContext, useErrorBoundary } from 'preact/hooks';
import htm from 'htm';
import { attachGlass, trackLight } from './glass.js';

export const html = htm.bind(h);
export { h, render, Fragment, createContext, useState, useEffect, useRef, useMemo, useCallback, useLayoutEffect, useContext, useErrorBoundary };

// ------------------------------------------------------------------ store
const state = {
  route: { view: 'chat', id: null },
  settings: null,
  chats: [],
  models: [],
  modelsLoaded: false,
  running: [],
  status: null,
  system: null,
  downloads: [],
  genJobs: [],
  toasts: [],
  sidebar: true,
  deleted: [],      // gallery ids deleted this session: every list hides them at once
  tempChat: false,  // the Temporary switch on the new-chat screen
};
const subs = new Set();
export const store = {
  get: () => state,
  set(patch) {
    Object.assign(state, typeof patch === 'function' ? patch(state) : patch);
    for (const fn of subs) fn();
  },
  sub(fn) { subs.add(fn); return () => subs.delete(fn); },
};
export function useStore(sel) {
  const [, force] = useState(0);
  const ref = useRef();
  ref.current = sel(state);
  useEffect(() => store.sub(() => {
    const next = sel(state);
    if (next !== ref.current) { ref.current = next; force((x) => x + 1); }
  }), []);
  return sel(state);
}

// ------------------------------------------------------------------ api
async function req(method, url, body, opts = {}) {
  const init = { method, headers: {} };
  if (body instanceof FormData) init.body = body;
  else if (body !== undefined) { init.body = JSON.stringify(body); init.headers['Content-Type'] = 'application/json'; }
  const r = await fetch(url, init);
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (!r.ok) {
    const msg = (data && data.detail) || (typeof data === 'string' ? data : `HTTP ${r.status}`);
    if (!opts.quiet) toast(String(msg), 'error');
    throw new Error(msg);
  }
  return data;
}
export const api = {
  get: (u, o) => req('GET', u, undefined, o),
  post: (u, b, o) => req('POST', u, b ?? {}, o),
  put: (u, b, o) => req('PUT', u, b, o),
  patch: (u, b, o) => req('PATCH', u, b, o),
  del: (u, o) => req('DELETE', u, undefined, o),
};

export function listen(url, onEvent) {
  let es, closed = false, retry = 0;
  const open = () => {
    es = new EventSource(url);
    es.onmessage = (m) => { retry = 0; try { onEvent(JSON.parse(m.data)); } catch (e) { console.error(e); } };
    es.onerror = () => {
      es.close();
      if (!closed) setTimeout(open, Math.min(8000, 500 * 2 ** retry++));
    };
  };
  open();
  return () => { closed = true; es && es.close(); };
}

// ------------------------------------------------------------------ toasts
let toastId = 0;
export function toast(text, kind = 'info', ms = 4200) {
  const id = ++toastId;
  store.set((s) => ({ toasts: [...s.toasts, { id, text, kind }] }));
  setTimeout(() => store.set((s) => ({ toasts: s.toasts.map((t) => t.id === id ? { ...t, leaving: true } : t) })), ms);
  setTimeout(() => store.set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })), ms + 400);
}

// ------------------------------------------------------------------ routing
export function navigate(hash, { transition = true } = {}) {
  if (location.hash === hash) return;
  if (transition && document.startViewTransition && !matchMedia('(prefers-reduced-motion: reduce)').matches && document.documentElement.dataset.motion !== 'off') {
    document.startViewTransition(() => { location.hash = hash; return new Promise((r) => setTimeout(r, 30)); });
  } else location.hash = hash;
}
export function parseRoute() {
  const [view = 'chat', id = null] = location.hash.replace(/^#\/?/, '').split('/');
  return { view: view || 'chat', id: id ? decodeURIComponent(id) : null };
}

// ------------------------------------------------------------------ utils
export const cls = (...a) => a.filter(Boolean).join(' ');
export function fmtBytes(n, d = 1) {
  if (!n && n !== 0) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i >= 3 ? d : 0)} ${u[i]}`;
}
export function fmtTokens(n) {
  if (!n) return '0';
  if (n >= 1024 * 1024) return `${(n / 1048576).toFixed(n % 1048576 ? 1 : 0)}M`;
  if (n >= 1024) return `${Math.round(n / 1024)}K`;
  return String(n);
}
export function fmtDuration(s) {
  if (s == null || !isFinite(s)) return '';
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  return `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
}
export function timeAgo(t) {
  const s = Date.now() / 1000 - t;
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  if (s < 86400 * 7) return `${Math.floor(s / 86400)}d ago`;
  return new Date(t * 1000).toLocaleDateString();
}
export function dayGroup(t) {
  const d = new Date(t * 1000), now = new Date();
  const days = Math.floor((new Date(now.toDateString()) - new Date(d.toDateString())) / 86400000);
  if (days <= 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days < 7) return 'This week';
  if (days < 31) return 'This month';
  return 'Older';
}
export function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}
export const copyText = async (t) => { try { await navigator.clipboard.writeText(t); toast('Copied', 'ok', 1400); } catch { toast('Copy failed', 'error'); } };

// ------------------------------------------------------------------ glass hook
export function useGlass(opts = {}, deps = []) {
  const ref = useRef();
  const glassOn = useStore((s) => s.effects !== 'light' && (s.settings?.appearance?.glass ?? 1) > 0);
  useLayoutEffect(() => (glassOn ? attachGlass(ref.current, opts) : undefined), [glassOn, ...deps]);
  return ref;
}
export { trackLight };

// ------------------------------------------------------------------ icons (stroke icons, 24px grid)
const P = {
  chat: 'M21 12a8.5 8.5 0 0 1-12.6 7.4L3 21l1.6-5.2A8.5 8.5 0 1 1 21 12Z',
  code: 'm16 18 6-6-6-6M8 6l-6 6 6 6',
  image: 'M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Zm6 4.5a1.5 1.5 0 1 0 0-.01M21 15l-5-5L5 21',
  infinity: 'M12 12c-2-2.67-4-4-6-4a4 4 0 1 0 0 8c2 0 4-1.33 6-4Zm0 0c2 2.67 4 4 6 4a4 4 0 0 0 0-8c-2 0-4 1.33-6 4Z',
  film: 'M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM7 3v18M17 3v18M3 7.5h4M3 12h18M3 16.5h4M17 7.5h4M17 16.5h4',
  studio: 'M12 3l1.9 4.6L18.5 9l-4.6 1.9L12 15.5l-1.9-4.6L5.5 9l4.6-1.4ZM19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9ZM5 16l.7 1.3L7 18l-1.3.7L5 20l-.7-1.3L3 18l1.3-.7Z',
  grid: 'M3 3h7v7H3zM14 3h7v7h-7zM14 14h7v7h-7zM3 14h7v7H3z',
  box: 'M21 8 12 3 3 8v8l9 5 9-5ZM3 8l9 5 9-5M12 13v8',
  settings: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z',
  plus: 'M12 5v14M5 12h14',
  send: 'M12 19V5M5 12l7-7 7 7',
  stop: 'M7 7h10v10H7z',
  clip: 'm21.4 11-8.8 8.8a5.6 5.6 0 0 1-8-8l8.8-8.8a3.8 3.8 0 0 1 5.3 5.3l-8.8 8.8a1.9 1.9 0 0 1-2.7-2.7L15.4 6.3',
  globe: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20ZM2 12h20M12 2a15 15 0 0 1 4 10 15 15 0 0 1-4 10 15 15 0 0 1-4-10 15 15 0 0 1 4-10Z',
  search: 'm21 21-4.3-4.3M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14Z',
  wand: 'm15 4-1 1M21 10l-1 1M18 3l-.5 1.5M20.5 6.5 19 7M15 9 3 21M14 10l1 1',
  terminal: 'm4 17 6-6-6-6M12 19h8',
  file: 'M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9ZM14 3v6h6',
  folder: 'M20 19a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9L10 3.9A2 2 0 0 0 8.4 3H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2Z',
  chevron: 'm9 18 6-6-6-6',
  down: 'm6 9 6 6 6-6',
  x: 'M18 6 6 18M6 6l12 12',
  check: 'M20 6 9 17l-5-5',
  trash: 'M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6',
  copy: 'M8 8h12v12H8zM16 8V4H4v12h4',
  refresh: 'M21 12a9 9 0 0 1-15.5 6.3L3 16M3 12a9 9 0 0 1 15.5-6.3L21 8M21 3v5h-5M3 21v-5h5',
  edit: 'M12 20h9M16.5 3.5a2.1 2.1 0 1 1 3 3L7 19l-4 1 1-4Z',
  sparkle: 'M12 3v4M12 17v4M3 12h4M17 12h4M5.6 5.6l2.8 2.8M15.6 15.6l2.8 2.8M5.6 18.4l2.8-2.8M15.6 8.4l2.8-2.8',
  cpu: 'M6 6h12v12H6zM9 9h6v6H9zM9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4',
  sun: 'M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10ZM12 1v2M12 21v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M1 12h2M21 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4',
  moon: 'M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z',
  play: 'M6 4l14 8-14 8Z',
  pause: 'M7 5h3v14H7zM14 5h3v14h-3z',
  wave: 'M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4',
  mic: 'M12 3a3 3 0 0 1 3 3v6a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3ZM5 11a7 7 0 0 0 14 0M12 18v3',
  speaker: 'M11 5 6 9H2v6h4l5 4ZM15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14',
  download: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3',
  eye: 'M1 12s4-8 11-8 11 8 11 8-4 8-11 8S1 12 1 12ZM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z',
  brain: 'M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 4.44-2.04ZM14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-4.44-2.04Z',
  clock: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20ZM12 6v6l4 2',
  calc: 'M5 2h14a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1ZM8 6h8M8 11h.01M12 11h.01M16 11h.01M8 15h.01M12 15h.01M16 15h.01M8 19h.01M12 19h.01M16 19h.01',
  memory: 'M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2ZM9 21h6M10 17v4M14 17v4',
  tool: 'M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.8-3.8a6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9Z',
  sliders: 'M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6',
  pin: 'M12 17v5M9 10.8V5h6v5.8l3 3.2H6Z',
  more: 'M12 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2ZM19 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2ZM5 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z',
  layers: 'm12 2 10 5-10 5L2 7ZM2 17l10 5 10-5M2 12l10 5 10-5',
  bolt: 'M13 2 3 14h9l-1 8 10-12h-9Z',
  side: 'M3 4h18v16H3zM9 4v16',
  external: 'M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6',
  save: 'M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2ZM17 21v-8H7v8M7 3v5h8',
  upload: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12',
  shuffle: 'M16 3h5v5M4 20 21 3M21 16v5h-5M15 15l6 6M4 4l5 5',
  info: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20ZM12 16v-4M12 8h.01',
  alert: 'M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0ZM12 9v4M12 17h.01',
  star: 'm12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1Z',
  heart: 'M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7Z',
  ctx: 'M4 6h16M4 12h10M4 18h7M18 15v6M15 18h6',
  wallpaper: 'M3 3h18v18H3zM3 16l5-5 4 4 3-3 6 6',
  user: 'M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z',
  monitor: 'M3 4h18v12H3zM8 20h8M12 16v4',
  pointer: 'M5 3l6.5 17 2.3-7.2L21 10.5Z',
  shield: 'M12 22s8-3.5 8-10V5l-8-3-8 3v7c0 6.5 8 10 8 10Z',
  command: 'M9 6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3Z',
  link: 'M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7',
};
export function Icon({ name, size = 18, stroke = 1.8, class: c = '', style }) {
  const d = P[name] || P.tool;
  return html`<svg class=${'ic ' + c} style=${style} width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width=${stroke} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${d} /></svg>`;
}
