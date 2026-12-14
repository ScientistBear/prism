import { html, render, useState, useEffect, useRef, useLayoutEffect, useGlass, useStore, store, cls, Icon, trackLight } from './lib.js';

// A floating glass surface with real refraction.
export function Glass({ as = 'div', class: c, children, bezel, strength, blur, light, style, ...rest }) {
  const ref = useGlass({ bezel, strength, blur });
  const Tag = as;
  return html`<${Tag} ref=${ref} class=${cls('glass', light && 'glass-light', c)} style=${style} onPointerMove=${light ? trackLight : undefined} ...${rest}>${children}</${Tag}>`;
}

export function Button({ children, icon, variant = 'glass', size = 'md', class: c, loading, ...rest }) {
  const ref = useGlass({ bezel: 10, strength: 0.8, blur: 1 }, []);
  const isGlass = variant === 'glass';
  return html`<button ref=${isGlass ? ref : undefined} class=${cls('btn', `btn-${variant}`, `btn-${size}`, isGlass && 'glass', loading && 'is-loading', c)} ...${rest}>
    ${loading ? html`<span class="spinner" />` : icon && html`<${Icon} name=${icon} size=${size === 'sm' ? 15 : 17} />`}
    ${children && html`<span>${children}</span>`}
  </button>`;
}

export function IconButton({ icon, title, active, class: c, size = 18, ...rest }) {
  return html`<button class=${cls('icon-btn', active && 'active', c)} title=${title} aria-label=${title} ...${rest}><${Icon} name=${icon} size=${size} /></button>`;
}

// Segmented control with a liquid thumb that stretches as it moves.
export function Segmented({ options, value, onChange, class: c, size = 'md' }) {
  const wrap = useGlass({ bezel: 12, strength: 0.9, blur: 1 });
  const thumbRef = useGlass({ bezel: 10, strength: 1.3, blur: 0 });
  const btns = useRef([]);
  const [pos, setPos] = useState(null);
  const prev = useRef(null);
  const idx = Math.max(0, options.findIndex((o) => o.value === value));
  const measure = (squish) => {
    const b = btns.current[idx];
    if (!b) return;
    const next = { x: b.offsetLeft, w: b.offsetWidth };
    if (prev.current && prev.current.x === next.x && prev.current.w === next.w) return;
    setPos(next);
    const th = thumbRef.current;
    if (squish && th && prev.current && prev.current.x !== next.x) {
      th.classList.remove('squish');
      void th.offsetWidth;
      th.classList.add('squish');
    }
    prev.current = next;
  };
  useLayoutEffect(() => measure(true), [idx, options.length]);
  // buttons that stretch to fill the control change size after the first layout: keep the bubble on them
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => measure(false));
    ro.observe(el);
    for (const b of btns.current) if (b) ro.observe(b);
    return () => ro.disconnect();
  }, [idx, options.length]);
  return html`<div ref=${wrap} class=${cls('glass segmented', `seg-${size}`, c)} role="tablist">
    <div ref=${thumbRef} class="glass seg-thumb" style=${pos ? `transform: translateX(${pos.x}px); width:${pos.w}px` : 'opacity:0'} />
    ${options.map((o, i) => html`<button role="tab" aria-selected=${o.value === value} ref=${(el) => (btns.current[i] = el)}
      class=${cls('seg-btn', o.value === value && 'on')} onClick=${() => onChange(o.value)} title=${o.title || ''}>
      ${o.icon && html`<${Icon} name=${o.icon} size=${15} />`}<span>${o.label}</span>
    </button>`)}
  </div>`;
}

