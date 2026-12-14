import {
  html, useState, useEffect, useRef, useMemo, useCallback, useLayoutEffect, useStore, store, api, toast, navigate, cls, Icon,
  fmtBytes, fmtTokens, copyText, useGlass, parseRoute,
} from './lib.js';
import { Glass, Button, IconButton, Popover, Toggle, Slider, Chip, Badge, Spinner, Modal, Ring, Segmented, EFFORTS, Info } from './components.js';
import { Markdown } from './md.js';
import { MediaGrid, openLightbox } from './media.js';
import { refreshChats, refreshModels } from './app.js';

// phones and tablets: return inserts a new line, like every messaging app there
const TOUCH = matchMedia('(hover: none) and (pointer: coarse)');

// ------------------------------------------------------------------ session hook
export function useChatSession(id, { onToolEnd } = {}) {
  const [chat, setChat] = useState(null);
  const [runId, setRunId] = useState(null);
  const [approvals, setApprovals] = useState([]);
  const ref = useRef(null);
  const unsub = useRef(null);
  const raf = useRef(0);
  const toolEndRef = useRef(onToolEnd);
  toolEndRef.current = onToolEnd;

  const flush = () => {
    if (raf.current) return;
    raf.current = requestAnimationFrame(() => { raf.current = 0; setChat(ref.current ? { ...ref.current } : null); });
  };

  const findMsg = (mid) => ref.current?.messages.find((m) => m.id === mid);
  const cur = useRef(null);

  const handle = (ev) => {
    const c = ref.current;
    if (!c) return;
    switch (ev.type) {
      case 'start': {
        const i = c.messages.findIndex((m) => m.id === ev.message.id);
        const msg = { ...ev.message, parts: [], streaming: true };
        if (i >= 0) c.messages[i] = msg; else c.messages.push(msg);
        cur.current = msg.id;
        break;
      }
      case 'thinking':
      case 'text': {
        const m = findMsg(cur.current);
        if (!m) break;
        const last = m.parts[m.parts.length - 1];
        if (last && last.type === ev.type && last.open) last.text += ev.text;
        else { m.parts.forEach((p) => (p.open = false)); m.parts.push({ type: ev.type, text: ev.text, open: true, t0: Date.now() }); }
        break;
      }
      case 'drop_text': {
        const m = findMsg(cur.current);
        const last = m?.parts[m.parts.length - 1];
        if (last && last.type === 'text') m.parts.pop();
        break;
      }
      case 'tool_start': {
        const m = findMsg(cur.current);
        if (!m) break;
        m.parts.forEach((p) => { if (p.open) { p.open = false; p.t1 = Date.now(); } });
        m.parts.push({ ...ev.part });
        break;
      }
      case 'compact': {  // older context summarised: a pending marker, then the summary (or null if it failed)
        const m = findMsg(cur.current);
        if (!m) break;
        m.parts.forEach((p) => { if (p.open) { p.open = false; p.t1 = Date.now(); } });
        const at = m.parts[ev.index]?.type === 'compact' && m.parts[ev.index].pending;
        if (ev.part && at) m.parts[ev.index] = ev.part;
        else if (ev.part) m.parts.splice(ev.index, 0, ev.part);
        else if (at) m.parts.splice(ev.index, 1);
        break;
      }
      case 'nudge': {  // Prism told the model to carry on; not shown, but keeps parts in step with the server
        const m = findMsg(cur.current);
        if (!m) break;
        m.parts.forEach((p) => { if (p.open) { p.open = false; p.t1 = Date.now(); } });
        m.parts.push({ ...ev.part });
        break;
      }
      case 'tool_progress': {
        const m = findMsg(cur.current);
        const p = m?.parts.find((x) => x.id === ev.part_id);
        if (p) Object.assign(p, { progress: ev.progress ?? p.progress, stage: ev.stage ?? p.stage, preview: ev.preview ?? p.preview, live: ev.output ?? p.live });
        break;
      }
      case 'tool_end': {
        const m = findMsg(cur.current);
        const i = m ? m.parts.findIndex((x) => x.id === ev.part.id) : -1;
        if (i >= 0) m.parts[i] = ev.part;
        toolEndRef.current && toolEndRef.current(ev.part);
        if (ev.part.media?.length) window.dispatchEvent(new CustomEvent('gallery-changed'));
        break;
      }
      case 'approval':
        setApprovals((a) => [...a, { ...ev, run: ev.run }]);
        break;
      case 'stats': {
        const m = findMsg(cur.current);
        if (m) m.stats = ev.stats;
        break;
      }
      case 'goal':
        c.goal = ev.goal;
        break;
      case 'notice': {
        const m = findMsg(cur.current);
        if (m) (m.notices = m.notices || []).push(ev.text);
        break;
      }
      case 'error': {
        const m = findMsg(cur.current);
        if (m) m.error = ev.text;
        else c.messages.push({ id: 'err' + Date.now(), role: 'assistant', parts: [], error: ev.text });
        break;
      }
      case 'title':
        c.title = ev.title;
        refreshChats();
        break;
      case 'done': {
        const i = c.messages.findIndex((m) => m.id === ev.message.id);
        const prev = i >= 0 ? c.messages[i] : null;
        const parts = (ev.message.parts || []).map((p, k) => {
          const old = prev?.parts?.[k];
          return old && old.type === p.type ? { ...p, t0: old.t0, t1: old.t1 || (p.type === 'thinking' ? Date.now() : undefined) } : p;
        });
        if (i >= 0) c.messages[i] = { ...ev.message, parts, notices: ev.message.notices || prev?.notices };
        else if (ev.message.parts?.length || ev.message.error) c.messages.push(ev.message);
        cur.current = null;
        setRunId(null);
        setApprovals([]);
        unsub.current && unsub.current();
        unsub.current = null;
        setTimeout(refreshChats, 300);
        setTimeout(refreshChats, 4000);
        break;
      }
      default:
    }
    flush();
  };

  const attach = (rid) => {
    unsub.current && unsub.current();
    setRunId(rid);
    let next = 0, closed = false, es = null, retry = 0;
    const open = () => {
      es = new EventSource(`/api/runs/${rid}/events?start=${next}`);
      es.onmessage = (m) => {
        const ev = JSON.parse(m.data);
        if (ev.type === 'ping') return;
        if (ev.seq != null) { if (ev.seq < next) return; next = ev.seq + 1; }
        retry = 0;
        handle(ev);
      };
      es.onerror = () => { es.close(); if (!closed) setTimeout(open, Math.min(5000, 400 * 2 ** retry++)); };
    };
    open();
    unsub.current = () => { closed = true; es && es.close(); };
  };

  const load = async () => {
    if (!id) { ref.current = null; setChat(null); return; }
    try {
      const c = await api.get(`/api/chats/${id}`, { quiet: true });
      ref.current = c;
      setChat({ ...c });
      if (c.active_run) attach(c.active_run.id);
    } catch {
      ref.current = null;
      setChat(null);
      // the chat was deleted: leave its URL, but only if we're still on it
      const r = parseRoute();
      if ((r.view === 'chat' || r.view === 'code') && r.id === id) navigate(`#/${r.view}`);
    }
  };

  useEffect(() => { load(); return () => { unsub.current && unsub.current(); unsub.current = null; }; }, [id]);

  const send = async (content, attachments = [], extra = {}) => {
    const c = ref.current;
    const r = await api.post(`/api/chats/${c.id}/send`, { content, attachments, ...extra });
    if (r.goal !== undefined) c.goal = r.goal;
    if (!r.run) {  // /goal on its own or /goal clear: nothing to run
      toast(/^\s*\/goal\s+\S/.test(content) ? 'Goal cleared' : c.goal ? `Goal: ${c.goal.text}` : 'No goal yet. Type /goal and what you want finished.');
      flush();
      return;
    }
    if (r.user) c.messages.push(r.user);
    if (extra.edit_from) {
      const i = c.messages.findIndex((m) => m.id === extra.edit_from);
      if (i >= 0) c.messages.splice(i, c.messages.length - i - 1);
    }
    if (extra.regenerate) {
      while (c.messages.length && c.messages[c.messages.length - 1].role === 'assistant') c.messages.pop();
    }
    flush();
    attach(r.run);
  };
  const stop = () => api.post(`/api/chats/${ref.current.id}/stop`);
  const update = async (patch) => {
    const c = await api.patch(`/api/chats/${ref.current.id}`, patch);
    ref.current = { ...ref.current, ...c, messages: ref.current.messages };
    flush();
    refreshChats();
  };
  const approve = async (a, decision) => {
    await api.post(`/api/runs/${a.run}/approve`, { id: a.id, decision });
    setApprovals((x) => x.filter((y) => y.id !== a.id));
  };
  return { chat, running: !!runId, send, stop, update, approvals, approve, reload: load };
}

