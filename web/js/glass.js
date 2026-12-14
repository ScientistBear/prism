// Liquid glass: real refraction for backdrop-filter.
//
// For every glass surface we model a slab of glass with a rounded-rectangle outline whose
// edge curves down like a squircle bezel. Light passing through the bezel is bent (Snell's
// law, n = 1.5); we precompute how far each pixel's view is shifted and bake that into a
// displacement map, which an SVG <feDisplacementMap> applies to whatever sits behind the
// element. Chromium supports SVG filters in backdrop-filter; other engines get frosted blur.

const NS = 'http://www.w3.org/2000/svg';
const UA = navigator.userAgent;
export const canRefract = /Chrome\/|Chromium\/|Edg\//.test(UA) && !/Firefox\//.test(UA) && CSS.supports('backdrop-filter', 'url(#a)');

let root = null;
let counter = 0;
let level = 1; // 0 = off (frosted only), 1 = full
const live = new Set();

function ensureRoot() {
  if (root) return root;
  root = document.createElementNS(NS, 'svg');
  root.setAttribute('width', '0');
  root.setAttribute('height', '0');
  root.setAttribute('aria-hidden', 'true');
  root.style.cssText = 'position:absolute;width:0;height:0;overflow:hidden;pointer-events:none';
  document.body.appendChild(root);
  return root;
}

// Displacement magnitude across the bezel, from the outer edge (0) to where the top turns flat (1).
const SAMPLES = 128;
const PROFILE = (() => {
  const h = (x) => Math.pow(1 - Math.pow(1 - Math.min(Math.max(x, 0), 1), 4), 0.25);
  const n = 1.5;
  const out = new Float32Array(SAMPLES);
  let max = 0;
  for (let i = 0; i < SAMPLES; i++) {
    const x = Math.min(0.999, Math.max(0.001, i / (SAMPLES - 1)));
    const e = 1e-3;
    const slope = (h(x + e) - h(x - e)) / (2 * e);
    const t1 = Math.atan(slope);
    const t2 = Math.asin(Math.sin(t1) / n);
    const d = Math.tan(t1 - t2) * h(x);
    out[i] = d;
    if (d > max) max = d;
  }
  for (let i = 0; i < SAMPLES; i++) out[i] /= max || 1;
  return out;
})();

function buildMap(w, h, r, bezel, res) {
  const W = Math.max(2, Math.round(w * res));
  const H = Math.max(2, Math.round(h * res));
  const R = Math.min(r * res, W / 2, H / 2);
  const B = Math.max(1, bezel * res);
  const c = document.createElement('canvas');
  c.width = W;
  c.height = H;
  const ctx = c.getContext('2d');
  const img = ctx.createImageData(W, H);
  const d = img.data;
  // neutral fill
  for (let i = 0; i < d.length; i += 4) {
    d[i] = 128; d[i + 1] = 128; d[i + 2] = 128; d[i + 3] = 255;
  }
  const cx = W / 2, cy = H / 2;
  const hx = W / 2 - R, hy = H / 2 - R;
  const band = Math.ceil(B + R) + 1;
  const visit = (x, y) => {
    const px = x + 0.5 - cx, py = y + 0.5 - cy;
    const ax = Math.abs(px), ay = Math.abs(py);
    const qx = ax - hx, qy = ay - hy;
    let dist, nx, ny;
    if (qx > 0 && qy > 0) {
      const len = Math.hypot(qx, qy);
      dist = R - len;
      nx = (qx / (len || 1)) * Math.sign(px);
      ny = (qy / (len || 1)) * Math.sign(py);
    } else if (qx > qy) {
      dist = R - qx;
      nx = Math.sign(px); ny = 0;
    } else {
      dist = R - qy;
      nx = 0; ny = Math.sign(py);
    }
    if (dist < 0 || dist >= B) return;
    const t = dist / B;
    const mag = PROFILE[Math.min(SAMPLES - 1, Math.floor(t * (SAMPLES - 1)))];
    const i = (y * W + x) * 4;
    // sample from further inside the glass: the rim shows a squeezed, magnified view
    d[i] = 128 - nx * mag * 127;
    d[i + 1] = 128 - ny * mag * 127;
  };
  for (let y = 0; y < H; y++) {
    if (y < band || y >= H - band) {
      for (let x = 0; x < W; x++) visit(x, y);
    } else {
      for (let x = 0; x < Math.min(band, W); x++) visit(x, y);
      for (let x = Math.max(band, W - band); x < W; x++) visit(x, y);
    }
  }
  ctx.putImageData(img, 0, 0);
  return c.toDataURL('image/png');
}

