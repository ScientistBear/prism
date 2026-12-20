import { html, useState, useEffect, useRef, useLayoutEffect, useStore, cls, Icon, api, toast, navigate, store, copyText } from './lib.js';
import { Glass, IconButton, Button, Popover, ask } from './components.js';

export const mediaUrl = (m) => m.url || `/media/gallery/${m.file}`;
const EXPORTS = [['glb', 'GLB', 'Shape and colours · Blender, games, web'], ['obj', 'OBJ (zip)', 'With its material and texture'],
  ['stl', 'STL', 'Shape only · 3D printing'], ['ply', 'PLY', 'Shape and vertex data'], ['off', 'OFF', 'Shape only · simple text']];
// grids show a small copy (the lightbox and downloads keep the original)
export const thumbUrl = (m, w = 640) => (m.url || !/\.(png|jpe?g|webp)$/i.test(m.file || '') ? mediaUrl(m) : `/media/thumb/${m.file}?w=${w}`);

// where each kind of picture is made, and the gallery kind it lands as
export const KIND_VIEW = { image: 'image', video: 'video', '3d': '3d', audio: 'speech' };
const isSpeechClip = (m) => (m?.template || '').startsWith('tts_');
const viewOf = (m) => (m.kind === 'audio' && !isSpeechClip(m) ? 'sound' : KIND_VIEW[m.kind] || 'image');

// <model-viewer> (Google, Apache-2.0, ~1 MB with three.js) loads the first time a 3D model is shown
let mvLoad = null;
// relative, so it gets the same cache-busting /static/v<hash>/ prefix as the module importing it
const loadModelViewer = () => (mvLoad ||= import('../vendor/model-viewer.min.js'));

const isDeleted = (m, deleted) => !!m?.id && deleted.includes(m.id);

// ------------------------------------------------------------------ audio
const fmtTime = (s) => {
  if (!Number.isFinite(s) || s < 0) s = 0;
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
};
let playing = null; // one clip at a time: starting another pauses this one

// A small player that knows the clip's length before loading it (the native one shows 0:00 / 0:00).
export function AudioPlayer({ src, duration, autoplay, big }) {
  const a = useRef();
  const drag = useRef(false);
  const [t, setT] = useState(0);
  const [d, setD] = useState(duration || 0);
  const [on, setOn] = useState(false);
  useEffect(() => {
    const el = a.current;
    if (!el) return;
    const sync = () => setT(el.currentTime);
    const meta = () => Number.isFinite(el.duration) && el.duration > 0 && setD(el.duration);
    const play = () => { if (playing && playing !== el) playing.pause(); playing = el; setOn(true); };
    const stop = () => setOn(false);
    const end = () => { setOn(false); setT(0); el.currentTime = 0; };
    el.addEventListener('timeupdate', sync);
    el.addEventListener('loadedmetadata', meta);
    el.addEventListener('play', play);
    el.addEventListener('pause', stop);
    el.addEventListener('ended', end);
    if (autoplay) el.play().catch(() => {});
    return () => {
      el.pause();
      el.removeEventListener('timeupdate', sync); el.removeEventListener('loadedmetadata', meta);
      el.removeEventListener('play', play); el.removeEventListener('pause', stop); el.removeEventListener('ended', end);
    };
  }, [src]);
  // smooth progress while playing (timeupdate only fires a few times a second)
  useEffect(() => {
    if (!on) return;
    let raf;
    const tick = () => { if (a.current && !drag.current) setT(a.current.currentTime); raf = requestAnimationFrame(tick); };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [on]);
  const toggle = (e) => {
    e.stopPropagation();
    const el = a.current;
    if (el.paused) el.play().catch(() => toast("That clip can't be played", 'error'));
    else el.pause();
  };
  const seekTo = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const f = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    const total = d || a.current.duration || 0;
    if (!total) return;
    a.current.currentTime = f * total;
    setT(f * total);
  };
  const pct = d ? Math.min(100, (t / d) * 100) : 0;
  return html`<div class=${cls('aplayer', big && 'big', on && 'on')} onClick=${(e) => e.stopPropagation()}>
    <button class="aplayer-btn" onClick=${toggle} title=${on ? 'Pause' : 'Play'} aria-label=${on ? 'Pause' : 'Play'}>
      <${Icon} name=${on ? 'pause' : 'play'} size=${big ? 18 : 13} stroke=${0} class="filled" /></button>
    <div class="aplayer-track" role="slider" aria-label="Position" aria-valuemin="0" aria-valuemax=${Math.round(d)} aria-valuenow=${Math.round(t)}
      onPointerDown=${(e) => { e.stopPropagation(); drag.current = true; e.currentTarget.setPointerCapture(e.pointerId); seekTo(e); }}
      onPointerMove=${(e) => drag.current && seekTo(e)}
      onPointerUp=${() => { drag.current = false; }} onPointerCancel=${() => { drag.current = false; }}>
      <div class="aplayer-fill" style=${`width:${pct}%`} /><div class="aplayer-knob" style=${`left:${pct}%`} />
    </div>
    <span class="aplayer-time">${fmtTime(t)} / ${fmtTime(d)}</span>
    <audio ref=${a} src=${src} preload=${duration ? 'none' : 'metadata'} />
  </div>`;
}

