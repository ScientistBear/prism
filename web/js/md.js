import { Marked } from 'marked';
import DOMPurify from 'dompurify';
import hljs from 'highlight';
import { html, useEffect, useRef, copyText } from './lib.js';

const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function highlight(code, lang) {
  try {
    if (lang && hljs.getLanguage(lang)) return hljs.highlight(code, { language: lang, ignoreIllegals: true }).value;
    if (code.length < 20000) return hljs.highlightAuto(code).value;
  } catch { /* fall through */ }
  return esc(code);
}

export function langFromPath(p = '') {
  const ext = p.split('.').pop().toLowerCase();
  return ({ py: 'python', js: 'javascript', mjs: 'javascript', cjs: 'javascript', ts: 'typescript', tsx: 'typescript', jsx: 'javascript',
    rs: 'rust', go: 'go', rb: 'ruby', sh: 'bash', bash: 'bash', zsh: 'bash', yml: 'yaml', yaml: 'yaml', md: 'markdown', json: 'json',
    html: 'xml', htm: 'xml', xml: 'xml', svg: 'xml', vue: 'xml', css: 'css', scss: 'scss', toml: 'ini', ini: 'ini', c: 'c', h: 'c',
    cpp: 'cpp', hpp: 'cpp', cc: 'cpp', java: 'java', kt: 'kotlin', swift: 'swift', php: 'php', sql: 'sql', lua: 'lua', cs: 'csharp',
    dockerfile: 'dockerfile', makefile: 'makefile' })[ext] || '';
}

const marked = new Marked({ gfm: true, breaks: false });
marked.use({
  renderer: {
    code({ text, lang }) {
      const l = (lang || '').trim().split(/\s+/)[0];
      const body = highlight(text, l);
      const canPreview = ['html', 'svg', 'xml'].includes(l.toLowerCase()) && /<(html|body|div|svg|canvas|script|style)/i.test(text);
      return `<div class="codeblock" data-lang="${esc(l)}"><div class="codeblock-bar"><span>${esc(l || 'text')}</span><span class="codeblock-actions">${canPreview ? '<button class="cb-btn" data-act="preview">Preview</button>' : ''}<button class="cb-btn" data-act="copy">Copy</button></span></div><pre><code class="hljs">${body}</code></pre></div>`;
    },
    link({ href, title, tokens }) {
      const text = this.parser.parseInline(tokens);
      return `<a href="${esc(href || '')}" target="_blank" rel="noopener noreferrer"${title ? ` title="${esc(title)}"` : ''}>${text}</a>`;
    },
  },
});

DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'A') { node.setAttribute('target', '_blank'); node.setAttribute('rel', 'noopener noreferrer'); }
});

export function renderMarkdown(src, streaming = false) {
  let s = src || '';
  // close an unterminated code fence while streaming so the block renders as code
  if (streaming && (s.match(/```/g) || []).length % 2 === 1) s += '\n```';
  // strip stray reasoning tags some models emit inline
  s = s.replace(/<think>[\s\S]*?<\/think>/g, '').replace(/^<think>[\s\S]*$/, '');
  return DOMPurify.sanitize(marked.parse(s), { ADD_ATTR: ['target', 'data-act', 'data-lang'] });
}

export function Markdown({ text, streaming, onPreview }) {
  const ref = useRef();
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const onClick = (e) => {
      const b = e.target.closest('.cb-btn');
      if (!b) return;
      const block = b.closest('.codeblock');
      const code = block.querySelector('code').innerText;
      if (b.dataset.act === 'copy') {
        copyText(code);
        b.textContent = 'Copied';
        setTimeout(() => (b.textContent = 'Copy'), 1200);
      } else if (b.dataset.act === 'preview') onPreview && onPreview(code);
    };
    el.addEventListener('click', onClick);
    return () => el.removeEventListener('click', onClick);
  }, [onPreview]);
  return html`<div class=${'md' + (streaming ? ' streaming' : '')} ref=${ref} dangerouslySetInnerHTML=${{ __html: renderMarkdown(text, streaming) }} />`;
}