function makeFilter(id) {
  const f = document.createElementNS(NS, 'filter');
  f.setAttribute('id', id);
  f.setAttribute('filterUnits', 'userSpaceOnUse');
  f.setAttribute('primitiveUnits', 'userSpaceOnUse');
  f.setAttribute('color-interpolation-filters', 'sRGB');
  f.innerHTML = `
    <feGaussianBlur in="SourceGraphic" stdDeviation="2" result="blur"/>
    <feImage result="map" preserveAspectRatio="none"/>
    <feDisplacementMap in="blur" in2="map" xChannelSelector="R" yChannelSelector="G" result="refract"/>
    <feColorMatrix in="refract" type="saturate" values="1.6"/>`;
  ensureRoot().appendChild(f);
  return f;
}

/**
 * Give an element real liquid glass. Returns a cleanup function.
 * opts: { bezel (px), strength (0..2), blur (px), radius (px, default from CSS) }
 */
export function attachGlass(el, opts = {}) {
  if (!el) return () => {};
  if (!canRefract) {
    el.classList.add('glass-fallback');
    return () => {};
  }
  const id = `lg${++counter}`;
  const filter = makeFilter(id);
  const [blurNode, imageNode, dispNode] = filter.children;
  let lastKey = '';
  let raf = 0;

  const update = () => {
    raf = 0;
    if (!el.isConnected) return;
    const w = el.offsetWidth, h = el.offsetHeight;
    if (!w || !h) return;
    const cs = getComputedStyle(el);
    const radius = opts.radius ?? (parseFloat(cs.borderTopLeftRadius) || 0);
    const bezel = Math.min(opts.bezel ?? Math.max(10, Math.min(28, Math.min(w, h) * 0.3)), Math.min(w, h) / 2);
    const strength = (opts.strength ?? 1) * level;
    const blur = opts.blur ?? 2;
    const key = `${w}x${h}r${radius}b${bezel}s${strength}l${blur}`;
    if (key === lastKey) return;
    lastKey = key;
    if (strength <= 0.01) {
      el.style.backdropFilter = '';
      el.classList.add('glass-fallback');
      return;
    }
    el.classList.remove('glass-fallback');
    const res = w * h > 250000 ? 0.5 : 1;
    const url = buildMap(w, h, radius, bezel, res);
    filter.setAttribute('x', '0');
    filter.setAttribute('y', '0');
    filter.setAttribute('width', String(w));
    filter.setAttribute('height', String(h));
    imageNode.setAttribute('href', url);
    imageNode.setAttribute('x', '0');
    imageNode.setAttribute('y', '0');
    imageNode.setAttribute('width', String(w));
    imageNode.setAttribute('height', String(h));
    blurNode.setAttribute('stdDeviation', String(blur));
    dispNode.setAttribute('scale', String(Math.round(bezel * 1.6 * strength)));
    el.style.backdropFilter = `url(#${id})`;
  };
  const schedule = () => { if (!raf) raf = requestAnimationFrame(update); };
  const ro = new ResizeObserver(schedule);
  ro.observe(el);
  const entry = { force: () => { lastKey = ''; schedule(); } };
  live.add(entry);
  schedule();
  return () => {
    ro.disconnect();
    live.delete(entry);
    if (raf) cancelAnimationFrame(raf);
    filter.remove();
    el.style.backdropFilter = '';
  };
}

export function setGlassLevel(v) {
  level = Math.max(0, Math.min(1.5, Number(v)));
  document.documentElement.style.setProperty('--glass-level', String(level));
  for (const e of live) e.force();
}

// Pointer-following highlight for glass cards (cheap: one CSS variable pair per element).
export function trackLight(e) {
  const el = e.currentTarget;
  const r = el.getBoundingClientRect();
  el.style.setProperty('--mx', `${e.clientX - r.left}px`);
  el.style.setProperty('--my', `${e.clientY - r.top}px`);
}