// ------------------------------------------------------------------ model picker
const capIcons = (m) => html`${m.tools && html`<${Badge} tone="blue" icon="tool" title="Tool use">tools</${Badge}>`}
  ${m.vision && html`<${Badge} tone="violet" icon="eye" title="Sees images">vision</${Badge}>`}
  ${m.thinking && html`<${Badge} tone="amber" icon="brain" title="Reasoning">think</${Badge}>`}`;

export function ModelPicker({ value, onChange, compact }) {
  const models = useStore((s) => s.models);
  const loaded = useStore((s) => s.modelsLoaded);
  const usable = models.filter((m) => !m.embedding);
  const cur = usable.find((m) => m.name === value) || usable[0];
  return html`<${Popover} width=${380} class="model-pop" trigger=${({ toggle, open }) => html`
    <button class=${cls('model-btn', open && 'open')} onClick=${toggle} title="Choose model">
      <span class="model-dot" />
      <span class="model-name">${cur ? cur.name : loaded ? 'No model installed' : 'Loading models…'}</span>
      ${!compact && cur?.params && html`<small>${cur.params}</small>`}
      <${Icon} name="down" size=${14} />
    </button>`}>
    ${({ close }) => html`<div class="model-list">
      ${usable.length === 0 && html`<div class="select-empty">No language models yet.</div>`}
      ${usable.map((m) => html`<button class=${cls('model-opt', cur && m.name === cur.name && 'on')} onClick=${() => { onChange(m.name); close(); }}>
        <div class="model-opt-top"><b>${m.name}</b><span class="model-opt-size">${fmtBytes(m.size)}</span></div>
        <div class="model-opt-meta">${m.params && html`<span>${m.params}</span>`}${m.quant && html`<span>${m.quant}</span>`}
          ${m.context_max && html`<span>${fmtTokens(m.context_max)} ctx</span>`}${capIcons(m)}</div>
      </button>`)}
      <button class="model-opt manage" onClick=${() => { close(); navigate('#/models'); }}><${Icon} name="download" size=${15} /> Get more models</button>
    </div>`}
  </${Popover}>`;
}

