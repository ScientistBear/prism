// Computer: an AI that sees your screen live and uses your mouse and keyboard while you watch.
import { html, useState, useEffect, useRef, useLayoutEffect, useStore, store, api, cls, Icon, toast } from './lib.js';
import { Glass, Button, IconButton, Segmented, Popover, Select, Field, Spinner } from './components.js';

const SPEEDS = [
  { value: 'deliberate', label: 'Deliberate', title: 'Moves slowly so you can follow every step' },
  { value: 'balanced', label: 'Balanced' },
  { value: 'fast', label: 'Fast', title: 'Quickest: the pointer jumps and text appears at once' },
];
const SPEED_ALIAS = { slow: 'deliberate', normal: 'balanced', instant: 'fast' };
const CONFIRM = [
  { value: 'risky', label: 'Risky steps', title: 'Sending, buying, deleting, Enter and text with line breaks wait for your OK' },
  { value: 'every', label: 'Every step', title: 'Every click and key press waits for your OK' },
  { value: 'never', label: 'Never', title: 'It hardly ever asks. Commands that wreck a computer are still refused' },
];
const DETAIL = [{ value: 'fast', label: 'Fast' }, { value: 'sharp', label: 'Sharp' }];
const KINDS = [{ value: 'desktop', label: 'This computer', icon: 'monitor' }, { value: 'practice', label: 'Practice screen', icon: 'shield' }];
const TOUCH = matchMedia('(hover: none) and (pointer: coarse)');
const IDEAS = [
  'Open the calculator and work out 27 × 14',
  'Open Notes, write "Buy milk and eggs" and save it',
  'Show me where the Mail app is and label every app on the desktop',
  'Send an email to sam@example.com saying "See you at noon"',
];
const VERB = { click: 'Click', type_text: 'Type', press_keys: 'Keys', scroll: 'Scroll', drag: 'Drag', move: 'Point at', open_app: 'Open',
  switch_window: 'Switch to', point: 'Show', wait: 'Wait', ask_user: 'Ask', confirm: 'Ask first', done: 'Done', note: 'Note',
  draw: 'Draw' };
const ACT_ICON = { click_sequence: 'grid', type_text: 'edit', press_keys: 'command', open_app: 'external', scroll: 'down', wait: 'clock', point: 'pin', note: 'chat',
  draw: 'edit' };
const CURSOR = 'M2 1.5 L2 16.5 L6.2 12.6 L9 18.6 L11.6 17.4 L8.9 11.6 L14.6 11.4 Z';

