// DOM helpers and Notion-like building blocks shared by every view.
import {icon} from './icons.js';
export {icon};

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k === 'html') el.innerHTML = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k === 'value') el.value = v;
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k in el && typeof v !== 'string') el[k] = v;
      else el.setAttribute(k, v === true ? '' : v);
    }
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children) {
    if (c === null || c === undefined || c === false) continue;
    if (Array.isArray(c)) append(el, c);
    else el.append(c instanceof Node ? c : String(c));
  }
}

export const clear = el => { while (el.firstChild) el.firstChild.remove(); return el; };

// ---------- formatting ----------
export function parseTime(s) {
  if (!s) return null;
  const d = new Date(String(s).includes('T') ? s : String(s).replace(' ', 'T') + 'Z');
  return isNaN(d) ? null : d;
}
const pad = n => String(n).padStart(2, '0');
export function fmtTime(s, {time = true} = {}) {
  const d = parseTime(s);
  if (!d) return '';
  const now = new Date();
  const date = d.getFullYear() === now.getFullYear() ? `${d.getMonth() + 1}月${d.getDate()}日` : `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
  return time ? `${date} ${pad(d.getHours())}:${pad(d.getMinutes())}` : date;
}
export const fmtDate = s => fmtTime(s, {time: false});
export function fmtDue(s) {
  const d = parseTime(s);
  if (!d) return '';
  const day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(d) - day(new Date())) / 86400000);
  if (d <= new Date()) return '已到期';
  if (diff === 0) return '今天';
  if (diff === 1) return '明天';
  return `${diff} 天后`;
}
export const truncate = (s, n) => { s = String(s ?? '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n) + '…' : s; };
export const pct = v => v === null || v === undefined || v === '' ? '—' : `${Math.round(Number.isInteger(v) || v > 1 ? v : v * 100)}%`;

// ---------- tags ----------
export const OUTCOME = {understood: ['弄懂了', 'green'], stuck: ['没懂', 'orange'], ai_wrong: ['AI 答错', 'red']};
export const STATUS = {pending: ['待确认', 'yellow'], active: ['复习中', 'blue'], dismissed: ['已删除', 'gray']};
export const ORIGIN = {analysis: ['分析', 'default'], manual: ['手动', 'default'], teacher: ['老师', 'purple']};
const PALETTE = ['gray', 'brown', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink', 'red'];

export function colorFor(name) {
  let n = 0;
  for (const ch of String(name)) n = (n * 31 + ch.codePointAt(0)) >>> 0;
  return PALETTE[n % PALETTE.length];
}
export function tag(text, color = 'default') {
  return h('span', {class: `tag c-${color}`, title: text}, text);
}
export const outcomeTag = o => OUTCOME[o] ? tag(...OUTCOME[o]) : null;
export const statusTag = s => STATUS[s] ? tag(...STATUS[s]) : null;
export const originTag = o => ORIGIN[o] ? tag(...ORIGIN[o]) : (o ? tag(o) : null);
export const nameTag = name => name ? tag(name, colorFor(name)) : null;
export const empty = (text = '空') => h('span', {class: 'empty-val'}, text);

// ---------- buttons ----------
export function button(label, {icon: ic, kind = '', onClick, title, disabled, type = 'button', size = ''} = {}) {
  return h('button', {type, class: ['btn', kind && `btn-${kind}`, size && `btn-${size}`, !label && 'btn-icon'].filter(Boolean).join(' '),
    title, disabled, onclick: onClick}, ic ? icon(ic) : null, label ? h('span', null, label) : null);
}
export const iconButton = (ic, title, onClick, cls = '') =>
  h('button', {type: 'button', class: 'icon-btn ' + cls, title, 'aria-label': title, onclick: onClick}, icon(ic));

export function spinner(cls = '') {
  return h('span', {class: 'spinner ' + cls, 'aria-hidden': 'true'});
}
export async function busy(btn, fn) {
  if (btn.disabled) return;
  btn.disabled = true;
  btn.classList.add('is-busy');
  const sp = spinner();
  btn.prepend(sp);
  try { return await fn(); }
  finally { btn.disabled = false; btn.classList.remove('is-busy'); sp.remove(); }
}

// ---------- toasts ----------
export function toast(text, {action, error = false, ms = 4000} = {}) {
  const box = document.getElementById('toasts');
  const t = h('div', {class: 'toast' + (error ? ' toast-error' : '')},
    error ? icon('alert') : null, h('span', null, text));
  if (action) t.append(h('button', {class: 'toast-action', onclick: () => { action.onClick(); t.remove(); }}, action.label));
  box.append(t);
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 200); }, action ? ms + 3000 : ms);
}
export const toastError = e => { if (e?.name !== 'AbortError') toast(e?.message || String(e), {error: true}); };

// ---------- popovers ----------
let openPop = null;
export function closePopover() { if (openPop) { openPop.remove(); openPop = null; } }
document.addEventListener('mousedown', e => {
  if (openPop && !openPop.contains(e.target) && !e.target.closest('[data-pop-anchor="open"]')) closePopover();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') closePopover(); });

export function popover(anchor, content, {width, align = 'left', offset = 4} = {}) {
  closePopover();
  const pop = h('div', {class: 'popover'}, content);
  if (width) pop.style.width = width + 'px';
  document.body.append(pop);
  const r = anchor.getBoundingClientRect();
  const pw = pop.offsetWidth, ph = pop.offsetHeight;
  let left = align === 'right' ? r.right - pw : r.left;
  left = Math.max(8, Math.min(left, innerWidth - pw - 8));
  let top = r.bottom + offset;
  if (top + ph > innerHeight - 8) top = Math.max(8, r.top - ph - offset);
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
  openPop = pop;
  return pop;
}

// items: {label, icon, onClick, checked, danger, hint, divider, header, node}
export function menu(anchor, items, opts = {}) {
  const list = h('div', {class: 'menu'});
  for (const it of items) {
    if (it.divider) { list.append(h('div', {class: 'menu-div'})); continue; }
    if (it.header) { list.append(h('div', {class: 'menu-header'}, it.header)); continue; }
    list.append(h('div', {class: 'menu-item' + (it.danger ? ' danger' : ''), role: 'menuitem',
      onclick: () => { closePopover(); it.onClick?.(); }},
      it.icon ? icon(it.icon) : null,
      it.node || h('span', {class: 'menu-label'}, it.label),
      it.hint ? h('span', {class: 'menu-hint'}, it.hint) : null,
      it.checked ? icon('check', 'menu-check') : null));
  }
  return popover(anchor, list, opts);
}

// Notion select editor: search box, options rendered as tags, optional "创建".
export function selectMenu(anchor, {options, value, onPick, onCreate, onClear, color = colorFor, placeholder = '搜索'}) {
  const input = h('input', {class: 'menu-search', placeholder});
  const list = h('div', {class: 'menu-options'});
  const draw = () => {
    clear(list);
    const q = input.value.trim().toLowerCase();
    const shown = options.filter(o => !q || o.label.toLowerCase().includes(q));
    for (const o of shown) {
      list.append(h('div', {class: 'menu-item', onclick: () => { closePopover(); onPick(o.value, o); }},
        o.tag || tag(o.label, typeof color === 'function' ? color(o.label) : color),
        String(o.value) === String(value) ? icon('check', 'menu-check') : null));
    }
    if (onCreate && q && !options.some(o => o.label.toLowerCase() === q)) {
      list.append(h('div', {class: 'menu-item', onclick: () => { closePopover(); onCreate(input.value.trim()); }},
        h('span', {class: 'menu-label'}, '创建'), tag(input.value.trim(), colorFor(input.value.trim()))));
    }
    if (!list.firstChild) list.append(h('div', {class: 'menu-empty'}, '无匹配'));
  };
  input.addEventListener('input', draw);
  input.addEventListener('keydown', e => { if (e.key === 'Enter') list.querySelector('.menu-item')?.click(); });
  draw();
  const body = h('div', {class: 'menu'}, h('div', {class: 'menu-search-wrap'}, input), list,
    onClear && value ? [h('div', {class: 'menu-div'}), h('div', {class: 'menu-item', onclick: () => { closePopover(); onClear(); }}, icon('x'), h('span', {class: 'menu-label'}, '清除'))] : null);
  popover(anchor, body, {width: 260});
  input.focus();
}

// ---------- dialog ----------
export function confirmDialog({text, ok = '删除', cancel = '取消', danger = true}) {
  return new Promise(resolve => {
    const done = v => { overlay.remove(); document.removeEventListener('keydown', onKey); resolve(v); };
    const onKey = e => { if (e.key === 'Escape') done(false); if (e.key === 'Enter') done(true); };
    const overlay = h('div', {class: 'overlay', onmousedown: e => { if (e.target === overlay) done(false); }},
      h('div', {class: 'dialog', role: 'dialog'},
        h('div', {class: 'dialog-text'}, text),
        h('button', {class: 'btn btn-block ' + (danger ? 'btn-danger' : 'btn-blue'), onclick: () => done(true)}, ok),
        h('button', {class: 'btn btn-block', onclick: () => done(false)}, cancel)));
    document.body.append(overlay);
    document.addEventListener('keydown', onKey);
    overlay.querySelector('.btn').focus();
  });
}

// ---------- blocks ----------
export function callout(ic, ...content) {
  return h('div', {class: 'callout'}, h('div', {class: 'callout-icon'}, icon(ic)), h('div', {class: 'callout-body'}, content));
}
export function pageTitle(text, extra) {
  return h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, text), extra || null);
}
export function heading(text, level = 2, extra) {
  return h('div', {class: `heading h${level}`}, h('span', null, text), extra || null);
}
export function toggleBlock(title, build, open = false) {
  const body = h('div', {class: 'toggle-body'});
  let built = false;
  const wrap = h('div', {class: 'toggle' + (open ? ' open' : '')});
  const head = h('div', {class: 'toggle-head', onclick: () => {
    wrap.classList.toggle('open');
    if (!built) { built = true; build(body); }
  }}, h('span', {class: 'toggle-tri'}, icon('chevron-right')), h('span', null, title));
  if (open) { built = true; build(body); }
  wrap.append(head, body);
  return wrap;
}

// Property block: rows of {icon, name, value(node|string), onClick}
export function props(rows) {
  return h('div', {class: 'props'}, rows.filter(Boolean).map(r =>
    h('div', {class: 'prop'},
      h('div', {class: 'prop-name'}, icon(r.icon || 'text'), h('span', null, r.name)),
      h('div', {class: 'prop-value' + (r.onClick ? ' editable' : ''), onclick: r.onClick ? e => r.onClick(e.currentTarget) : null},
        r.value === null || r.value === undefined || r.value === '' ? empty() : r.value))));
}

// Inline editable text value (property row or block).
export function editableText(value, onSave, {multiline = false, placeholder = '空'} = {}) {
  const view = h('span', {class: value ? '' : 'empty-val'}, value || placeholder);
  const wrap = h('div', {class: 'inline-edit'}, view);
  wrap.addEventListener('click', () => {
    if (wrap.querySelector('textarea,input')) return;
    const field = h(multiline ? 'textarea' : 'input', {class: 'field', value: value || ''});
    if (multiline) field.rows = 3;
    const finish = async save => {
      const v = field.value.trim();
      if (save && v !== (value || '')) {
        try { await onSave(v); value = v; } catch (e) { toastError(e); }
      }
      view.textContent = value || placeholder;
      view.className = value ? '' : 'empty-val';
      field.replaceWith(view);
    };
    field.addEventListener('keydown', e => {
      if (e.key === 'Enter' && (!multiline || e.metaKey || e.ctrlKey)) { e.preventDefault(); field.blur(); }
      if (e.key === 'Escape') { field.dataset.cancel = '1'; field.blur(); }
    });
    field.addEventListener('blur', () => finish(!field.dataset.cancel));
    view.replaceWith(field);
    field.focus();
  });
  return wrap;
}

export function field(labelText, input) {
  return h('label', {class: 'form-row'}, h('span', {class: 'form-label'}, labelText), input);
}
export function input(attrs = {}) { return h('input', {class: 'field', ...attrs}); }
export function textarea(attrs = {}) { return h('textarea', {class: 'field', rows: 4, ...attrs}); }

export function checkbox(checked, onChange) {
  const box = h('span', {class: 'cb' + (checked ? ' on' : ''), role: 'checkbox', 'aria-checked': String(!!checked), tabindex: 0}, icon('check'));
  box.addEventListener('click', e => { e.stopPropagation(); const on = !box.classList.contains('on'); box.classList.toggle('on', on); box.setAttribute('aria-checked', String(on)); onChange(on); });
  return box;
}

export function emptyState(text) { return h('div', {class: 'empty-state'}, text); }
export function errorState(e) { return h('div', {class: 'empty-state error'}, icon('alert'), h('span', null, e?.message || String(e))); }
export function loadingState() { return h('div', {class: 'empty-state'}, spinner()); }
