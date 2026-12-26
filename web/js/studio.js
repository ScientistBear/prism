import { html, useState, useEffect, useRef, useStore, store, api, navigate, cls, Icon, toast, fmtBytes } from './lib.js';
import { Glass, Button, IconButton, Segmented, Slider, Toggle, Select, Progress, Empty, Chip, Modal, Spinner, ask, Info } from './components.js';
import { MediaItem, MediaMasonry, openLightbox, mediaUrl } from './media.js';

const ASPECTS = [['1:1', 1, 1], ['4:5', 4, 5], ['3:4', 3, 4], ['2:3', 2, 3], ['9:16', 9, 16], ['16:9', 16, 9], ['3:2', 3, 2], ['4:3', 4, 3], ['21:9', 21, 9]];
const RESOLUTIONS = [{ value: 480, label: '480p' }, { value: 720, label: '720p' }, { value: 1080, label: '1080p' }];
// 3D settings (the TRELLIS Studio set); "detail" is the voxel grid, whose scale differs per model
const DETAIL_TRELLIS = [{ value: 1024, label: 'Fast' }, { value: 1536, label: 'Standard' }, { value: 2048, label: 'Max' }];
const DETAIL_HY = [{ value: 256, label: 'Standard' }, { value: 384, label: 'High' }, { value: 512, label: 'Max' }];
const FACES = [{ value: 100000, label: '100k' }, { value: 300000, label: '300k' }, { value: 700000, label: '700k' }, { value: 1500000, label: '1.5M' }];
// a model with its own limits lists its choices (Hunyuan3D 2.0 paints far fewer faces than TRELLIS.2)
const facesFor = (e) => e.params.faces.options?.map((n) => ({ value: n, label: `${n / 1000}k` })) || FACES;
const TEXTURES = [{ value: 1024, label: '1K' }, { value: 2048, label: '2K' }, { value: 4096, label: '4K' }];
const UVS = [{ value: 'pec', label: 'Fast' }, { value: 'adaptive', label: 'Careful' }];
const REFINE_RES = [{ value: 512, label: '512' }, { value: 1024, label: '1024' }, { value: 1536, label: '1536' }];
const D3_KEYS = ['detail', 'faces', 'texture_size', 'uv_method'];

function sizeFor(entry, aspect, res) {
  const p = entry?.params || {};
  const dw = p.width?.default, dh = p.height?.default;
  if (!dw || !dh) return null;
  const a = ASPECTS.find((x) => x[0] === aspect) || ASPECTS[0];
  if (res && entry.kind === 'video') {  // short side = the chosen resolution
    const long = Math.round((res * Math.max(a[1], a[2])) / Math.min(a[1], a[2]));
    const [w0, h0] = a[1] >= a[2] ? [long, res] : [res, long];
    const snap = (v) => Math.round(v / 32 - 0.01) * 32;  // halfway rounds down: 720 → 704, not 736
    return { w: snap(w0), h: snap(h0) };
  }
  const area = dw * dh;
  const w = Math.sqrt((area * a[1]) / a[2]);
  const snap = entry.kind === 'video' ? 32 : 16;
  return { w: Math.round(w / snap) * snap, h: Math.round(area / w / snap) * snap };
}

function Dropzone({ value, onChange, label, video }) {
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const up = async (files) => {
    if (!files?.length) return;
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append('files', files[0]);
      const r = await api.post('/api/uploads', fd);
      onChange({ id: r.files[0].id, url: r.files[0].url });
    } finally { setBusy(false); }
  };
  return html`<label class=${cls('dropzone', over && 'over')}
    onDragOver=${(e) => { e.preventDefault(); setOver(true); }} onDragLeave=${() => setOver(false)}
    onDrop=${(e) => { e.preventDefault(); setOver(false); up([...e.dataTransfer.files]); }}>
    ${value ? html`${video ? html`<video src=${value.url} muted loop autoplay playsinline />` : html`<img src=${value.url} />`}<${IconButton} class="dz-clear" icon="x" title="Remove" onClick=${(e) => { e.preventDefault(); onChange(null); }} />`
      : busy ? html`<span class="spinner" />` : html`<${Icon} name="upload" size=${22} /><span>${label}</span><small>${video ? 'Drop a video or click to choose' : 'Drop an image or click to choose'}</small>`}
    <input type="file" accept=${video ? 'video/*' : 'image/*'} hidden onChange=${(e) => up([...e.target.files])} />
  </label>`;
}

// the slider runs to 20 s; typing the number can go to this, and the server caps there too
const MAX_TYPED_SECONDS = 60;

function JobCard({ j }) {
  const running = j.status === 'running' || j.status === 'queued';
  const w = j.params?.width, h = j.params?.height;
  const ar = j.kind === 'audio' ? 3 : w && h ? w / h : 1;
  const dismiss = () => store.set({ genJobs: store.get().genJobs.filter((x) => x.id !== j.id) });
  return html`<div class=${cls('job-card', j.status === 'error' && 'failed')}>
    <div class="job-preview" style=${`--ar:${ar}`}>
      ${j.preview ? html`<img src=${j.preview} style=${`filter: blur(${Math.max(0, 16 * (1 - (j.progress || 0)))}px) saturate(1.3)`} />` : html`<div class=${cls('gen-shimmer', !running && 'still')} />`}
    </div>
    <div class="job-info">
      <div class="row"><span class="job-stage">${j.status === 'error' ? 'Failed' : j.status === 'cancelled' ? 'Cancelled' : j.stage}</span>
        ${running && html`<span>${Math.round((j.progress || 0) * 100)}%</span>`}
        ${running ? html`<${IconButton} icon="x" title=${j.params?.endless ? 'Stop (keeps what it has made)' : 'Cancel'} size=${14} onClick=${() => api.post(`/api/generate/${j.id}/cancel`)} />`
          : html`<${IconButton} icon="x" title="Dismiss" size=${14} onClick=${dismiss} />`}</div>
      ${running && html`<${Progress} value=${j.progress} indeterminate=${j.status === 'queued'} small />`}
      ${j.error && html`<div class="job-err">${j.error}</div>`}
      ${running && j.results?.length > 0 && html`<button type="button" class="link job-watch" onClick=${() => openLightbox(j.results[0], [j.results[0]])}>
        <${Icon} name="play" size=${13} />Watch so far · ${j.results[0].clips} clip${j.results[0].clips === 1 ? '' : 's'}${j.results[0].duration ? `, ${Math.round(j.results[0].duration)} s` : ''}</button>`}
      <small class="muted">${j.title}</small>
    </div>
  </div>`;
}

// ------------------------------------------------------------------ speech (Breeze TTS 2, Qwen3-TTS, ZONOS3-Mini)
const DESCRIBE = '__describe';
const MODEL_HINT = { breeze2: 'English and Chinese · vocal events like (laugh)', qwen3: '10 languages · built-in voices · design a voice from words',
  zonos3: '43 languages · 27 voices · moods · clones from any clip' };