// The orb: Prism's mark for the AI at work (the same one the Computer bar shows on the screen).
function Orb({ k = 1, state = 'idle' }) {
  return html`<span class=${cls('cu-orb', state)} style=${`zoom:${k}`} aria-hidden="true">
    <span class="petals"><i /><i /><i /><i /><i /></span><span class="core" />
    <svg viewBox="0 0 18 20"><path d=${CURSOR} /></svg></span>`;
}
const isRemote = !['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname);

// Talking to it: the microphone until you stop talking, as a 16 kHz WAV for /api/voice/transcribe.
// (A ScriptProcessor rather than MediaRecorder: the same plain PCM in every browser, and its level tells
// when you've stopped.)
async function wavOf(chunks, rate) {
  // to 16 kHz mono 16-bit (the browser's own resampler: dropping samples would garble it)
  const n = chunks.reduce((a, c) => a + c.length, 0), all = new Float32Array(n);
  let o = 0; for (const c of chunks) { all.set(c, o); o += c.length; }
  const m = Math.ceil(n * 16000 / rate), off = new OfflineAudioContext(1, m, 16000);
  const ab = off.createBuffer(1, n, rate); ab.copyToChannel(all, 0);
  const bs = off.createBufferSource(); bs.buffer = ab; bs.connect(off.destination); bs.start();
  const low = (await off.startRendering()).getChannelData(0), pcm = new Int16Array(low.length);
  for (let i = 0; i < low.length; i++) pcm[i] = Math.max(-1, Math.min(1, low[i])) * 32767;
  const buf = new ArrayBuffer(44 + pcm.length * 2), dv = new DataView(buf);
  const str = (p, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(p + i, s.charCodeAt(i)); };
  str(0, 'RIFF'); dv.setUint32(4, 36 + pcm.length * 2, true); str(8, 'WAVEfmt '); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true);
  dv.setUint16(22, 1, true); dv.setUint32(24, 16000, true); dv.setUint32(28, 32000, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
  str(36, 'data'); dv.setUint32(40, pcm.length * 2, true);
  new Int16Array(buf, 44).set(pcm);
  return new Blob([buf], { type: 'audio/wav' });
}

// onPhrase: it keeps listening, handing over one thing you said after another, until you stop it.
function recordSpeech({ onLevel, onPhrase }) {
  let stop, cancelled = false;
  const done = (async () => {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(2048, 1, 1);
    const chunks = [], began = performance.now();
    let floor = 0, spoke = false, lastVoice = 0, t = 0, voiced = 0;
    const next = () => { chunks.length = 0; spoke = false; lastVoice = t; voiced = 0; };
    const rate = ctx.sampleRate;
    await new Promise((resolve) => {
      stop = resolve;
      proc.onaudioprocess = (e) => {
        const d = e.inputBuffer.getChannelData(0);
        chunks.push(new Float32Array(d));
        let sum = 0;
        for (let i = 0; i < d.length; i++) sum += d[i] * d[i];
        const v = Math.sqrt(sum / d.length);
        t += d.length / rate;
        if (t < 0.35) floor = Math.min(Math.max(floor, v), 0.015);  // the room's own noise (capped: you may already be talking)
        if (v > Math.max(0.012, floor * 2.5)) { spoke = true; lastVoice = t; voiced += d.length / rate; } else if (onPhrase) floor += (Math.min(v, 0.03) - floor) * 0.05;
        onLevel?.(Math.min(1, v * 4));
        if (onPhrase) {
          if (!spoke) while (chunks.length > rate / 2 / d.length) chunks.shift();  // the start of a word is quiet
          else if (t - lastVoice > 0.65 || chunks.length * d.length > rate * 30) {
            if (voiced >= 0.25) onPhrase(wavOf([...chunks], rate));  // (less is a knock or a key press)
            next();
          }
          if (performance.now() - began > 1800000) resolve();
        } else if ((spoke && t - lastVoice > 0.9) || (!spoke && t > 7) || t > 30) resolve();
      };
      src.connect(proc); proc.connect(ctx.destination);
    });
    proc.disconnect(); src.disconnect(); stream.getTracks().forEach((tr) => tr.stop()); ctx.close();
    return cancelled || !spoke ? null : wavOf(chunks, rate);
  })();
  return { done, stop: () => stop?.(), cancel: () => { cancelled = true; stop?.(); } };
}

// The mic button: set it up the first time, then talk; what you said is sent like a typed message.
function MicButton({ onText, voice, refreshVoice, disabled, keep, kind, working }) {
  const [state, setState] = useState('idle');  // idle | listening | hearing | setup
  const [level, setLevel] = useState(0);
  const rec = useRef(null), heardAt = useRef(0);
  const can = !!navigator.mediaDevices?.getUserMedia && window.isSecureContext;
  const start = async () => {
    if (!voice?.ready) {
      if (voice?.installing) return;
      if (!confirm(`Talking to it needs speech recognition: about ${voice?.size_mb || 215} MB to download once (Whisper base.en, it runs on the processor). Set it up now?`)) return;
      setState('setup');
      await api.post('/api/voice/install');
      for (let i = 0; i < 600; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        const v = await refreshVoice();
        if (!v?.installing) { if (v?.error) toast(v.error, 'error'); break; }
      }
      setState('idle');
      return;
    }
    api.post('/api/voice/quiet', {}, { quiet: true }).catch(() => {});
    setState('listening');
    heardAt.current = Date.now();
    const r = recordSpeech({ onLevel: setLevel, onPhrase: keep ? (wav) => { heardAt.current = Date.now(); hear(wav, true); } : null });
    rec.current = r;
    let wav;
    try { wav = await r.done; } catch (e) { toast(`The microphone didn't work: ${e.message || e.name}`, 'error'); setState('idle'); return; }
    rec.current = null;
    if (!wav) { setState('idle'); return; }
    setState('hearing');
    await hear(wav);
    setState('idle');
  };
  const hear = async (recording, more) => {
    try {
      const wav = await recording;
      const res = await fetch('/api/voice/transcribe', { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wav });
      const d = await res.json();
      if (!res.ok) throw new Error(d.detail || res.status);
      if (/^(please )?(stop listening|mic off|turn off the mic(rophone)?)[.!]?$/i.test(d.text)) rec.current?.cancel();
      else if (d.text) onText(d.text); else if (!more) toast('Didn’t catch that', 'info');
    } catch (e) { toast(`Couldn't hear that: ${e.message}`, 'error'); }
  };
  const live = useRef(false);
  live.current = working;
  useEffect(() => {  // while it listens the model keeps up with the screen, so it starts as soon as you've said it
    if (state !== 'listening') return;
    const tick = () => {
      if (live.current) heardAt.current = Date.now();
      if (keep && Date.now() - heardAt.current > 90000) return rec.current?.cancel();  // you're done, it seems
      api.post('/api/computer/attend', { kind }, { quiet: true }).catch(() => {});
    };
    tick();
    const id = setInterval(tick, 20000);
    return () => clearInterval(id);
  }, [state, kind, keep]);
  useEffect(() => () => rec.current?.cancel(), []);
  const busy = state === 'hearing' || state === 'setup' || voice?.installing;
  const title = !can ? 'The microphone needs this page on localhost or https'
    : !voice?.ready ? (voice?.installing ? `${voice.stage || 'Setting up'} ${Math.round((voice.progress || 0) * 100)}%` : 'Talk to it (sets up speech recognition first)')
      : state === 'listening' ? (keep ? 'Listening: just talk, also while it works (click when you’re done)' : 'Listening… it sends when you stop (click to send now)') : 'Talk to it';
  return html`<button class=${cls('mic-btn', state === 'listening' && 'on', busy && 'busy')} title=${title} disabled=${!can || disabled || busy}
    style=${state === 'listening' ? `--lvl:${level}` : ''}
    onClick=${() => (state === 'listening' ? (keep ? rec.current?.cancel() : rec.current?.stop()) : start())}>
    ${busy ? html`<${Spinner} size=${16} />` : html`<${Icon} name="mic" size=${18} stroke=${2} />`}</button>`;
}

// The log, built from the pilot's events: tasks you gave, what it said and did, what it asked.
function reduce(items, ev) {
  const last = items[items.length - 1];
  switch (ev.type) {
    case 'task': return ev.said ? items : [...items, { k: 'task', text: ev.text, kind: ev.kind, id: ev.id }];
    case 'say': return [...items, { k: 'say', text: ev.text }];
    case 'step':
      if (ev.phase === 'thinking') return [...items, { k: 'step', n: ev.n, text: '', actions: [], busy: true }];
      return items.map((it) => (it === last && it.k === 'step' ? { ...it, busy: false, ms: ev.ms } : it));
    case 'text':
      if (last?.k === 'step') return [...items.slice(0, -1), { ...last, text: last.text + ev.text }];
      return items;
    case 'action': {
      const i = items.map((it) => it.k).lastIndexOf('step');
      if (i < 0 || ev.sub || ['ask_user', 'confirm', 'done'].includes(ev.name)) return items;
      const st = items[i];
      if (st.actions.some((a) => a.id === ev.id)) return items;
      const a = { id: ev.id, name: ev.name, label: ev.label || label(ev.name, ev.args), ok: null, at: ev.at, to: ev.to };
      return items.map((it, j) => (j === i ? { ...st, actions: [...st.actions, a] } : it));
    }
    case 'action_done':
      return items.map((it) => (it.k === 'step' && it.actions.some((a) => a.id === ev.id)
        ? { ...it, actions: it.actions.map((a) => (a.id === ev.id ? { ...a, ok: ev.ok, result: ev.result } : a)) } : it));
    case 'ask': return [...items, { k: 'ask', id: ev.id, kind: ev.kind, text: ev.text, answer: undefined }];
    case 'answered': return items.map((it) => (it.k === 'ask' && it.id === ev.id ? { ...it, answer: ev.answer } : it));
    case 'point': return [...items, { k: 'note', icon: 'pin', text: ev.note, at: ev.at, seq: ev.seq }];
    case 'notice': return [...items, { k: 'note', icon: 'info', text: ev.text }];
    case 'error': return [...items, { k: 'note', icon: 'alert', text: ev.text, error: true }];
    case 'end': return [...items.map((it) => (it.busy ? { ...it, busy: false } : it)), { k: 'end', outcome: ev.outcome, text: ev.summary, steps: ev.steps }];
    default: return items;
  }
}

function label(name, a = {}) {
  if (name === 'click') return `${a.clicks >= 2 ? 'Double-click' : a.button === 'right' ? 'Right-click' : 'Click'} ${a.target || ''}`;
  if (name === 'type_text') return `Type “${String(a.text || '').slice(0, 60)}”${a.enter ? ' ⏎' : ''}`;
  if (name === 'press_keys') return `Press ${a.keys}`;
  if (name === 'open_app') return `Open ${a.name}`;
  if (name === 'switch_window') return `Switch to ${a.title}`;
  if (name === 'scroll') return `Scroll ${a.direction || 'down'}`;
  if (name === 'wait') return `Wait ${a.seconds || 2} s`;
  return VERB[name] || name;
}

// Follow /api/computer/events, picking up where it left off after a reconnect.
function useComputerLog() {
  const [items, setItems] = useState([]);
  const [status, setStatus] = useState(null);
  const pos = useRef({ run: '', n: 0 });
  useEffect(() => {
    let es, closed = false, retry = 0, timer;
    const open = () => {
      const { run, n } = pos.current;
      es = new EventSource(`/api/computer/events?run=${run}&start=${n}`);
      es.onmessage = (m) => {
        retry = 0;
        let ev;
        try { ev = JSON.parse(m.data); } catch { return; }
        if (ev.type === 'ping') return;
        if (ev.run && ev.run !== pos.current.run) { pos.current = { run: ev.run, n: 0 }; setItems([]); }
        pos.current.n = (ev.seq ?? pos.current.n) + 1;
        if (ev.type === 'status') setStatus(ev);
        setItems((it) => reduce(it, ev));
      };
      es.onerror = () => { es.close(); if (!closed) timer = setTimeout(open, Math.min(8000, 500 * 2 ** retry++)); };
    };
    open();
    return () => { closed = true; clearTimeout(timer); es && es.close(); };
  }, []);
  return { items, status, setStatus, reset: () => { pos.current = { run: '', n: 0 }; setItems([]); } };
}

// Read the MJPEG stream with fetch and draw each picture on a canvas: it works the same in every browser
// (an <img> showing multipart JPEG is patchy: some never draw the first frame, screenshots miss it).
function useStreamCanvas(url, canvas, onFail) {
  useEffect(() => {
    if (!url) return undefined;
    const ctrl = new AbortController();
    const latin = new TextDecoder('latin1');
    (async () => {
      const r = await fetch(url, { signal: ctrl.signal });
      if (!r.ok || !r.body) throw new Error(`stream ${r.status}`);
      const reader = r.body.getReader();
      let buf = new Uint8Array(0);
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        const n = new Uint8Array(buf.length + value.length);
        n.set(buf); n.set(value, buf.length); buf = n;
        let latest = null;
        for (;;) {
          const head = latin.decode(buf.subarray(0, Math.min(buf.length, 300)));
          const m = /Content-Length: (\d+)\r\n\r\n/.exec(head);
          if (!m) break;
          const start = m.index + m[0].length, len = +m[1];
          if (buf.length < start + len) break;
          latest = buf.slice(start, start + len);
          buf = buf.slice(start + len);
        }
        const el = canvas.current;
        if (latest && el) {
          const bmp = await createImageBitmap(new Blob([latest], { type: 'image/jpeg' }));
          if (el.width !== bmp.width || el.height !== bmp.height) { el.width = bmp.width; el.height = bmp.height; }
          el.getContext('2d').drawImage(bmp, 0, 0);
          bmp.close?.();
        }
      }
      throw new Error('stream ended');
    })().catch((e) => { if (!ctrl.signal.aborted) onFail(e); });
    return () => ctrl.abort();
  }, [url]);
}

