import {
  html, render, useState, useEffect, useRef, useLayoutEffect, useErrorBoundary, useStore, store, api, listen, navigate, parseRoute, cls, Icon,
  dayGroup, fmtBytes, useGlass, toast,
} from './lib.js';
import { Glass, IconButton, Toasts, Ring, ConfirmHost, Segmented, ask } from './components.js';
import { setGlassLevel } from './glass.js';
import { applyEffects } from './effects.js';
import { Lightbox } from './media.js';
import { Welcome } from './welcome.js';

// views are loaded lazily so a bug in one never blanks the whole app
const media = () => import('./studio.js').then((m) => m.MediaView);
const views = {
  chat: () => import('./chat.js').then((m) => m.ChatView),
  code: () => import('./code.js').then((m) => m.CodeView),
  image: media, video: media, '3d': media, speech: media, sound: media,
  computer: () => import('./computer.js').then((m) => m.ComputerView),
  gallery: () => import('./gallery.js').then((m) => m.GalleryView),
  models: () => import('./models.js').then((m) => m.ModelsView),
  settings: () => import('./settings.js').then((m) => m.SettingsView),
};
// pages that moved: Studio became the Image/Video/3D/Speech tabs, Control moved into Settings
const MOVED = { studio: '#/image', control: '#/settings' };
const MEDIA_VIEWS = { image: 'image', video: 'video', '3d': '3d', sound: 'audio' };  // tab -> the kind of job it runs

export async function refreshChats() {
  try { const r = await api.get('/api/chats', { quiet: true }); store.set({ chats: r.chats }); } catch { /* offline */ }
}
export async function refreshModels() {
  try {
    const r = await api.get('/api/llm/models', { quiet: true });
    store.set({ models: r.models || [], running: r.running || [], modelsError: r.error || null, modelsLoaded: !r.error });
  } catch { /* offline */ }
}
export async function refreshSettings() {
  const s = await api.get('/api/settings', { quiet: true });
  store.set({ settings: s });
  applyAppearance(s.appearance || {});
  return s;
}