const SOUND_NAMES = { SFX: 'Sound effect', 'One-shot': 'One-shot', Instrument: 'Instrument', Music: 'Music' };

// a speech clip or a sound: who's speaking (or what kind of sound), its words and a player
export function AudioCard({ m, onOpen }) {
  const p = m.params || {};
  return html`<div class="audio-card">
    <div class="audio-top" onClick=${() => onOpen && onOpen(m)}>
      <span class="audio-icon"><${Icon} name=${isSpeechClip(m) ? 'wave' : 'speaker'} size=${15} /></span>
      <span class="audio-meta"><b>${isSpeechClip(m) ? p.voice || 'Speech' : SOUND_NAMES[p.category] || 'Sound'}</b><small>${[m.model, p.instruction].filter(Boolean).join(' · ')}</small></span>
    </div>
    ${m.prompt && html`<div class="audio-text" onClick=${() => onOpen && onOpen(m)}>${m.prompt}</div>`}
    <${AudioPlayer} src=${mediaUrl(m)} duration=${m.duration} />
  </div>`;
}

// ------------------------------------------------------------------ 3D
// A tile shows a still of its model and runs the live 3D view only while it's pointed at: a live
// view per tile made a gallery of models crawl on slower computers. The first time a model is
// shown, the live view takes the still and Prism keeps it.
const GID = /^g_[0-9a-f]{6,32}$/;
function Model3DTile({ m, url, spin }) {
  const id = GID.test(m?.id || '') ? m.id : null;
  const [still, setStill] = useState(() => m?.poster || (id ? `/media/poster/${id}.webp` : null));
  const [ok, setOk] = useState(false);       // the still has loaded
  const [missing, setMissing] = useState(!still);
  const ref = useRef();
  const live = spin || missing;
  useEffect(() => {
    if (!missing || !id) return;
    const el = ref.current;
    if (!el) return;
    let gone = false;
    const take = async () => {
      // the next frames have the model drawn
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      if (gone || !el.toBlob) return;
      try {
        const blob = await el.toBlob({ mimeType: 'image/webp', qualityArgument: 0.9, idealAspect: false });
        if (gone || !blob?.size) return;
        const r = await fetch(`/api/gallery/${id}/poster`, { method: 'PUT', body: blob, headers: { 'content-type': blob.type } });
        if (!r.ok || gone) return;
        const j = await r.json();
        setStill(j.poster); setOk(false); setMissing(false);
      } catch { /* the live view stays */ }
    };
    el.addEventListener('load', take, { once: true });
    return () => { gone = true; el.removeEventListener('load', take); };
  }, [missing, id]);
  return html`<div class="model3d-tile">
    ${still && !missing && html`<img class=${cls('model3d-still', ok && 'loaded')} src=${still} alt="3D model" loading="lazy" decoding="async"
      onLoad=${() => setOk(true)} onError=${() => setMissing(true)} />`}
    ${live && html`<${Model3D} url=${url} spin=${spin} ref_=${ref} />`}
  </div>`;
}