function LiveScreen({ kind, active, screen, lastAction, point, pilot }) {
  const canvas = useRef();
  const stage = useRef();
  const [fit, setFit] = useState(null);  // the biggest box of the screen's shape that fits
  const [w, setW] = useState(1280);
  const [broken, setBroken] = useState(0);
  const [visible, setVisible] = useState(!document.hidden);
  useEffect(() => {
    const on = () => setVisible(!document.hidden);
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);
  const [sw, sh] = screen?.size?.[0] ? screen.size : [16, 9];
  useLayoutEffect(() => {
    const el = stage.current;
    if (!el) return undefined;
    const measure = () => {
      // side by side the stage fills the column; stacked (narrow windows) it's as tall as the picture, up to most of the window
      const stacked = getComputedStyle(el).flexGrow === '0';
      const W = el.clientWidth, H = stacked ? innerHeight * 0.68 : el.clientHeight || W;
      const width = Math.min(W, H * sw / sh);
      setFit({ width, height: width * sh / sw });
      const px = Math.round(width * Math.min(devicePixelRatio || 1, 2) / 160) * 160;
      setW(Math.max(480, Math.min(isRemote ? 1280 : 1920, px)));
    };
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    addEventListener('resize', measure);
    measure();
    return () => { ro.disconnect(); removeEventListener('resize', measure); };
  }, [sw, sh]);
  const light = document.documentElement.dataset.effects === 'light';
  const fps = isRemote ? 4 : light ? 5 : 10;
  const live = screen?.state === 'live';
  const src = live && active && visible ? `/api/computer/stream?kind=${kind}&w=${w}&fps=${fps}&b=${broken}` : '';
  const [size] = screen?.size || [0, 0];
  const working = pilot && ['running', 'starting', 'asking'].includes(pilot.state);
  const rings = src && !screen?.bar;  // a screen with the Computer bar on it already shows these in the picture
  useStreamCanvas(src, canvas, () => setTimeout(() => setBroken((b) => b + 1), 1500));
  return html`<div ref=${stage} class="cu-stage"><div class=${cls('cu-screen', working && 'working')}
    style=${fit ? `width:${fit.width}px; height:${fit.height}px` : 'width:100%; aspect-ratio:16/9'}>
    ${src && html`<canvas ref=${canvas} class="cu-frame" role="img" aria-label="The screen, live" />`}
    ${rings && lastAction && lastAction.at && html`<div key=${lastAction.id} class=${cls('cu-mark', lastAction.name)}
      style=${`left:${lastAction.at[0] / 10}%; top:${lastAction.at[1] / 10}%`}>
      <span class="cu-ring" /><span class="cu-tag">${lastAction.label}</span></div>`}
    ${rings && lastAction?.to && html`<svg class="cu-drag" viewBox="0 0 1000 1000" preserveAspectRatio="none">
      <line x1=${lastAction.at[0]} y1=${lastAction.at[1]} x2=${lastAction.to[0]} y2=${lastAction.to[1]} /></svg>`}
    ${rings && point && html`<div key=${point.k} class="cu-point" style=${`left:${point.at[0] / 10}%; top:${point.at[1] / 10}%`}>
      <span class="cu-ring big" /><span class="cu-tag">${point.note}</span></div>`}
    ${live && !src && html`<div class="cu-paused-view"><${Icon} name="eye" size=${22} /><span>The live view pauses while this page is hidden.</span></div>`}
    ${size > 0 && src && html`<div class="cu-res">${screen.size[0]}×${screen.size[1]}</div>`}
  </div></div>`;
}

function Connect({ kind, screen, available, onConnect, connecting, shortcut }) {
  const desk = available?.desktop;
  if (kind === 'practice') {
    return html`<div class="cu-connect">
      <div class="cu-hero"><${Orb} k=${1.7} /></div>
      <h3>Practice screen</h3>
      <p>A pretend desktop with Notes, Files, a Calculator, Mail and Paint. The AI uses it exactly as it would your real screen, so you can see
        how a model copes, and what it draws to show you things, without anything touching your own computer.</p>
      <${Button} icon="play" onClick=${onConnect} loading=${connecting}>Open the practice screen</${Button}>
    </div>`;
  }
  const asking = screen?.state === 'asking' || connecting;
  const win = desk?.how === 'windows';
  return html`<div class="cu-connect">
    <div class="cu-hero"><${Orb} k=${1.7} /></div>
    <h3>Prism can use this computer</h3>
    <p>Share your screen and Prism's bar appears at the top of it. Tell it what to do (${shortcut || 'click the orb'}), and it works
      right there with its own pointer while you watch, or draws labels, arrows and boxes to show you how.</p>
    <p class="cu-small">Move your mouse to take over at any time; ${win ? 'press Esc twice' : 'press the stop button in the bar'} to stop.
      Anything that sends, buys or deletes for good waits for your OK.</p>
    ${desk && !desk.ok ? html`<p class="cu-warn"><${Icon} name="alert" size=${15} /> ${desk.why}</p>` : html`
      <${Button} variant="primary" icon="monitor" onClick=${onConnect} loading=${asking}>${asking ? 'Waiting for your OK…' : 'Share my screen with Prism'}</${Button}>
      ${desk?.how === 'portal' && html`<p class="cu-small">${asking
        ? 'Your desktop is asking whether to allow remote control: choose Allow (tick “remember” so it doesn’t ask again).'
        : 'The first time, your desktop asks whether to allow remote control. While it’s on, the desktop shows a remote-control indicator.'}</p>`}`}
    ${screen?.error && html`<p class="cu-warn"><${Icon} name="alert" size=${15} /> ${screen.error}</p>`}
  </div>`;
}

function SettingsPop({ settings, models }) {
  const save = async (patch) => {
    const next = await api.put('/api/settings', patch);
    store.set({ settings: next });
  };
  const vision = (models || []).filter((m) => m.vision);
  const [instr, setInstr] = useState(settings?.computer_instructions || '');
  useEffect(() => setInstr(settings?.computer_instructions || ''), [settings?.computer_instructions]);
  const cur = settings?.computer_model || '';
  const opts = [{ value: '', label: 'Automatic', hint: 'The chat model if it can see, else the first that can' },
    ...vision.map((m) => ({ value: m.name, label: m.name.split('/').pop(), hint: [m.params, m.quant].filter(Boolean).join(' · ') }))];
  return html`<${Popover} width=${360} align="right" trigger=${({ toggle }) => html`<${IconButton} icon="sliders" title="Computer settings" onClick=${toggle} />`}>
    <div class="cu-settings">
      <${Field} label="Model" hint=${vision.length ? 'It has to be able to see pictures' : 'No installed model can see pictures yet: download one from Models'}>
        <${Select} value=${cur} options=${opts} onChange=${(v) => save({ computer_model: v })} width=${320} /></${Field}>
      <${Field} label="Action speed" hint="How the pointer moves and how fast it types">
        <${Segmented} size="sm" value=${SPEED_ALIAS[settings?.computer_speed] || settings?.computer_speed || 'balanced'} options=${SPEEDS}
          onChange=${(v) => save({ computer_speed: v })} /></${Field}>
      <${Field} label="Custom instructions" hint="How you like things done; it follows these every time">
        <textarea class="cu-instr" rows="3" maxlength="2000" placeholder="e.g. Use Firefox for the web. Ask before closing any window."
          value=${instr} onInput=${(e) => setInstr(e.target.value)}
          onBlur=${() => { if (instr !== (settings?.computer_instructions || '')) save({ computer_instructions: instr }); }} /></${Field}>
      <${Field} label="Ask before" hint="Steps that wait for you to say yes">
        <${Segmented} size="sm" value=${settings?.computer_confirm || 'risky'} options=${CONFIRM} onChange=${(v) => save({ computer_confirm: v })} /></${Field}>
      <${Field} label="How it sees" hint="Video: it watches what happens, also before you ask (Qwen models). Pictures: one screenshot a step">
        <${Segmented} size="sm" value=${settings?.computer_sees || 'video'} options=${[{ value: 'video', label: 'Live video' }, { value: 'pictures', label: 'Pictures' }]}
          onChange=${(v) => save({ computer_sees: v })} /></${Field}>
      <${Field} label="Detail" hint="Sharp reads small text better but each step takes longer">
        <${Segmented} size="sm" value=${settings?.computer_detail || 'fast'} options=${DETAIL} onChange=${(v) => save({ computer_detail: v })} /></${Field}>
      <${Field} label="Computer bar" hint="The orb, its status and its drawings on the screen it uses">
        <${Segmented} size="sm" value=${settings?.computer_bar === false ? 'off' : 'on'} options=${[{ value: 'on', label: 'Show' }, { value: 'off', label: 'Hide' }]}
          onChange=${(v) => save({ computer_bar: v === 'on' })} /></${Field}>
      <${Field} label="Model speed" hint=${cur ? 'Applies when the model is Automatic' : 'Fastest uses your smallest model that can see'}>
        <${Segmented} size="sm" value=${settings?.computer_model_speed || 'default'} options=${[{ value: 'default', label: 'Default' }, { value: 'fastest', label: 'Fastest' }]}
          onChange=${(v) => save({ computer_model_speed: v })} /></${Field}>
      <${Field} label="Voice" hint="It says what it's doing, asks out loud and says when it's done (your computer's own voice)">
        <${Segmented} size="sm" value=${settings?.computer_voice && settings.computer_voice !== 'off' ? 'system' : 'off'}
          options=${[{ value: 'off', label: 'Off' }, { value: 'system', label: 'On' }]} onChange=${(v) => save({ computer_voice: v })} /></${Field}>
      <${Field} label="Microphone" hint="Keep listening: one request after another, also while it works, until you turn it off">
        <${Segmented} size="sm" value=${settings?.computer_talk === 'once' ? 'once' : 'keep'}
          options=${[{ value: 'keep', label: 'Keeps listening' }, { value: 'once', label: 'One at a time' }]} onChange=${(v) => save({ computer_talk: v })} /></${Field}>
      <${Field} label="Ctrl+Space" hint="In the bar on your screen; with listening it hears you at once (press again when you're done)">
        <${Segmented} size="sm" value=${settings?.computer_listen === false ? 'type' : 'listen'}
          options=${[{ value: 'listen', label: 'Listens' }, { value: 'type', label: 'Opens the box' }]} onChange=${(v) => save({ computer_listen: v === 'listen' })} /></${Field}>
      <${Field} label="Think before each step" hint="Slower, sometimes smarter">
        <${Segmented} size="sm" value=${settings?.computer_think ? 'on' : 'off'} options=${[{ value: 'off', label: 'Off' }, { value: 'on', label: 'On' }]}
          onChange=${(v) => save({ computer_think: v === 'on' })} /></${Field}>
      <p class="cu-credit">Runs on <a href="https://github.com/walidboulanouar/freefall" target="_blank" rel="noreferrer">Freefall</a> (MIT), with your local model.</p>
    </div>
  </${Popover}>`;
}

function AskCard({ it }) {
  const [text, setText] = useState('');
  const answer = (value) => api.post('/api/computer/answer', { id: it.id, value });
  if (it.answer !== undefined) {
    const v = it.kind === 'confirm' ? (it.answer ? 'You said yes' : it.answer === false ? 'You said no' : 'Stopped') : (it.answer ? `You answered: ${it.answer}` : 'No answer');
    return html`<div class="cu-ask done"><${Icon} name=${it.kind === 'confirm' ? 'shield' : 'chat'} size=${15} /><div><b>${it.text}</b><span>${v}</span></div></div>`;
  }
  return html`<div class=${cls('cu-ask', it.kind)}>
    <div class="cu-ask-q"><${Icon} name=${it.kind === 'confirm' ? 'shield' : 'chat'} size=${16} />
      <span>${it.kind === 'confirm' ? html`<small>Okay to do this?</small>` : ''}<b>${it.text}</b></span></div>
    ${it.kind === 'confirm' ? html`<div class="cu-ask-btns">
        <${Button} size="sm" variant="primary" icon="check" onClick=${() => answer(true)}>Yes, go ahead</${Button}>
        <${Button} size="sm" icon="x" onClick=${() => answer(false)}>No</${Button}></div>`
      : html`<form class="cu-ask-form" onSubmit=${(e) => { e.preventDefault(); answer(text); }}>
        <input value=${text} placeholder="Your answer" onInput=${(e) => setText(e.target.value)} autofocus />
        <${Button} size="sm" variant="primary" icon="send">Answer</${Button}></form>`}
  </div>`;
}

function Log({ items, kind, onIdea }) {
  const ref = useRef();
  const stick = useRef(true);
  useLayoutEffect(() => { const el = ref.current; if (el && stick.current) el.scrollTop = el.scrollHeight; }, [items]);
  if (!items.length) {
    return html`<div class="cu-log empty">
      <p class="muted">Tell it what to do, in your own words. It works step by step and tells you what it's doing.</p>
      ${kind === 'practice' && html`<div class="cu-ideas">${IDEAS.map((t) => html`<button class="cu-idea" onClick=${() => onIdea(t)}>${t}</button>`)}</div>`}
    </div>`;
  }
  return html`<div class="cu-log" ref=${ref} onScroll=${(e) => { const el = e.target; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40; }}>
    ${items.map((it, i) => {
      if (it.k === 'task') return html`<div class="cu-you" key=${i}>${it.text}</div>`;
      if (it.k === 'say') return html`<div class="cu-you say" key=${i}>${it.text}</div>`;
      if (it.k === 'ask') return html`<${AskCard} key=${it.id} it=${it} />`;
      if (it.k === 'note') return html`<div class=${cls('cu-note', it.error && 'error')} key=${i}><${Icon} name=${it.icon} size=${14} /><span>${it.text}</span></div>`;
      if (it.k === 'end') {
        const icon = { done: 'check', failed: 'alert', stopped: 'stop', limit: 'clock' }[it.outcome] || 'check';
        const head = { done: 'Done', failed: 'It couldn’t finish', stopped: 'Stopped', limit: 'Stopped at the step limit' }[it.outcome] || it.outcome;
        return html`<div class=${cls('cu-end', it.outcome)} key=${i}><${Icon} name=${icon} size=${15} /><div><b>${head}</b>${it.text && html`<span>${it.text}</span>`}</div></div>`;
      }
      return html`<div class="cu-step" key=${i}>
        <div class="cu-say">${it.text.trim() || (it.busy ? html`<span class="muted">Looking at the screen…</span>` : html`<span class="muted">Step ${it.n}</span>`)}
          ${it.busy && html` <${Spinner} size=${12} />`}</div>
        ${it.actions.length > 0 && html`<div class="cu-acts">${it.actions.map((a) => html`<span class=${cls('cu-act', a.ok === false && 'bad', a.ok === null && 'now')}
          title=${a.result || ''}><${Icon} name=${ACT_ICON[a.name] || 'pointer'} size=${12} />${a.label}</span>`)}</div>`}
      </div>`;
    })}
  </div>`;
}

export function ComputerView({ active }) {
  const settings = useStore((s) => s.settings);
  const models = useStore((s) => s.models);
  const [kind, setKind] = useState(() => localStorage.getItem('prism-computer-kind') || 'desktop');
  const [info, setInfo] = useState(null);
  const [connecting, setConnecting] = useState(false);
  const [text, setText] = useState('');
  const { items, status, setStatus, reset } = useComputerLog();
  const [voice, setVoice] = useState(null);
  const refreshVoice = async () => { try { const v = await api.get('/api/voice', { quiet: true }); setVoice(v); return v; } catch { return null; } };
  useEffect(() => { if (active) refreshVoice(); }, [active]);
  const ta = useRef();
  const pilot = status || info?.pilot;
  const screen = info?.screen?.kind === kind ? info.screen : null;
  const working = pilot && ['running', 'starting', 'asking', 'paused'].includes(pilot.state);

  const refresh = async () => {
    try { const r = await api.get(`/api/computer?kind=${kind}`, { quiet: true }); setInfo(r); if (!status) setStatus(r.pilot); } catch { /* offline */ }
  };
  useEffect(() => { if (active) refresh(); }, [active, kind]);
  useEffect(() => {
    if (!active) return undefined;
    const t = setInterval(() => { if (!document.hidden) refresh(); }, screen?.state === 'live' ? 6000 : 2500);
    return () => clearInterval(t);
  }, [active, kind, screen?.state]);
  useLayoutEffect(() => {
    const el = ta.current;
    if (el) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 200) + 'px'; }
  }, [text]);

  const pickKind = (k) => { setKind(k); localStorage.setItem('prism-computer-kind', k); };
  const connect = async () => {
    setConnecting(true);
    try { await api.post('/api/computer/connect', { kind }); } catch { /* the error toasts */ }
    setConnecting(false);
    refresh();
  };
  const disconnect = async () => { await api.post('/api/computer/disconnect', { kind }); refresh(); };
  const send = async (t = text) => {
    t = t.trim();
    if (!t) return;
    setText('');
    if (pilot?.kind && pilot.kind !== kind && working) { toast('It’s busy on the other screen: stop it first', 'error'); return; }
    await api.post('/api/computer/task', { text: t, kind });
    setTimeout(refresh, 800);
  };
  const sendRef = useRef(send);
  sendRef.current = send;  // an open microphone outlives many renders
  const control = (a) => api.post(`/api/computer/${a}`);
  const clear = async () => { await api.post('/api/computer/clear'); reset(); };

  // the newest action and "show me" note, drawn over the live view for a moment
  const lastA = (() => {
    for (let i = items.length - 1; i >= 0; i--) {
      const it = items[i];
      if (it.k === 'step' && it.actions.length) return it.actions[it.actions.length - 1];
    }
    return null;
  })();
  const lastP = [...items].reverse().find((i) => i.k === 'note' && i.at);
  const [lastAction, setLastAction] = useState(null);
  const [point, setPoint] = useState(null);
  useEffect(() => {
    if (!lastA?.at) return undefined;
    setLastAction(lastA);
    const t = setTimeout(() => setLastAction(null), 2600);
    return () => clearTimeout(t);
  }, [lastA?.id]);
  useEffect(() => {
    if (!lastP) return undefined;
    setPoint({ k: lastP.seq, at: lastP.at, note: lastP.text });
    const t = setTimeout(() => setPoint(null), 6000);
    return () => clearTimeout(t);
  }, [lastP?.seq]);

  const live = screen?.state === 'live';
  const sayNow = (() => {  // what it says it's doing now, as the bar on the screen shows it
    for (let i = items.length - 1; i >= 0; i--) {
      const it = items[i];
      if (it.k === 'step' && it.text.trim()) return it.text.trim().replace(/\s+/g, ' ').slice(0, 90);
      if (it.k === 'task' || it.k === 'end') return '';
    }
    return '';
  })();
  const stateText = !pilot ? '' : {
    idle: live ? (kind === 'practice' ? 'Practice screen ready' : 'Your screen is shared with Prism') : 'Not connected',
    starting: 'Starting…', running: `Working · step ${pilot.steps}`, asking: 'Waiting for your answer', paused: 'Paused',
  }[pilot.state] || pilot.state;
  // with no model chosen for this, it uses the chat model (or, if that can't see pictures, the first one that can)
  const modelName = (pilot?.model || settings?.computer_model || settings?.default_model || '').split('/').pop();

  return html`<div class="page computer-page">
    <${Glass} class="page-head" bezel=${18}>
      <h2>Computer</h2>
      <span class=${cls('cu-pill', working && pilot.state, working && 'on')}>
        <${Orb} k=${0.42} state=${!working ? 'idle' : pilot.state === 'running' || pilot.state === 'starting' ? 'working' : pilot.state} />
        <span class="cu-pill-t">${working && pilot.state === 'running' && sayNow ? sayNow : stateText}</span>
        ${working && html`<button class="cu-pill-stop" title="Stop" onClick=${() => control('stop')}><i /></button>`}
      </span>
      <div class="grow" />
      <${Segmented} size="sm" value=${kind} onChange=${pickKind} options=${KINDS} />
      ${live && html`<${IconButton} icon="x" title=${kind === 'practice' ? 'Close the practice screen' : 'Stop sharing the screen'} onClick=${disconnect} />`}
      <${SettingsPop} settings=${settings} models=${models} />
    </${Glass}>
    <div class="page-body cu-body">
      <div class="cu-main">
        ${live ? html`<${LiveScreen} kind=${kind} active=${active} screen=${screen} lastAction=${lastAction} point=${point} pilot=${pilot} />`
          : html`<${Glass} class="cu-screen cu-empty" bezel=${20}><${Connect} kind=${kind} screen=${screen} available=${info?.available}
              onConnect=${connect} connecting=${connecting} shortcut=${settings?.computer_shortcut} /></${Glass}>`}
        ${working && pilot.kind === kind && html`<div class=${cls('cu-banner', pilot.state)}>
          <span class="cu-pulse" />
          <span>${pilot.state === 'paused' ? (pilot.pause_reason || 'Paused') : kind === 'practice' ? 'The AI is using the practice screen.' : `The AI is using your computer. ${
            (info?.available?.desktop?.how === 'windows') ? 'Move your mouse to take over, or press Esc twice to stop.' : 'Move your mouse to take over, or press Meta+Shift+Esc to stop.'}`}</span>
          <div class="grow" />
          ${pilot.state === 'paused' ? html`<${Button} size="sm" icon="play" onClick=${() => control('resume')}>Resume</${Button}>`
            : html`<${Button} size="sm" icon="pause" onClick=${() => control('pause')}>Pause</${Button}>`}
          <${Button} size="sm" variant="danger" icon="stop" onClick=${() => control('stop')}>Stop</${Button}>
        </div>`}
      </div>
      <${Glass} class="cu-side" bezel=${20}>
        <div class="cu-side-head"><b>${modelName || 'Pick a model'}</b>
          <span class="cu-side-acts">
            ${live && html`<button class="link-btn" title="Take its notes and drawings off the screen" onClick=${() => api.post('/api/computer/marks/clear', { kind })}>Clear marks</button>`}
            ${items.length > 0 && !working && html`<button class="link-btn" onClick=${clear}>Clear log</button>`}</span></div>
        <${Log} items=${items} kind=${kind} onIdea=${(t) => { setText(t); ta.current?.focus(); }} />
        <div class="cu-composer">
          <textarea ref=${ta} rows="1" value=${text} placeholder=${working ? 'Tell it something while it works…' : 'What should it do?'}
            onInput=${(e) => setText(e.target.value)}
            onKeyDown=${(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !TOUCH.matches) { e.preventDefault(); send(); } }} />
          <${MicButton} voice=${voice} refreshVoice=${refreshVoice} onText=${(t) => sendRef.current(t)}
            keep=${settings?.computer_talk !== 'once'} kind=${kind} working=${working} />
          <button class=${cls('send-btn', text.trim() && 'ready')} onClick=${() => send()} title="Send" disabled=${!text.trim()}>
            <${Icon} name="send" size=${18} stroke=${2.2} /></button>
        </div>
      </${Glass}>
    </div>
  </div>`;
}