export function applyAppearance(a) {
  const root = document.documentElement;
  const theme = a.theme === 'system' ? (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark') : (a.theme || 'dark');
  root.dataset.theme = theme;
  root.dataset.motion = a.motion === false ? 'off' : 'on';
  // the drifting background makes every glass panel redraw each frame: off unless you ask for it
  root.dataset.drift = a.drift === true && a.motion !== false ? 'on' : 'off';
  if (a.accent) root.style.setProperty('--accent', a.accent);
  setGlassLevel(a.glass ?? 1);
  const wp = a.wallpaper || 'aurora';
  root.dataset.wallpaper = wp.startsWith('/') || wp.startsWith('http') ? 'image' : wp;
  root.style.setProperty('--wallpaper-url', wp.startsWith('/') || wp.startsWith('http') ? `url("${wp}")` : 'none');
}

// below this width the conversation list is a slide-in drawer instead of a column
const NARROW = matchMedia('(max-width: 1100px)');

const NAV = [
  { view: 'chat', icon: 'chat', label: 'Chat' },
  { view: 'image', icon: 'image', label: 'Image' },
  { view: 'video', icon: 'film', label: 'Video' },
  { view: '3d', icon: 'box', label: '3D' },
  { view: 'speech', icon: 'wave', label: 'Speech' },
  { view: 'sound', icon: 'speaker', label: 'Sound' },
  { view: 'computer', icon: 'pointer', label: 'Computer' },
  { view: 'gallery', icon: 'grid', label: 'Gallery' },
  { view: 'models', icon: 'layers', label: 'Models' },
];
// Chat and Code share the Chat tab
const navOf = (view) => (view === 'code' ? 'chat' : view);
const lastChat = (mode) => sessionStorage.getItem(`prism-last-${mode}`);

function Rail({ route }) {
  const ref = useGlass({ bezel: 22, strength: 1.1, blur: 2 });
  const thumb = useGlass({ bezel: 14, strength: 1.4, blur: 0 });
  const items = useRef({});
  const [pos, setPos] = useState(null);
  const prevY = useRef(null);
  const sys = useStore((s) => s.system);
  const dls = useStore((s) => s.downloads);
  const gens = useStore((s) => s.genJobs);
  const activeDl = dls.filter((d) => d.status === 'running' || d.status === 'queued');
  const activeGen = gens.filter((g) => g.status === 'running' || g.status === 'queued');
  const view = navOf(route.view);
  const gpu = sys?.gpu?.gpus?.[0];
  const genKinds = new Set(activeGen.map((g) => g.kind || 'image'));
  // The bubble lives inside .rail-items, but Settings sits outside it at the bottom of the rail:
  // measure every item against the bubble's own container, not its offsetParent.
  const place = (squish) => {
    const el = items.current[view];
    const box = thumb.current?.parentElement;
    if (!el || !box) { setPos(null); return; }
    const y = Math.round(el.getBoundingClientRect().top - box.getBoundingClientRect().top);
    setPos(y);
    const th = thumb.current;
    if (squish && th && prevY.current != null && prevY.current !== y) {
      th.classList.remove('squish-y'); void th.offsetWidth; th.classList.add('squish-y');
    }
    prevY.current = y;
  };
  useLayoutEffect(() => place(true), [view]);
  // Settings moves when the window is resized or a meter appears above it
  useLayoutEffect(() => place(false), [!!gpu, activeDl.length > 0]);
  useEffect(() => {
    const on = () => place(false);
    window.addEventListener('resize', on);
    return () => window.removeEventListener('resize', on);
  }, [view]);
  const vram = gpu ? gpu.vram_used / gpu.vram_total : 0;
  const dlProgress = activeDl.length ? activeDl.reduce((a, d) => a + (d.progress || 0), 0) / activeDl.length : 0;
  return html`<nav ref=${ref} class="glass rail">
    <a class="rail-logo" href="#/chat" title="Prism"><span class="prism-glyph" /></a>
    <div class="rail-items">
      <div ref=${thumb} class="glass rail-thumb" style=${pos != null ? `transform:translateY(${pos}px)` : 'opacity:0'} />
      ${NAV.map((n) => html`<a ref=${(el) => (items.current[n.view] = el)} href=${`#/${n.view}`} class=${cls('rail-item', view === n.view && 'on')}
        onClick=${(e) => {
          e.preventDefault();
          // back to the conversation you were in (Chat or Code)
          if (n.view === 'chat') { const m = view === 'chat' ? route.view : (sessionStorage.getItem('prism-last-mode') || 'chat'); navigate(`#/${m}${lastChat(m) && view !== 'chat' ? `/${lastChat(m)}` : ''}`); }
          else navigate(`#/${n.view}`);
        }} title=${n.label}>
        <${Icon} name=${n.icon} size=${20} />
        <span class="rail-label">${n.label}</span>
        ${n.view === 'models' && activeDl.length > 0 && html`<span class="rail-dot pulse" />`}
        ${MEDIA_VIEWS[n.view] && genKinds.has(MEDIA_VIEWS[n.view]) && html`<span class="rail-dot pulse violet" />`}
      </a>`)}
    </div>
    <div class="grow" />
    ${activeDl.length > 0 && html`<a class="rail-meter" href="#/models/downloads" title=${`${activeDl.length} download(s)`}>
      <${Ring} value=${dlProgress} size=${34} stroke=${3}><${Icon} name="download" size=${13} /></${Ring}></a>`}
    ${gpu && html`<a class="rail-meter" href="#/settings" title=${`${gpu.name}\nVRAM ${fmtBytes(gpu.vram_used * 1048576)} / ${fmtBytes(gpu.vram_total * 1048576)}\nGPU ${gpu.util}% · ${gpu.temp}°C\nClick for what's using it`}>
      <${Ring} value=${vram} size=${34} stroke=${3} color=${vram > 0.9 ? 'var(--danger)' : null}><span class="ring-txt">${Math.round(vram * 100)}</span></${Ring}>
      <small>VRAM</small></a>`}
    <a ref=${(el) => (items.current.settings = el)} href="#/settings" class=${cls('rail-item', view === 'settings' && 'on')}
      onClick=${(e) => { e.preventDefault(); navigate('#/settings'); }} title="Settings"><${Icon} name="settings" size=${20} /><span class="rail-label rail-label-m">Settings</span></a>
  </nav>`;
}

function Sidebar({ route }) {
  const chats = useStore((s) => s.chats);
  const open = useStore((s) => s.sidebar);
  const [q, setQ] = useState('');
  const mode = route.view === 'code' ? 'code' : 'chat';
  const list = chats.filter((c) => c.mode === mode && (!q || (c.title + ' ' + c.preview).toLowerCase().includes(q.toLowerCase())));
  const groups = {};
  for (const c of list) (groups[c.pinned ? 'Pinned' : dayGroup(c.updated)] ||= []).push(c);
  const del = async (c, e) => {
    e.preventDefault(); e.stopPropagation();
    if (!(await ask({ title: `Delete "${c.title}"?`, body: "The conversation and all its messages are deleted. This can't be undone.", ok: "Delete", danger: true }))) return;
    await api.del(`/api/chats/${c.id}`);
    if (route.id === c.id) navigate(`#/${mode}`);
    refreshChats();
  };
  const pin = async (c, e) => {
    e.preventDefault(); e.stopPropagation();
    await api.patch(`/api/chats/${c.id}`, { pinned: !c.pinned });
    refreshChats();
  };
  const switchTo = (m) => { if (m === mode) return; const id = lastChat(m); navigate(`#/${m}${id ? `/${id}` : ''}`); };
  return html`<${Glass} as="aside" class=${cls('sidebar', !open && 'closed')} bezel=${20} strength=${1}>
    <div class="side-mode"><${Segmented} size="sm" value=${mode} onChange=${switchTo}
      options=${[{ value: 'chat', label: 'Chat', icon: 'chat' }, { value: 'code', label: 'Code', icon: 'code' }]} /></div>
    <div class="side-head">
      <button class="new-chat" onClick=${() => { store.set({ drawer: false }); navigate(`#/${mode}`); }}>
        <${Icon} name="plus" size=${17} /><span>${mode === 'code' ? 'New project session' : 'New chat'}</span>
      </button>
      <${IconButton} icon="side" title="Hide sidebar" onClick=${() => store.set(NARROW.matches ? { drawer: false } : { sidebar: false })} />
    </div>
    <div class="side-search"><${Icon} name="search" size=${15} /><input placeholder="Search" value=${q} onInput=${(e) => setQ(e.target.value)} /></div>
    <div class="side-list">
      ${list.length === 0 && html`<div class="side-empty">${q ? 'No matches' : mode === 'code' ? 'Open a project to start' : 'Your conversations will appear here'}</div>`}
      ${Object.entries(groups).map(([g, items]) => html`<div class="side-group">
        <div class="side-group-title">${g}</div>
        ${items.map((c, i) => html`<a key=${c.id} href=${`#/${mode}/${c.id}`} class=${cls('side-item', route.id === c.id && 'on')} style=${`--i:${i}`}
          onClick=${(e) => { e.preventDefault(); store.set({ drawer: false }); navigate(`#/${mode}/${c.id}`); }}>
          <span class="side-title">${c.running && html`<span class="live-dot" />`}${c.title}</span>
          <span class="side-sub">${mode === 'code' && c.workspace ? c.workspace.split('/').slice(-1)[0] : c.preview}</span>
          <span class="side-actions">
            <button title=${c.pinned ? 'Unpin' : 'Pin'} onClick=${(e) => pin(c, e)}><${Icon} name="pin" size=${13} /></button>
            <button title="Delete" onClick=${(e) => del(c, e)}><${Icon} name="trash" size=${13} /></button>
          </span>
        </a>`)}
      </div>`)}
    </div>
  </${Glass}>`;
}

function Background() {
  return html`<div class="bg" aria-hidden="true">
    <div class="bg-image" />
    <div class="blob b1" /><div class="blob b2" /><div class="blob b3" /><div class="blob b4" /><div class="blob b5" />
    <div class="bg-grain" />
  </div>`;
}

function EngineBanner() {
  const status = useStore((s) => s.status);
  const models = useStore((s) => s.models);
  const err = useStore((s) => s.modelsError);
  const updated = useStore((s) => s.updated);
  if (!status) return null;
  if (updated) {  // Prism updated itself: this page is still the old one
    return html`<${Glass} class="banner" bezel=${14}><${Icon} name="sparkle" size=${16} />
      <span>Prism has been updated. Reload to use the new version.</span>
      <button class="link" onClick=${() => location.reload()}>Reload</button>
    </${Glass}>`;
  }
  if (!status.ollama.up) {
    return html`<${Glass} class="banner" bezel=${14}><${Icon} name="alert" size=${16} />
      <span>${status.ollama.starting ? 'Starting Ollama…' : `Ollama isn't running${status.ollama.error ? ` — ${status.ollama.error}` : ''}.`}</span>
      ${!status.ollama.starting && html`<button class="link" onClick=${() => api.post('/api/engines/ollama/start').then(refreshAll)}>Start it</button>`}
    </${Glass}>`;
  }
  return null;
}

// One page crashing must never take the rail, sidebar and other pages down with it.
function ViewBoundary({ viewKey, children }) {
  const [error, reset] = useErrorBoundary((e) => console.error('view crashed:', e));
  const lastKey = useRef(viewKey);
  useEffect(() => {
    if (lastKey.current !== viewKey) { lastKey.current = viewKey; if (error) reset(); }
  }, [viewKey]);
  if (error) {
    return html`<div class="view-error">
      <h3>Something went wrong on this page</h3>
      <p class="muted">The rest of Prism is fine. Try again, or switch to another section.</p>
      <pre>${String(error && (error.stack || error.message) || error).split('\n').slice(0, 6).join('\n')}</pre>
      <button class="btn btn-glass glass" onClick=${reset}><span>Try again</span></button>
    </div>`;
  }
  return children;
}

// Every tab you open stays alive, hidden while you're elsewhere, so it's just as you left it when you come
// back: what you typed, the settings you picked, where you'd scrolled, what was playing.
function ViewHost({ route }) {
  const [comps, setComps] = useState({});        // view -> component, once loaded
  const [kept, setKept] = useState([]);           // views opened so far, in the order first opened
  const routes = useRef({});                      // the route each view last had
  const [err, setErr] = useState(null);
  const view = views[route.view] ? route.view : 'chat';
  routes.current[view] = route;
  useEffect(() => {
    let alive = true;
    setErr(null);
    if (!kept.includes(view)) setKept((k) => [...k, view]);
    if (!comps[view]) views[view]().then((C) => alive && setComps((c) => ({ ...c, [view]: C }))).catch((e) => { console.error(e); alive && setErr(e); });
    return () => { alive = false; };
  }, [view]);
  if (err) return html`<div class="view-error"><h3>This view failed to load</h3><pre>${String(err.stack || err)}</pre></div>`;
  return html`${!comps[view] && html`<div class="view-loading"><span class="spinner" /></div>`}
    ${kept.filter((v) => comps[v]).map((v) => {
      const C = comps[v], r = routes.current[v], on = v === view;
      const key = v + ':' + (v === 'chat' || v === 'code' ? r.id : '');
      return html`<div key=${v} class=${cls('view-slot', !on && 'off')} aria-hidden=${!on}>
        <${ViewBoundary} viewKey=${v + (on ? location.hash : '')}><${C} key=${key} id=${r.id} route=${r} active=${on} /></${ViewBoundary}>
      </div>`;
    })}`;
}

let pageVersion = null;  // the Prism version this page was loaded from
async function refreshAll() {
  const [st] = await Promise.allSettled([api.get('/api/status', { quiet: true })]);
  if (st.status === 'fulfilled') {
    const v = st.value.version;
    if (pageVersion === null) pageVersion = v;
    store.set({ status: st.value, updated: !!(v && pageVersion && v !== pageVersion) });
  }
  refreshModels();
}

// first run (and Settings → Scan my computer): the hardware scan and suggested models
function WelcomeHost() {
  const settings = useStore((s) => s.settings);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const on = () => setOpen(true);
    window.addEventListener('open-welcome', on);
    return () => window.removeEventListener('open-welcome', on);
  }, []);
  useEffect(() => { if (settings && !settings.welcomed) setOpen(true); }, [!!settings]);
  return html`<${Welcome} open=${open} onClose=${() => setOpen(false)} />`;
}

function App() {
  const [route, setRoute] = useState(parseRoute());
  const sidebar = useStore((s) => s.sidebar);
  const drawer = useStore((s) => s.drawer);
  const settings = useStore((s) => s.settings);
  useEffect(() => {
    let lastView = null;
    const on = () => {
      const r = parseRoute();
      if (MOVED[r.view]) { location.replace(MOVED[r.view]); return; }
      // leaving Image, Video or 3D: the failed and cancelled jobs there have been seen, so clear them
      // away (one that fails while you're elsewhere stays until you've been back)
      const left = MEDIA_VIEWS[lastView];
      if (left && r.view !== lastView) {
        store.set({ genJobs: store.get().genJobs.filter((j) => (j.kind || 'image') !== left || (j.status !== 'error' && j.status !== 'cancelled')) });
      }
      if (r.view === 'chat' || r.view === 'code') {
        sessionStorage.setItem('prism-last-mode', r.view);
        if (r.id) sessionStorage.setItem(`prism-last-${r.view}`, r.id); else sessionStorage.removeItem(`prism-last-${r.view}`);
      }
      lastView = r.view;
      setRoute(r);
      store.set({ route: r, drawer: false });
    };
    window.addEventListener('hashchange', on);
    on();
    refreshSettings();
    refreshChats();
    api.get('/api/remote', { quiet: true }).then((r) => store.set({ remote: r })).catch(() => {});
    refreshAll();
    let t1;
    // nothing to show while the window is hidden or minimised: don't keep the server busy
    const tick = async () => {
      if (!document.hidden) await refreshAll();
      const st = store.get().status;
      t1 = setTimeout(tick, st && st.ollama.up ? 15000 : 3000);
    };
    t1 = setTimeout(tick, 3000);
    const pollSys = async () => { if (document.hidden) return; try { store.set({ system: await api.get('/api/system', { quiet: true }) }); } catch { /* */ } };
    pollSys();
    const t2 = setInterval(pollSys, 4000);
    const onShow = () => { if (!document.hidden) { refreshAll(); pollSys(); } };
    document.addEventListener('visibilitychange', onShow);
    const off1 = listen('/api/downloads/events', (j) => {
      if (j.type === 'ping') return;
      const list = store.get().downloads.filter((d) => d.id !== j.id);
      store.set({ downloads: [j, ...list].sort((a, b) => b.created - a.created) });
      if (j.status === 'done') { toast(`Downloaded ${j.title}`, 'ok'); refreshModels(); window.dispatchEvent(new CustomEvent('models-changed')); }
      if (j.status === 'error') toast(`Download failed: ${j.title} — ${j.error}`, 'error', 8000);
    });
    const off2 = listen('/api/generate/events', (j) => {
      if (j.type === 'ping') return;
      const list = store.get().genJobs.filter((d) => d.id !== j.id);
      store.set({ genJobs: [j, ...list].sort((a, b) => b.created - a.created).slice(0, 60) });
      if (j.status === 'done') window.dispatchEvent(new CustomEvent('gallery-changed'));
    });
    // while a model works, the background holds still (it would make every glass panel redraw each frame)
    const offBusy = store.sub(() => {
      const st = store.get();
      const busy = st.genJobs.some((j) => j.status === 'running' || j.status === 'queued') || st.chats.some((c) => c.running);
      const v = busy ? 'on' : 'off';
      if (document.documentElement.dataset.busy !== v) document.documentElement.dataset.busy = v;
    });
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); navigate(`#/${parseRoute().view === 'code' ? 'code' : 'chat'}`); }
      if ((e.ctrlKey || e.metaKey) && e.key === '\\') { e.preventDefault(); store.set({ sidebar: !store.get().sidebar }); }
    };
    document.addEventListener('keydown', onKey);
    return () => { clearTimeout(t1); clearInterval(t2); off1(); off2(); offBusy(); document.removeEventListener('keydown', onKey); document.removeEventListener('visibilitychange', onShow); };
  }, []);
  const stopped = useStore((s) => s.stopped);
  if (stopped) {
    return html`<${Background} />
      <div class="stopped-screen"><${Glass} class="stopped-card" bezel=${26}>
        <span class="prism-glyph big" />
        <h2>Prism has stopped</h2>
        <p>Ollama and ComfyUI were shut down too. Start Prism again from the icon on your desktop.</p>
        <button class="btn btn-glass glass" onClick=${() => location.reload()}><span>Reload this page</span></button>
      </${Glass}></div>`;
  }
  const showSide = (route.view === 'chat' || route.view === 'code');
  return html`<${Background} />
    <div class=${cls('shell', showSide && sidebar && 'with-side', showSide && drawer && 'drawer')}>
      <${Rail} route=${route} />
      ${showSide && html`<${Sidebar} route=${route} />`}
      ${showSide && drawer && html`<div class="drawer-scrim" onClick=${() => store.set({ drawer: false })} />`}
      ${showSide && !sidebar && html`<button class="side-reveal glass" onClick=${() => store.set({ sidebar: true })} title="Show sidebar"><${Icon} name="side" size=${17} /></button>`}
      <main class="main" style="view-transition-name: main">
        <${EngineBanner} />
        ${settings ? html`<${ViewHost} route=${route} />` : html`<div class="view-loading"><span class="spinner" /></div>`}
      </main>
    </div>
    <${Lightbox} />
    <${WelcomeHost} />
    <${Toasts} />
    <${ConfirmHost} />`;
}

applyEffects();
render(html`<${App} />`, document.getElementById('app'));