// ------------------------------------------------------------------ context window control
const CTX_STEPS = [2048, 4096, 8192, 12288, 16384, 24576, 32768, 49152, 65536, 98304, 131072, 196608, 262144, 524288, 1048576];

export function ContextControl({ chat, model, onChange, used, onCompact, running }) {
  const settings = useStore((s) => s.settings);
  const [compacting, setCompacting] = useState(false);
  const canCompact = onCompact && !running && (chat?.messages || []).some((m) => m.role === 'assistant');
  const compactNow = async () => {
    setCompacting(true);
    try { await onCompact(); } catch { /* the error was shown as a toast */ } finally { setCompacting(false); }
  };
  const max = model?.context_max || 131072;
  const steps = CTX_STEPS.filter((x) => x <= max);
  if (!steps.includes(max) && max > 2048) steps.push(max);
  const value = Math.min(chat?.settings?.num_ctx || settings?.num_ctx || 8192, max);
  const [draft, setDraft] = useState(null);
  const v = draft ?? value;
  const idx = Math.max(0, steps.findIndex((x) => x >= v));
  const kvType = settings?.ollama_kv_cache || 'f16';
  const kvMul = kvType === 'q8_0' ? 0.53 : kvType === 'q4_0' ? 0.28 : 1;
  const kvBytes = model?.kv_bytes_per_token_f16 ? model.kv_bytes_per_token_f16 * v * kvMul : null;
  const pct = used ? used / value : 0;
  return html`<${Popover} width=${340} align="right" trigger=${({ toggle, open }) => html`
    <button class=${cls('ctx-btn', open && 'open')} onClick=${toggle} title="Context window">
      <${Ring} value=${pct} size=${22} stroke=${3} color=${pct > 0.85 ? 'var(--danger)' : pct > 0.6 ? 'var(--warn)' : null} />
      <span>${fmtTokens(value)}</span>
    </button>`}>
    <div class="pop-pad">
      <div class="pop-title"><${Icon} name="ctx" size=${16} /> Context window</div>
      <p class="pop-hint">How much of the conversation the model can see at once. Bigger windows remember more but use more memory and run slower.</p>
      <${Slider} min=${0} max=${steps.length - 1} value=${idx} format=${() => `${fmtTokens(steps[idx])} tokens`} label="Size"
        onInput=${(i) => setDraft(steps[i])} onChange=${(i) => { setDraft(null); onChange(steps[i]); }} />
      <div class="ctx-facts">
        <div><span>Model maximum</span><b>${model?.context_max ? fmtTokens(model.context_max) : '—'}</b></div>
        <div><span>Used in last reply</span><b>${used ? `${fmtTokens(used)} (${Math.round(pct * 100)}%)` : '—'}</b></div>
        <div><span>KV cache memory (${kvType})</span><b>${kvBytes ? `≈ ${fmtBytes(kvBytes)}` : '—'}</b></div>
      </div>
      <div class="ctx-presets">${[4096, 8192, 16384, 32768, 65536, 131072].filter((x) => x <= max).map((x) => html`
        <${Chip} active=${value === x} onClick=${() => onChange(x)}>${fmtTokens(x)}</${Chip}>`)}</div>
      ${onCompact && html`<div class="ctx-compact">
        <p class="pop-hint">${settings?.auto_compact === false
          ? 'Auto-compact is off in Settings: when the window fills, the oldest messages are left out.'
          : 'When the window fills, Prism first trims old tool output, then has the model summarise the older part of the conversation.'}</p>
        <${Button} size="sm" icon="layers" loading=${compacting} disabled=${!canCompact || compacting} onClick=${compactNow}
          title=${running ? 'Wait for the reply to finish' : 'Summarise the conversation so far; the next reply starts from the summary'}>Compact now</${Button}>
      </div>`}
    </div>
  </${Popover}>`;
}

// ------------------------------------------------------------------ chat settings
export function ChatSettings({ chat, update, model, mode }) {
  const settings = useStore((s) => s.settings);
  const cs = chat?.settings || {};
  const groups = (settings?.tool_groups || []).filter((g) => g.modes.includes(mode));
  const tg = cs.tool_groups || {};
  const [sys, setSys] = useState(cs.system || '');
  const [temp, setTemp] = useState(cs.temperature ?? settings?.temperature ?? 0.7);
  useEffect(() => { setSys(cs.system || ''); setTemp(cs.temperature ?? settings?.temperature ?? 0.7); }, [chat?.id]);
  const set = (patch) => update({ settings: patch });
  return html`<${Popover} width=${360} align="right" trigger=${({ toggle, open }) => html`
    <${IconButton} icon="sliders" title="Chat settings" active=${open} onClick=${toggle} />`}>
    <div class="pop-pad settings-pop">
      <div class="pop-title"><${Icon} name="sliders" size=${16} /> This conversation</div>
      <${Toggle} label="Tools" hint=${model && !model.tools ? 'This model does not support tools' : 'Let the model search, run code and make media'}
        checked=${cs.tools_enabled !== false && !!model?.tools} disabled=${model && !model.tools} onChange=${(v) => set({ tools_enabled: v })} />
      ${cs.tools_enabled !== false && model?.tools && html`<div class="tool-groups">${groups.map((g) => html`
        <${Chip} active=${tg[g.id] !== false} onClick=${() => set({ tool_groups: { ...tg, [g.id]: tg[g.id] === false } })}>${g.label}</${Chip}>`)}</div>`}
      ${model?.thinking && html`<${Toggle} label="Think before answering" hint="Slower, better on hard problems" checked=${cs.think ?? settings?.think ?? true} onChange=${(v) => set({ think: v })} />`}
      ${model?.effort && (cs.think ?? settings?.think ?? true) && html`<div class="field">
        <span class="field-label">Thinking effort<${Info}>High double-checks everything and can think for many minutes</${Info}></span>
        <${Segmented} size="sm" value=${cs.think_effort || settings?.think_effort || 'medium'} onChange=${(v) => set({ think_effort: v })} options=${EFFORTS} /></div>`}
      <${Slider} label="Temperature" min=${0} max=${1.5} step=${0.05} value=${temp} format=${(v) => v.toFixed(2)}
        onInput=${setTemp} onChange=${(v) => set({ temperature: v })} />
      <label class="field"><span class="field-label">System instructions<${Info}>Added to Prism's own prompt for this chat</${Info}></span>
        <textarea class="input" rows="4" value=${sys} placeholder="e.g. Answer like a senior engineer. Be terse."
          onInput=${(e) => setSys(e.target.value)} onBlur=${() => sys !== (cs.system || '') && set({ system: sys })} /></label>
      ${cs.auto_approve && html`<${Toggle} label="Commands run without asking" hint="You chose 'Always allow' in this chat" checked=${true} onChange=${() => set({ auto_approve: false })} />`}
    </div>
  </${Popover}>`;
}

