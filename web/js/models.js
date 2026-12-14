import { html, useState, useEffect, useMemo, useRef, useStore, store, api, navigate, cls, Icon, toast, copyText, fmtBytes, fmtTokens, fmtDuration, debounce } from './lib.js';
import { Glass, Button, IconButton, Segmented, Progress, Badge, Chip, Empty, Spinner, ask } from './components.js';
import { refreshModels } from './app.js';

const TABS = [
  { value: 'llm', label: 'Language', icon: 'chat' },
  { value: 'media', label: 'Image & Video', icon: 'image' },
  { value: 'files', label: 'Files on disk', icon: 'layers' },
  { value: 'downloads', label: 'Downloads', icon: 'download' },
];

function vramGB() {
  const g = store.get().system?.gpu?.gpus?.[0];
  return g ? g.vram_total / 1024 : 16;
}
function ramGB() {
  const r = store.get().system?.ram;
  return r?.total ? r.total / 1073741824 : 0;
}
function fit(bytes) {
  const gb = bytes / 1073741824;
  const v = vramGB();
  const ram = ramGB();
  if (gb < v * 0.8) return { cls: 'fit-good', label: 'Fits in VRAM', tip: 'Runs entirely on the GPU' };
  if (gb < v * 1.15) return { cls: 'fit-tight', label: 'Tight fit', tip: 'Fills the GPU; little room left for context' };
  // what doesn't fit on the GPU runs from RAM, and the OS, browser and engines need some of that
  if (ram && gb > v + ram * 0.7) return { cls: 'fit-bad', label: 'Too big for this PC', tip: "Larger than this PC's GPU and RAM can hold" };
  if (gb > v * 2) return { cls: 'fit-bad', label: 'Mostly on CPU', tip: 'Most layers run on the CPU from RAM: slow' };
  return { cls: 'fit-bad', label: 'Partly on CPU', tip: 'Some layers run on the CPU from RAM: slower' };
}
function parseSize(s) {
  const m = /([\d.]+)\s*([GMK])B/i.exec(s || '');
  if (!m) return 0;
  return parseFloat(m[1]) * ({ G: 1073741824, M: 1048576, K: 1024 }[m[2].toUpperCase()]);
}

export function DlStatus({ job }) {
  if (!job) return null;
  return html`<div class="dl-row">
    <${Progress} value=${job.progress} indeterminate=${!job.total} />
    <div class="row"><span>${job.total ? `${fmtBytes(job.done)} / ${fmtBytes(job.total)}` : job.detail || 'Starting…'}</span>
      <span>${job.speed ? `${fmtBytes(job.speed)}/s` : ''}${job.eta ? ` · ${fmtDuration(job.eta)} left` : ''}</span></div>
  </div>`;
}

// ------------------------------------------------------------------ language models
function InstalledLLM({ m, i, running }) {
  const del = async () => {
    if (!(await ask({ title: `Delete ${m.name}?`, body: `Frees ${fmtBytes(m.size)}. You can download it again from Models.`, ok: 'Delete', danger: true }))) return;
    await api.del(`/api/llm/models/${encodeURIComponent(m.name)}`);
    toast(`Deleted ${m.name}`, 'ok');
    refreshModels();
  };
  const setDefault = async () => {
    const s = await api.put('/api/settings', { default_model: m.name });
    store.set({ settings: { ...store.get().settings, ...s } });
    toast(`${m.name} is now the default`, 'ok');
  };
  const isDefault = store.get().settings?.default_model === m.name;
  return html`<${Glass} class="mcard" light style=${`--i:${i}`} bezel=${16} strength=${0.7}>
    <div class="mcard-top"><div class="grow"><b>${m.name}</b></div>
      ${running && html`<${Badge} tone="green" icon="bolt">loaded</${Badge}>`}
      ${isDefault && html`<${Badge} tone="blue" icon="star">default</${Badge}>`}</div>
    <div class="mcard-meta">${m.params && html`<span>${m.params}</span>`}<span>·</span><span>${m.quant || m.format}</span><span>·</span><span>${fmtBytes(m.size)}</span>
      ${m.context_max && html`<span>·</span><span>${fmtTokens(m.context_max)} context</span>`}</div>
    <div class="mcard-meta">${m.tools && html`<${Badge} tone="blue" icon="tool">tools</${Badge}>`}${m.vision && html`<${Badge} tone="violet" icon="eye">vision</${Badge}>`}
      ${m.thinking && html`<${Badge} tone="amber" icon="brain">thinking</${Badge}>`}${m.embedding && html`<${Badge}>embedding</${Badge}>`}
      <span class=${fit(m.size).cls}>${fit(m.size).label}</span></div>
    <div class="mcard-actions">
      ${!m.embedding && html`<${Button} size="sm" icon="chat" onClick=${async () => { const c = await api.post('/api/chats', { mode: 'chat', model: m.name }); navigate(`#/chat/${c.id}`); }}>Chat</${Button}>`}
      ${!m.embedding && !isDefault && html`<${Button} size="sm" variant="ghost" icon="star" onClick=${setDefault}>Make default</${Button}>`}
      <div class="grow" /><${IconButton} icon="trash" title="Delete" onClick=${del} />
    </div>
  </${Glass}>`;
}

