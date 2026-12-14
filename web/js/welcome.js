// The start-up helper: shown on first run (and from Settings → Scan my computer). It looks at the
// graphics card, memory and disk, suggests one model per job that suits them, downloads the ones you
// tick, and ends with a short tour of the tabs.
import { html, useState, useEffect, store, api, navigate, cls, Icon, toast, fmtBytes } from './lib.js';
import { Modal, Button, Spinner, Info } from './components.js';

const TOUR = [
  ['chat', 'Chat', 'Talk to a local AI. It can search the web, run code, make pictures and speak. Switch to Code mode to have it build projects.'],
  ['image', 'Image', 'Describe a picture and press Generate, or switch to Edit to change one you have.'],
  ['film', 'Video', 'Make a clip from a description, or bring a picture to life.'],
  ['box', '3D', 'Turn a picture into a 3D model, then refine it or save it for Blender, games or 3D printing.'],
  ['wave', 'Speech and Sound', 'Read text aloud in many voices, clone a voice, or make sound effects and music.'],
  ['grid', 'Gallery', 'Everything you make lands here. Open anything to save, remix or ask Chat about it.'],
  ['cpu', 'Models', 'Download more models whenever you like. Everything runs on this computer.'],
];

export function Welcome({ open, onClose }) {
  const [scan, setScan] = useState(null);
  const [step, setStep] = useState(0);
  const [pick, setPick] = useState({});
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setStep(0); setScan(null);
    api.get('/api/system/scan', { quiet: true }).then((r) => {
      setScan(r);
      // tick what's missing for a job nothing else covers yet
      setPick(Object.fromEntries(r.suggestions.map((s) => [s.id, !s.installed && !s.covered])));
    }).catch(() => setScan({ error: true, suggestions: [] }));
  }, [open]);
  const finish = async () => {
    const s = store.get().settings;
    if (!s?.welcomed) {
      const next = await api.put('/api/settings', { welcomed: true });
      store.set({ settings: { ...s, ...next } });
    }
    onClose();
  };
  const chosen = (scan?.suggestions || []).filter((s) => pick[s.id] && !s.installed);
  const total = chosen.reduce((a, s) => a + (s.size || 0), 0);
  const download = async () => {
    setBusy(true);
    try {
      for (const s of chosen) {
        if (s.kind === 'llm') await api.post('/api/llm/pull', { name: s.id });
        else await api.post('/api/media/download', { template: s.id });
      }
      toast(`Downloading ${chosen.length} model${chosen.length > 1 ? 's' : ''}. Follow them in Models.`, 'ok');
      setStep(2);
    } finally { setBusy(false); }
  };

  const hw = scan && !scan.error && html`<div class="wl-hw">
    <div><${Icon} name="cpu" size=${18} /><span><b>${scan.gpu ? scan.gpu.name : 'No NVIDIA graphics card'}</b>
      <small>${scan.gpu ? `${scan.gpu.vram_gb} GB of graphics memory` : 'Pictures and video need one'}</small></span></div>
    <div><${Icon} name="brain" size=${18} /><span><b>${scan.ram_gb} GB memory</b><small>${scan.cpu.cores} threads · ${scan.cpu.name}</small></span></div>
    <div><${Icon} name="folder" size=${18} /><span><b>${fmtBytes(scan.disk.free)} free</b><small>where models are kept</small></span></div>
  </div>`;

  const body = !scan ? html`<div class="wl-loading"><${Spinner} size=${22} /><span>Looking at your computer…</span></div>`
    : step === 0 ? html`
      <p class="wl-lead">Prism runs AI models right here on your computer: nothing you make leaves it. Here's what yours can do.</p>
      ${hw}
      ${scan.error ? html`<p class="desc">Couldn't read the hardware. You can still pick models in Models.</p>`
        : html`<div class="wl-tier"><b>${scan.tier_label}</b><span>${scan.summary}</span></div>`}`
    : step === 1 ? html`
      <p class="wl-lead">One model for each job, chosen for your computer. Ticked ones aren't installed yet.</p>
      <div class="wl-list">${scan.suggestions.map((s) => html`
        <label class=${cls('wl-item', s.installed && 'have')}>
          <input type="checkbox" checked=${s.installed || !!pick[s.id]} disabled=${s.installed} onChange=${(e) => setPick({ ...pick, [s.id]: e.target.checked })} />
          <span class="wl-job">${s.label}</span>
          <span class="wl-name"><b>${s.name}</b><small>${s.why}</small></span>
          <span class="wl-size">${s.installed ? html`<${Icon} name="check" size=${14} /> Installed` : s.covered ? 'You have another' : s.size ? fmtBytes(s.size) : ''}</span>
        </label>`)}</div>
      <div class="wl-total">${chosen.length ? html`<span>${chosen.length} to download, up to ${fmtBytes(total)}${!scan.fits_disk ? ' (more than your free space)' : ''}</span>
        <${Info}>Files some models share are only downloaded once, so it's often less. Downloads keep going in the background.</${Info}>`
        : html`<span>Everything ticked is already installed.</span>`}</div>`
    : html`
      <p class="wl-lead">A quick look around. The tabs are on the left.</p>
      <div class="wl-tour">${TOUR.map(([icon, name, text]) => html`<div><${Icon} name=${icon} size=${18} /><span><b>${name}</b><small>${text}</small></span></div>`)}</div>
      <p class="desc">Hover or tap an <span class="wl-i"><${Icon} name="info" size=${12} /></span> to learn what a setting does. You can open this again from Settings.</p>`;

  const actions = !scan ? null : step === 0 ? html`
      <${Button} variant="ghost" onClick=${finish}>Skip</${Button}>
      <${Button} variant="primary" icon="chevron" onClick=${() => setStep(1)}>Suggested models</${Button}>`
    : step === 1 ? html`
      <${Button} variant="ghost" onClick=${() => setStep(2)}>${chosen.length ? 'Not now' : 'Next'}</${Button}>
      ${chosen.length > 0 && html`<${Button} variant="primary" icon="download" loading=${busy} onClick=${download}>Download ${chosen.length}</${Button}>`}`
    : html`
      <${Button} variant="ghost" onClick=${() => { finish(); navigate('#/models'); }}>Open Models</${Button}>
      <${Button} variant="primary" icon="check" onClick=${finish}>Start</${Button}>`;

  return html`<${Modal} open=${open} onClose=${finish} wide class="welcome"
    title=${step === 0 ? 'Welcome to Prism' : step === 1 ? 'Models for your computer' : 'Getting around'} actions=${actions}>
    <div class="wl-steps">${[0, 1, 2].map((i) => html`<i class=${cls(i === step && 'on', i < step && 'done')} />`)}</div>
    ${body}
  </${Modal}>`;
}