// ------------------------------------------------------------------ messages
function ThinkingPart({ part, streaming }) {
  const [open, setOpen] = useState(false);
  const live = streaming && part.open;
  const secs = part.t1 && part.t0 ? Math.max(1, Math.round((part.t1 - part.t0) / 1000)) : null;
  return html`<div class=${cls('think', live && 'live', open && 'open')}>
    <button class="think-head" onClick=${() => setOpen(!open)}>
      <${Icon} name="brain" size=${15} />
      <span class=${live ? 'shimmer-text' : ''}>${live ? 'Thinking…' : secs ? `Thought for ${secs}s` : 'Thoughts'}</span>
      <${Icon} name="down" size=${14} class="think-caret" />
    </button>
    <div class="collapse"><div class="collapse-inner"><div class="think-body">${part.text}</div></div></div>
  </div>`;
}

function argSummary(p) {
  const a = p.args || {};
  return a.query || a.url || a.prompt || a.instruction || a.command || a.path || a.expression || a.fact || (a.code ? a.code.split('\n')[0] : '') || '';
}

function ToolCard({ part }) {
  const [open, setOpen] = useState(false);
  const running = part.status === 'running';
  const d = part.display || {};
  const hasMedia = part.media && part.media.length;
  const isMedia = ['generate_image', 'edit_image', 'generate_video'].includes(part.name);
  const body = () => {
    if (d.kind === 'search') return html`<div class="tc-results">${(d.results || []).map((r) => html`
      <a class="tc-result" href=${r.url} target="_blank" rel="noopener"><img src=${`https://www.google.com/s2/favicons?sz=32&domain=${(() => { try { return new URL(r.url).hostname; } catch { return ''; } })()}`} loading="lazy" onError=${(e) => (e.target.style.visibility = 'hidden')} />
        <span><b>${r.title}</b><small>${(() => { try { return new URL(r.url).hostname.replace(/^www\./, ''); } catch { return r.url; } })()}</small></span></a>`)}</div>`;
    if (d.kind === 'page') return html`<a class="tc-page" href=${d.url} target="_blank" rel="noopener"><b>${d.title}</b><small>${d.url} · ${Math.round((d.chars || 0) / 1000)}k chars</small></a>`;
    if (d.kind === 'command' || d.kind === 'python') return html`<div class="term"><div class="term-cmd">${d.kind === 'command' ? `$ ${d.command}` : d.code}</div>${(d.output || part.live) && html`<pre class="term-out">${d.output ?? part.live}</pre>`}${d.exit != null && html`<div class=${cls('term-exit', d.exit === 0 ? 'ok' : 'bad')}>exit ${d.exit}${d.seconds != null ? ` · ${d.seconds}s` : ''}</div>`}</div>`;
    if (d.kind === 'diff') return html`<pre class="diff">${(d.diff || '').split('\n').map((l) => html`<span class=${l.startsWith('+') && !l.startsWith('+++') ? 'add' : l.startsWith('-') && !l.startsWith('---') ? 'del' : l.startsWith('@@') ? 'hunk' : ''}>${l}\n</span>`)}</pre>`;
    if (part.live) return html`<pre class="term-out">${part.live}</pre>`;
    return html`<pre class="tc-raw">${part.result_text || JSON.stringify(part.args, null, 2)}</pre>`;
  };
  return html`<div class=${cls('toolcard', running && 'running', part.status === 'error' && 'error', isMedia && 'media-tool')}>
    <button class="tc-head" onClick=${() => setOpen(!open)}>
      <span class="tc-icon">${running ? html`<${Spinner} size=${14} />` : html`<${Icon} name=${part.icon || 'tool'} size=${15} />`}</span>
      <span class="tc-label">${part.status === 'error' ? `${part.label || part.name} failed` : part.label || part.name}</span>
      <span class="tc-arg">${argSummary(part)}</span>
      ${running && part.stage && html`<span class="tc-stage">${part.stage}</span>`}
      ${!running && part.seconds != null && html`<span class="tc-time">${part.seconds}s</span>`}
      <${Icon} name="down" size=${14} class=${cls('tc-caret', open && 'open')} />
    </button>
    ${isMedia && running && html`<div class="gen-live">
      <div class="gen-frame">${part.preview ? html`<img src=${part.preview} style=${`filter: blur(${Math.max(0, 14 * (1 - (part.progress || 0)))}px) saturate(1.2)`} />` : html`<div class="gen-shimmer" />`}
        <div class="gen-bar"><div style=${`width:${Math.round((part.progress || 0) * 100)}%`} /></div></div>
    </div>`}
    ${hasMedia && html`<${MediaGrid} items=${part.media} onOpen=${(m) => openLightbox(m, part.media)} />`}
    <div class=${cls('collapse', open && 'open')}><div class="collapse-inner"><div class="tc-body">
      ${part.args && Object.keys(part.args).length > 0 && !['command', 'python'].includes(d.kind) && html`<div class="tc-args">${Object.entries(part.args).map(([k, v]) => html`<div><i>${k}</i><span>${typeof v === 'string' ? v : JSON.stringify(v)}</span></div>`)}</div>`}
      ${body()}
    </div></div></div>
  </div>`;
}