export function Model3D({ url, interactive, spin, class: c, m, ref_ }) {
  if (m) return html`<${Model3DTile} m=${m} url=${url} spin=${spin} />`;
  return html`<${Model3DView} url=${url} interactive=${interactive} spin=${spin} class=${c} ref_=${ref_} />`;
}

function Model3DView({ url, interactive, spin, class: c, ref_ }) {
  const own = useRef();
  const ref = ref_ || own;
  useEffect(() => { loadModelViewer(); }, []);
  // a tile stands still until you point at it, then turns; it settles back to the front afterwards
  useEffect(() => {
    if (interactive || spin) return;
    const el = ref.current;
    try { el?.resetTurntableRotation?.(0); } catch { /* not upgraded yet */ }
  }, [spin]);
  return html`<model-viewer ref=${ref} class=${cls('model3d', c)} src=${url} alt="3D model" auto-rotate=${interactive || spin ? '' : undefined}
    auto-rotate-delay="0" rotation-per-second="30deg" camera-controls=${interactive ? '' : undefined} disable-zoom=${interactive ? undefined : ''}
    interaction-prompt="none" shadow-intensity="1" exposure="1.05" environment-image="neutral" loading=${interactive ? 'eager' : 'lazy'} touch-action="pan-y" />`;
}

// ------------------------------------------------------------------ tiles
const aspectOf = (m) => {
  const w = m.width || m.params?.width, h = m.height || m.params?.height;
  return w && h ? w / h : null;
};