const PACES = ['Slower', 'Normal', 'Faster'];

function SpeechForm({ onDone }) {
  const settings = useStore((x) => x.settings);
  const [info, setInfo] = useState(null);
  const [model, setModel] = useState(null);
  const [text, setText] = useState('');
  const [voice, setVoice] = useState(null);
  const [describe, setDescribe] = useState('');
  const [direction, setDirection] = useState('');
  const [language, setLanguage] = useState('Auto');
  const [mood, setMood] = useState('Neutral');
  const [pace, setPace] = useState('Normal');
  const [seed, setSeed] = useState('');
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState(0);
  const [cloning, setCloning] = useState(false);
  const load = async () => {
    try {
      const r = await api.get('/api/tts', { quiet: true });
      setInfo(r);
      setModel((m) => m || r.default);
      setVoice((v) => v || settings?.tts_voice || r.voices[0]?.id);
    } catch { setInfo({ installed: false, voices: [], models: [] }); }
  };
  useEffect(() => { load(); }, []);
  const [, tick] = useState(0);
  useEffect(() => { if (!busy) return; const t = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(t); }, [busy]);
  if (!info) return html`<div class="view-loading" style="padding:30px"><${Spinner} size=${20} /></div>`;
  if (!info.installed) return html`<${Empty} icon="sparkle" title="No speech model is installed">Breeze TTS 2 goes next to ComfyUI in a breeze-tts folder, Qwen3-TTS in a qwen3-tts folder, each with its Python environment and model weights.</${Empty}>`;
  const installed = info.models.filter((m) => m.installed);
  const cur = installed.find((m) => m.id === model) || installed[0];
  const usable = info.voices.filter((x) => x.models.includes(cur.id));
  // a voice only the other model has (Qwen's built-in ones) falls back to the first one this model has
  const vid = (voice === DESCRIBE && cur.designs) || usable.some((x) => x.id === voice) ? voice : usable[0]?.id;
  const v = usable.find((x) => x.id === vid);
  const moods = cur.moods?.length ? cur.moods : null;   // ZONOS3: moods instead of written directions
  const langs = cur.pick_language ? (cur.languages.includes('Auto') ? cur.languages : ['Auto', ...cur.languages]) : null;
  const lang = langs?.includes(language) ? language : 'Auto';
  const noDirection = v?.kind === 'cloned' && !cur.directs_clones;
  const speak = async () => {
    if (!text.trim()) { toast('Write something to say', 'error'); return; }
    if (vid === DESCRIBE && !describe.trim()) { toast('Describe the voice you want', 'error'); return; }
    // a designed voice is itself a description: add the direction to it; other voices take the direction on its own
    const instruction = vid === DESCRIBE ? `${describe.trim()} ${direction.trim()}`.trim()
      : v?.kind === 'designed' ? (direction.trim() ? `${v.instruction} ${direction.trim()}` : undefined)
      : (!noDirection && direction.trim()) || undefined;
    setBusy(true); setStarted(Date.now());
    try {
      const r = await api.post('/api/tts/speak', { text, model: cur.id, language: langs && lang !== 'Auto' ? lang : undefined,
        voice: vid === DESCRIBE ? null : vid, instruction: moods ? undefined : instruction, seed: seed === '' ? undefined : Number(seed),
        mood: moods ? mood : undefined, pace: moods ? pace : undefined });
      toast(`Spoke ${r.params?.seconds ?? ''} s of audio in ${r.took} s`, 'ok');
      if (r.note) toast(r.note);
      window.dispatchEvent(new CustomEvent('gallery-changed'));
      load();
      onDone && onDone();
    } finally { setBusy(false); }
  };
  const remove = async () => {
    if (!v || v.builtin) return;
    if (!(await ask({ title: `Delete the voice "${v.name}"?`, body: 'Clips already made with it stay in the gallery.', ok: 'Delete', danger: true }))) return;
    await api.del(`/api/tts/voices/${v.id}`);
    setVoice(usable[0]?.id);
    load();
  };
  const options = [
    ...usable.map((x) => ({ value: x.id, label: x.name, hint: x.kind === 'speaker' ? 'Qwen3-TTS voice' : x.kind === 'zonos' ? x.language
      : x.builtin ? 'Built-in' : x.kind === 'cloned' ? 'Your voice' : '' })),
    ...(cur.designs ? [{ value: DESCRIBE, label: 'Describe a new voice…', hint: 'Voice design' }] : []),
  ];
  return html`<div class="speech-form">
    ${installed.length > 1 && html`<div class="field"><span class="field-label">Model<${Info}>${MODEL_HINT[cur.id] || ''}</${Info}></span>
      <${Segmented} size="sm" value=${cur.id} onChange=${setModel} options=${installed.map((m) => ({ value: m.id, label: m.model }))} /></div>`}
    <label class="field"><span class="field-label">What to say<${Info}>${cur.events ? 'English or Chinese · add (laugh), (sigh), (cough), (clears throat) where you want them' : moods ? 'Any of 43 languages; numbers, dates and prices are read out naturally' : 'Chinese, English, Japanese, Korean, German, French, Russian, Portuguese, Spanish or Italian'}</${Info}></span>
      <textarea class="input prompt-box" rows="6" value=${text} onInput=${(e) => setText(e.target.value)}
        placeholder=${cur.events ? '(clears throat) Good evening, and welcome to the show. Tonight we have something special for you.' : 'Good evening, and welcome to the show. Tonight we have something special for you.'} /></label>
    <div class="field"><span class="field-label">Voice</span>
      <div class="voice-row">
        <${Select} value=${vid} width=${300} options=${options} onChange=${setVoice} />
        ${v && !v.builtin && html`<${IconButton} icon="trash" title="Delete this voice" onClick=${remove} />`}
        <${Button} size="sm" icon="user" onClick=${() => setCloning(true)} title="Make a voice from a short recording">Clone</${Button}>
      </div>
      ${v && html`<small class="voice-desc">${v.kind === 'cloned' ? (v.ref_text ? `Cloned from: “${v.ref_text}”` : 'Cloned from a recording without its words, so Breeze TTS 2 can\'t use it.')
        : v.kind === 'speaker' || v.kind === 'zonos' ? v.description
        : moods && v.kind === 'designed' ? `${cur.model} doesn't design voices from words, so this preset uses its closest voice.` : v.instruction}</small>`}</div>
    ${vid === DESCRIBE && html`<label class="field"><span class="field-label">Describe the voice<${Info}>Age, gender, tone, accent, pace</${Info}></span>
      <textarea class="input" rows="3" value=${describe} onInput=${(e) => setDescribe(e.target.value)} placeholder="A cheerful older woman with a soft Scottish accent and a gentle, unhurried way of speaking." /></label>`}
    ${moods ? html`<div class="speech-row">
        <div class="field"><span class="field-label">Mood</span>
          <${Select} value=${mood} width=${170} options=${moods.map((m) => ({ value: m, label: m }))} onChange=${setMood} /></div>
        <div class="field"><span class="field-label">Pace</span>
          <${Segmented} size="sm" value=${pace} onChange=${setPace} options=${PACES.map((p) => ({ value: p, label: p }))} /></div>
      </div>`
    : html`<label class="field"><span class="field-label">How to say it<${Info}>${noDirection ? `${cur.model} speaks a cloned voice as recorded; switch model to direct it` : 'Optional: emotion, pace, delivery'}</${Info}></span>
      <input class="input" value=${noDirection ? '' : direction} disabled=${noDirection} onInput=${(e) => setDirection(e.target.value)} placeholder=${noDirection ? 'Not available for this voice' : 'Excited and a little out of breath'} /></label>`}
    ${langs && html`<div class="field"><span class="field-label">Language<${Info}>${moods ? 'Auto uses the voice\'s own language (English for your voices). Set it when the text is in another language.' : 'Auto works it out from the text'}</${Info}></span>
      <${Select} value=${lang} width=${200} options=${langs.map((l) => ({ value: l, label: l === 'Auto' && moods ? 'Auto (the voice\'s)' : l }))} onChange=${setLanguage} /></div>`}
    <label class="field"><span class="field-label">Seed<${Info}>Empty = 42; change it for a different take</${Info}></span>
      <div style="display:flex;gap:6px"><input class="input" value=${seed} placeholder="42" onInput=${(e) => setSeed(e.target.value.replace(/\D/g, ''))} />
      <${IconButton} icon="shuffle" title="Random seed" onClick=${() => setSeed(String(Math.floor(Math.random() * 100000)))} /></div></label>
    <div class="speech-foot">
      <${Button} variant="primary" size="lg" icon="sparkle" loading=${busy} onClick=${speak}>Speak</${Button}>
      <small>${busy ? `Working… ${Math.round((Date.now() - started) / 1000)} s${cur.up ? '' : ' (loading the model the first time)'}` : `${cur.model} · ${cur.up ? 'ready' : 'starts when you press Speak'}`}</small>
    </div>
    <${CloneVoice} open=${cloning} wordsOptional=${info.clone_without_words} onClose=${() => setCloning(false)}
      onSaved=${(nv) => { setCloning(false); if (!nv.ref_text && !cur.clones_without_words) setModel(installed.find((m) => m.clones_without_words)?.id || cur.id); load().then(() => setVoice(nv.id)); }} />
  </div>`;
}