// where the model's view of the conversation was summarised; open it to read what it remembers
function CompactPart({ part }) {
  const [open, setOpen] = useState(false);
  if (part.pending) return html`<div class="compact-part pending"><${Spinner} size=${13} /><span>Compacting context…</span></div>`;
  const saved = part.before && part.after ? ` · ${fmtTokens(part.before)} → ${fmtTokens(part.after)} tokens` : '';
  return html`<div class=${cls('compact-part', open && 'open')}>
    <button class="compact-head" onClick=${() => setOpen(!open)} title="The model now sees this summary instead of everything above it">
      <${Icon} name="layers" size=${14} /><span>Context compacted${saved}</span><${Icon} name="down" size=${13} class="think-caret" />
    </button>
    ${open && html`<div class="compact-body"><${Markdown} text=${part.summary} /></div>`}
  </div>`;
}

// Read a reply aloud with Breeze TTS 2 (nothing is saved). One plays at a time; click again to stop.
let readingStop = null;
function ReadAloud({ text }) {
  const [state, setState] = useState('idle');  // idle | loading | playing
  useEffect(() => () => { if (state !== 'idle' && readingStop) readingStop(); }, []);
  const go = async () => {
    if (state !== 'idle') { readingStop && readingStop(); return; }
    readingStop && readingStop();
    let audio = null, cancelled = false, url = null;
    const stop = () => { cancelled = true; if (audio) audio.pause(); if (url) URL.revokeObjectURL(url); setState('idle'); if (readingStop === stop) readingStop = null; };
    readingStop = stop;
    setState('loading');
    try {
      const r = await fetch('/api/tts/say', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text, markdown: true }) });
      if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(e.detail || `HTTP ${r.status}`); }
      const blob = await r.blob();
      if (cancelled) return;
      url = URL.createObjectURL(blob);
      audio = new Audio(url);
      audio.onended = stop;
      setState('playing');
      await audio.play();
    } catch (e) { if (!cancelled) { toast(`Couldn't read it aloud: ${e.message}`, 'error'); stop(); } }
  };
  return state === 'loading'
    ? html`<button class="icon-btn" title="Preparing speech… (click to cancel)" onClick=${go}><${Spinner} size=${14} /></button>`
    : html`<${IconButton} icon=${state === 'playing' ? 'stop' : 'play'} title=${state === 'playing' ? 'Stop reading' : 'Read aloud'} size=${15} active=${state === 'playing'} onClick=${go} />`;
}

function AssistantMessage({ msg, last, running, onRegenerate, onPreview }) {
  const streaming = !!msg.streaming && running;
  const text = (msg.parts || []).filter((p) => p.type === 'text').map((p) => p.text).join('\n\n');
  const empty = !(msg.parts || []).length && !msg.error;
  const s = msg.stats || {};
  return html`<div class=${cls('msg assistant', streaming && 'is-streaming')}>
    <div class="avatar"><span class="prism-glyph" /></div>
    <div class="msg-body">
      ${empty && streaming && html`<div class="typing"><span /><span /><span /></div>`}
      ${(msg.parts || []).map((p, i) => p.type === 'thinking'
        ? html`<${ThinkingPart} key=${i} part=${p} streaming=${streaming} />`
        : p.type === 'text'
          ? html`<${Markdown} key=${i} text=${p.text} streaming=${streaming && p.open} onPreview=${onPreview} />`
          : p.type === 'tool'
            ? html`<${ToolCard} key=${p.id} part=${p} />`
            : p.type === 'compact'
              ? html`<${CompactPart} key=${'c' + i} part=${p} />`
              : null)}
      ${(msg.notices || []).map((n) => html`<div class="notice"><${Icon} name="info" size=${14} />${n}</div>`)}
      ${msg.error && html`<div class="msg-error"><${Icon} name="alert" size=${16} /><span>${msg.error}</span></div>`}
      ${(msg.stopped || (empty && !streaming)) && html`<div class="notice"><${Icon} name="stop" size=${12} /> ${empty ? 'No reply — it was stopped' : 'Stopped'}</div>`}
      ${!streaming && !empty && html`<div class="msg-foot">
        ${text && html`<${IconButton} icon="copy" title="Copy" size=${15} onClick=${() => copyText(text)} />`}
        ${text && html`<${ReadAloud} text=${text} />`}
        ${last && html`<${IconButton} icon="refresh" title="Regenerate" size=${15} onClick=${onRegenerate} />`}
        ${s.output_tokens ? html`<span class="msg-stats">${msg.model} · ${s.tps ? `${s.tps} tok/s · ` : ''}${fmtTokens(s.context_used)} / ${fmtTokens(s.num_ctx)} ctx</span>` : msg.model ? html`<span class="msg-stats">${msg.model}</span>` : null}
      </div>`}
    </div>
  </div>`;
}

