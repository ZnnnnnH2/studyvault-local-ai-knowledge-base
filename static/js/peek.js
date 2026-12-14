// Side peek panel on the right, like opening a database row.
import {h, clear, icon, iconButton, menu} from './ui.js';

let current = null;

export function closePeek() {
  const el = document.getElementById('peek');
  if (!current) return;
  const c = current;
  current = null;
  el.classList.remove('open');
  el.hidden = true;
  clear(el);
  document.querySelectorAll('.dbtable tr.peeked').forEach(tr => tr.classList.remove('peeked'));
  c.onClose?.();
}

// build(page) fills the page element; may be async. expand: hash to open as full page.
export function openPeek({build, expand, menuItems, onClose, key}) {
  const el = document.getElementById('peek');
  if (current) { const c = current; current = null; c.onClose?.(); }
  clear(el);
  const page = h('div', {class: 'peek-page'});
  const head = h('div', {class: 'peek-head'},
    h('div', {class: 'peek-head-left'},
      iconButton('chevrons-right', '关闭', closePeek),
      expand ? iconButton('expand', '整页打开', () => { closePeek(); location.hash = expand; }) : null),
    h('div', {class: 'peek-head-right'},
      menuItems ? (() => { const b = iconButton('more', '更多', () => menu(b, menuItems(), {align: 'right', width: 220})); return b; })() : null));
  const scroll = h('div', {class: 'peek-scroll'}, page);
  el.append(head, scroll);
  el.hidden = false;
  requestAnimationFrame(() => el.classList.add('open'));
  current = {onClose, key};
  document.querySelectorAll('.dbtable tr.peeked').forEach(tr => tr.classList.remove('peeked'));
  if (key !== undefined) document.querySelector(`.dbtable tr[data-key="${CSS.escape(String(key))}"]`)?.classList.add('peeked');
  const result = build(page, {close: closePeek, scroll});
  return {page, close: closePeek, result};
}

export const peekOpen = () => !!current;

document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && current && !document.querySelector('.popover,.overlay')) closePeek();
});
document.addEventListener('mousedown', e => {
  if (!current) return;
  if (e.target.closest('#peek,.popover,.overlay,.toast,.dbtable tbody tr,.sidebar')) return;
  if (e.target.closest('#scroller')) closePeek();
});