function LibraryCard({ m, i, installed, jobs }) {
  const [tags, setTags] = useState(null);
  const pull = (name) => api.post('/api/llm/pull', { name }).then(() => toast(`Downloading ${name}`, 'ok'));
  const loadTags = async () => setTags((await api.get(`/api/llm/library/${encodeURIComponent(m.name)}/tags`)).tags || []);
  const active = jobs.filter((j) => j.kind === 'ollama' && (j.ref === m.name || j.ref.startsWith(m.name + ':')) && ['queued', 'running'].includes(j.status));
  return html`<${Glass} class="mcard" light style=${`--i:${i}`} bezel=${16} strength=${0.7}>
    <div class="mcard-top"><div class="grow"><b>${m.name}</b></div>${m.pulls && html`<small class="muted">${m.pulls} pulls</small>`}</div>
    <div class="mcard-desc">${m.description}</div>
    <div class="mcard-meta">${(m.tags || []).map((t) => html`<${Badge} tone=${t === 'tools' ? 'blue' : t === 'vision' ? 'violet' : t === 'thinking' ? 'amber' : 'plain'}>${t}</${Badge}>`)}
      ${m.updated && html`<span>${m.updated}</span>`}</div>
    ${active.map((j) => html`<div><small>${j.ref}</small><${DlStatus} job=${j} /></div>`)}
    <div class="size-chips">
      ${(m.sizes?.length ? m.sizes : ['latest']).map((s) => {
        const name = s === 'latest' ? m.name : `${m.name}:${s}`;
        const have = installed.has(name) || (s === 'latest' && installed.has(`${m.name}:latest`));
        return html`<${Chip} icon=${have ? 'check' : 'download'} active=${have} onClick=${() => !have && pull(name)} title=${have ? 'Installed' : `Download ${name}`}>${s}</${Chip}>`;
      })}
      <${Chip} icon="more" onClick=${loadTags} title="All variants">variants</${Chip}>
    </div>
    ${tags && html`<div class="hf-quants">${tags.slice(0, 30).map((t) => html`<div class="hf-q"><b>${t.tag}</b><span class=${fit(parseSize(t.size)).cls} title=${fit(parseSize(t.size)).tip}>${t.size}</span><span class="muted">${t.context}</span><div class="grow" />
      ${installed.has(`${m.name}:${t.tag}`) ? html`<${Badge} tone="green">installed</${Badge}>` : html`<${Button} size="sm" icon="download" onClick=${() => pull(`${m.name}:${t.tag}`)}>Get</${Button}>`}</div>`)}</div>`}
  </${Glass}>`;
}

