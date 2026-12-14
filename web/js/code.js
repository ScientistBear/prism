import { html, useState, useEffect, useRef, useLayoutEffect, useStore, api, navigate, cls, Icon, toast, timeAgo } from './lib.js';
import { Glass, Button, IconButton, Modal, Empty, ask } from './components.js';
import { ChatPanel, useChatSession } from './chat.js';
import { highlight, langFromPath } from './md.js';
import { refreshChats } from './app.js';

// ------------------------------------------------------------------ folder browser
export function FolderBrowser({ open, onClose, onPick, start }) {
  const [data, setData] = useState(null);
  const [path, setPath] = useState(start || '');
  const load = async (p) => {
    try { const d = await api.get(`/api/fs/browse?path=${encodeURIComponent(p || '')}`); setData(d); setPath(d.path); } catch { /* toast shown */ }
  };
  useEffect(() => { if (open) load(start || ''); }, [open]);
  return html`<${Modal} open=${open} onClose=${onClose} title="Open a project folder"
    actions=${html`<${Button} variant="ghost" onClick=${onClose}>Cancel</${Button}><${Button} variant="primary" icon="folder" onClick=${() => onPick(path)}>Open this folder</${Button}>`}>
    <div class="browser">
      <div class="browser-path">
        <${IconButton} icon="chevron" title="Up" style="transform:rotate(180deg)" onClick=${() => data?.parent && load(data.parent)} />
        <input class="input" value=${path} onInput=${(e) => setPath(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && load(path)} />
      </div>
      ${data?.is_project && html`<div class="notice"><${Icon} name="check" size=${14} /> Looks like a project</div>`}
      <div class="browser-list">
        ${data?.dirs.length === 0 && html`<div class="select-empty">No sub-folders</div>`}
        ${data?.dirs.map((d) => html`<button class="browser-row" onDblClick=${() => onPick(d.path)} onClick=${() => load(d.path)}>
          <${Icon} name="folder" size=${16} /> ${d.name}</button>`)}
      </div>
    </div>
  </${Modal}>`;
}

