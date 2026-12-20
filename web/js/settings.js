import { html, useState, useEffect, useRef, useStore, store, api, cls, Icon, toast, copyText, fmtTokens, fmtBytes } from './lib.js';
import { Glass, Button, IconButton, Toggle, Slider, Select, Segmented, Field, Progress, Spinner, EFFORTS, ask, Masonry, Info } from './components.js';
import { applyAppearance, refreshModels, refreshChats } from './app.js';
import { effectsChoice, setEffects } from './effects.js';
import { DlStatus } from './models.js';

const GB = 1073741824;
const refreshStatus = async () => { try { store.set({ status: await api.get('/api/status', { quiet: true }) }); } catch { /* offline */ } };
const refreshSystem = async () => { try { store.set({ system: await api.get('/api/system', { quiet: true }) }); } catch { /* offline */ } };

function Meter({ label, used, total, detail, warn = 0.9 }) {
  const v = total ? used / total : 0;
  return html`<div class="meter">
    <div class="meter-top"><span>${label}</span><b>${total ? `${(used / GB).toFixed(1)} / ${(total / GB).toFixed(0)} GB` : '—'}</b></div>
    <div class=${cls('meter-bar', v > warn && 'hot')}><div style=${`width:${Math.min(100, v * 100).toFixed(1)}%`} /></div>
    ${detail && html`<small>${detail}</small>`}
  </div>`;
}

// What the computer is doing: memory, what's running and what's holding the graphics card.
function SystemPanel({ speech, onSpeech }) {
  const sys = useStore((x) => x.system);
  const chats = useStore((x) => x.chats).filter((c) => c.running);
  const gens = useStore((x) => x.genJobs).filter((g) => ['queued', 'running'].includes(g.status));
  const dls = useStore((x) => x.downloads).filter((d) => ['queued', 'running'].includes(d.status));
  const [busy, setBusy] = useState('');
  const gpu = sys?.gpu?.gpus?.[0];
  const ram = sys?.ram;
  const loaded = sys?.running || [];
  const talking = (speech?.models || []).filter((m) => m.up);
  const unload = async (name) => {
    setBusy(name);
    try { await api.post('/api/llm/unload', { name }); } catch { /* toasted */ } finally { setBusy(''); setTimeout(refreshSystem, 600); }
  };
  const stopSpeech = async () => { setBusy('speech'); try { await api.post('/api/tts/stop'); } finally { setBusy(''); onSpeech(); setTimeout(refreshSystem, 800); } };
  const free = async () => {
    setBusy('free');
    try { const r = await api.post('/api/vram/free'); toast(r.unloaded.length ? `Freed video memory and unloaded ${r.unloaded.join(', ')}` : 'Video memory freed', 'ok'); } finally { setBusy(''); refreshSystem(); }
  };
  const holding = loaded.length || sys?.comfy_vram || talking.length;
  return html`<${Glass} class="panel ctl-card" bezel=${20}>
    <div class="ctl-head"><h3><${Icon} name="cpu" size=${16} /> ${gpu ? gpu.name : 'This computer'}</h3>
      <${Button} size="sm" variant="ghost" icon="sparkle" onClick=${() => window.dispatchEvent(new CustomEvent('open-welcome'))} title="See what this computer can run and get suggested models">Scan my computer</${Button}></div>
    ${gpu ? html`<${Meter} label="Video memory" used=${gpu.vram_used * 1048576} total=${gpu.vram_total * 1048576} detail=${`GPU ${gpu.util}% busy · ${gpu.temp}°C`} />`
      : html`<p class="desc">${sys ? 'No NVIDIA GPU found.' : 'Reading…'}</p>`}
    ${ram?.total && html`<${Meter} label="System memory" used=${ram.total - ram.available} total=${ram.total} />`}
    ${(chats.length > 0 || gens.length > 0 || dls.length > 0) && html`<div class="ctl-sub">Running now</div>
      ${chats.map((c) => html`<div class="ctl-row" key=${c.id}>
        <${Spinner} size=${15} />
        <a class="grow" href=${`#/${c.mode}/${c.id}`}><b>${c.title}</b><small>${c.mode === 'code' ? 'Code agent' : 'Chat'} is replying</small></a>
        <${Button} size="sm" variant="ghost" icon="x" onClick=${async () => { await api.post(`/api/chats/${c.id}/stop`); setTimeout(refreshChats, 500); }}>Stop</${Button}>
      </div>`)}
      ${gens.map((g) => html`<div class="ctl-row col" key=${g.id}>
        <div class="ctl-row-in"><${Icon} name=${g.kind === 'video' ? 'film' : g.kind === '3d' ? 'box' : 'image'} size=${15} />
          <div class="grow"><b>${g.prompt || g.title}</b><small>${g.title} · ${g.stage}</small></div>
          <${Button} size="sm" variant="ghost" icon="x" onClick=${() => api.post(`/api/generate/${g.id}/cancel`)}>Cancel</${Button}></div>
        <${Progress} value=${g.progress} indeterminate=${g.status === 'queued'} small />
      </div>`)}
      ${dls.map((d) => html`<div class="ctl-row col" key=${d.id}>
        <div class="ctl-row-in"><${Icon} name="download" size=${15} /><div class="grow"><b>${d.title}</b></div>
          <${Button} size="sm" variant="ghost" icon="x" onClick=${async () => { if (await ask({ title: `Cancel the ${d.title} download?`, body: 'You can start it again from Models.', ok: 'Cancel download', cancel: 'Keep downloading', danger: true, icon: 'x' })) api.post(`/api/downloads/${d.id}/cancel`); }}>Cancel</${Button}></div>
        <${DlStatus} job=${d} />
      </div>`)}`}
    ${holding ? html`<div class="ctl-sub">On the graphics card</div>` : ''}
    ${loaded.map((m) => {
      const onGpu = m.size ? m.vram / m.size : 1;
      return html`<div class="ctl-row" key=${'r' + m.name}>
        <span class="ctl-live" />
        <div class="grow"><b>${m.name}</b>
          <small>${fmtBytes(m.size)} · ${onGpu > 0.99 ? 'all on GPU' : `${Math.round(onGpu * 100)}% on GPU`}${m.context ? ` · ${Math.round(m.context / 1024)}K context` : ''}</small></div>
        <${Button} size="sm" variant="ghost" loading=${busy === m.name} onClick=${() => unload(m.name)}>Unload</${Button}>
      </div>`;
    })}
    ${sys?.comfy_vram > 0 && html`<div class="ctl-row"><span class="ctl-live" /><div class="grow"><b>ComfyUI</b><small>Holding ${fmtBytes(sys.comfy_vram)} for the last image or video model</small></div></div>`}
    ${talking.map((m) => html`<div class="ctl-row" key=${m.id}><span class="ctl-live" /><div class="grow"><b>${m.model}</b><small>Speech engine${m.ours ? ', stops by itself after 10 idle minutes' : ''}</small></div>
      ${m.ours && html`<${Button} size="sm" variant="ghost" loading=${busy === 'speech'} onClick=${stopSpeech}>Stop</${Button}>`}</div>`)}
    <div class="ctl-actions"><${Button} size="sm" icon="cpu" loading=${busy === 'free'} onClick=${free}
      title="Unload the chat model and clear ComfyUI's memory">Free all video memory</${Button}></div>
  </${Glass}>`;
}

function EngineRow({ id, name, st, busyNow, extra, sub }) {
  const [busy, setBusy] = useState(false);
  const act = async (what) => {
    if (what === 'stop' && busyNow && !(await ask({ title: `Stop ${name}?`, body: `It's busy right now (${busyNow}), and stopping it ends that work.`, ok: 'Stop anyway', danger: true, icon: 'stop' }))) return;
    setBusy(true);
    try {
      const r = await api.post(`/api/engines/${id}/${what}`);
      if (r && r.ok === false) toast(r.error || `${name} didn't start`, 'error');
    } catch { /* toasted */ } finally {
      await refreshStatus(); await refreshSystem(); refreshModels(); setBusy(false);
    }
  };
  const up = st?.up;
  return html`<div class="toggle-row">
    <span class="toggle-text"><span><span class=${cls('status-dot', up && 'up')} /> ${name}</span>
      <small>${st?.starting ? 'Starting…' : up ? extra || 'Running' : st?.error || 'Stopped'} · ${sub}</small></span>
    ${up && !st?.ours ? html`<small class="muted" title="Prism only stops engines it started">Not started by Prism</small>`
      : up ? html`<${Button} size="sm" variant="ghost" icon="x" loading=${busy} onClick=${() => act('stop')}>Stop</${Button}>`
      : html`<${Button} size="sm" icon="play" loading=${busy || st?.starting} onClick=${() => act('start')}>Start</${Button}>`}
  </div>`;
}

