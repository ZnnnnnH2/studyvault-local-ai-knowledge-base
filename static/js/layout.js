// Top bar (breadcrumbs + actions) and page container.
import {h, clear, icon} from './ui.js';

export function setTop(crumbs, actions = []) {
  const bar = document.getElementById('topbar');
  clear(bar);
  const left = h('nav', {class: 'crumbs', 'aria-label': '路径'});
  crumbs.forEach((c, i) => {
    if (i) left.append(h('span', {class: 'crumb-sep'}, '/'));
    const node = h(c.href ? 'a' : 'span', {class: 'crumb', href: c.href}, c.icon ? icon(c.icon) : null, h('span', {class: 'crumb-text'}, c.label));
    left.append(node);
  });
  bar.append(left, h('div', {class: 'top-actions'}, actions.filter(Boolean)));
}

export function page(root, {wide = false} = {}) {
  clear(root);
  const el = h('div', {class: 'page' + (wide ? ' wide' : '')});
  root.append(el);
  document.getElementById('scroller').scrollTop = 0;
  return el;
}

export const topLink = (label, href, ic) => h('a', {class: 'top-btn', href, download: ''}, ic ? icon(ic) : null, h('span', null, label));
export const topButton = (label, onClick, ic) => h('button', {class: 'top-btn', onclick: onClick}, ic ? icon(ic) : null, h('span', null, label));