// A small (i) beside a label: point at it (or tap it) to read what the setting does, instead of a
// line of small print under every control.
export function Info({ children, text }) {
  const [open, setOpen] = useState(false);
  const content = text ?? children;
  if (!content || (Array.isArray(content) && !content.filter(Boolean).length)) return null;
  const mouse = (e) => e.pointerType === 'mouse';
  return html`<span class="info-wrap" onPointerEnter=${(e) => mouse(e) && setOpen(true)} onPointerLeave=${(e) => mouse(e) && setOpen(false)}>
    <${Popover} open=${open} onOpenChange=${setOpen} width=${290} class="info-pop" trigger=${({ toggle }) => html`
      <button type="button" class="info-btn" aria-label="What is this?" aria-expanded=${open}
        onClick=${(e) => { e.preventDefault(); e.stopPropagation(); toggle(); }}><${Icon} name="info" size=${14} /></button>`}>
      <div class="info-text">${content}</div>
    </${Popover}>
  </span>`;
}

export function Toggle({ checked, onChange, label, hint, disabled }) {
  return html`<label class=${cls('toggle-row', disabled && 'disabled')}>
    <span class="toggle-text"><span>${label}<${Info}>${hint}</${Info}></span></span>
    <button type="button" role="switch" aria-checked=${!!checked} class=${cls('toggle', checked && 'on')} disabled=${disabled}
      onClick=${() => !disabled && onChange(!checked)}><span class="knob" /></button>
  </label>`;
}

// `edit` ({ min, max, step, unit }) makes the number clickable to type a value, which may go past
// the slider's own range up to edit.max.
export function Slider({ value, min, max, step = 1, onInput, onChange, format, label, marks, edit }) {
  const pct = Math.min(100, Math.max(0, ((value - min) / (max - min)) * 100));
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const box = useRef();
  useEffect(() => { if (editing && box.current) { box.current.focus(); box.current.select(); } }, [editing]);
  const commit = () => {
    if (!editing) return;
    setEditing(false);
    const n = parseFloat(String(draft).replace(',', '.'));
    if (!Number.isFinite(n)) return;
    const st = edit.step ?? step;
    const v = Math.min(edit.max ?? max, Math.max(edit.min ?? min, Math.round(n / st) * st));
    onInput && onInput(v);
    onChange && onChange(v);
  };
  const shown = format ? format(value) : value;
  return html`<div class="slider-wrap">
    ${label && html`<div class="slider-head"><span>${label}</span>${!edit ? html`<b>${shown}</b>`
      : editing ? html`<span class="slider-edit"><input ref=${box} type="number" inputmode="decimal" min=${edit.min ?? min} max=${edit.max ?? max} step=${edit.step ?? step}
          value=${draft} onInput=${(e) => setDraft(e.target.value)} onBlur=${commit}
          onKeyDown=${(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setEditing(false); } }} />${edit.unit && html`<span>${edit.unit}</span>`}</span>`
      : html`<button type="button" class="slider-value" title="Click to type a value" onClick=${() => { setDraft(String(value)); setEditing(true); }}>${shown}</button>`}</div>`}
    <input type="range" class="slider" min=${min} max=${max} step=${step} value=${value} style=${`--p:${pct}%`}
      onInput=${(e) => onInput && onInput(Number(e.target.value))} onChange=${(e) => onChange && onChange(Number(e.target.value))} />
    ${marks && html`<div class="slider-marks">${marks.map((m) => html`<span>${m}</span>`)}</div>`}
  </div>`;
}

export function Field({ label, hint, children, row }) {
  return html`<label class=${cls('field', row && 'field-row')}>
    <span class="field-label">${label}<${Info}>${hint}</${Info}></span>
    ${children}
  </label>`;
}

