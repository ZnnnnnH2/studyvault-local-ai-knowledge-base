// Markdown + KaTeX rendering of message text (vendor globals: marked, DOMPurify, katex).
import {h} from './ui.js';

let parser = null;
function getParser() {
  if (parser) return parser;
  parser = new window.marked.Marked({gfm: true, breaks: true});
  parser.use({extensions: [
    {name: 'blockMath', level: 'block', start: s => s.search(/\$\$|\\\[/),
      tokenizer(s) { const m = /^(?:\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\])(?:\n|$)/.exec(s); if (m) return {type: 'blockMath', raw: m[0], text: m[1] || m[2]}; },
      renderer: t => `<div class="math" data-tex="${encodeURIComponent(t.text)}" data-display="1"></div>`},
    {name: 'inlineMath', level: 'inline', start: s => s.search(/\$|\\\(/),
      tokenizer(s) { const m = /^(?:\$([^$\n]+?)\$|\\\(([\s\S]+?)\\\))/.exec(s); if (m) return {type: 'inlineMath', raw: m[0], text: m[1] || m[2]}; },
      renderer: t => `<span class="math" data-tex="${encodeURIComponent(t.text)}"></span>`},
  ]});
  return parser;
}

const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

async function copyText(text) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text);
  const f = h('textarea', {value: text});
  document.body.append(f); f.select(); document.execCommand('copy'); f.remove();
}

export function highlight(node, needle) {
  if (!needle) return;
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  const texts = [];
  while (walker.nextNode()) texts.push(walker.currentNode);
  const low = needle.toLowerCase();
  for (const t of texts) {
    if (t.parentElement.closest('.katex,button,mark')) continue;
    const src = t.textContent;
    let i = src.toLowerCase().indexOf(low);
    if (i < 0) continue;
    const frag = document.createDocumentFragment();
    let at = 0;
    while (i >= 0) {
      frag.append(src.slice(at, i), h('mark', null, src.slice(i, i + needle.length)));
      at = i + needle.length;
      i = src.toLowerCase().indexOf(low, at);
    }
    frag.append(src.slice(at));
    t.replaceWith(frag);
  }
}

export function renderMarkdown(source, {mark} = {}) {
  const node = h('div', {class: 'md'});
  try {
    node.innerHTML = window.DOMPurify.sanitize(getParser().parse(String(source ?? '')), {
      USE_PROFILES: {html: true},
      FORBID_TAGS: ['img', 'iframe', 'video', 'audio', 'style', 'form', 'input'],
      FORBID_ATTR: ['style'],
    });
    node.querySelectorAll('.math').forEach(el => {
      try { window.katex.render(decodeURIComponent(el.dataset.tex), el, {displayMode: el.dataset.display === '1', throwOnError: false, trust: false, maxExpand: 1000}); }
      catch { el.textContent = decodeURIComponent(el.dataset.tex); }
    });
    node.querySelectorAll('a').forEach(a => { a.target = '_blank'; a.rel = 'noopener noreferrer'; });
    node.querySelectorAll('pre').forEach(pre => {
      const code = pre.querySelector('code');
      if (!code) return;
      const lang = (code.className.match(/language-(\S+)/) || [])[1];
      const btn = h('button', {class: 'code-copy', type: 'button'}, '复制');
      btn.onclick = async () => { await copyText(code.textContent); btn.textContent = '已复制'; setTimeout(() => btn.textContent = '复制', 1500); };
      pre.prepend(h('div', {class: 'code-bar'}, h('span', {class: 'code-lang'}, lang || ''), btn));
    });
    if (mark) highlight(node, mark);
  } catch {
    node.innerHTML = esc(source ?? '').replace(/\n/g, '<br>');
  }
  return node;
}

export function plainCode(text, lang = '') {
  const pre = h('pre', {class: 'codeblock'}, h('code', null, text));
  const btn = h('button', {class: 'code-copy', type: 'button'}, '复制');
  btn.onclick = async () => { await copyText(text); btn.textContent = '已复制'; setTimeout(() => btn.textContent = '复制', 1500); };
  pre.prepend(h('div', {class: 'code-bar'}, h('span', {class: 'code-lang'}, lang), btn));
  return h('div', {class: 'md'}, pre);
}

export {copyText};