function HFCard({ m, i, installed }) {
  const [info, setInfo] = useState(null); // { quants, gated }
  const [loading, setLoading] = useState(false);
  const quants = info?.quants;
  const gated = m.gated || info?.gated;
  const allSplit = quants?.length > 0 && quants.every((q) => q.split);
  const open = async () => {
    if (info) { setInfo(null); return; }
    setLoading(true);
    try { setInfo(await api.get(`/api/llm/hf/${m.id}/quants`)); } catch {} finally { setLoading(false); }
  };
  // Gated repos go by their long host name: their sign-in lives on huggingface.co, and Ollama
  // won't follow an hf.co pull there.
  const host = gated ? 'huggingface.co' : 'hf.co';
  const have = (q) => installed.has(`hf.co/${m.id}:${q}`) || installed.has(`huggingface.co/${m.id}:${q}`);
  const pull = (q) => api.post('/api/llm/pull', { name: `${host}/${m.id}:${q}` }).then(() => toast(`Downloading ${m.id} ${q}`, 'ok'));
  const copyKey = async () => { try { copyText((await api.get('/api/llm/ollama-key')).key); } catch {} };
  return html`<${Glass} class="mcard" light style=${`--i:${i}`} bezel=${16} strength=${0.7}>
    <div class="mcard-top"><div class="grow"><b>${m.id.split('/')[1]}</b><div class="muted" style="font-size:12px">${m.id.split('/')[0]}</div></div>
      <a class="icon-btn" href=${`https://huggingface.co/${m.id}`} target="_blank" rel="noopener" title="Open on Hugging Face"><${Icon} name="external" size=${15} /></a></div>
    <div class="mcard-meta"><span>${Intl.NumberFormat('en', { notation: 'compact' }).format(m.downloads)} downloads</span><span>·</span><span>♥ ${m.likes}</span>${m.pipeline && html`<${Badge}>${m.pipeline}</${Badge}>`}
      ${gated && html`<${Badge} tone="amber" icon="lock" title="You have to accept this model's terms on Hugging Face before you can download it">gated</${Badge}>`}</div>
    <div class="mcard-actions"><${Button} size="sm" icon=${quants ? 'down' : 'layers'} loading=${loading} onClick=${open}>${quants ? 'Hide files' : 'Choose quality'}</${Button}></div>
    ${quants && html`<div class="hf-quants">${quants.length === 0 && html`<small class="muted">No GGUF files found.</small>`}
      ${allSplit && html`<div class="hf-note"><${Icon} name="info" size=${15} /><span>Every quality here is split into several files. Ollama can only download single-file GGUFs, so this repo can't be installed from here.</span></div>`}
      ${gated && !allSplit && html`<div class="hf-note"><${Icon} name="lock" size=${15} />
        <span>Gated: sign in on Hugging Face, accept the terms on the <a href=${`https://huggingface.co/${m.id}`} target="_blank" rel="noopener">model page</a>, then add your Ollama key under <a href="https://huggingface.co/settings/keys" target="_blank" rel="noopener">SSH keys</a>.</span>
        <${Button} size="sm" icon="copy" onClick=${copyKey}>Copy Ollama key</${Button}></div>`}
      ${quants.map((q) => html`<div class="hf-q"><b>${q.quant}</b><span>${fmtBytes(q.size)}</span><span class=${fit(q.size).cls} title=${fit(q.size).tip}>${fit(q.size).label}</span><div class="grow" />
        ${have(q.quant) ? html`<${Badge} tone="green">installed</${Badge}>`
          : q.split ? html`<span class="muted" title="Split into several files, which Ollama can't download">${q.files.length} files</span>`
          : html`<${Button} size="sm" icon="download" onClick=${() => pull(q.quant)}>Get</${Button}>`}</div>`)}</div>`}
  </${Glass}>`;
}

function LLMTab() {
  const models = useStore((s) => s.models);
  const running = useStore((s) => s.running);
  const jobs = useStore((s) => s.downloads);
  const [source, setSource] = useState('ollama');
  const [q, setQ] = useState('');
  // results remember which source they came from, so Ollama results are never drawn as
  // Hugging Face cards (or the reverse) while a new search is still loading
  const [results, setResults] = useState(null); // { source, items }
  const [custom, setCustom] = useState('');
  const installed = new Set(models.map((m) => m.name));
  const run = new Set(running.map((r) => r.name));
  const seq = useRef(0);
  const search = async (query, src) => {
    const mine = ++seq.current;
    setResults(null);
    let items = [];
    try {
      const r = src === 'hf' ? await api.get(`/api/llm/hf?q=${encodeURIComponent(query)}`) : await api.get(`/api/llm/library?q=${encodeURIComponent(query)}`);
      items = r.models || [];
    } catch { /* toast already shown */ }
    if (mine === seq.current) setResults({ source: src, items }); // ignore answers to older searches
  };
  const dsearch = useMemo(() => debounce(search, 350), []);
  useEffect(() => { search(q, source); }, [source]);
  const shown = results && results.source === source ? results.items : null;
  const srcRef = useRef(source);
  srcRef.current = source;
  return html`
    <div class="section-title">Installed · ${models.length}</div>
    ${models.length === 0 && html`<${Empty} icon="chat" title="No language models yet">Pick one below. For a 16 GB card, 7–14B models at Q4 run fast and leave room for long context.</${Empty}>`}
    <div class="model-cards">${models.map((m, i) => html`<${InstalledLLM} key=${m.name} m=${m} i=${i} running=${run.has(m.name)} />`)}</div>
    <div class="section-title">Get more</div>
    <div class="filters" style="margin:0 4px 12px">
      <${Segmented} size="sm" value=${source} onChange=${(v) => setSource(v)} options=${[{ value: 'ollama', label: 'Ollama library', icon: 'box' }, { value: 'hf', label: 'Hugging Face GGUF', icon: 'globe' }]} />
      <div class="search-input"><${Icon} name="search" size=${15} /><input placeholder=${source === 'hf' ? 'Search GGUF models, e.g. qwen coder' : 'Search the library'} value=${q} onInput=${(e) => { setQ(e.target.value); dsearch(e.target.value, srcRef.current); }} /></div>
      <div class="grow" />
      <div class="search-input" style="min-width:300px"><${Icon} name="download" size=${15} /><input placeholder="Pull by name, e.g. qwen3:8b or hf.co/user/repo:Q4_K_M" value=${custom} onInput=${(e) => setCustom(e.target.value)}
        onKeyDown=${(e) => { if (e.key === 'Enter' && custom.trim()) { api.post('/api/llm/pull', { name: custom.trim() }).then(() => toast(`Downloading ${custom.trim()}`, 'ok')); setCustom(''); } }} /></div>
    </div>
    ${shown === null ? html`<div class="view-loading" style="padding:40px"><${Spinner} size=${22} /></div>` : html`<div class="model-cards">
      ${shown.length === 0 && html`<${Empty} icon="search" title="No matches" />`}
      ${shown.slice(0, 60).map((m, i) => source === 'hf'
        ? (m.id ? html`<${HFCard} key=${'hf:' + m.id} m=${m} i=${i} installed=${installed} />` : null)
        : (m.name ? html`<${LibraryCard} key=${'ol:' + m.name} m=${m} i=${i} installed=${installed} jobs=${jobs} />` : null))}
    </div>`}`;
}

// ------------------------------------------------------------------ image & video models
const MEDIA_FILTERS = [
  { value: 'rec', label: 'Recommended', icon: 'star' },
  { value: 'ready', label: 'Installed', icon: 'check' },
  { value: 'image', label: 'Image', icon: 'image' },
  { value: 'edit', label: 'Editing', icon: 'wand' },
  { value: 'video', label: 'Video', icon: 'film' },
  { value: 'tools', label: 'Enhance', icon: 'sparkle' },
  { value: 'audio', label: 'Sound & music', icon: 'speaker' },
  { value: 'all', label: 'All', icon: 'grid' },
];

function TemplateCard({ t, i, job }) {
  const [busy, setBusy] = useState(false);
  const missing = t.files.filter((f) => !f.present);
  const get = async () => {
    setBusy(true);
    try { await api.post('/api/media/download', { template: t.id }); toast(`Downloading ${t.title}`, 'ok'); } finally { setBusy(false); }
  };
  const [thumbOk, setThumbOk] = useState(true);
  return html`<${Glass} class="mcard tpl-card" light style=${`--i:${i}`} bezel=${16} strength=${0.7}>
    <div class="tpl-thumb">
      ${thumbOk ? html`<img src=${`/api/media/thumb/${t.id}`} loading="lazy" onError=${() => setThumbOk(false)} />` : html`<div class="gen-shimmer" style="animation:none" />`}
      <div class="badges">
        <span class="badge">${t.kind === 'video' ? 'Video' : t.kind === 'audio' ? (t.task === 'music' ? 'Music' : 'Sound') : t.kind === '3d' ? '3D' : 'Image'}</span>
        ${t.ready && html`<span class="badge"><${Icon} name="check" size=${11} /> Ready</span>`}
        ${t.recommended && html`<span class="badge"><${Icon} name="star" size=${11} /> Pick</span>`}
      </div>
    </div>
    <div class="tpl-body">
      <b>${t.title}</b>
      <div class="mcard-desc">${t.description}</div>
      <div class="mcard-meta">${t.tags.slice(0, 4).map((x) => html`<${Badge}>${x}</${Badge}>`)}</div>
      <div class="mcard-meta"><span>${t.family}</span>${t.size ? html`<span>·</span><span>${fmtBytes(t.size)} total</span>` : ''}
        ${!t.ready && missing.length > 0 && html`<span>·</span><span>${missing.length} file${missing.length > 1 ? 's' : ''} to get</span>`}</div>
      ${job && ['queued', 'running'].includes(job.status) ? html`<${DlStatus} job=${job} />` : html`<div class="mcard-actions">
        ${t.ready ? html`<${Button} size="sm" variant="primary" icon="sparkle" onClick=${() => navigate(t.kind === 'video' ? '#/video' : t.kind === '3d' ? '#/3d' : t.kind === 'audio' ? (t.task === 'music' ? '#/sound/music' : '#/sound') : t.task === 'edit' ? '#/image/edit' : ['upscale', 'background', 'image-other'].includes(t.task) ? '#/image/enhance' : '#/image')}>Use it</${Button}>`
          : t.downloadable ? html`<${Button} size="sm" variant="primary" icon="download" loading=${busy} onClick=${get}>Download</${Button}>`
            : html`<small class="muted">Some files have no download link</small>`}
        <div class="grow" />
        <span class="muted" style="font-size:11.5px" title=${t.files.map((f) => `${f.present ? '✓' : '·'} ${f.directory}/${f.name}`).join('\n')}>${t.files.length} files</span>
      </div>`}
      ${job?.status === 'error' && html`<div class="job-err">${job.error}</div>`}
    </div>
  </${Glass}>`;
}

function MediaTab() {
  const [data, setData] = useState(null);
  const [filter, setFilter] = useState('rec');
  const [q, setQ] = useState('');
  const jobs = useStore((s) => s.downloads);
  const load = async (refresh = false) => {
    try { setData(await api.get(`/api/media/catalog${refresh ? '?refresh=1' : ''}`)); } catch { setData({ templates: [] }); }
  };
  useEffect(() => {
    load();
    const on = () => load();
    window.addEventListener('models-changed', on);
    return () => window.removeEventListener('models-changed', on);
  }, []);
  if (!data) return html`<div class="view-loading" style="padding:60px"><${Spinner} size=${24} /></div>`;
  if (!data.templates.length) {
    return html`<${Empty} icon="image" title=${data.comfy_dir ? 'Waiting for ComfyUI' : 'ComfyUI not found'}>
      ${data.comfy_dir ? html`<p>Prism reads the image and video models from ComfyUI's templates. It's starting in the background.</p>
        <${Button} icon="refresh" onClick=${async () => { await api.post('/api/engines/comfy/start'); load(true); }}>Start ComfyUI and refresh</${Button}>`
        : html`<p>Set your ComfyUI folder in Settings → Engines.</p>`}</${Empty}>`;
  }
  const ql = q.toLowerCase();
  const list = data.templates.filter((t) => {
    if (ql && !(t.title + ' ' + t.family + ' ' + t.tags.join(' ') + ' ' + t.description).toLowerCase().includes(ql)) return false;
    switch (filter) {
      case 'rec': return t.recommended || t.ready;
      case 'ready': return t.ready;
      case 'image': return t.kind === 'image' && t.task === 't2i';
      case 'edit': return t.task === 'edit';
      case 'video': return t.kind === 'video' && ['t2v', 'i2v'].includes(t.task);
      case 'tools': return ['upscale', 'background', 'image-other', 'video-other'].includes(t.task);
      case 'audio': return t.kind === 'audio';
      default: return true;
    }
  }).sort((a, b) => (b.ready - a.ready) || (a.rank - b.rank) || (b.usage || 0) - (a.usage || 0));
  const jobFor = (t) => jobs.find((j) => j.ref === 'tpl:' + t.id && j.status !== 'done' && j.status !== 'cancelled');
  return html`
    <div class="filters" style="margin:6px 4px 14px">
      ${MEDIA_FILTERS.map((f) => html`<${Chip} icon=${f.icon} active=${filter === f.value} onClick=${() => setFilter(f.value)}>${f.label}</${Chip}>`)}
      <div class="grow" />
      <div class="search-input"><${Icon} name="search" size=${15} /><input placeholder="Search models" value=${q} onInput=${(e) => setQ(e.target.value)} /></div>
      <${IconButton} icon="refresh" title="Rescan" onClick=${() => load(true)} />
    </div>
    <p class="muted" style="margin:0 6px 12px;font-size:12.5px">From ComfyUI's official workflows. Downloads go into ${data.comfy_dir}/models. Many share files (text encoders, VAEs), so the second model of a family is often much smaller.</p>
    <div class="model-cards">${list.map((t, i) => html`<${TemplateCard} key=${t.id} t=${t} i=${i} job=${jobFor(t)} />`)}</div>
    ${list.length === 0 && html`<${Empty} icon="search" title="Nothing matches" />`}`;
}

// ------------------------------------------------------------------ files & downloads
function FilesTab() {
  const [data, setData] = useState(null);
  const load = async () => setData(await api.get('/api/media/files'));
  useEffect(() => { load(); }, []);
  if (!data) return html`<div class="view-loading" style="padding:60px"><${Spinner} size=${24} /></div>`;
  const total = data.files.reduce((a, f) => a + f.size, 0);
  const del = async (f) => {
    if (!(await ask({ title: `Delete ${f.path.split('/').pop()}?`, body: `Frees ${fmtBytes(f.size)}. Models that use this file will need to download it again.`, ok: 'Delete', danger: true }))) return;
    await api.del(`/api/media/files?path=${encodeURIComponent(f.path)}`);
    toast('Deleted', 'ok');
    load();
    window.dispatchEvent(new CustomEvent('models-changed'));
  };
  return html`<${Glass} class="panel" bezel=${20}>
    <h3>ComfyUI model files</h3><p class="desc">${data.root} · ${fmtBytes(total)} in ${data.files.length} files</p>
    <table class="files-table"><thead><tr><th>File</th><th>Folder</th><th>Size</th><th>Used by</th><th /></tr></thead><tbody>
      ${data.files.map((f) => html`<tr><td>${f.name}</td><td><small>${f.folder}</small></td><td>${fmtBytes(f.size)}</td>
        <td><small>${f.used_by.slice(0, 3).join(', ')}${f.used_by.length > 3 ? ` +${f.used_by.length - 3}` : ''}</small></td>
        <td><${IconButton} icon="trash" title="Delete" size=${15} onClick=${() => del(f)} /></td></tr>`)}
    </tbody></table>
  </${Glass}>`;
}

function DownloadsTab() {
  const jobs = useStore((s) => s.downloads);
  if (!jobs.length) return html`<${Empty} icon="download" title="No downloads">Models you download appear here with their progress.</${Empty}>`;
  return html`<div style="display:flex;justify-content:flex-end;margin:0 4px 10px"><${Button} size="sm" variant="ghost" icon="x" onClick=${async () => { await api.post('/api/downloads/clear'); store.set({ downloads: store.get().downloads.filter((d) => ['queued', 'running'].includes(d.status)) }); }}>Clear finished</${Button}></div>
    <div class="dl-list">${jobs.map((j) => html`<${Glass} class="dl-item" key=${j.id} bezel=${14}>
      <span class="tc-icon"><${Icon} name=${j.kind === 'ollama' ? 'chat' : 'image'} size=${16} /></span>
      <div class="grow"><b>${j.title}</b>
        ${['queued', 'running'].includes(j.status) ? html`<${DlStatus} job=${j} />` : html`<small>${j.status === 'done' ? `Done · ${fmtBytes(j.total)}` : j.status === 'error' ? `Failed: ${j.error}` : 'Cancelled'}</small>`}
      </div>
      ${['queued', 'running'].includes(j.status) && html`<${Button} size="sm" variant="ghost" icon="x" onClick=${() => api.post(`/api/downloads/${j.id}/cancel`)}>Cancel</${Button}>`}
      ${j.status === 'done' && html`<${Icon} name="check" size=${18} class="fit-good" />`}
    </${Glass}>`)}</div>`;
}

export function ModelsView({ id }) {
  const tab = TABS.find((t) => t.value === id) ? id : 'llm';
  const dls = useStore((s) => s.downloads).filter((d) => ['queued', 'running'].includes(d.status));
  return html`<div class="page">
    <${Glass} class="page-head" bezel=${18}>
      <h2>Models</h2>
      <${Segmented} value=${tab} onChange=${(v) => navigate(`#/models/${v}`)} options=${TABS.map((t) => (t.value === 'downloads' && dls.length ? { ...t, label: `Downloads · ${dls.length}` } : t))} />
      <div class="grow" />
      <${Button} size="sm" variant="ghost" icon="cpu" onClick=${async () => { const r = await api.post('/api/vram/free'); toast(r.unloaded.length ? `Unloaded ${r.unloaded.join(', ')}` : 'VRAM freed', 'ok'); }}>Free VRAM</${Button}>
    </${Glass}>
    <div class="page-body">
      ${tab === 'llm' && html`<${LLMTab} />`}
      ${tab === 'media' && html`<${MediaTab} />`}
      ${tab === 'files' && html`<${FilesTab} />`}
      ${tab === 'downloads' && html`<${DownloadsTab} />`}
    </div>
  </div>`;
}