// Popover anchored to its trigger; closes on outside click / Escape.
// The open panel is drawn in its own layer on <body>, not inside the page: rows that animate in get a
// layer of their own, and a menu inside one was covered by the rows below it (which then took the clicks).
export function Popover({ trigger, children, align = 'left', width, open: ctrlOpen, onOpenChange, class: c, up }) {
  const [openState, setOpenState] = useState(false);
  const open = ctrlOpen ?? openState;
  const setOpen = (v) => { onOpenChange ? onOpenChange(v) : setOpenState(v); };
  const root = useRef();
  const layer = useRef(null);
  const [pos, setPos] = useState(null);
  const place = () => {
    const r = root.current?.getBoundingClientRect();
    if (!r) return;
    const vw = window.innerWidth, vh = window.innerHeight, gap = 8, edge = 10;
    const below = vh - r.bottom - gap - edge, above = r.top - gap - edge;
    const goUp = up || (below < 220 && above > below);
    const w = width ? Math.min(width, vw - 2 * edge) : null;
    const p = { maxHeight: Math.max(160, Math.min(640, (goUp ? above : below))), up: goUp };
    if (align === 'right') p.right = Math.max(edge, vw - r.right);
    else p.left = Math.max(edge, Math.min(r.left, vw - (w || 240) - edge));
    if (goUp) p.bottom = vh - r.top + gap; else p.top = r.bottom + gap;
    if (w) p.width = w;
    setPos(p);
  };
  useLayoutEffect(() => {
    if (!open) return;
    place();
    const on = () => place();
    window.addEventListener('resize', on);
    document.addEventListener('scroll', on, true);
    return () => { window.removeEventListener('resize', on); document.removeEventListener('scroll', on, true); };
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const inside = (t) => (root.current && root.current.contains(t)) || (layer.current && layer.current.contains(t));
    const onDown = (e) => { if (!inside(e.target)) setOpen(false); };
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false); };
    setTimeout(() => document.addEventListener('pointerdown', onDown), 0);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('pointerdown', onDown); document.removeEventListener('keydown', onKey); };
  }, [open]);
  // draw (or clear) the panel in its layer after every render, so its contents stay current
  useLayoutEffect(() => {
    if (!open || !pos) {
      if (layer.current) { render(null, layer.current); layer.current.remove(); layer.current = null; }
      return;
    }
    if (!layer.current) {
      layer.current = document.createElement('div');
      layer.current.className = 'pop-layer';
      document.body.appendChild(layer.current);
    }
    const px = (v) => (v == null ? '' : `${Math.round(v)}px`);
    const style = `top:${px(pos.top)};bottom:${px(pos.bottom)};left:${px(pos.left)};right:${px(pos.right)};width:${px(pos.width)};max-height:${px(pos.maxHeight)}`;
    render(html`<${Glass} class=${cls('popover', `pop-${align}`, pos.up && 'pop-up', c)} style=${style} bezel=${18} strength=${1.1}>
      ${typeof children === 'function' ? children({ close: () => setOpen(false) }) : children}
    </${Glass}>`, layer.current);
  });
  useEffect(() => () => { if (layer.current) { render(null, layer.current); layer.current.remove(); layer.current = null; } }, []);
  return html`<div class=${cls('popover-root', open && 'open')} ref=${root}>
    ${trigger({ open, toggle: () => setOpen(!open), close: () => setOpen(false) })}
  </div>`;
}

export function Modal({ open, onClose, title, children, wide, class: c, actions }) {
  const [closing, setClosing] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (e) => { if (e.key === 'Escape') close(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open]);
  const close = () => { setClosing(true); setTimeout(() => { setClosing(false); onClose && onClose(); }, 220); };
  if (!open) return null;
  return html`<div class=${cls('modal-scrim', closing && 'closing')} onPointerDown=${(e) => e.target === e.currentTarget && close()}>
    <${Glass} class=${cls('modal', wide && 'modal-wide', c)} bezel=${26} strength=${1}>
      ${title && html`<div class="modal-head"><h3>${title}</h3><${IconButton} icon="x" title="Close" onClick=${close} /></div>`}
      <div class="modal-body">${children}</div>
      ${actions && html`<div class="modal-actions">${actions}</div>`}
    </${Glass}>
  </div>`;
}

export function Progress({ value, indeterminate, small }) {
  return html`<div class=${cls('progress', indeterminate && 'indeterminate', small && 'small')}>
    <div class="progress-fill" style=${`width:${Math.round((value || 0) * 1000) / 10}%`} />
  </div>`;
}

