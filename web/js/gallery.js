import { html, useState, useEffect, useStore, api, debounce, Icon } from './lib.js';
import { Glass, Segmented, Empty } from './components.js';
import { openLightbox, MediaItem, MediaMasonry } from './media.js';

const KINDS = [
  { value: '', label: 'All' },
  { value: 'image', label: 'Images', icon: 'image' },
  { value: 'video', label: 'Videos', icon: 'film' },
  { value: '3d', label: '3D', icon: 'box' },
  { value: 'audio', label: 'Audio', icon: 'wave' },
];

export function GalleryView() {
  const [items, setItems] = useState(null);
  // a tab's "Open Gallery" link opens it on that kind
  const [kind, setKind] = useState(() => { const k = sessionStorage.getItem('prism-gallery-kind'); sessionStorage.removeItem('prism-gallery-kind'); return k || ''; });
  const [q, setQ] = useState('');
  const deleted = useStore((s) => s.deleted);
  const load = async (k = kind, query = q) => {
    const r = await api.get(`/api/gallery?kind=${k}&q=${encodeURIComponent(query)}`);
    setItems(r.items);
  };
  useEffect(() => {
    load();
    const on = () => load();
    window.addEventListener('gallery-changed', on);
    return () => window.removeEventListener('gallery-changed', on);
  }, [kind]);
  const search = debounce((v) => load(kind, v), 250);
  const shown = (items || []).filter((m) => !deleted.includes(m.id));
  const what = KINDS.find((k) => k.value === kind);
  return html`<div class="page">
    <${Glass} class="page-head" bezel=${18}>
      <h2>Gallery</h2><span class="sub">${items ? `${shown.length} item${shown.length === 1 ? '' : 's'}` : ''}</span>
      <div class="grow" />
      <div class="search-input"><${Icon} name="search" size=${15} /><input placeholder="Search prompts" value=${q} onInput=${(e) => { setQ(e.target.value); search(e.target.value); }} /></div>
      <${Segmented} size="sm" value=${kind} onChange=${(k) => { setItems(null); setKind(k); }} options=${KINDS} />
    </${Glass}>
    <div class="page-body">
      ${items && !shown.length && html`<${Empty} icon=${what?.icon || 'grid'} title=${q ? 'No matches' : 'Nothing here yet'}>${q
        ? 'Nothing you made has those words in its prompt.'
        : 'Everything you make in Image, Video, 3D, Speech or Chat is kept here.'}</${Empty}>`}
      ${items && html`<${MediaMasonry} key=${kind} items=${shown} min=${240} class="gallery-grid"
        render=${(m, i) => html`<div class="media-cell" style=${`--i:${Math.min(i, 24)}`}><${MediaItem} m=${m} caption onOpen=${(x) => openLightbox(x, shown)} /></div>`} />`}
    </div>
  </div>`;
}