function UserMessage({ msg, onEdit, canEdit }) {
  const atts = msg.attachments || [];
  return html`<div class="msg user">
    <div class="msg-body">
      ${atts.length > 0 && html`<div class="msg-atts">${atts.map((a) => a.kind === 'image'
        ? html`<img class="att-img" src=${a.url} onClick=${() => openLightbox({ ...a, kind: 'image' })} />`
        : html`<span class="att-file"><${Icon} name="file" size=${14} />${a.name}</span>`)}</div>`}
      ${msg.content && html`<div class="bubble">${msg.content}</div>`}
      <div class="msg-foot right">
        <${IconButton} icon="copy" title="Copy" size=${14} onClick=${() => copyText(msg.content)} />
        ${canEdit && html`<${IconButton} icon="edit" title="Edit and resend" size=${14} onClick=${() => onEdit(msg)} />`}
      </div>
    </div>
  </div>`;
}

function ApprovalCard({ a, onDecide }) {
  const cmd = a.args.command || a.args.code || JSON.stringify(a.args);
  return html`<${Glass} class="approval" bezel=${16}>
    <div class="approval-head"><${Icon} name="terminal" size=${16} /> <b>${a.tool === 'run_command' ? 'Run this command?' : 'Run this code?'}</b></div>
    <pre class="approval-cmd">${cmd}</pre>
    <div class="approval-actions">
      <${Button} size="sm" variant="primary" icon="check" onClick=${() => onDecide(a, 'allow')}>Allow</${Button}>
      <${Button} size="sm" onClick=${() => onDecide(a, 'always')}>Always allow in this chat</${Button}>
      <${Button} size="sm" variant="ghost" onClick=${() => onDecide(a, 'deny')}>Deny</${Button}>
    </div>
  </${Glass}>`;
}

// ------------------------------------------------------------------ composer
export function Composer({ onSend, onStop, running, disabled, placeholder, chatSettings, onSettings, model, autofocus, initial }) {
  const [text, setText] = useState(initial || '');
  const [atts, setAtts] = useState([]);
  const [uploading, setUploading] = useState(false);
  const [drag, setDrag] = useState(false);
  const ta = useRef();
  const glass = useGlass({ bezel: 24, strength: 1.1, blur: 3 });
  useLayoutEffect(() => {
    const el = ta.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, window.innerHeight * 0.4) + 'px';
  }, [text]);
  useEffect(() => { if (autofocus) ta.current?.focus(); }, [autofocus]);
  useEffect(() => { if (initial) setText(initial); }, [initial]);

  const upload = async (files) => {
    if (!files?.length) return;
    setUploading(true);
    try {
      const fd = new FormData();
      for (const f of files) fd.append('files', f);
      const r = await api.post('/api/uploads', fd);
      setAtts((a) => [...a, ...r.files]);
    } finally { setUploading(false); }
  };
  const submit = () => {
    if (running) { onStop(); return; }
    const t = text.trim();
    if ((!t && !atts.length) || disabled || uploading) return;
    onSend(t, atts);
    setText('');
    setAtts([]);
  };
  const tg = chatSettings?.tool_groups || {};
  const thinkDefault = useStore((s) => s.settings?.think) !== false;
  const thinking = chatSettings?.think ?? thinkDefault;
  const toolsOn = chatSettings?.tools_enabled !== false && model?.tools;
  const quick = [{ id: 'web', icon: 'globe', label: 'Web' }, { id: 'media', icon: 'image', label: 'Create' }, { id: 'python', icon: 'code', label: 'Python' }];
  return html`<div class=${cls('composer-wrap', drag && 'dragging')}
    onDragOver=${(e) => { e.preventDefault(); setDrag(true); }} onDragLeave=${() => setDrag(false)}
    onDrop=${(e) => { e.preventDefault(); setDrag(false); upload([...e.dataTransfer.files]); }}>
    <div ref=${glass} class="glass composer">
      ${atts.length > 0 && html`<div class="att-row">${atts.map((a) => html`<div class="att-chip">
        ${a.kind === 'image' ? html`<img src=${a.url} />` : html`<${Icon} name="file" size=${16} />`}
        <span>${a.name}</span><button onClick=${() => setAtts(atts.filter((x) => x.id !== a.id))}><${Icon} name="x" size=${12} /></button></div>`)}</div>`}
      <textarea ref=${ta} rows="1" value=${text} placeholder=${placeholder || 'Message Prism…'}
        onInput=${(e) => setText(e.target.value)}
        onPaste=${(e) => { const fs = [...(e.clipboardData?.files || [])]; if (fs.length) { e.preventDefault(); upload(fs); } }}
        onKeyDown=${(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !TOUCH.matches) { e.preventDefault(); submit(); } }} />
      <div class="composer-bar">
        <label class="icon-btn" title="Attach files or images">
          ${uploading ? html`<${Spinner} size=${16} />` : html`<${Icon} name="clip" size=${18} />`}
          <input type="file" multiple hidden onChange=${(e) => { upload([...e.target.files]); e.target.value = ''; }} />
        </label>
        ${toolsOn && onSettings && quick.map((q) => html`<${Chip} icon=${q.icon} active=${tg[q.id] !== false}
          onClick=${() => onSettings({ tool_groups: { ...tg, [q.id]: tg[q.id] === false } })} title=${`${q.label} tools`}>${q.label}</${Chip}>`)}
        ${model?.thinking && onSettings && html`<${Chip} icon="brain" active=${thinking}
          onClick=${() => onSettings({ think: !thinking })} title="Reasoning">Think</${Chip}>`}
        <div class="grow" />
        <button class=${cls('send-btn', running && 'stop', (text.trim() || atts.length) && 'ready')} onClick=${submit} title=${running ? 'Stop' : 'Send'} disabled=${disabled && !running}>
          <${Icon} name=${running ? 'stop' : 'send'} size=${18} stroke=${2.2} />
        </button>
      </div>
    </div>
  </div>`;
}