const ACCENTS = ['#7c9cff', '#a78bfa', '#f472b6', '#fb7185', '#fb923c', '#facc15', '#34d399', '#22d3ee', '#60a5fa', '#e5e7eb'];
const WALLS = [
  { id: 'aurora', label: 'Aurora', css: 'radial-gradient(circle at 20% 20%, #7c9cff, transparent 50%), radial-gradient(circle at 80% 30%, #c58bff, transparent 50%), radial-gradient(circle at 50% 90%, #2ad4c0, transparent 50%), #0b0d16' },
  { id: 'mesh', label: 'Mesh', css: 'conic-gradient(from 210deg at 60% 40%, #1a1440, #0d2a4a, #2a0f3a, #1a1440)' },
  { id: 'mono', label: 'Mono', css: 'radial-gradient(circle at 30% 30%, #777, transparent 55%), radial-gradient(circle at 70% 70%, #444, transparent 55%), #111' },
];

function RemotePanel() {
  const st = useStore((x) => x.remote);
  const [busy, setBusy] = useState(false);
  const [port, setPort] = useState('');
  const check = async () => {
    try { const r = await api.get('/api/remote?refresh=1', { quiet: true }); store.set({ remote: r }); setPort(String(r.port)); } catch { /* offline */ }
  };
  useEffect(() => { check(); }, []);
  const toggle = async (on) => {
    if (!on && st.via_remote && !(await ask({ title: 'Turn off remote access?', body: "You're using Prism through Tailscale right now, so this ends your connection.", ok: 'Turn off', danger: true, icon: 'globe' }))) return;
    setBusy(true);
    try {
      const r = await api.post(`/api/remote/${on ? 'enable' : 'disable'}`, on ? { port: Number(port) || st.port } : {});
      store.set({ remote: { ...st, ...r } });
      if (on) toast('Prism is on your tailnet', 'ok');
    } catch { /* toasted */ } finally { setBusy(false); }
  };
  let body;
  if (!st) body = html`<p class="desc">Checking Tailscale…</p>`;
  else if (!st.installed) body = html`<p class="desc">Tailscale isn't installed on this computer. Install it from <a class="link" href="https://tailscale.com/download" target="_blank" rel="noopener">tailscale.com/download</a>, sign in, then check again.</p>
    <${Button} size="sm" icon="refresh" onClick=${check}>Check again</${Button}>`;
  else if (!st.running) body = html`<p class="desc">Tailscale isn't connected on this computer${st.state ? ` (${st.state})` : ''}. Sign in to it, then check again.</p>
    <${Button} size="sm" icon="refresh" onClick=${check}>Check again</${Button}>`;
  else body = html`
    <${Toggle} label="Open Prism to my tailnet" disabled=${busy || (!st.https && !st.enabled)} checked=${st.enabled} onChange=${toggle}
      hint=${st.enabled ? 'On. Only your own devices can open it.' : `Gives Prism the address https://${st.dns}:${port || st.port}`} />
    ${!st.https && html`<p class="desc warn-text">HTTPS certificates are off for your tailnet. Turn on “HTTPS Certificates” on the DNS page of the Tailscale admin console, then check again.</p>`}
    ${st.conflict && !st.enabled && html`<p class="desc warn-text">Port ${st.port} on your tailnet is already used by something else. Pick another port.</p>`}
    ${st.enabled && st.url && html`<div class="remote-box">
      <img class="remote-qr" src=${`/api/remote/qr.svg?u=${encodeURIComponent(st.url)}`} alt="QR code for the Prism address" width="132" height="132" />
      <div class="remote-info">
        <small>Scan it with your phone's camera, or open</small>
        <a class="remote-url" href=${st.url} target="_blank" rel="noopener">${st.url.replace('https://', '')}</a>
        <div class="remote-btns"><${Button} size="sm" icon="copy" onClick=${() => copyText(st.url)}>Copy link</${Button}></div>
        <small>On an iPhone, Share → Add to Home Screen turns it into an app.</small>
      </div>
    </div>`}
    <${Field} label="Port on your tailnet" hint="Not 443, 8443 or 10000: Tailscale Funnel can publish those to the internet." row>
      <input class="input" type="number" min="1" max="65535" value=${port} disabled=${st.enabled || busy} style="width:100px"
        onInput=${(e) => setPort(e.target.value)} onBlur=${() => api.put('/api/settings', { remote_port: Number(port) }).then(check).catch(() => {})} /></${Field}>
    <p class="desc">Signed in as ${st.owner}${st.via_remote ? html` · <b>you're connected through Tailscale now</b>` : ''}. This computer has to be on, with Prism running.</p>`;
  return html`<${Glass} class="panel" bezel=${20}>
    <h3>Remote access</h3>
    <p class="desc">Use Prism from your phone through Tailscale, over HTTPS, from devices signed in to your own account. Nothing is opened to the internet.</p>
    ${body}
  </${Glass}>`;
}

// Lend this GPU to your other computers over Tailscale (share.py)
function LendPanel() {
  const remote = useStore((x) => x.remote);
  const [st, setSt] = useState(null);
  const [busy, setBusy] = useState(false);
  const load = async () => { try { setSt(await api.get('/api/share', { quiet: true })); } catch { /* offline */ } };
  useEffect(() => { load(); }, [remote?.enabled]);
  useEffect(() => {  // who's using it, while it's on
    if (!st?.on) return;
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [st?.on]);
  const set = async (body) => {
    setBusy(true);
    try { setSt(await api.post('/api/share', body)); } catch { /* toasted */ } finally { setBusy(false); }
  };
  const newKey = async () => {
    if (!(await ask({ title: 'Make a new connection code?', icon: 'link', ok: 'New code',
      body: 'Computers using the old code stop borrowing until you give them the new one.' }))) return;
    set({ new_key: true });
  };
  let body;
  if (!st) body = html`<p class="desc">Checking…</p>`;
  else if (!st.remote) body = html`<p class="desc">Turn on <b>Remote access</b> above first: your other computers reach this one through it.</p>`;
  else body = html`
    <${Toggle} label="Lend this computer's GPU" disabled=${busy || remote?.via_remote} checked=${st.on} onChange=${(v) => set({ share_on: v })}
      hint=${st.on ? 'On. Your other computers with the code below can use it.' : 'Your other computers on your Tailscale account can borrow it'} />
    ${st.on && html`
      <div class="lend-code">
        <small>Connection code: paste it into <b>Borrow a GPU</b> in Prism on the other computer</small>
        <code>${st.code}</code>
        <div class="remote-btns">
          <${Button} size="sm" icon="copy" onClick=${() => { copyText(st.code); toast('Copied', 'ok'); }}>Copy code</${Button}>
          <${Button} size="sm" variant="ghost" icon="refresh" disabled=${busy} onClick=${newKey}>New code</${Button}>
        </div>
      </div>
      <${Toggle} label="Chat models" hint="Its chats run on this computer's Ollama" checked=${st.chat} disabled=${busy} onChange=${(v) => set({ share_chat: v })} />
      <${Toggle} label="Pictures, video, 3D, speech and sound" hint="Its jobs queue here with yours; results go back to it" checked=${st.media} disabled=${busy} onChange=${(v) => set({ share_media: v })} />
      <div class="lend-users">
        ${st.borrowers.length ? st.borrowers.map((b) => html`<div class="mcp-row"><span class=${cls('dot', b.ago < 90 && 'ok')}></span>
            <b>${b.name}</b><small>${b.jobs} job${b.jobs === 1 ? '' : 's'} · ${b.chats} chat message${b.chats === 1 ? '' : 's'} · ${b.ago < 90 ? 'active now' : `last seen ${fmtAgo(b.ago)} ago`}</small></div>`)
          : html`<small class="desc">No computer has borrowed it since Prism started.</small>`}
      </div>`}
    <p class="desc">Only devices signed in to your own Tailscale account (${remote?.owner || 'you'}) can connect, and only to models, jobs and speech: never your chats, files, settings or the shell tools.</p>`;
  return html`<${Glass} class="panel" bezel=${20}>
    <h3>Lend this GPU</h3>
    <p class="desc">Let a weaker computer of yours use this one's graphics card. It keeps its own chats and gallery; the heavy work runs here.</p>
    ${body}
  </${Glass}>`;
}

const fmtAgo = (s) => (s < 3600 ? `${Math.round(s / 60)} min` : s < 86400 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} d`);

