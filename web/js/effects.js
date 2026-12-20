// How much eye candy this device can afford: the see-through blur and refraction behind every
// panel cost a lot of drawing on a slow computer. Kept per device, not in Prism's settings,
// because a phone, a slow laptop and the big PC can all open the same Prism.
//   auto  (default) full effects, unless the device looks weak or scrolling turns out slow here
//   full  always the whole look
//   light no see-through blur or refraction, a still background
import { store, toast } from './lib.js';

const KEY = 'prism-effects';
const SEEN = 'prism-effects-auto';  // what Auto settled on for this device

export const effectsChoice = () => localStorage.getItem(KEY) || 'auto';

// a device that can't draw this fast: no graphics card in use, or very few cores and little memory
function looksWeak() {
  const cores = navigator.hardwareConcurrency || 8;
  const mem = navigator.deviceMemory || 8;
  if (cores <= 2 || (cores <= 4 && mem <= 4)) return true;
  try {
    const gl = document.createElement('canvas').getContext('webgl');
    if (!gl) return true;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const name = ext ? String(gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)) : '';
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return /swiftshader|llvmpipe|softpipe|basic render|software/i.test(name);
  } catch { return false; }
}

// While you scroll, time the frames: if most take longer than 40 ms (under 25 a second), go light.
let unwatch = null;
function watchScrolling(onSlow) {
  let lastScroll = 0, last = 0, frames = 0, slow = 0, raf = 0;
  const tick = (now) => {
    raf = 0;
    if (last) { frames++; if (now - last > 40) slow++; }
    if (frames >= 90) {
      if (slow > frames / 2) { stop(); onSlow(); return; }
      frames = 0; slow = 0;
    }
    if (performance.now() - lastScroll < 250) { last = now; raf = requestAnimationFrame(tick); } else last = 0;
  };
  const onScroll = () => { lastScroll = performance.now(); if (!raf) raf = requestAnimationFrame(tick); };
  const stop = () => { removeEventListener('scroll', onScroll, true); if (raf) cancelAnimationFrame(raf); };
  addEventListener('scroll', onScroll, { capture: true, passive: true });
  return stop;
}

export function applyEffects() {
  const choice = effectsChoice();
  let mode = choice;
  if (choice === 'auto') {
    mode = localStorage.getItem(SEEN);
    if (mode !== 'light' && mode !== 'full') localStorage.setItem(SEEN, (mode = looksWeak() ? 'light' : 'full'));
  }
  document.documentElement.dataset.effects = mode;
  store.set({ effects: mode });
  unwatch?.(); unwatch = null;
  if (choice === 'auto' && mode === 'full') {
    unwatch = watchScrolling(() => {
      localStorage.setItem(SEEN, 'light');
      applyEffects();
      toast('Scrolling was slow on this computer, so Prism switched to lighter effects (Settings → Appearance).', 'info', 8000);
    });
  }
  return mode;
}

export function setEffects(choice) {
  localStorage.setItem(KEY, choice);
  if (choice === 'auto') localStorage.removeItem(SEEN);  // look again from scratch
  return applyEffects();
}