export function Ring({ value = 0, size = 34, stroke = 3.5, children, color }) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  return html`<div class="ring" style=${`width:${size}px;height:${size}px`}>
    <svg width=${size} height=${size}><circle cx=${size / 2} cy=${size / 2} r=${r} class="ring-bg" stroke-width=${stroke} />
      <circle cx=${size / 2} cy=${size / 2} r=${r} class="ring-fg" stroke-width=${stroke} stroke-dasharray=${c}
        stroke-dashoffset=${c * (1 - Math.min(1, Math.max(0, value)))} style=${color ? `stroke:${color}` : ''} /></svg>
    <div class="ring-label">${children}</div>
  </div>`;
}

export function Chip({ children, icon, active, onClick, tone, class: c, title }) {
  return html`<button class=${cls('chip', active && 'on', tone && `chip-${tone}`, c)} onClick=${onClick} title=${title} type="button">
    ${icon && html`<${Icon} name=${icon} size=${13} />`}${children}</button>`;
}

export function Badge({ children, tone = 'plain', icon, title }) {
  return html`<span class=${`badge badge-${tone}`} title=${title}>${icon && html`<${Icon} name=${icon} size=${12} />`}${children}</span>`;
}

export function Empty({ icon, title, children }) {
  return html`<div class="empty">
    <div class="empty-icon"><${Icon} name=${icon} size=${28} /></div>
    <h3>${title}</h3>
    <div class="empty-body">${children}</div>
  </div>`;
}

export function Toasts() {
  const toasts = useStore((s) => s.toasts);
  return html`<div class="toasts">${toasts.map((t) => html`<${Glass} key=${t.id} class=${cls('toast', `toast-${t.kind}`, t.leaving && 'leaving')} bezel=${14}>
    <${Icon} name=${t.kind === 'error' ? 'alert' : t.kind === 'ok' ? 'check' : 'info'} size=${16} /><span>${t.text}</span>
  </${Glass}>`)}</div>`;
}

export function Select({ value, options, onChange, placeholder = 'Choose…', class: c, width = 300, renderOption, up }) {
  const cur = options.find((o) => o.value === value);
  return html`<${Popover} class=${cls('select-pop', c)} width=${width} up=${up} trigger=${({ toggle, open }) => html`
    <button type="button" class=${cls('select-btn', open && 'open')} onClick=${toggle}>
      <span class="select-val">${cur ? cur.label : html`<i>${placeholder}</i>`}</span><${Icon} name="down" size=${14} />
    </button>`}>
    ${({ close }) => html`<div class="select-list">${options.length ? options.map((o) => html`
      <button type="button" class=${cls('select-opt', o.value === value && 'on')} onClick=${() => { onChange(o.value); close(); }}>
        ${renderOption ? renderOption(o) : html`<span>${o.label}</span>${o.hint && html`<small>${o.hint}</small>`}`}
        ${o.value === value && html`<${Icon} name="check" size=${14} class="select-check" />`}
      </button>`) : html`<div class="select-empty">Nothing here yet</div>`}</div>`}
  </${Popover}>`;
}

export function Spinner({ size = 16 }) {
  return html`<span class="spinner" style=${`width:${size}px;height:${size}px`} />`;
}

// ------------------------------------------------------------------ confirm dialog
// `await ask({ title, body, ok, cancel, danger, icon, media })` → true/false, in place of window.confirm.
// With `input: { value, placeholder }` it asks for text instead and gives back the text, or false.
// `media` ({ url, kind }) shows what is about to be deleted.
export function ask(opts) {
  return new Promise((resolve) => {
    const prev = store.get().confirm;
    if (prev) prev.resolve(false);
    store.set({ confirm: { ...opts, resolve } });
  });
}

export function confirmDialog(text) {
  return ask({ title: text, ok: 'OK' });
}