function ProjectPicker() {
  const chats = useStore((s) => s.chats);
  const settings = useStore((s) => s.settings);
  const [browse, setBrowse] = useState(false);
  const recent = [];
  const seen = new Set();
  for (const c of chats.filter((c) => c.mode === 'code' && c.workspace)) {
    if (seen.has(c.workspace)) continue;
    seen.add(c.workspace);
    recent.push(c);
  }
  const start = async (workspace) => {
    setBrowse(false);
    const c = await api.post('/api/chats', { mode: 'code', settings: { workspace } });
    await refreshChats();
    navigate(`#/code/${c.id}`);
  };
  return html`<div class="page"><div class="page-body"><div class="projects">
    <div class="hero" style="padding-top:2vh">
      <div class="hero-orb"><${Icon} name="code" size=${42} /></div>
      <h1 class="hero-title">Code with Prism</h1>
      <p class="hero-sub">Point Prism at a project folder. It reads your code, edits files, runs your tests and commands, and looks things up on the web while it works.</p>
      <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center">
        <${Button} variant="primary" size="lg" icon="folder" onClick=${() => setBrowse(true)}>Open a folder</${Button}>
        <${Button} size="lg" icon="plus" onClick=${() => start(settings.workspace)}>Start in the scratch workspace</${Button}>
      </div>
    </div>
    ${recent.length > 0 && html`<div class="section-title">Recent projects</div>
      <div class="project-grid">${recent.map((c, i) => html`<${Glass} as="button" light class="project-card" style=${`--i:${i}`} bezel=${16} strength=${0.7}
        onClick=${() => navigate(`#/code/${c.id}`)}>
        <span class="pc-icon"><${Icon} name="folder" size=${19} /></span>
        <div><b>${c.workspace.split('/').filter(Boolean).slice(-1)[0]}</b><small>${c.title} · ${timeAgo(c.updated)}</small></div>
      </${Glass}>`)}</div>`}
  </div></div>
  <${FolderBrowser} open=${browse} onClose=${() => setBrowse(false)} onPick=${start} />
  </div>`;
}

// ------------------------------------------------------------------ file tree
function TreeNode({ root, item, depth, open, toggle, onOpen, active, flash, children }) {
  return html`<div>
    <button class=${cls('tree-row', item.dir && 'dir', active === item.path && 'on', flash.has(item.path) && 'flash')}
      style=${`padding-left:${8 + depth * 14}px`} onClick=${() => (item.dir ? toggle(item.path) : onOpen(item.path))} title=${item.path}>
      ${item.dir ? html`<${Icon} name="chevron" size=${12} class=${cls('tree-caret', open && 'open')} />` : html`<span style="width:12px" />`}
      <${Icon} name=${item.dir ? 'folder' : 'file'} size=${15} />
      <span>${item.name}</span>
    </button>
    ${open && children}
  </div>`;
}

function FileTree({ root, version, onOpen, active, flash }) {
  const [dirs, setDirs] = useState({});
  const [open, setOpen] = useState(new Set(['']));
  const load = async (path) => {
    try {
      const r = await api.get(`/api/fs/tree?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`, { quiet: true });
      setDirs((d) => ({ ...d, [path]: r.items }));
    } catch { /* gone */ }
  };
  useEffect(() => { setDirs({}); setOpen(new Set([''])); load(''); }, [root]);
  useEffect(() => { if (version) for (const p of open) load(p); }, [version]);
  const toggle = (p) => {
    const n = new Set(open);
    if (n.has(p)) n.delete(p); else { n.add(p); if (!dirs[p]) load(p); }
    setOpen(n);
  };
  const renderDir = (path, depth) => (dirs[path] || []).map((it) => html`<${TreeNode} key=${it.path} root=${root} item=${it} depth=${depth}
    open=${open.has(it.path)} toggle=${toggle} onOpen=${onOpen} active=${active} flash=${flash}>${it.dir && open.has(it.path) ? renderDir(it.path, depth + 1) : null}</${TreeNode}>`);
  return html`<div class="tree">${dirs[''] ? (dirs[''].length ? renderDir('', 0) : html`<div class="side-empty">Empty folder</div>`) : html`<div class="view-loading"><span class="spinner" /></div>`}</div>`;
}

// ------------------------------------------------------------------ editor
function Editor({ tab, onChange, onSave }) {
  const ta = useRef();
  const pre = useRef();
  const gut = useRef();
  const lang = langFromPath(tab.path);
  const lines = (tab.content.match(/\n/g) || []).length + 1;
  const sync = () => {
    if (!ta.current) return;
    pre.current.scrollTop = ta.current.scrollTop;
    pre.current.scrollLeft = ta.current.scrollLeft;
    gut.current.style.transform = `translateY(${-ta.current.scrollTop}px)`;
  };
  useLayoutEffect(sync, [tab.content]);
  const big = tab.content.length > 400000;
  const hl = big ? tab.content.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c])) : highlight(tab.content, lang);
  return html`<div class="editor">
    <div class="gutter" ref=${gut}>${Array.from({ length: lines }, (_, i) => i + 1).join('\n')}</div>
    <pre ref=${pre} class="hljs" aria-hidden="true" dangerouslySetInnerHTML=${{ __html: hl + '\n' }} />
    <textarea ref=${ta} spellcheck=${false} value=${tab.content} onScroll=${sync}
      onInput=${(e) => onChange(e.target.value)}
      onKeyDown=${(e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); onSave(); }
        if (e.key === 'Tab') {
          e.preventDefault();
          const el = e.target, s = el.selectionStart, en = el.selectionEnd;
          const v = el.value.slice(0, s) + '    ' + el.value.slice(en);
          onChange(v);
          requestAnimationFrame(() => { el.selectionStart = el.selectionEnd = s + 4; });
        }
      }} />
  </div>`;
}

export function CodeView({ id }) {
  const [version, setVersion] = useState(0);
  const [flash, setFlash] = useState(new Set());
  const [tabs, setTabs] = useState([]);
  const [active, setActive] = useState(null);
  const [browse, setBrowse] = useState(false);
  const tabsRef = useRef(tabs);
  tabsRef.current = tabs;
  const session = useChatSession(id, {
    onToolEnd: (part) => {
      if (!['write_file', 'edit_file', 'run_command', 'run_python'].includes(part.name)) return;
      setVersion((v) => v + 1);
      const p = part.display?.path;
      if (p) {
        setFlash(new Set([p]));
        setTimeout(() => setFlash(new Set()), 1500);
        const t = tabsRef.current.find((x) => x.path === p);
        if (t && !t.dirty) reload(p);
      }
    },
  });
  const chat = session.chat;
  const root = chat?.settings?.workspace || '';
  const reload = async (path) => {
    try {
      const f = await api.get(`/api/fs/file?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`, { quiet: true });
      setTabs((ts) => ts.map((t) => t.path === path ? { ...t, content: f.content ?? '', saved: f.content ?? '', dirty: false } : t));
    } catch { /* deleted */ }
  };
  const openFile = async (path) => {
    setActive(path);
    if (tabs.find((t) => t.path === path)) return;
    const isImg = /\.(png|jpe?g|gif|webp|svg)$/i.test(path);
    if (isImg) { setTabs((ts) => [...ts, { path, image: true }]); return; }
    const f = await api.get(`/api/fs/file?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`);
    setTabs((ts) => [...ts, { path, content: f.content ?? '', saved: f.content ?? '', binary: f.binary, dirty: false }]);
  };
  const save = async (tab) => {
    await api.put('/api/fs/file', { root, path: tab.path, content: tab.content });
    setTabs((ts) => ts.map((t) => t.path === tab.path ? { ...t, saved: t.content, dirty: false } : t));
    toast(`Saved ${tab.path}`, 'ok', 1500);
  };
  const close = async (path, e) => {
    e && e.stopPropagation();
    const t = tabs.find((x) => x.path === path);
    if (t?.dirty && !(await ask({ title: 'Discard unsaved changes?', body: path, ok: 'Discard', danger: true }))) return;
    const rest = tabs.filter((x) => x.path !== path);
    setTabs(rest);
    if (active === path) setActive(rest.length ? rest[rest.length - 1].path : null);
  };
  const changeFolder = async (ws) => {
    setBrowse(false);
    await session.update({ settings: { workspace: ws } });
    setTabs([]); setActive(null);
    session.reload();
  };
  if (!id) return html`<${ProjectPicker} />`;
  const tab = tabs.find((t) => t.path === active);
  const name = root.split('/').filter(Boolean).slice(-1)[0] || 'project';
  const header = html`<button class="ws-chip" title=${root} onClick=${() => setBrowse(true)}><${Icon} name="folder" size=${14} /><span>${name}</span></button>`;
  return html`<div class=${cls('codeview', !tabs.length && 'no-editor')}>
    <${Glass} class="code-tree" bezel=${20}>
      <div class="code-tree-head"><b title=${root}>${name}</b>
        <${IconButton} icon="refresh" title="Refresh" size=${15} onClick=${() => setVersion((v) => v + 1)} />
        <${IconButton} icon="folder" title="Change folder" size=${15} onClick=${() => setBrowse(true)} />
      </div>
      ${root && html`<${FileTree} root=${root} version=${version} onOpen=${openFile} active=${active} flash=${flash} />`}
    </${Glass}>
    ${tabs.length > 0 && html`<${Glass} class="code-editor" bezel=${20}>
      <div class="editor-tabs">
        ${tabs.map((t) => html`<button class=${cls('etab', t.path === active && 'on')} onClick=${() => setActive(t.path)} title=${t.path}>
          ${t.dirty && html`<span class="dirty" />`}<span>${t.path.split('/').pop()}</span>
          <span class="x" onClick=${(e) => close(t.path, e)}><${Icon} name="x" size=${12} /></span></button>`)}
        <div class="grow" />
        ${tab && !tab.image && !tab.binary && html`<${Button} size="sm" icon="save" disabled=${!tab.dirty} onClick=${() => save(tab)}>Save</${Button}>`}
      </div>
      ${tab ? (tab.image ? html`<div class="editor-img"><img src=${`/api/fs/raw?root=${encodeURIComponent(root)}&path=${encodeURIComponent(tab.path)}&v=${version}`} /></div>`
        : tab.binary ? html`<div class="editor-empty">Binary file</div>`
          : html`<${Editor} tab=${tab} onSave=${() => save(tab)} onChange=${(v) => setTabs((ts) => ts.map((t) => t.path === tab.path ? { ...t, content: v, dirty: v !== t.saved } : t))} />`)
        : html`<div class="editor-empty">Open a file from the tree</div>`}
    </${Glass}>`}
    <div class="code-chat"><${ChatPanel} id=${id} mode="code" session=${session} header=${header} compact /></div>
    <${FolderBrowser} open=${browse} start=${root} onClose=${() => setBrowse(false)} onPick=${changeFolder} />
  </div>`;
}