function CloneVoice({ open, onClose, onSaved, wordsOptional }) {
  const [name, setName] = useState('');
  const [transcript, setTranscript] = useState('');
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    if (!name.trim() || !file || (!wordsOptional && !transcript.trim())) {
      toast(wordsOptional ? 'Add a name and the clip' : 'Add a name, the clip and its exact words', 'error'); return;
    }
    const fd = new FormData();
    fd.append('name', name.trim());
    fd.append('transcript', transcript.trim());
    fd.append('audio', file);
    setBusy(true);
    try { const v = await api.post('/api/tts/voices', fd); toast(`Saved "${v.name}"`, 'ok'); setName(''); setTranscript(''); setFile(null); onSaved(v); }
    finally { setBusy(false); }
  };
  return html`<${Modal} open=${open} onClose=${onClose} title="Clone a voice" actions=${html`
      <${Button} variant="ghost" onClick=${onClose}>Cancel</${Button}>
      <${Button} variant="primary" icon="user" loading=${busy} onClick=${save}>Save voice</${Button}>`}>
    <p class="desc">A clean recording of 5 to 20 seconds of one person speaking, with no music or background noise${wordsOptional ? '' : ', and the exact words they say'}. Only clone voices you have permission to use.</p>
    <label class="field"><span class="field-label">Name</span><input class="input" value=${name} onInput=${(e) => setName(e.target.value)} placeholder="Me, reading" /></label>
    <label class="field"><span class="field-label">Recording<${Info}>WAV, MP3, FLAC or OGG</${Info}></span>
      <input class="input" type="file" accept="audio/*" onChange=${(e) => setFile(e.target.files[0] || null)} /></label>
    <label class="field"><span class="field-label">Exact words in the recording${wordsOptional ? ' (optional)' : ''}
      ${wordsOptional && html`<${Info}>With them, every speech model can use the voice and Qwen3-TTS copies it more closely. Without them, Breeze TTS 2 can't use it.</${Info}>`}</span>
      <textarea class="input" rows="3" value=${transcript} onInput=${(e) => setTranscript(e.target.value)} placeholder="Type exactly what is said, word for word." /></label>
  </${Modal}>`;
}

// Each media tab: its sub-modes (Create, Edit, Enhance…), the model tasks each one uses, and the
// gallery kind its results are.
const TABS = {
  image: { label: 'Image', icon: 'image', gallery: 'image', modes: [
    { value: 'create', label: 'Create', icon: 'image', mode: 'image', tasks: ['t2i'] },
    { value: 'edit', label: 'Edit', icon: 'wand', mode: 'edit', tasks: ['edit'] },
    { value: 'enhance', label: 'Enhance', icon: 'sparkle', mode: 'tools', tasks: ['upscale', 'background', 'image-other'] }] },
  video: { label: 'Video', icon: 'film', gallery: 'video', modes: [
    { value: 'create', label: 'Create', icon: 'film', mode: 'video', tasks: ['t2v', 'i2v'] },
    { value: 'edit', label: 'Edit', icon: 'wand', mode: 'vedit', tasks: ['vedit'], always: true, suggest: 'video_capybara_v0_1_video_edit' },
    { value: 'endless', label: 'Endless', icon: 'infinity', mode: 'endless', tasks: ['i2v'] },
    { value: 'enhance', label: 'Enhance', icon: 'sparkle', mode: 'tools', tasks: ['video-other'] }] },
  '3d': { label: '3D', icon: 'box', gallery: '3d', modes: [{ value: 'create', label: 'Create', icon: 'box', mode: '3d', tasks: ['i23d', 't23d'] },
    { value: 'refine', label: 'Refine', icon: 'sparkle', mode: 'refine3d', tasks: ['refine3d'] }] },
  speech: { label: 'Speech', icon: 'wave', gallery: 'audio', only: (m) => isSpeechClip(m), modes: [] },
  sound: { label: 'Sound', icon: 'speaker', gallery: 'audio', only: (m) => !isSpeechClip(m), modes: [
    { value: 'create', label: 'Sounds', icon: 'speaker', mode: 'sound', tasks: ['sound'] },
    { value: 'music', label: 'Music', icon: 'wave', mode: 'music', tasks: ['music'] }] },
};
const NOUN = { image: 'images', video: 'videos', '3d': '3D models', speech: 'speech clips', sound: 'sounds' };
const isSpeechClip = (m) => (m.template || '').startsWith('tts_');
// Stable Audio's kinds of sound, what to call them here, and a sensible starting length for each
const SOUND_KINDS = { SFX: ['Effect', 6], 'One-shot': ['One-shot', 2], Instrument: ['Instrument', 12], Music: ['Music', 30] };
const KIND_ORDER = Object.keys(SOUND_KINDS);

export function MediaView({ route }) {
  const tab = TABS[route.view] ? route.view : 'image';
  const T = TABS[tab];
  const [catalog, setCatalog] = useState(null);
  const [tid, setTid] = useState(null);
  const [prompt, setPrompt] = useState('');
  const [neg, setNeg] = useState('');
  const [aspect, setAspect] = useState('1:1');
  const [steps, setSteps] = useState(null);
  const [turbo, setTurbo] = useState(null);
  const [cfg, setCfg] = useState(null);
  const [res, setRes] = useState(720);
  const [seed, setSeed] = useState('');
  const [count, setCount] = useState(1);
  const [seconds, setSeconds] = useState(null);
  const [image, setImage] = useState(null);
  const [busy, setBusy] = useState(false);
  const [category, setCategory] = useState(null);
  const [lyrics, setLyrics] = useState('');
  const [scale, setScale] = useState(4);
  const [reprompt, setReprompt] = useState(null);
  const [recent, setRecent] = useState(null);
  const [d3, setD3] = useState({});          // 3D settings: detail, faces, texture_size, uv_method
  const [model3d, setModel3d] = useState(null);  // Refine: the model to sharpen
  const [refineRes, setRefineRes] = useState(1024);
  const [noBg, setNoBg] = useState(true);
  const [video, setVideo] = useState(null);         // a video to edit or enhance
  const [more, setMore] = useState([]);             // models that take several pictures: the 2nd, 3rd…
  const [keepGoing, setKeepGoing] = useState(true);  // endless video: the chat model writes on when your lines run out
  const [total, setTotal] = useState(0);             // and for how long (0: until you stop it)
  const pending = useRef(null);              // settings to restore once their model is picked (Remake)
  const [advanced, setAdvanced] = useState(() => localStorage.getItem('prism-advanced') === '1');
  const toggleAdvanced = () => setAdvanced((a) => { localStorage.setItem('prism-advanced', a ? '0' : '1'); return !a; });
  const jobs = useStore((s) => s.genJobs);
  const deleted = useStore((s) => s.deleted);
  const settings = useStore((s) => s.settings);

  const load = async () => {
    try { setCatalog(await api.get('/api/media/catalog', { quiet: true })); } catch { setCatalog({ templates: [] }); }
  };
  const loadRecent = async () => {
    try { setRecent((await api.get(`/api/gallery?kind=${T.gallery}`, { quiet: true })).items.filter(T.only || (() => true)).slice(0, 60)); } catch { setRecent([]); }
  };
  const takePrefill = () => {
    const pre = sessionStorage.getItem('prism-studio-prefill');
    if (!pre) return;
    sessionStorage.removeItem('prism-studio-prefill');
    const p = JSON.parse(pre);
    if (p.prompt && p.mode === 'again') setPrompt(p.prompt);
    if (p.mode === 'again') setLyrics(p.params?.lyrics || '');
    if (p.image && p.mode !== 'again' && p.mode !== 'refine3d') setImage({ id: p.image, url: `/media/gallery/${p.image}` });
    if (p.mode === 'refine3d') { setModel3d(p.image); setImage(null); }
    if (p.video) { setVideo({ id: p.video, url: p.video_url || `/media/gallery/${p.video}` }); setImage(null); }
    // Remake: the same picture and settings (3D models remember the picture they were made from)
    if (p.mode === 'again' && p.inputs?.[0]) {
      const r = p.inputs[0];
      setImage({ id: r, url: r.startsWith('/') ? r : `/media/gallery/${r}` });
    }
    if (p.mode === 'again' && p.template) { pending.current = { template: p.template, params: p.params || {} }; setTid(p.template); }
  };
  useEffect(() => {
    load(); loadRecent(); takePrefill();
    window.addEventListener('gallery-changed', loadRecent);
    window.addEventListener('models-changed', load);
    window.addEventListener('studio-prefill', takePrefill);
    return () => {
      window.removeEventListener('gallery-changed', loadRecent);
      window.removeEventListener('models-changed', load);
      window.removeEventListener('studio-prefill', takePrefill);
    };
  }, []);
  // fix gallery image urls (need the file extension)
  useEffect(() => {
    if (image && image.id?.startsWith('g_') && !/\.\w+$/.test(image.url)) {
      api.get('/api/gallery', { quiet: true }).then((r) => {
        const g = r.items.find((x) => x.id === image.id);
        if (g) setImage({ id: g.id, url: mediaUrl(g) });
      });
    }
  }, [image]);

  const all = catalog?.templates || [];
  const readyFor = (md) => all.filter((t) => t.ready && md.tasks.includes(t.task));
  // a sub-mode shows once a model for it is installed (Create always shows)
  const modes = T.modes.filter((md, i) => i === 0 || md.always || readyFor(md).length);
  const md = modes.find((x) => x.value === route.id) || modes[0];
  const mode = md?.mode || 'voice';
  const suggested = md?.suggest ? all.find((t) => t.id === md.suggest) : null;
  // endless video continues from one frame: models that need a first and last frame don't fit it
  const ready = md ? readyFor(md).filter((t) => md.mode !== 'endless' || (t.image_count || 1) <= 1)
    .sort((a, b) => a.rank - b.rank || a.title.localeCompare(b.title)) : [];
  // Sound: until you pick a model yourself, effects use the effects model and music the music one
  const wantsSfx = !['Music', 'Instrument'].includes(category ?? 'SFX');
  const soundFit = (t) => /sfx|soundeffect/i.test(t.family + t.title) === wantsSfx;
  const entry = ready.find((t) => t.id === tid) || (mode === 'sound' && ready.find(soundFit))
    || ready.find((t) => t.id === (mode === 'video' ? settings?.default_video_model : mode === 'endless' ? 'video_minimax_h3_i2v' : mode === '3d' ? '3d_trellis2_image_to_model' : settings?.default_image_model)) || ready[0];
  useEffect(() => { if (!pending.current) setTid(null); }, [md?.value]);
  useEffect(() => setMore([]), [entry?.id]);
  useEffect(() => {
    if (!entry) return;
    const t = entry.params.turbo ? !!entry.params.turbo.default : null;
    setTurbo(t);
    setSteps((t ? entry.params.steps_turbo?.default : undefined) ?? entry.params.steps?.default ?? null);
    setCfg((t ? entry.params.cfg_turbo?.default : undefined) ?? entry.params.cfg?.default ?? null);
    const len = entry.params.length?.default, fps = entry.params.fps?.default;
    // In Sound the kind of sound always shows: it also picks the model (MOSS for effects, Medium for music), even
    // when the model in use has no such setting itself
    const opts = entry.params.category?.options || (mode === 'sound' ? KIND_ORDER : []);
    const keep = category && opts.includes(category);  // switching model for the kind of sound keeps your choices
    const cat = !opts.length ? null : keep ? category : mode === 'sound' && opts.includes('SFX') ? 'SFX' : entry.params.category?.default ?? opts[0];
    setCategory(cat);
    setReprompt(entry.params.reprompt ? !!entry.params.reprompt.default : null);
    const d = {};
    for (const k of D3_KEYS) if (entry.params[k]) d[k] = entry.params[k].default;
    // Remake: put back the settings it was made with
    const pre = pending.current?.template === entry.id ? pending.current.params : null;
    if (pre) {
      for (const k of D3_KEYS) if (pre[k] != null && d[k] != null) d[k] = pre[k];
      if (pre.seed != null) setSeed(String(pre.seed));
      if (pre.lyrics != null) setLyrics(pre.lyrics);
      if (pre.scale != null) setScale(pre.scale);
      if (pre.steps != null && entry.params.steps) setSteps(pre.steps);
      if (pre.cfg != null && entry.params.cfg) setCfg(pre.cfg);
      pending.current = null;
    }
    setD3(d);
    if (!(keep && seconds != null)) {
      setSeconds(len && fps ? Math.round(((len - 1) / fps) * 10) / 10 : entry.params.length ? 5
        : entry.params.duration ? (SOUND_KINDS[cat]?.[1] ?? Math.min(60, entry.params.duration.default || 30)) : null);
    }
  }, [entry?.id]);
  const pickCategory = (c) => { setCategory(c); if (SOUND_KINDS[c]) setSeconds(SOUND_KINDS[c][1]); };

  // a start frame or image to edit keeps its own shape
  useEffect(() => {
    if (!image?.url || mode === 'image') return;
    const im = new Image();
    im.onload = () => {
      const r = im.naturalWidth / im.naturalHeight;
      const best = ASPECTS.reduce((a, b) => (Math.abs(b[1] / b[2] - r) < Math.abs(a[1] / a[2] - r) ? b : a));
      setAspect(best[0]);
    };
    im.src = image.url;
  }, [image?.url, mode]);

  // a video to edit keeps its own shape, and its length (up to what the model is made for)
  useEffect(() => {
    if (!video?.url) return;
    const v = document.createElement('video');
    v.preload = 'metadata';
    v.onloadedmetadata = () => {
      const r = v.videoWidth / v.videoHeight;
      if (r) setAspect(ASPECTS.reduce((a, b) => (Math.abs(b[1] / b[2] - r) < Math.abs(a[1] / a[2] - r) ? b : a))[0]);
      if (v.duration && isFinite(v.duration)) setSeconds(clampSec(Math.min(v.duration, entry?.max_seconds || 10)));
    };
    v.src = video.url;
  }, [video?.url, entry?.id]);

  const size = entry && entry.kind !== '3d' ? sizeFor(entry, aspect, res) : null;
  // endless video makes its first clip from words when a text-to-video model is installed
  const textStart = all.some((t) => t.ready && t.task === 't2v');
  const needsImage = mode === 'endless' ? !textStart : entry?.needs_image === 'required';
  const acceptsImage = entry && entry.needs_image !== 'none';
  const needsVideo = entry?.needs_video === 'required';
  const slots = mode === 'endless' ? 1 : Math.max(1, entry?.image_count || 1);
  const slotLabel = (i) => {
    const ls = entry?.image_labels || [];
    const l = ls[i];
    if (l) return ls.filter((x) => x === l).length > 1 ? `${l} ${ls.slice(0, i + 1).filter((x) => x === l).length}` : l;
    return mode === '3d' ? ['Front', 'Left', 'Back', 'Right'][i] || `View ${i + 1}` : mode === 'edit' ? (i ? `Reference ${i}` : 'Image to edit')
      : entry?.kind === 'video' ? (i ? `Frame ${i + 1}` : 'Start frame') : `Picture ${i + 1}`;
  };

  const models3d = mode === 'refine3d' ? (recent || []).filter((r) => r.kind === '3d' && !deleted.includes(r.id)) : [];
  const target3d = models3d.find((r) => r.id === model3d) || models3d.find((r) => !r.untextured) || models3d[0];
  const go = async () => {
    if (!entry || busy) return;
    if (needsImage && !image) { toast(mode === '3d' ? 'Add a picture of the object first' : 'This model needs an input image', 'error'); return; }
    if (needsVideo && !video) { toast('Add the video to work on first', 'error'); return; }
    if (mode === 'refine3d') {
      if (!target3d) { toast('Make a 3D model first, then refine it here', 'error'); return; }
      if (!image && !target3d.inputs?.length) { toast('Add a picture of the object: this model doesn\'t remember the one it was made from', 'error'); return; }
    }
    if (entry.params.prompt && !prompt.trim() && mode !== 'tools') { toast(mode === 'endless' ? 'Describe what happens first' : 'Write a prompt first', 'error'); return; }
    setBusy(true);
    try {
      await api.post('/api/generate', {
        template: entry.id, prompt, negative_prompt: entry.params.negative_prompt ? neg : undefined,
        width: size?.w, height: size?.h, steps, cfg, turbo: turbo ?? undefined, seed: seed === '' ? null : Number(seed), count,
        seconds: (entry.kind === 'video' || isAudio) && seconds != null ? clampSec(seconds) : undefined,
        // pictures in their slots; an empty slot reuses the first picture
        images: image ? [image, ...more.slice(0, slots - 1)].slice(0, 1 + more.slice(0, slots - 1).reduce((n, x, i) => (x ? i + 1 : n), 0)).map((x) => (x || image).id) : [],
        videos: needsVideo && video ? [video.id] : [],
        lyrics: entry.params.lyrics ? lyrics : undefined, scale: entry.params.scale ? scale : undefined,
        category: entry.params.category ? category ?? undefined : undefined, reprompt: entry.params.reprompt ? reprompt ?? undefined : undefined,
        ...d3, ...(mode === 'refine3d' ? { model3d: target3d.id, resolution: refineRes, remove_background: noBg } : {}),
        ...(mode === 'endless' ? { count: 1, endless: { keep_going: keepGoing, clips: total ? Math.ceil(total / clampSec(seconds || 5)) : 0 } } : {}),
      });
    } finally { setBusy(false); }
  };

  // slider tops come from the model's defaults, never the current value (that ran away before)
  const stepsMax = Math.max(50, (entry?.params.steps?.default || 0) * 2);
  const cfgMax = Math.max(10, (entry?.params.cfg?.default || 0) * 2);
  const pickTurbo = (on) => {
    setTurbo(on);
    const p = entry?.params || {};
    if (p.steps_turbo) setSteps(on ? p.steps_turbo.default : p.steps?.default ?? null);
    if (p.cfg_turbo) setCfg(on ? p.cfg_turbo.default : p.cfg?.default ?? null);
  };
  const isAudio = entry?.kind === 'audio';
  const secMax = isAudio ? entry.max_seconds || 300 : MAX_TYPED_SECONDS;  // sounds can be longer (MOSS: 30 s); the server caps both
  const sliderMax = isAudio ? Math.min(secMax, category === 'Music' || mode === 'music' ? 180 : 30) : 20;
  const clampSec = (v) => Math.round(Math.min(secMax, Math.max(1, Number(v) || 5)) * 2) / 2;

  // results: this tab's jobs still running (or failed), finished ones until the gallery has them, then the gallery
  const mine = tab === 'speech' ? [] : jobs.filter((j) => j.source === 'studio' && (j.kind || 'image') === T.gallery);
  const recentList = (recent || []).filter((r) => !deleted.includes(r.id));
  const inRecent = new Set(recentList.map((r) => r.id));
  const live = mine.filter((j) => j.status !== 'done').map((j) => ({ ...j, __job: true,
    estimate: (w) => (j.kind === 'audio' ? w / 3 : w / ((j.params?.width / j.params?.height) || 1)) + 86 }));
  const justDone = mine.filter((j) => j.status === 'done' && Date.now() / 1000 - (j.finished || 0) < 600)
    .flatMap((j) => j.results || []).filter((r) => !inRecent.has(r.id) && !deleted.includes(r.id));
  const items = [...live, ...justDone, ...recentList];
  const results = items.filter((x) => !x.__job);
  const isSpeech = tab === 'speech';
  const goLabel = mode === 'endless' ? 'Start endless video' : mode === 'vedit' ? 'Edit video' : mode === 'video' ? 'Generate video' : mode === 'edit' ? 'Apply edit' : mode === '3d' ? 'Make 3D model' : mode === 'refine3d' ? 'Refine model'
    : mode === 'sound' ? (category === 'Music' ? 'Make music' : 'Make sound') : mode === 'music' ? 'Make music' : mode === 'tools' ? 'Run' : 'Generate';
  const promptLabel = mode === 'endless' ? 'What happens' : mode === 'edit' || mode === 'vedit' ? 'What to change' : isAudio ? (category === 'Music' || mode === 'music' ? 'Describe the music' : 'Describe the sound') : 'Prompt';
  const placeholder = mode === 'endless' ? 'One line per clip, in order:\nA paper boat drifts down a rain-soaked street at night\nIt tips over the curb into a rushing gutter stream\nThe stream carries it out into a moonlit harbour'
    : mode === 'vedit' ? 'Make it a snowy winter evening, turn the red car blue…'
    : mode === 'video' ? 'A slow dolly shot through a rain-soaked neon alley, reflections rippling…'
    : mode === 'edit' ? 'Make it golden hour, add a red umbrella…'
    : isAudio ? (category === 'Music' || mode === 'music' ? 'Warm lo-fi hip hop with soft vinyl crackle, mellow piano and brushed drums'
      : category === 'One-shot' ? 'A single punchy kick drum hit' : category === 'Instrument' ? 'Solo cello playing a slow, mournful melody'
      : 'A heavy wooden door creaking open in an empty stone hall')
    : 'Describe the image: subject, setting, lighting, style…';

  return html`<div class="page">
    <div class="studio">
      <${Glass} class="studio-form" bezel=${22}>
        <div class="studio-form-body">
          <div class="studio-title"><${Icon} name=${T.icon} size=${18} /><h2>${T.label}</h2>
            ${modes.length > 1 && html`<${Segmented} size="sm" value=${md.value} options=${modes}
              onChange=${(v) => navigate(v === modes[0].value ? `#/${tab}` : `#/${tab}/${v}`, { transition: false })} />`}</div>
          ${isSpeech && html`<${SpeechForm} onDone=${loadRecent} />`}
          ${!isSpeech && catalog && !ready.length && (suggested
            ? html`<${Empty} icon=${md.icon} title=${`Install a model to ${md.label.toLowerCase()} videos`}>
                <p><b>${suggested.title}</b>: ${mode === 'vedit' ? 'give it a video and say what to change, like the weather, the time of day or what someone is wearing.' : suggested.description?.slice(0, 160)}</p>
                <p class="muted">${fmtBytes(suggested.size)} download${suggested.download ? ` · downloading, ${Math.round((suggested.download.progress || 0) * 100)}%` : ''}. It runs on this computer.</p>
                <div class="row" style="gap:8px;justify-content:center">
                  <${Button} variant="primary" icon="download" disabled=${!!suggested.download} onClick=${async () => {
                    await api.post('/api/media/download', { template: suggested.id });
                    toast(`Downloading ${suggested.title}. It shows up here when it's done.`, 'ok'); load();
                  }}>${suggested.download ? 'Downloading…' : `Download (${fmtBytes(suggested.size)})`}</${Button}>
                  <${Button} icon="search" onClick=${() => navigate('#/models/media')}>Other models</${Button}></div></${Empty}>`
            : html`<${Empty} icon=${md.icon} title=${`No ${md.value === 'create' ? T.label.toLowerCase() : md.label.toLowerCase()} model installed`}>
            <p>Download one from Models. It takes one click.</p><${Button} variant="primary" icon="download" onClick=${() => navigate('#/models/media')}>Browse models</${Button}></${Empty}>`)}
          ${!isSpeech && entry && html`
            <label class="field"><span class="field-label">Model</span>
              <${Select} value=${entry.id} width=${360} options=${ready.map((t) => ({ value: t.id, label: t.title, t }))} onChange=${setTid}
                renderOption=${(o) => html`<span class="mm-opt"><img src=${`/api/media/thumb/${o.t.id}`} onError=${(e) => (e.target.style.visibility = 'hidden')} /><span><b>${o.t.title}</b><small>${o.t.family}${o.t.size ? ' · ' + fmtBytes(o.t.size) : ''}</small></span></span>`} />
            </label>
            ${mode === 'refine3d' && html`<div class="field"><span class="field-label">3D model to refine<${Info}>Hi3D rebuilds its shape in much finer detail. The result is shape only, without colours, so it's best for 3D printing, sculpting or re-texturing.</${Info}></span>
              ${models3d.length ? html`<${Select} value=${target3d?.id} width=${360} onChange=${setModel3d}
                options=${models3d.map((r) => ({ value: r.id, label: r.prompt || r.model || 'Model', hint: `${r.untextured ? 'Refined · ' : ''}${new Date(r.created * 1000).toLocaleDateString()}` }))} />`
              : html`<div class="slider-note">No 3D models yet. Make one in Create first.</div>`}</div>`}
            ${needsVideo && html`<div class="field"><span class="field-label">${mode === 'vedit' ? 'Video to edit' : 'Video'}${mode === 'vedit' ? html`<${Info}>It edits up to ${entry.max_seconds || 10} s of the video. The result keeps its motion and shape.</${Info}>` : ''}</span>
              <${Dropzone} video value=${video} onChange=${setVideo} label=${mode === 'vedit' ? 'The video to change' : 'The video to work on'} /></div>`}
            ${acceptsImage && slots > 1 && html`<div class="field"><span class="field-label">Pictures<${Info}>${entry.title.split(':')[0]} takes ${slots} pictures. The first is needed; empty ones reuse it.</${Info}></span>
              <div class="dz-grid">${Array.from({ length: slots }, (_, i) => html`<div class="dz-slot" key=${i}><span class="dz-cap">${slotLabel(i)}</span>
                <${Dropzone} value=${i ? more[i - 1] : image} label=${i ? 'Optional' : 'Drop or choose'}
                  onChange=${(v) => (i ? setMore((m) => { const n = [...m]; n[i - 1] = v; return n; }) : setImage(v))} /></div>`)}</div></div>`}
            ${acceptsImage && slots === 1 && html`<div class="field"><span class="field-label">${mode === 'video' || mode === 'endless' ? 'Start frame' : mode === '3d' || mode === 'refine3d' ? 'Picture of the object' : 'Input image'}${!needsImage ? html`<small>Optional</small>` : ''}
              ${mode === 'refine3d' && html`<${Info}>Leave it empty to use the picture the model was made from.</${Info}>`}</span>
              <${Dropzone} value=${image} onChange=${setImage} label=${mode === 'endless' ? 'The first clip starts from this picture' : mode === 'video' ? 'Animate an image' : mode === '3d' ? 'One object, plain background works best'
                : mode === 'refine3d' ? (target3d?.inputs?.length ? 'Uses its own picture unless you add one' : 'Needed: a picture of this object') : 'Image to work on'} /></div>`}
            ${mode === 'refine3d' && html`<div class="field"><span class="field-label">Detail<${Info}>1024 takes about 5 minutes on a 16 GB card. 1536 is the finest and much slower.</${Info}></span>
                <${Segmented} size="sm" value=${refineRes} onChange=${setRefineRes} options=${REFINE_RES} /></div>
              <${Toggle} label="Remove the picture's background" checked=${noBg} onChange=${setNoBg} />`}
            ${mode === '3d' && Object.keys(d3).length > 0 && html`<div class="d3-grid">
              ${d3.detail != null && html`<div class="field"><span class="field-label">Shape detail<${Info}>How fine the model's shape is. Max needs the most graphics memory and time.</${Info}></span>
                <${Segmented} size="sm" value=${d3.detail} onChange=${(v) => setD3({ ...d3, detail: v })} options=${entry.params.detail.default >= 1024 ? DETAIL_TRELLIS : DETAIL_HY} /></div>`}
              ${d3.faces != null && html`<div class="field"><span class="field-label">Max faces<${Info}>Fewer faces make a lighter file for games and the web; more keep fine detail.</${Info}></span>
                <${Segmented} size="sm" value=${d3.faces} onChange=${(v) => setD3({ ...d3, faces: v })} options=${facesFor(entry)} /></div>`}
              ${d3.texture_size != null && html`<div class="field"><span class="field-label">Texture<${Info}>The size of the colour image wrapped around the model.</${Info}></span>
                <${Segmented} size="sm" value=${d3.texture_size} onChange=${(v) => setD3({ ...d3, texture_size: v })} options=${TEXTURES} /></div>`}
              ${d3.uv_method != null && html`<div class="field"><span class="field-label">UV unwrap<${Info}>How the texture is laid out. Fast runs on the graphics card; Careful uses the processor, is slower and makes fewer seams.</${Info}></span>
                <${Segmented} size="sm" value=${d3.uv_method} onChange=${(v) => setD3({ ...d3, uv_method: v })} options=${UVS} /></div>`}
            </div>`}
            ${category != null && html`<div class="field"><span class="field-label">Kind of sound</span>
              <${Segmented} size="sm" class="fill" value=${category} onChange=${pickCategory}
                options=${[...(entry.params.category?.options || KIND_ORDER)].sort((a, b) => (KIND_ORDER.indexOf(a) + 1 || 99) - (KIND_ORDER.indexOf(b) + 1 || 99))
                  .map((o) => ({ value: o, label: SOUND_KINDS[o]?.[0] || o }))} /></div>`}
            ${entry.params.prompt && html`<label class="field"><span class="field-label">${promptLabel}<${Info}>Ctrl Enter to ${goLabel.toLowerCase()}</${Info}></span>
              <textarea class="input prompt-box" value=${prompt} placeholder=${placeholder}
                onInput=${(e) => setPrompt(e.target.value)} onKeyDown=${(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) go(); }} /></label>`}
            ${entry.params.lyrics && html`<label class="field"><span class="field-label">Lyrics<small>Optional</small><${Info}>Put [Verse], [Chorus] or [Bridge] on lines of their own. Leave it empty for music without singing.</${Info}></span>
              <textarea class="input prompt-box" style="min-height:150px" value=${lyrics} placeholder=${'[Verse]\nHeadlights on the harbour wall\n\n[Chorus]\nStay with me until the morning'}
                onInput=${(e) => setLyrics(e.target.value)} onKeyDown=${(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) go(); }} /></label>`}
            ${entry.params.scale && html`<div class="field"><span class="field-label">Size<${Info}>How many times wider and taller. 1× only sharpens. Fine details are invented, so check faces and small text.</${Info}></span>
              <${Segmented} size="sm" value=${scale} onChange=${setScale} options=${[{ value: 1, label: '1×' }, { value: 2, label: '2×' }, { value: 4, label: '4×' }]} /></div>`}
            ${mode === 'endless' && html`<${Toggle} label="Keep the story going" checked=${keepGoing} onChange=${setKeepGoing}
                hint=${keepGoing ? 'When your lines run out, the chat model writes what happens next' : 'When your lines run out, the last one carries on'} />
              <div class="field"><span class="field-label">How long<${Info}>Each clip starts from the last frame of the one before, and they're joined into one video in your gallery that grows as it goes. Watch it while it's made, and press Stop when you've seen enough: everything made so far is kept. Other pictures and videos wait until it's done.</${Info}></span>
                <${Segmented} size="sm" value=${total} onChange=${setTotal} options=${[{ value: 0, label: 'Until I stop' }, { value: 30, label: '30 s' }, { value: 60, label: '1 min' }, { value: 300, label: '5 min' }]} /></div>`}
            ${entry.params.negative_prompt && html`<label class="field"><span class="field-label">Avoid<${Info}>Negative prompt, ignored by distilled models</${Info}></span>
              <input class="input" value=${neg} onInput=${(e) => setNeg(e.target.value)} placeholder=${isAudio ? 'low quality, distortion, background noise' : 'blurry, text, watermark'} /></label>`}
            ${reprompt != null && entry.params.reprompt && html`<${Toggle} label=${mode === 'edit' ? 'Improve my instruction' : 'Improve my description'}
              hint=${mode === 'edit' ? 'A Qwen model rewrites it in the detail this model was trained on (about 20 s more). If an edit misses part of what you asked, try it off.' : 'A small Qwen model turns a short idea into a detailed prompt first (a few seconds more)'} checked=${reprompt} onChange=${setReprompt} />`}
            ${size && entry.kind === 'video' && html`<div class="field"><span class="field-label">Resolution <${Info}>Higher looks sharper and takes longer</${Info}></span>
              <${Segmented} size="sm" value=${res} onChange=${setRes} options=${RESOLUTIONS} /></div>`}
            ${size && html`<div class="field"><span class="field-label">Shape <small>${size.w} × ${size.h}</small></span>
              <div class="aspects">${ASPECTS.map(([k, a, b]) => html`<button class=${cls('aspect', aspect === k && 'on')} onClick=${() => setAspect(k)}>
                <i style=${`width:${a >= b ? 22 : Math.round(22 * a / b)}px;height:${b >= a ? 22 : Math.round(22 * b / a)}px`} />${k}</button>`)}</div></div>`}
            ${seconds != null && html`<${Slider} label=${mode === 'endless' ? 'Each clip' : entry.params.lyrics ? 'Length, at most' : 'Length'} min=${1} max=${sliderMax} step=${0.5} value=${clampSec(seconds)}
              format=${(v) => `${v} s`} onInput=${(v) => setSeconds(clampSec(v))} edit=${{ min: 1, max: secMax, step: 0.5, unit: 's' }} />`}
            ${seconds != null && entry.max_seconds && seconds > entry.max_seconds && html`<div class="slider-note">${entry.title.split(':')[0]} is made for clips up to ${entry.max_seconds} s. Longer ones take much longer and can fall apart.</div>`}
            ${turbo != null && html`<${Toggle} label="Turbo" hint="The model's fast mode (a few-step LoRA): several times quicker, a little less detail" checked=${turbo} onChange=${pickTurbo} />`}
            ${mode !== '3d' && mode !== 'refine3d' && mode !== 'endless' && html`<label class="field"><span class="field-label">How many<${Info}>Make several at once, each with a different seed, and keep the best</${Info}></span>
                <div class="filters">${[1, 2, 4].map((n) => html`<${Chip} active=${count === n} onClick=${() => setCount(n)}>${n}×</${Chip}>`)}</div></label>`}
            <button type="button" class=${cls('adv-toggle', advanced && 'open')} onClick=${toggleAdvanced} aria-expanded=${advanced}>
              <${Icon} name="chevron" size=${14} /><span>Advanced</span><small>${[steps != null && 'steps', cfg != null && 'guidance', 'seed'].filter(Boolean).join(', ')}</small></button>
            ${advanced && html`<div class="adv-body">
              ${steps != null && html`<${Slider} label="Steps" min=${1} max=${stepsMax} value=${steps} onInput=${setSteps}
                edit=${{ min: 1, max: 200, step: 1 }} />`}
              ${steps != null && turbo && entry.params.steps_turbo && html`<div class="slider-hint">Turbo is tuned for ${entry.params.steps_turbo.default} steps.</div>`}
              ${steps != null && !turbo && html`<div class="slider-hint">More steps add detail and take longer. The model's default is a good start.</div>`}
              ${cfg != null && html`<${Slider} label="Guidance (CFG)" min=${0} max=${cfgMax} step=${0.1} value=${cfg} format=${(v) => Number(v).toFixed(1)} onInput=${setCfg}
                edit=${{ min: 0, max: 30, step: 0.1 }} />`}
              ${cfg != null && html`<div class="slider-hint">How strictly it follows your words. Too high looks harsh.</div>`}
              <label class="field"><span class="field-label">Seed<${Info}>The same seed and settings make the same result. Empty picks a new one each time.</${Info}></span>
                <div style="display:flex;gap:6px"><input class="input" value=${seed} placeholder="random" onInput=${(e) => setSeed(e.target.value.replace(/\D/g, ''))} />
                <${IconButton} icon="shuffle" title="Random seed" onClick=${() => setSeed(String(Math.floor(Math.random() * 2 ** 40)))} /></div></label>
            </div>`}`}
        </div>
        ${!isSpeech && entry && html`<div class="studio-form-foot">
          <${Button} variant="primary" size="lg" icon="sparkle" loading=${busy} onClick=${go}>${goLabel}</${Button}>
        </div>`}
      </${Glass}>
      <${Glass} class="studio-results" bezel=${22}>
        <div class="results-head"><b>Recent ${NOUN[tab]}</b>${results.length > 0 && html`<small>${results.length}${results.length >= 60 ? '+' : ''}</small>`}
          <div class="grow" /><a class="link" href="#/gallery" onClick=${() => sessionStorage.setItem('prism-gallery-kind', T.gallery)}>Open Gallery</a></div>
        <div class="results-scroll">
          ${recent && !items.length && html`<${Empty} icon=${T.icon} title=${`Your ${NOUN[tab]} appear here`}>${isSpeech
            ? 'Write something, pick a voice and press Speak. Chat can speak too, and every reply has Read aloud.'
            : tab === 'sound' ? 'Describe a sound, pick how long it should be and press Make sound. Chat can make them too.'
            : 'Pick a model, describe what you want and press the button. You can also just ask for them in Chat.'}</${Empty}>`}
          <${MediaMasonry} key=${tab} items=${items} min=${T.gallery === 'audio' ? 240 : 200} keyOf=${(x) => (x.__job ? `job-${x.id}` : x.id)}
            render=${(x, i) => x.__job ? html`<${JobCard} j=${x} />`
              : html`<div class="media-cell" style=${`--i:${Math.min(i, 20)}`}><${MediaItem} m=${x} onOpen=${(m) => openLightbox(m, results)} /></div>`} />
        </div>
      </${Glass}>
    </div>
  </div>`;
}