export function ConfirmHost() {
  const c = useStore((s) => s.confirm);
  const [closing, setClosing] = useState(false);
  const shut = useRef(false);
  const [text, setText] = useState('');
  const done = (v) => {
    if (!c || shut.current) return;
    if (v && c.input) { if (!text.trim()) return; v = text.trim(); }
    shut.current = true;
    setClosing(true);
    setTimeout(() => { store.set({ confirm: null }); setClosing(false); c.resolve(v); }, 170);
  };
  const doneRef = useRef(done);
  doneRef.current = done;
  useEffect(() => {
    if (!c) return;
    shut.current = false;
    setText(c.input?.value || '');
    // keys belong to the dialog while it's open, not to the viewer behind it
    const onKey = (e) => {
      if (e.key === 'Tab') return;
      e.stopPropagation();
      if (e.key === 'Escape') { e.preventDefault(); doneRef.current(false); }
      else if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); doneRef.current(true); }
    };
    window.addEventListener('keydown', onKey, true);
    const t = setTimeout(() => { const box = document.querySelector('.confirm input'); if (box) { box.focus(); box.select(); } else document.querySelector('.confirm [data-ok]')?.focus(); }, 40);
    return () => { window.removeEventListener('keydown', onKey, true); clearTimeout(t); };
  }, [c]);
  if (!c) return null;
  const m = c.media;
  return html`<div class=${cls('modal-scrim confirm-scrim', closing && 'closing')} onPointerDown=${(e) => e.target === e.currentTarget && done(false)}>
    <${Glass} class=${cls('modal confirm', c.danger && 'is-danger')} bezel=${26} strength=${1} role="alertdialog" aria-modal="true">
      ${m?.url
        ? html`<div class="confirm-media">${m.kind === 'video'
          ? html`<video src=${m.url} muted playsinline autoplay loop preload="metadata" />`
          : html`<img src=${m.url} alt="" />`}</div>`
        : html`<div class="confirm-icon"><${Icon} name=${c.icon || (c.danger ? 'trash' : 'alert')} size=${22} /></div>`}
      <div class="confirm-text">
        <h3>${c.title}</h3>
        ${c.body && html`<p>${c.body}</p>`}
      </div>
      ${c.input && html`<input class="input confirm-input" value=${text} placeholder=${c.input.placeholder || ''} onInput=${(e) => setText(e.target.value)} />`}
      <div class="confirm-actions">
        <button class="btn btn-ghost btn-md" onClick=${() => done(false)}><span>${c.cancel || 'Cancel'}</span></button>
        <button data-ok class=${cls('btn btn-md', c.danger ? 'btn-danger-solid' : 'btn-primary')} onClick=${() => done(true)}>
          ${c.danger && html`<${Icon} name=${c.icon || 'trash'} size=${16} />`}<span>${c.ok || 'OK'}</span></button>
      </div>
    </${Glass}>
  </div>`;
}

// how hard a reasoning model thinks (Settings and the chat settings popover)
export const EFFORTS = [{ value: 'low', label: 'Low' }, { value: 'medium', label: 'Medium' }, { value: 'high', label: 'High' }];

// Cards in columns that each stack from the top, so a short card isn't pushed below the tallest
// one in the row above (what a plain grid does). Reading order stays left to right.
export function Masonry({ min, gap, children, class: className }) {
  const ref = useRef();
  const [cols, setCols] = useState(1);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fit = () => setCols(Math.max(1, Math.floor((el.clientWidth + gap) / (min + gap))));
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, [min, gap]);
  const kids = (Array.isArray(children) ? children : [children]).flat().filter(Boolean);
  const columns = Array.from({ length: cols }, (_, c) => kids.filter((_, i) => i % cols === c));
  return html`<div ref=${ref} class=${cls('masonry', className)} style=${`gap:${gap}px`}>
    ${columns.map((col, c) => html`<div class="masonry-col" key=${c} style=${`gap:${gap}px`}>${col}</div>`)}
  </div>`;
}