// Use another of your computers' GPU (borrow.py)
function BorrowPanel({ s }) {
  const [st, setSt] = useState(null);
  const [code, setCode] = useState('');
  const [found, setFound] = useState(null);
  const [busy, setBusy] = useState('');
  const load = async () => { try { setSt(await api.get('/api/borrow', { quiet: true })); } catch { /* offline */ } };
  useEffect(() => { load(); }, []);
  const after = async (r) => { setSt(r); await refreshStatus(); refreshModels?.(); };
  const find = async () => {
    setBusy('find');
    try { setFound((await api.post('/api/borrow/find')).computers); } catch { setFound([]); } finally { setBusy(''); }
  };
  const connect = async (c) => {
    setBusy('connect');
    try { await after(await api.post('/api/borrow/connect', { code: c || code })); setCode(''); toast(`Using ${(await api.get('/api/borrow')).host_name}'s GPU`, 'ok'); }
    catch { /* toasted */ } finally { setBusy(''); }
  };
  const set = async (body) => { setBusy('set'); try { await after(await api.post('/api/borrow', body)); } catch { /* toasted */ } finally { setBusy(''); } };
  const stop = async () => { setBusy('stop'); try { await after(await api.post('/api/borrow/disconnect')); } finally { setBusy(''); } };
  let body;
  if (!st) body = html`<p class="desc">Checking…</p>`;
  else if (st.on) body = html`
    <div class="cloud-pod">
      <div class="cloud-pod-head"><span class=${cls('dot', st.connected ? 'ok' : 'busy')}></span>
        <b>${st.host_name}</b>${st.host?.gpu && html`<span>${st.host.gpu}${st.host.vram_gb ? ` · ${st.host.vram_gb} GB` : ''}</span>`}
        <small>${st.connected ? 'Connected' : 'Not answering'}</small></div>
      ${st.error && html`<small class="warn-text">${st.error}</small>`}
    </div>
    <${Toggle} label="Chat models" hint=${`Chats here use ${st.host_name}'s models`} checked=${st.chat} disabled=${!!busy} onChange=${(v) => set({ borrow_chat: v })} />
    <${Toggle} label="Pictures, video, 3D, speech and sound" hint=${`Made on ${st.host_name}, kept in this gallery`} checked=${st.media} disabled=${!!busy} onChange=${(v) => set({ borrow_media: v })} />
    <div class="remote-btns">
      <${Button} size="sm" icon="refresh" disabled=${!!busy} onClick=${() => set({})}>Check again</${Button}>
      <${Button} size="sm" variant="ghost" icon="x" disabled=${!!busy} onClick=${stop}>Stop borrowing</${Button}>
    </div>`;
  else body = html`
    <${Field} label="Connection code" hint="On the computer with the GPU: Settings → Lend this GPU → Copy code">
      <div class="row" style="display:flex;gap:8px">
        <input class="input" style="flex:1" placeholder="https://…ts.net:8420#…" value=${code} onInput=${(e) => setCode(e.target.value.trim())}
          onKeyDown=${(e) => e.key === 'Enter' && code && connect()} />
        <${Button} size="sm" variant="primary" icon="link" disabled=${!code || !!busy} onClick=${() => connect()}>${busy === 'connect' ? 'Connecting…' : 'Connect'}</${Button}>
      </div></${Field}>
    <div class="remote-btns"><${Button} size="sm" variant="ghost" icon="search" disabled=${!!busy} onClick=${find}>${busy === 'find' ? 'Looking…' : 'Find my computers running Prism'}</${Button}></div>
    ${found && html`<div class="lend-users">${found.length ? found.map((f) => html`<div class="mcp-row"><span class=${cls('dot', f.sharing && 'ok')}></span><b>${f.name}</b>
        <small>${f.sharing ? 'lending its GPU: paste its code above' : 'not lending (turn on Lend this GPU there)'}</small></div>`)
      : html`<small class="desc">None found. On the other computer, turn on Remote access and Lend this GPU.</small>`}</div>`}`;
  return html`<${Glass} class="panel" bezel=${20}>
    <h3>Borrow a GPU</h3>
    <p class="desc">Use another of your computers' graphics card through Tailscale. Your chats, gallery and projects stay on this computer.</p>
    ${body}
  </${Glass}>`;
}

// Cloud GPU (RunPod): rent a bigger card by the hour; your own account and key
const POD_STATE = { PROVISIONING: 'Renting the GPU', STARTING: 'Starting', RUNNING: 'Running', EXITED: 'Stopped', ERROR: 'Failed to start' };
function CloudPanel({ s, save }) {
  const [st, setSt] = useState(null);
  const [gpus, setGpus] = useState(null);
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState('');
  const [logText, setLogText] = useState(null);
  const load = async () => { try { setSt(await api.get('/api/cloud', { quiet: true })); } catch { /* offline */ } };
  useEffect(() => { load(); }, [s.runpod_key_set]);
  useEffect(() => {
    if (!s.runpod_key_set) return;
    api.get('/api/cloud/gpus', { quiet: true }).then((r) => setGpus(r.gpus)).catch(() => setGpus([]));
  }, [s.runpod_key_set]);
  const pod = st?.pod;
  const settingUp = pod && (['PROVISIONING', 'STARTING'].includes(pod.status) || (pod.status === 'RUNNING' && st?.gate?.state !== 'Ready'));
  useEffect(() => {  // while it starts, check on it every few seconds
    if (!settingUp) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [settingUp]);
  const type = s.cloud_type || 'SECURE';
  const priceOf = (g) => (type === 'COMMUNITY' ? g?.community ?? g?.secure : g?.secure ?? g?.community);
  const gpu = (gpus || []).find((g) => g.id === s.cloud_gpu) || (gpus || []).find((g) => g.availability !== 'NONE' && (g.memory || 0) >= 24 && priceOf(g));
  const act = async (a, body) => {
    setBusy(a);
    try { setSt(await api.post(`/api/cloud/${a}`, body || {})); } catch { /* toasted */ } finally { setBusy(''); }
  };
  const rent = async () => {
    if (!gpu) return;
    const bal = st?.balance?.balanceAmount;
    if (!(await ask({ title: `Rent a ${gpu.name}?`, icon: 'cpu', ok: 'Rent and start',
      body: `It costs about $${priceOf(gpu)?.toFixed(2)} an hour while it runs, from your RunPod balance${bal != null ? ` ($${bal.toFixed(2)} left)` : ''}, and its ${s.cloud_disk_gb} GB disk is billed even while it's stopped. The first start takes 10 to 20 minutes while it sets itself up. It stops by itself after ${s.cloud_idle_minutes} minutes with nothing to do.` }))) return;
    await act('start', { gpu: gpu.id, cloud: type, disk: s.cloud_disk_gb });
  };
  const del = async () => {
    if (!(await ask({ title: 'Delete the cloud GPU?', danger: true, icon: 'trash', ok: 'Delete',
      body: "Its disk and the models downloaded to it are deleted, and so are all its charges. This can't be undone. You can rent a new one any time." }))) return;
    await act('delete');
  };
  const showLog = async () => { try { setLogText((await api.post('/api/cloud/log')).log || '(nothing yet)'); } catch { /* toasted */ } };

  let body;
  if (!s.runpod_key_set) {
    body = html`<p class="desc">You need a RunPod account with some credit, and an API key: on runpod.io open Settings → API Keys, create one, and paste it here. Only Prism uses it, from this computer.</p>
      <div style="display:flex;gap:6px"><input class="input" type="password" value=${key} placeholder="rpa_…" onInput=${(e) => setKey(e.target.value)} />
        <${Button} disabled=${!key.trim()} onClick=${async () => { await save({ runpod_api_key: key.trim() }); setKey(''); toast('RunPod key saved', 'ok'); }}>Save</${Button}></div>
      <a class="link" href="https://www.runpod.io/console/user/settings" target="_blank" rel="noopener">Open RunPod's API keys page</a>`;
  } else {
    const bal = st?.balance;
    body = html`
      ${st?.error && html`<p class="desc warn-text">${st.error}</p>`}
      ${bal && html`<p class="desc">Balance: <b>$${bal.balanceAmount.toFixed(2)}</b>${bal.balanceAmount < 2 ? html` · <span class="warn-text">add credit at runpod.io to keep using it</span>` : ''}</p>`}
      ${pod ? html`<div class="cloud-pod">
          <div class="cloud-pod-head"><span class=${cls('dot', pod.status === 'RUNNING' && st?.gate?.state === 'Ready' ? 'ok' : settingUp ? 'busy' : 'off')} />
            <b>${pod.gpu?.id?.replace('NVIDIA ', '').replace('GeForce ', '') || 'Cloud GPU'}</b>
            <span>${pod.status === 'RUNNING' ? (st?.gate?.state === 'Ready' ? 'Running' : `Setting up: ${st?.gate?.state || 'starting'}`) : POD_STATE[pod.status] || pod.status}</span>
            ${pod.cost != null && html`<small>$${Number(pod.cost).toFixed(2)}/h while running</small>`}</div>
          ${st?.gate?.gpu && html`<small class="muted">${(st.gate.gpu.vram_used / 2 ** 30).toFixed(1)} of ${(st.gate.gpu.vram_total / 2 ** 30).toFixed(0)} GB graphics memory in use · ${(st.gate.disk_free / 2 ** 30).toFixed(0)} GB disk free</small>`}
          <div class="row" style="gap:6px;flex-wrap:wrap;margin-top:8px">
            ${['EXITED', 'ERROR'].includes(pod.status) && html`<${Button} size="sm" variant="primary" icon="play" loading=${busy === 'start'} onClick=${() => act('start')}>Start</${Button}>`}
            ${['RUNNING', 'STARTING', 'PROVISIONING'].includes(pod.status) && html`<${Button} size="sm" icon="stop" loading=${busy === 'stop'} onClick=${() => act('stop')}>Stop</${Button}>`}
            ${pod.status === 'RUNNING' && html`<${Button} size="sm" variant="ghost" icon="terminal" onClick=${showLog}>Setup log</${Button}>`}
            <${Button} size="sm" variant="ghost" icon="trash" loading=${busy === 'delete'} onClick=${del}>Delete</${Button}></div>
          ${logText != null && html`<pre class="cloud-log">${logText}</pre>`}
        </div>`
      : html`
        <${Field} label="GPU" hint=${gpu ? `${gpu.memory} GB graphics memory · about $${priceOf(gpu)?.toFixed(2)} an hour` : gpus ? 'None of these are free right now' : 'Loading prices…'}>
          <${Select} value=${gpu?.id} width=${320} placeholder="Pick a GPU" onChange=${(v) => save({ cloud_gpu: v })}
            options=${(gpus || []).filter((g) => priceOf(g)).map((g) => ({ value: g.id, label: `${g.name} · ${g.memory} GB`,
              hint: g.availability === 'NONE' ? 'none free now' : `$${priceOf(g).toFixed(2)}/h${g.availability === 'LOW' ? ' · few free' : ''}` }))} /></${Field}>
        <${Field} label="Where" hint=${type === 'SECURE' ? 'RunPod\'s data centres: reliable' : 'Machines people rent out: cheaper, can be less reliable'} row>
          <${Segmented} size="sm" value=${type} onChange=${(v) => save({ cloud_type: v })} options=${[{ value: 'SECURE', label: 'Secure' }, { value: 'COMMUNITY', label: 'Community' }]} /></${Field}>
        <${Field} label="Disk for models" hint="Video models are 20 to 45 GB each. It's billed while the GPU is stopped, too." row>
          <${Segmented} size="sm" value=${s.cloud_disk_gb} onChange=${(v) => save({ cloud_disk_gb: v })} options=${[50, 100, 200].map((n) => ({ value: n, label: `${n} GB` }))} /></${Field}>
        <${Button} variant="primary" icon="cpu" disabled=${!gpu} loading=${busy === 'start'} onClick=${rent}>Rent and start</${Button}>`}
      <${Toggle} label="Use the cloud GPU" checked=${s.cloud_on} onChange=${(v) => save({ cloud_on: v })}
        hint=${s.cloud_on ? 'When something needs it, it starts by itself (a minute or two once it\'s set up)' : 'Off: everything runs on this computer'} />
      ${s.cloud_on && html`<div class="cloud-uses">
        <${Toggle} label="Pictures, video and 3D" checked=${s.cloud_media} onChange=${(v) => save({ cloud_media: v })}
          hint="Every ComfyUI model can run there. Its files download to the cloud GPU the first time." />
        <${Toggle} label="Chat models" checked=${s.cloud_chat} onChange=${(v) => save({ cloud_chat: v })}
          hint="Download big chat models on the Models page while it's on. They run there." /></div>`}
      <${Field} label="Stop it after" hint="With nothing to do for this long" row>
        <${Segmented} size="sm" value=${s.cloud_idle_minutes} onChange=${(v) => save({ cloud_idle_minutes: v })} options=${[10, 20, 30, 60].map((n) => ({ value: n, label: `${n} min` }))} /></${Field}>
      <${Field} label="And at the latest" hint="After it starts, whatever it's doing" row>
        <${Segmented} size="sm" value=${s.cloud_max_hours} onChange=${(v) => save({ cloud_max_hours: v })} options=${[2, 6, 12].map((n) => ({ value: n, label: `${n} h` }))} /></${Field}>
      <${Button} size="sm" variant="ghost" onClick=${async () => {
        if (pod && !(await ask({ title: 'Remove the RunPod key?', body: 'Prism stops using the cloud GPU. It stays in your RunPod account (stopped ones still bill for their disk): delete it here first if you want it gone.', ok: 'Remove key' }))) return;
        await save({ runpod_remove: true }); setSt(null);
      }}>Remove key</${Button}>`;
  }
  return html`<${Glass} class="panel" bezel=${20}>
    <h3>Cloud GPU <small class="muted">RunPod</small></h3>
    <p class="desc">Rent a bigger graphics card by the hour when yours isn't enough: models that need more memory than you have, or faster video. Prism sets it up and runs your models there, then stops it when you're done.</p>
    ${body}
  </${Glass}>`;
}