// ------------------------------------------------------------------ the chat panel
const SUGGESTIONS = [
  { icon: 'globe', title: 'What happened in AI this week?', text: 'Search the web and give me a briefing on the most important AI news from this week, with sources.' },
  { icon: 'image', title: 'Paint a scene', text: 'Create an image: a lighthouse on a cliff at dusk, storm clouds parting, warm light spilling across wet rocks, cinematic.' },
  { icon: 'film', title: 'Make a short video', text: 'Generate a 5 second video of a paper boat drifting down a rain-soaked street at night, neon reflections, slow dolly shot.' },
  { icon: 'code', title: 'Crunch some numbers', text: 'Use Python to simulate 10,000 rolls of two dice and chart the distribution of the sums.' },
];

export function ChatPanel({ id, mode = 'chat', session, header, headerEnd, onNewChat, compact, temporary }) {
  const settings = useStore((s) => s.settings);
  const models = useStore((s) => s.models);
  const modelsLoaded = useStore((s) => s.modelsLoaded);
  const { chat, running, send, stop, update, approvals, approve } = session;
  const compactNow = async () => {
    const r = await api.post(`/api/chats/${chat.id}/compact`);
    if (r?.ok) toast(`Context compacted: about ${fmtTokens(r.before)} → ${fmtTokens(r.after)} tokens`);
    await session.reload();
  };
  const scroller = useRef();
  const stick = useRef(true);
  const [preview, setPreview] = useState(null);
  const [prefill, setPrefill] = useState('');
  const [draftModel, setDraftModel] = useState(null);
  const [draftSettings, setDraftSettings] = useState({});  // the composer switches, before the chat exists
  const editFrom = useRef(null);
  const modelName = chat?.model || draftModel || settings?.default_model || models.find((m) => !m.embedding)?.name;
  const model = models.find((m) => m.name === modelName);

  useEffect(() => {
    const p = sessionStorage.getItem('prism-chat-prefill');
    if (p && mode === 'chat') { sessionStorage.removeItem('prism-chat-prefill'); setPrefill(JSON.parse(p).text || ''); }
  }, [id]);

  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [chat]);
  const onScroll = () => {
    const el = scroller.current;
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  const doSend = async (t, atts) => {
    stick.current = true;
    if (!chat) {
      const c = await onNewChat({ model: modelName, settings: draftSettings });
      if (!c) return;
      await api.post(`/api/chats/${c.id}/send`, { content: t, attachments: atts });
      refreshChats();
      navigate(`#/${mode}/${c.id}`);
      return;
    }
    if (modelName && chat.model !== modelName) await update({ model: modelName });
    await send(t, atts);
    refreshChats();
  };
  const msgs = chat?.messages || [];
  const lastAssistant = [...msgs].reverse().find((m) => m.role === 'assistant');
  const lastUserIdx = msgs.map((m) => m.role).lastIndexOf('user');
  const used = lastAssistant?.stats?.context_used;
  const setModel = (n) => { if (chat) update({ model: n }); else setDraftModel(n); };
  const setSettings = (patch) => chat ? update({ settings: patch }) : setDraftSettings((d) => ({ ...d, ...patch }));
  const editMsg = (m) => {
    setPrefill(m.content);
    editFrom.current = m.id;
    const ta = document.querySelector('.composer textarea');
    ta && ta.focus();
  };

  return html`<div class=${cls('chatpanel', compact && 'compact', !msgs.length && 'is-empty')}>
    <${Glass} class="chat-head" bezel=${18} strength=${1}>
      <${IconButton} class="drawer-btn" icon="side" title="Conversations" onClick=${() => store.set({ drawer: true })} />
      ${header}
      <${ModelPicker} value=${modelName} onChange=${setModel} compact=${compact} />
      <div class="grow" />
      ${headerEnd}
      ${chat && html`<${ContextControl} chat=${chat} model=${model} used=${used} running=${running} onCompact=${compactNow}
        onChange=${(n) => update({ settings: { num_ctx: n } })} />`}
      ${chat && html`<${ChatSettings} chat=${chat} update=${update} model=${model} mode=${mode} />`}
    </${Glass}>
    <div class="messages" ref=${scroller} onScroll=${onScroll}>
      <div class="messages-inner">
        ${!msgs.length && html`<div class=${cls('hero', temporary && 'temporary')}>
          <div class="hero-orb"><span class="prism-glyph big" /></div>
          <h1 class="hero-title">${temporary ? 'Temporary chat' : mode === 'code' ? 'What are we building?' : 'What shall we make?'}</h1>
          <p class="hero-sub">${temporary ? "It isn't saved or listed, and it doesn't use or add to what Prism remembers about you. It's deleted when you leave it."
            : models.length || !modelsLoaded ? `Running locally on ${modelName || 'your GPU'}. It can search the web, run code${mode === 'code' ? ', edit your project' : ''} and create images and video.` : html`No language model yet. <a href="#/models">Download one</a> to start.`}</p>
          ${mode === 'chat' && html`<div class="suggestions">${SUGGESTIONS.map((s, i) => html`<${Glass} as="button" light class="suggestion" style=${`--i:${i}`} bezel=${16} strength=${0.7}
            onClick=${() => doSend(s.text, [])}><${Icon} name=${s.icon} size=${18} /><b>${s.title}</b><span>${s.text}</span></${Glass}>`)}</div>`}
        </div>`}
        ${msgs.map((m, i) => m.role === 'user'
          ? html`<${UserMessage} key=${m.id} msg=${m} canEdit=${!running && i === lastUserIdx} onEdit=${editMsg} />`
          : html`<${AssistantMessage} key=${m.id} msg=${m} running=${running} last=${m === lastAssistant && !running}
              onRegenerate=${() => send('', [], { regenerate: true })} onPreview=${setPreview} />`)}
        ${approvals.map((a) => html`<${ApprovalCard} key=${a.id} a=${a} onDecide=${approve} />`)}
      </div>
    </div>
    ${chat?.goal && html`<${GoalBar} goal=${chat.goal} running=${running} onClear=${() => send('/goal clear')} />`}
    <${Composer} running=${running} model=${model} chatSettings=${chat ? chat.settings : draftSettings} onSettings=${setSettings}
      initial=${prefill} autofocus=${true}
      placeholder=${mode === 'code' ? 'Ask Prism to build, fix or explain something… or /goal to have it work until done' : 'Message Prism…'}
      onSend=${(t, a) => {
        if (editFrom.current) { const ef = editFrom.current; editFrom.current = null; return send(t, a, { edit_from: ef }); }
        return doSend(t, a);
      }} onStop=${stop} disabled=${!models.length} />
    <${Modal} open=${!!preview} onClose=${() => setPreview(null)} title="Preview" wide>
      <iframe class="html-preview" sandbox="allow-scripts" srcdoc=${preview || ''} />
    </${Modal}>
  </div>`;
}