export function MediaItem({ m, onOpen, compact, caption }) {
  const deleted = useStore((s) => s.deleted);
  const [broken, setBroken] = useState(false);  // its file is gone (deleted elsewhere)
  const [hover, setHover] = useState(false);
  if (broken || isDeleted(m, deleted)) return null;
  const url = mediaUrl(m);
  const ar = aspectOf(m);
  const open = () => onOpen && onOpen(m);
  const cap = caption && m.prompt && html`<div class="gallery-cap">${m.prompt}</div>`;
  if (m.kind === 'audio') {
    return html`<div class=${cls('media-item is-audio', compact && 'compact')}><${AudioCard} m=${m} onOpen=${onOpen} /></div>`;
  }
  if (m.kind === '3d') {
    return html`<div class=${cls('media-item is-3d', compact && 'compact')} onClick=${open}
      onMouseEnter=${() => setHover(true)} onMouseLeave=${() => setHover(false)}>
      <${Model3D} url=${url} m=${m} spin=${hover} />
      <span class="media-badge"><${Icon} name="box" size=${11} /> 3D</span>${cap}
    </div>`;
  }
  if (m.kind === 'video') {
    // still until hovered: shows its first frame, plays while the pointer is on it
    return html`<div class=${cls('media-item is-video', compact && 'compact')} onClick=${open} style=${ar ? `--ar:${ar}` : ''}>
      <video src=${`${url}#t=0.1`} muted loop playsinline preload="metadata" onError=${() => setBroken(true)}
        onMouseEnter=${(e) => e.target.play().catch(() => {})} onMouseLeave=${(e) => { e.target.pause(); e.target.currentTime = 0.1; }} />
      <span class="media-badge"><${Icon} name="play" size=${11} /> video</span>${cap}
    </div>`;
  }
  return html`<div class=${cls('media-item', compact && 'compact')} onClick=${open} style=${ar ? `--ar:${ar}` : ''}>
    <img src=${thumbUrl(m, Math.round(640 * Math.min(2, window.devicePixelRatio || 1)))} loading="lazy" decoding="async" alt=${m.prompt || m.name || ''}
      onLoad=${(e) => e.target.classList.add('loaded')} onError=${() => setBroken(true)} />${cap}
  </div>`;
}

export function MediaGrid({ items, onOpen }) {
  const deleted = useStore((s) => s.deleted);
  const shown = (items || []).filter((m) => !isDeleted(m, deleted));
  if (!shown.length) return null;
  return html`<div class=${cls('media-grid', `n${Math.min(shown.length, 4)}`)}>
    ${shown.map((m) => html`<${MediaItem} key=${m.id || m.url} m=${m} onOpen=${onOpen} />`)}
  </div>`;
}

// ------------------------------------------------------------------ masonry
// Items fill the columns left to right, row by row (CSS columns run top to bottom instead). Each
// cell is placed absolutely and measured, so new items slide the others along instead of
// re-mounting them.
function guessHeight(m, w) {
  if (m.estimate) return m.estimate(w);
  if (m.kind === 'audio') return 190;
  if (m.kind === '3d') return w;
  return w / (aspectOf(m) || (m.kind === 'video' ? 16 / 9 : 1));
}

export function MediaMasonry({ items, render, keyOf = (m) => m.id, min = 240, gap = 12, class: c }) {
  const ref = useRef();
  const [width, setWidth] = useState(0);
  const [heights, setHeights] = useState({});
  const [ready, setReady] = useState(false);
  const heightsRef = useRef(heights);
  heightsRef.current = heights;
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fit = () => { if (el.clientWidth > 0) setWidth(el.clientWidth); };  // 0 while its tab is hidden
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // measure every cell after each render, and again whenever one changes size (a picture loading)
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const next = { ...heightsRef.current };
      let changed = false;
      for (const cell of el.children) {
        const k = cell.dataset.k;
        const h = cell.offsetHeight;
        if (k && Math.abs((next[k] ?? -1) - h) > 0.5) { next[k] = h; changed = true; }
      }
      if (changed) setHeights(next);
    };
    measure();
    const ro = new ResizeObserver(measure);
    for (const cell of el.children) ro.observe(cell);
    return () => ro.disconnect();
  });
  useEffect(() => { if (width && !ready) requestAnimationFrame(() => setReady(true)); }, [width]);
  const narrow = width && width < 440;  // a phone: two columns of smaller tiles
  const g = narrow ? Math.min(gap, 8) : gap;
  const colMin = narrow ? Math.min(min, 150) : min;
  const cols = Math.max(1, Math.floor((width + g) / (colMin + g)));
  const colW = width ? (width - g * (cols - 1)) / cols : 0;
  const tops = new Array(cols).fill(0);
  const pos = items.map((m) => {
    let col = 0;
    for (let k = 1; k < cols; k++) if (tops[k] < tops[col] - 1) col = k;
    const k = String(keyOf(m));
    const y = tops[col];
    tops[col] += (heights[k] ?? guessHeight(m, colW)) + g;
    return { x: col * (colW + g), y };
  });
  const total = Math.max(0, ...tops) - g;
  return html`<div ref=${ref} class=${cls('masonry-abs', ready && 'ready', c)} style=${`height:${Math.max(0, total)}px`}>
    ${width > 0 && items.map((m, i) => html`<div key=${keyOf(m)} data-k=${keyOf(m)} class="masonry-cell"
      style=${`width:${colW}px;transform:translate(${pos[i].x}px,${pos[i].y}px)`}>${render(m, i)}</div>`)}
  </div>`;
}

// ------------------------------------------------------------------ lightbox
let openFn = null;
export const openLightbox = (m, list) => openFn && openFn(m, list);

export function Lightbox() {
  const [state, setState] = useState(null);
  const deleted = useStore((s) => s.deleted);
  useEffect(() => { openFn = (m, list) => setState({ m, list: list || [m] }); return () => (openFn = null); }, []);
  useEffect(() => {
    if (!state) return;
    const onKey = (e) => {
      if (e.target.closest?.('input, textarea')) return;
      if (e.key === 'Escape') setState(null);
      if (e.key === 'ArrowRight') step(1);
      if (e.key === 'ArrowLeft') step(-1);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [state]);
  if (!state) return null;
  const { m } = state;
  const list = state.list.filter((x) => !isDeleted(x, deleted));
  const i = list.findIndex((x) => (x.id || x.url) === (m.id || m.url));
  const step = (d) => { const n = list[(i + d + list.length) % list.length]; if (n) setState({ m: n, list }); };
  const url = mediaUrl(m);
  const isGallery = !!m.id && m.id.startsWith('g_');
  const noun = m.kind === 'video' ? 'video' : m.kind === '3d' ? '3D model' : m.kind === 'audio' ? 'speech clip' : 'image';
  const del = async () => {
    if (!(await ask({ title: `Delete this ${noun}?`, body: "It's removed from the gallery and deleted from disk. This can't be undone.",
      ok: 'Delete', danger: true, media: m.kind === '3d' || m.kind === 'audio' ? undefined : { url, kind: m.kind } }))) return;
    await api.del(`/api/gallery/${m.id}`);
    store.set({ deleted: [...store.get().deleted, m.id] });
    toast('Deleted', 'ok');
    setState(null);
    window.dispatchEvent(new CustomEvent('gallery-changed', { detail: { deleted: m.id } }));
  };
  const saveVoice = async () => {
    const name = await ask({ title: 'Keep this voice', body: 'Other clips can then speak in exactly this voice. Give it a name:', ok: 'Save voice', icon: 'user',
      input: { value: m.params?.voice && m.params.voice !== 'Custom' ? `${m.params.voice} (saved)` : 'My voice', placeholder: 'Voice name' } });
    if (!name) return;
    const fd = new FormData();
    fd.append('name', name);
    fd.append('from_gallery', m.id);
    await api.post('/api/tts/voices', fd);
    toast(`Saved "${name}": pick it under Voice in Speech`, 'ok');
  };
  const wallpaper = async () => {
    const s = store.get().settings;
    const appearance = { ...(s.appearance || {}), wallpaper: url };
    const next = await api.put('/api/settings', { appearance });
    store.set({ settings: { ...s, ...next } });
    toast('Set as wallpaper', 'ok');
  };
  // open the picture in Image, Video or 3D, ready to work on
  const send = (to) => {
    const route = { edit: '#/image/edit', video: '#/video', vedit: '#/video/edit', '3d': '#/3d', refine3d: '#/3d/refine',
      again: m.endless ? '#/video/endless' : `#/${viewOf(m)}` }[to];
    sessionStorage.setItem('prism-studio-prefill', JSON.stringify(to === 'vedit' ? { mode: to, video: m.id, video_url: mediaUrl(m) }
      : { mode: to, image: m.id, prompt: m.endless && m.story ? m.story.join('\n') : m.prompt || '', template: m.template, params: m.params, inputs: m.inputs }));
    setState(null);
    navigate(route);
    window.dispatchEvent(new CustomEvent('studio-prefill'));
  };
  const toChat = () => {
    sessionStorage.setItem('prism-chat-prefill', JSON.stringify({ text: `Look at ${m.id} and ` }));
    setState(null);
    navigate('#/chat');
  };
  const details = [...(m.endless ? [['clips', m.clips], ['length', `${Math.round(m.duration || 0)} s`]] : []),
    ...Object.entries(m.params || {}).filter(([k, v]) => v != null && v !== '' && k !== 'voice' && typeof v !== 'object')].slice(0, 8);
  return html`<div class="lightbox" onPointerDown=${(e) => e.target === e.currentTarget && setState(null)}>
    <div class="lb-stage" onPointerDown=${(e) => e.target === e.currentTarget && setState(null)}>
      ${m.kind === 'audio'
        ? html`<div class="lb-media lb-audio" key=${url}>
            <div class="lb-audio-voice"><span class="audio-icon"><${Icon} name=${isSpeechClip(m) ? 'wave' : 'speaker'} size=${18} /></span>
              <b>${isSpeechClip(m) ? m.params?.voice || 'Speech' : SOUND_NAMES[m.params?.category] || 'Sound'}</b></div>
            <div class="lb-audio-text">${m.prompt}</div><${AudioPlayer} src=${url} duration=${m.duration} autoplay big /></div>`
        : m.kind === '3d'
        ? html`<${Model3D} key=${url} url=${url} interactive class="lb-media lb-3d" />`
        : m.kind === 'video'
        ? html`<video key=${url} src=${url} controls autoplay loop playsinline class="lb-media" />`
        : html`<img key=${url} src=${url} class="lb-media" />`}
      ${list.length > 1 && html`<button class="lb-nav prev" aria-label="Previous" onClick=${() => step(-1)}><${Icon} name="chevron" size=${22} style="transform:rotate(180deg)" /></button>
        <button class="lb-nav next" aria-label="Next" onClick=${() => step(1)}><${Icon} name="chevron" size=${22} /></button>`}
    </div>
    <${Glass} class="lb-panel" bezel=${22}>
      <div class="lb-head">
        <div><b>${m.model || m.name || 'Media'}</b>${m.width ? html`<small>${m.width}×${m.height}</small>` : m.duration ? html`<small>${fmtTime(m.duration)}</small>` : ''}</div>
        <${IconButton} icon="x" title="Close" onClick=${() => setState(null)} />
      </div>
      ${m.prompt && m.kind !== 'audio' && html`<div class="lb-prompt">${m.prompt}</div>`}
      ${details.length > 0 && html`<div class="lb-params">${details.map(([k, v]) => html`<span><i>${k}</i> ${String(v)}</span>`)}</div>`}
      <div class="lb-actions">
        ${m.kind === '3d' && isGallery ? html`<${Popover} width=${230} class="select-pop" trigger=${({ toggle }) => html`
            <${Button} size="sm" icon="download" onClick=${toggle}>Save as…</${Button}>`}>
            ${({ close }) => html`<div class="select-list">${EXPORTS.map(([f, label, hint]) => html`
              <a class="select-opt" href=${f === 'glb' ? url : `/api/gallery/${m.id}/export?format=${f}`} download onClick=${() => { close(); if (f !== 'glb') toast(`Converting to ${f.toUpperCase()}…`); }}>
                <span>${label}</span><small>${hint}</small></a>`)}</div>`}
          </${Popover}>`
        : html`<a class="btn btn-glass btn-sm glass" href=${url} download><${Icon} name="download" size=${15} /><span>Save</span></a>`}
        ${m.prompt && html`<${Button} size="sm" icon="copy" onClick=${() => copyText(m.prompt)}>${m.kind === 'audio' ? 'Text' : 'Prompt'}</${Button}>`}
        ${isGallery && m.kind === 'image' && html`<${Button} size="sm" icon="film" onClick=${() => send('video')}>Animate</${Button}>`}
        ${isGallery && m.kind === 'image' && html`<${Button} size="sm" icon="wand" onClick=${() => send('edit')}>Edit</${Button}>`}
        ${isGallery && m.kind === 'image' && html`<${Button} size="sm" icon="box" onClick=${() => send('3d')} title="Turn this picture into a 3D model">3D</${Button}>`}
        ${isGallery && m.kind === 'video' && html`<${Button} size="sm" icon="wand" onClick=${() => send('vedit')} title="Change this video by describing what to change">Edit</${Button}>`}
        ${isGallery && m.kind !== '3d' && !isSpeechClip(m) && html`<${Button} size="sm" icon="refresh" onClick=${() => send('again')}>Remix</${Button}>`}
        ${isGallery && m.kind === '3d' && m.inputs?.length > 0 && !m.untextured && html`<${Button} size="sm" icon="refresh" onClick=${() => send('again')} title="Open its picture and settings in 3D to make it again">Remake</${Button}>`}
        ${isGallery && m.kind === '3d' && !m.untextured && html`<${Button} size="sm" icon="sparkle" onClick=${() => send('refine3d')} title="Sharpen its shape with Hi3D">Refine</${Button}>`}
        ${isGallery && isSpeechClip(m) && html`<${Button} size="sm" icon="user" onClick=${saveVoice} title="Keep this voice so other clips can use it">Use as voice</${Button}>`}
        ${isGallery && html`<${Button} size="sm" icon="chat" onClick=${toChat}>Ask about it</${Button}>`}
        ${m.kind === 'image' && html`<${Button} size="sm" icon="wallpaper" onClick=${wallpaper}>Wallpaper</${Button}>`}
        ${isGallery && html`<${Button} size="sm" variant="danger" icon="trash" onClick=${del}>Delete</${Button}>`}
      </div>
    </${Glass}>
  </div>`;
}