// Updates: Prism is a git copy of the GitHub project, and updates itself while nothing is running
function UpdatePanel({ s, save }) {
  const [u, setU] = useState(null);
  const [busy, setBusy] = useState('');
  const updating = useStore((st) => st.updating);
  const updated = useStore((st) => st.updated);
  useEffect(() => {
    api.get('/api/update', { quiet: true }).then(setU).catch(() => {});
    if (updated) store.set({ updating: false });
  }, [updated]);
  const check = async () => {
    setBusy('check');
    try { const r = await api.post('/api/update/check'); setU(r); if (!r.error && !r.behind) toast("You're up to date", 'ok'); } catch { /* toasted */ } finally { setBusy(''); }
  };
  const apply = async () => {
    setBusy('apply');
    try { setU(await api.post('/api/update/apply')); store.set({ updating: true }); toast('Updating: Prism restarts in a moment', 'info', 8000); } catch { /* toasted */ } finally { setBusy(''); }
  };
  const v = u?.version;
  const when = u?.checked ? new Date(u.checked * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
  return html`<${Glass} class="panel" bezel=${20}>
    <h3>Updates</h3>
    <p class="desc">${v?.commit ? html`This is the version from <b>${v.date}</b> <small class="muted">(${v.commit})</small>.` : 'Version unknown.'}
      ${when && html` Checked ${when}.`}</p>
    ${u?.unavailable ? html`<p class="desc warn-text">${u.unavailable}</p>` : html`
      ${u?.error && html`<p class="desc warn-text">${u.error}</p>`}
      ${u?.behind > 0 && html`<div class="update-box">
        <b>${u.behind} new change${u.behind > 1 ? 's' : ''}</b>
        <ul>${u.changes.slice(0, 6).map((c) => html`<li>${c}</li>`)}${u.changes.length > 6 ? html`<li class="muted">and ${u.changes.length - 6} more</li>` : ''}</ul>
        ${u.dirty ? html`<small class="warn-text">This copy has changes of its own, so Prism won't overwrite them.</small>`
          : html`<${Button} size="sm" variant="primary" icon="download" loading=${busy === 'apply' || updating} disabled=${!!u.busy}
              onClick=${apply}>${u.busy ? `Waiting for ${u.busy} to finish` : 'Update and restart'}</${Button}>`}
      </div>`}
      <${Toggle} label="Update automatically" checked=${s.auto_update} onChange=${(on) => save({ auto_update: on })}
        hint="Checks a few times a day, and updates while nothing is running. Your chats, pictures and settings are kept." />
      <${Button} size="sm" variant="ghost" icon="refresh" loading=${busy === 'check'} onClick=${check}>Check now</${Button}>`}
  </${Glass}>`;
}

function ClaudePanel() {
  const [info, setInfo] = useState(null);
  const [busy, setBusy] = useState(false);
  const viaRemote = useStore((x) => x.remote?.via_remote);
  useEffect(() => { api.get('/api/mcp', { quiet: true }).then(setInfo).catch(() => {}); }, []);
  const cx = info?.codex;
  const addCodex = async () => {
    setBusy(true);
    try { setInfo(await api.post('/api/mcp/codex')); toast('Added to Codex. New Codex chats have it.', 'ok'); } catch { /* toasted */ } finally { setBusy(false); }
  };
  return html`<${Glass} class="panel" bezel=${20}>
    <h3>Use Prism from Claude Code and Codex</h3>
    <p class="desc">Lets your coding agent use your local models: make and edit pictures, video and 3D models (with export), speech, sounds and music,
      and hand tasks to local agents that run on your graphics card. Prism has to be running.</p>
    <div class="mcp-row"><b>Claude Code</b>${info?.added ? html`<span class="mcp-ok"><${Icon} name="check" size=${14} /> Added</span>` : html`<small class="muted">Run this once in a terminal:</small>`}</div>
    ${info && !info.added && html`<div class="mcp-cmd"><code>${info.command}</code><${IconButton} icon="copy" title="Copy" onClick=${() => copyText(info.command)} /></div>`}
    <div class="mcp-row"><b>Codex</b>${cx?.added ? html`<span class="mcp-ok"><${Icon} name="check" size=${14} /> Added</span>`
      : cx && !viaRemote && !cx.other && !cx.error ? html`<${Button} size="sm" variant="primary" loading=${busy} onClick=${addCodex}>Add to Codex</${Button}>` : ''}</div>
    ${cx && !cx.added && html`<small class="muted">${cx.error || cx.other || (cx.found ? `Adds Prism to ${cx.config}, with time for long video jobs. The rest of the file stays as it is.`
      : "Codex isn't set up on this computer yet. Adding Prism creates its settings file.")}</small>`}
  </${Glass}>`;
}

// per device: a slow laptop can go light without changing how the big PC looks
function EffectsField() {
  const mode = useStore((s) => s.effects);
  const [choice, setChoice] = useState(effectsChoice);
  const pick = (v) => { setChoice(v); setEffects(v); };
  return html`<${Field} label="Effects" row hint=${html`Light turns off the see-through blur and the refraction behind panels, which take a lot of drawing: smoother on slower computers.
      Auto starts full and goes light by itself if scrolling is slow. Saved for this device only.${choice === 'auto' ? html`<br /><br />Auto is using ${mode === 'light' ? 'light' : 'full'} effects here.` : ''}`}>
    <${Segmented} size="sm" value=${choice} onChange=${pick}
      options=${[{ value: 'auto', label: choice === 'auto' ? `Auto · ${mode === 'light' ? 'light' : 'full'}` : 'Auto' }, { value: 'full', label: 'Full' }, { value: 'light', label: 'Light' }]} />
  </${Field}>`;
}

export function SettingsView({ active = true }) {
  const s = useStore((x) => x.settings);
  const status = useStore((x) => x.status);
  const models = useStore((x) => x.models);
  const viaRemote = useStore((x) => x.remote?.via_remote);
  const [catalog, setCatalog] = useState([]);
  const sys = useStore((x) => x.system);
  const gens = useStore((x) => x.genJobs).filter((g) => ['queued', 'running'].includes(g.status));
  const [speech, setSpeech] = useState(null);
  const loadSpeech = () => api.get('/api/tts', { quiet: true }).then((r) => setSpeech(r.installed ? r : null)).catch(() => {});
  useEffect(() => {
    loadSpeech(); refreshStatus(); refreshSystem(); refreshChats();
    // what's running changes without events: keep it fresh while Settings is open
    const t = setInterval(() => { if (activeRef.current) { refreshStatus(); refreshChats(); loadSpeech(); } }, 5000);
    return () => clearInterval(t);
  }, []);
  const activeRef = useRef(active);
  activeRef.current = active;
  const voices = speech?.voices || [];
  const speechModels = (speech?.models || []).filter((m) => m.installed);
  const [mem, setMem] = useState([]);
  const [newMem, setNewMem] = useState('');
  const [gallery, setGallery] = useState([]);
  const [tok, setTok] = useState('');
  useEffect(() => {
    api.get('/api/media/catalog', { quiet: true }).then((r) => setCatalog(r.templates.filter((t) => t.ready))).catch(() => {});
    api.get('/api/memory').then((r) => setMem(r.items));
    api.get('/api/gallery?kind=image').then((r) => setGallery(r.items.slice(0, 7)));
  }, []);
  if (!s) return null;
  const save = async (patch) => {
    const next = await api.put('/api/settings', patch);
    store.set({ settings: { ...s, ...next } });
    if (patch.appearance) applyAppearance(next.appearance);
  };
  const ap = s.appearance || {};
  const setAp = (patch) => { const a = { ...ap, ...patch }; applyAppearance(a); store.set({ settings: { ...s, appearance: a } }); save({ appearance: a }); };
  const quit = async () => {
    if (!(await ask({ title: 'Quit Prism?', body: 'This also stops Ollama and ComfyUI if Prism started them.', ok: 'Quit', danger: true, icon: 'stop' }))) return;
    await api.post('/api/shutdown');
    store.set({ stopped: true });
  };
  const imgModels = catalog.filter((t) => t.task === 't2i');
  const vidModels = catalog.filter((t) => t.kind === 'video');
  return html`<div class="page">
    <${Glass} class="page-head" bezel=${18}><h2>Settings</h2><span class="sub">Saved automatically</span></${Glass}>
    <div class="page-body"><${Masonry} class="settings-grid" min=${420} gap=${10}>

      <${SystemPanel} speech=${speech} onSpeech=${loadSpeech} />

      <${Glass} class="panel" bezel=${20}>
        <h3>Appearance</h3>
        <${Field} label="Theme" row><${Segmented} size="sm" value=${ap.theme || 'dark'} onChange=${(v) => setAp({ theme: v })}
          options=${[{ value: 'dark', label: 'Dark', icon: 'moon' }, { value: 'light', label: 'Light', icon: 'sun' }, { value: 'system', label: 'Auto' }]} /></${Field}>
        <div class="field"><span class="field-label">Accent</span><div class="swatches">
          ${ACCENTS.map((c) => html`<button class=${cls('swatch', ap.accent === c && 'on')} style=${`background:${c};color:${c}`} onClick=${() => setAp({ accent: c })} />`)}
          <label class="swatch" style=${`background:conic-gradient(red,yellow,lime,cyan,blue,magenta,red);cursor:pointer`} title="Custom colour"><input type="color" hidden value=${ap.accent} onChange=${(e) => setAp({ accent: e.target.value })} /></label>
        </div></div>
        <div class="field"><span class="field-label">Wallpaper<${Info}>Or open any image in the Gallery and choose “Wallpaper”</${Info}></span><div class="wallpapers">
          ${WALLS.map((w) => html`<button class=${cls('wp', ap.wallpaper === w.id && 'on')} style=${`background:${w.css}`} title=${w.label} onClick=${() => setAp({ wallpaper: w.id })} />`)}
          ${gallery.slice(0, 5).map((g) => { const u = `/media/gallery/${g.file}`; return html`<button class=${cls('wp', ap.wallpaper === u && 'on')} style=${`background-image:url('${u}')`} onClick=${() => setAp({ wallpaper: u })} />`; })}
        </div></div>
        <${EffectsField} />
        <${Slider} label="Liquid glass" min=${0} max=${1.5} step=${0.05} value=${ap.glass ?? 1} format=${(v) => (v === 0 ? 'Off (frosted)' : `${Math.round(v * 100)}%`)}
          onInput=${(v) => applyAppearance({ ...ap, glass: v })} onChange=${(v) => setAp({ glass: v })} />
        <${Toggle} label="Animations" hint="Springy motion when things open, move and appear" checked=${ap.motion !== false} onChange=${(v) => setAp({ motion: v })} />
        <${Toggle} label="Moving background" hint="Slowly drifting colours behind the glass. Pretty, but the whole window redraws constantly, which can stutter on a busy graphics card. It pauses while a model is working." checked=${ap.drift === true} disabled=${ap.motion === false} onChange=${(v) => setAp({ drift: v })} />
      </${Glass}>

      <${Glass} class="panel" bezel=${20}>
        <h3>Language model</h3>
        <${Field} label="Default model"><${Select} value=${s.default_model} placeholder="First installed" options=${models.filter((m) => !m.embedding).map((m) => ({ value: m.name, label: m.name, hint: m.params }))} onChange=${(v) => save({ default_model: v })} /></${Field}>
        <${Slider} label="Default context window" min=${11} max=${18} step=${1} value=${Math.round(Math.log2(s.num_ctx || 8192))} format=${(v) => `${fmtTokens(2 ** v)} tokens`}
          onChange=${(v) => save({ num_ctx: 2 ** v })} onInput=${(v) => store.set({ settings: { ...s, num_ctx: 2 ** v } })} />
        <${Slider} label="Temperature" min=${0} max=${1.5} step=${0.05} value=${s.temperature} format=${(v) => v.toFixed(2)} onInput=${(v) => store.set({ settings: { ...s, temperature: v } })} onChange=${(v) => save({ temperature: v })} />
        <${Toggle} label="Thinking" hint="Let reasoning models think before they answer" checked=${s.think} onChange=${(v) => save({ think: v })} />
        ${s.think && html`<div class="field field-row">
          <span class="field-label">Thinking effort<${Info}>For models that support it, like Qwen3.8 Flash. High double-checks everything and can think for many minutes.</${Info}></span>
          <${Segmented} size="sm" value=${s.think_effort || 'medium'} onChange=${(v) => save({ think_effort: v })} options=${EFFORTS} /></div>`}
        <${Toggle} label="Auto-compact long conversations" hint="When the context window fills, trim old tool output, then have the model summarise the older part instead of forgetting it"
          checked=${s.auto_compact !== false} onChange=${(v) => save({ auto_compact: v })} />
        <${Field} label="Keep model loaded for" row><${Select} width=${180} value=${s.keep_alive} onChange=${(v) => save({ keep_alive: v })}
          options=${['5m', '15m', '1h', '4h', '-1'].map((v) => ({ value: v, label: v === '-1' ? 'Forever' : v }))} /></${Field}>
        <${Field} label="Max tool steps per reply" row><input class="input" type="number" min="1" max="100" value=${s.max_tool_rounds} style="width:90px" onChange=${(e) => save({ max_tool_rounds: Number(e.target.value) })} /></${Field}>
        <label class="field"><span class="field-label">Global instructions<${Info}>Added to every conversation</${Info}></span>
          <textarea class="input" rows="3" value=${s.system_prompt} onBlur=${(e) => save({ system_prompt: e.target.value })} placeholder="e.g. I'm a software engineer in Berlin. Use metric units." /></label>
      </${Glass}>

      <${Glass} class="panel" bezel=${20}>
        <h3>Tools</h3>
        <${Field} label="Shell commands (Code)" hint="When the agent wants to run a terminal command" row>
          <${Segmented} size="sm" value=${s.shell_approval} onChange=${(v) => save({ shell_approval: v })} options=${[{ value: 'ask', label: 'Ask me' }, { value: 'auto', label: 'Just run' }]} /></${Field}>
        <${Field} label="Python sandbox" row>
          <${Segmented} size="sm" value=${s.python_approval} onChange=${(v) => save({ python_approval: v })} options=${[{ value: 'ask', label: 'Ask me' }, { value: 'auto', label: 'Just run' }]} /></${Field}>
        <label class="field"><span class="field-label">SearXNG URL<${Info}>Optional. Web search uses DuckDuckGo and others by default.</${Info}></span>
          <input class="input" value=${s.searxng_url} placeholder="http://localhost:8080" onBlur=${(e) => save({ searxng_url: e.target.value.trim() })} /></label>
        <label class="field"><span class="field-label">Default project folder</span>
          <input class="input" value=${s.workspace} onBlur=${(e) => save({ workspace: e.target.value.trim() })} /></label>
      </${Glass}>

      <${Glass} class="panel" bezel=${20}>
        <h3>Image & video</h3>
        <${Field} label="Default image model"><${Select} value=${s.default_image_model} placeholder="Best installed" options=${imgModels.map((t) => ({ value: t.id, label: t.title }))} onChange=${(v) => save({ default_image_model: v })} /></${Field}>
        <${Field} label="Default video model"><${Select} value=${s.default_video_model} placeholder="Best installed" options=${vidModels.map((t) => ({ value: t.id, label: t.title }))} onChange=${(v) => save({ default_video_model: v })} /></${Field}>
        ${speechModels.length > 1 && html`<${Field} label="Speech model" hint="Read aloud in Chat, and speech Chat makes for you"><${Select} value=${s.tts_model || speech.default} options=${speechModels.map((m) => ({ value: m.id, label: m.model, hint: m.id === 'qwen3' ? '10 languages, faster' : 'English and Chinese' }))} onChange=${(v) => save({ tts_model: v })} /></${Field}>`}
        ${voices.length > 0 && html`<${Field} label="Default voice" hint=${speechModels.length > 1 ? 'Voices marked Qwen3-TTS always speak with Qwen3-TTS' : `${speech.model}: Read aloud in Chat, and speech Chat makes for you`}><${Select} value=${s.tts_voice || voices[0].id} options=${voices.map((v) => ({ value: v.id, label: v.name, hint: v.kind === 'speaker' ? 'Qwen3-TTS' : v.builtin ? 'Built-in' : v.ref_text ? 'Your voice' : 'Your voice · Qwen3-TTS only' }))} onChange=${(v) => save({ tts_voice: v })} /></${Field}>`}
        <${Toggle} label="Smart VRAM swapping" hint="Unload the chat model before generating images and video, and the reverse. Needed on cards under 24 GB." checked=${s.smart_vram} onChange=${(v) => save({ smart_vram: v })} />
        <${Field} label="Parallel connections per download" row><input class="input" type="number" min="1" max="16" value=${s.download_connections} style="width:90px" onChange=${(e) => save({ download_connections: Number(e.target.value) })} /></${Field}>
        <label class="field"><span class="field-label">Hugging Face token<${Info}>${s.hf_token_set ? 'A token is saved. Enter a new one to replace it.' : 'Only needed for gated models'}</${Info}></span>
          <div style="display:flex;gap:6px"><input class="input" type="password" value=${tok} placeholder="hf_…" onInput=${(e) => setTok(e.target.value)} />
          <${Button} disabled=${!tok} onClick=${async () => { await save({ hf_token: tok }); setTok(''); toast('Token saved', 'ok'); }}>Save</${Button}></div></label>
      </${Glass}>

      <${Glass} class="panel" bezel=${20}>
        <h3>Engines</h3>
        <${EngineRow} id="ollama" name="Ollama" st=${status?.ollama} sub=${s.ollama_url.replace(/^https?:\/\//, '')}
          busyNow=${(sys?.running || []).length ? 'a model is loaded' : ''} extra=${`Running${status?.ollama?.version ? ` v${status.ollama.version}` : ''}`} />
        <${EngineRow} id="comfy" name="ComfyUI" st=${status?.comfy} sub=${s.comfy_url.replace(/^https?:\/\//, '')}
          busyNow=${gens.length ? `${gens.length} generation${gens.length > 1 ? 's' : ''}` : ''} />
        <label class="field"><span class="field-label">ComfyUI folder</span><input class="input" value=${s.comfy_dir} onBlur=${(e) => save({ comfy_dir: e.target.value.trim() })} /></label>
        <${Toggle} label="Start and stop Ollama for me" checked=${s.manage_ollama} onChange=${(v) => save({ manage_ollama: v })} />
        <${Toggle} label="Start and stop ComfyUI for me" checked=${s.manage_comfy} onChange=${(v) => save({ manage_comfy: v })} />
        <${Field} label="KV cache precision" hint="q8_0 halves context memory with little quality loss. Applies when Prism starts Ollama." row>
          <${Segmented} size="sm" value=${s.ollama_kv_cache} onChange=${(v) => save({ ollama_kv_cache: v })} options=${[{ value: 'f16', label: 'f16' }, { value: 'q8_0', label: 'q8' }, { value: 'q4_0', label: 'q4' }]} /></${Field}>
        <${Toggle} label="Flash attention" hint="Faster, needed for a quantised KV cache" checked=${s.ollama_flash_attention} onChange=${(v) => save({ ollama_flash_attention: v })} />
        ${!viaRemote && html`<div class="toggle-row"><span class="toggle-text"><span>Quit Prism</span><small>Stops Prism, and Ollama and ComfyUI if Prism started them. Start it again from the desktop icon.</small></span>
          <${Button} size="sm" variant="danger" icon="x" onClick=${quit}>Quit</${Button}></div>`}
      </${Glass}>

      <${RemotePanel} />
      <${LendPanel} />
      <${BorrowPanel} s=${s} />
      <${CloudPanel} s=${s} save=${save} />
      <${UpdatePanel} s=${s} save=${save} />
      <${ClaudePanel} />

      <${Glass} class="panel" bezel=${20}>
        <h3>Memory</h3><p class="desc">Things Prism remembers about you across conversations. It adds to this when you tell it something worth keeping.</p>
        <div class="memory-list">${mem.map((m) => html`<div class="memory-item"><${Icon} name="memory" size=${14} /><span>${m.text}</span>
          <${IconButton} icon="x" size=${14} title="Forget" onClick=${async () => { await api.del(`/api/memory/${m.id}`); setMem(mem.filter((x) => x.id !== m.id)); }} /></div>`)}
          ${!mem.length && html`<small class="muted">Nothing yet.</small>`}</div>
        <div style="display:flex;gap:6px;margin-top:10px"><input class="input" value=${newMem} placeholder="Add something to remember" onInput=${(e) => setNewMem(e.target.value)}
          onKeyDown=${async (e) => { if (e.key === 'Enter' && newMem.trim()) { setMem((await api.post('/api/memory', { text: newMem.trim() })).items); setNewMem(''); } }} /></div>
        <p class="desc" style="margin-top:14px">Shortcuts: <span class="kbd">Ctrl K</span> new chat · <span class="kbd">Ctrl \\</span> sidebar · <span class="kbd">Ctrl Enter</span> generate in Image and Video</p>
      </${Glass}>
    </${Masonry}></div>
  </div>`;
}