// /goal: what the agent is working towards, shown above the message box until it's met or cleared
function GoalBar({ goal, running, onClear }) {
  const st = goal.status === 'done' ? ['check', 'Goal met'] : goal.status === 'blocked' ? ['alert', 'Needs you'] : ['sparkle', running ? 'Working on the goal' : 'Goal'];
  return html`<div class=${cls('goal-bar', `goal-${goal.status}`)}>
    <${Icon} name=${st[0]} size=${15} /><b>${st[1]}</b><span class="goal-text" title=${goal.text}>${goal.text}</span>
    <${Info}>${goal.status === 'active' ? 'Prism keeps working, testing as it goes, until it reports the goal is met. Type /goal clear to drop it.'
      : goal.summary || 'Type /goal and something new to set another goal.'}</${Info}>
    ${!running && html`<button class="goal-x" title="Clear the goal" onClick=${onClear}><${Icon} name="x" size=${13} /></button>`}
  </div>`;
}

// A temporary chat is deleted when you leave it: for another chat or page, or by closing the tab.
function useTemporaryCleanup(chat) {
  const ref = useRef(chat);
  ref.current = chat;
  useEffect(() => {
    const gone = () => { const c = ref.current; if (c?.temporary) fetch(`/api/chats/${c.id}`, { method: 'DELETE', keepalive: true }).catch(() => {}); };
    window.addEventListener('pagehide', gone);
    return () => {
      window.removeEventListener('pagehide', gone);
      const c = ref.current;
      if (c?.temporary) api.del(`/api/chats/${c.id}`, { quiet: true }).catch(() => {});
    };
  }, []);
}

export function ChatView({ id }) {
  const session = useChatSession(id);
  const tempNext = useStore((s) => s.tempChat);
  const [editing, setEditing] = useState(false);
  useTemporaryCleanup(session.chat);
  const temporary = session.chat ? !!session.chat.temporary : tempNext;
  const newChat = async ({ model, settings }) => api.post('/api/chats', { mode: 'chat', model, settings, temporary: tempNext });
  const title = session.chat?.title;
  const header = session.chat && !temporary ? (editing
    ? html`<input class="title-input" value=${title} autofocus onBlur=${(e) => { setEditing(false); e.target.value.trim() && session.update({ title: e.target.value.trim() }); }}
        onKeyDown=${(e) => e.key === 'Enter' && e.target.blur()} />`
    : html`<button class="chat-title" onClick=${() => setEditing(true)} title="Rename">${title}</button>`)
    : html`<span class="chat-title muted">${temporary ? 'Temporary chat' : 'New chat'}</span>`;
  // on the new-chat screen: switch the next chat to temporary; in one: say that it is
  const headerEnd = session.chat
    ? temporary && html`<span class="temp-chip" title="Deleted when you leave it"><${Icon} name="chat" size=${13} class="dashed" />Not saved</span>`
    : html`<button class=${cls('temp-toggle', tempNext && 'on')} onClick=${() => store.set({ tempChat: !tempNext })} aria-pressed=${tempNext}
        title=${tempNext ? 'Back to a normal chat' : "A chat that isn't saved, listed or remembered"}><${Icon} name="chat" size=${14} class="dashed" /><span>Temporary</span></button>`;
  return html`<${ChatPanel} id=${id} mode="chat" session=${session} header=${header} headerEnd=${headerEnd} onNewChat=${newChat} temporary=${temporary} />`;
}
