// Boot: read /api/me, draw the sidebar for the portal, route by location.hash.
import {h, clear, icon, popover, closePopover, errorState, loadingState} from './ui.js';
import {state, loadMe, onMe} from './state.js';
import {setTop} from './layout.js';
import {closePeek} from './peek.js';

const STUDENT = [
  {key: 'import', label: '导入', icon: 'import', load: () => import('./import.js')},
  {key: 'pending', label: '待确认', icon: 'inbox', count: c => c.pending_cards, load: () => import('./pending.js')},
  {key: 'review', label: '复习', icon: 'review', count: c => c.due_cards, load: () => import('./review.js')},
  {gap: true},
  {key: 'cards', label: '卡片', icon: 'cards', load: () => import('./cards.js')},
  {key: 'conversations', label: '会话库', icon: 'chat', load: () => import('./conversations.js')},
  {key: 'group', label: '班级', icon: 'users', badge: c => c.new_notices, load: () => import('./group.js')},
  {gap: true},
  {key: 'stats', label: '统计', icon: 'chart', load: () => import('./stats.js')},
  {key: 'sql', label: 'SQL 查询', icon: 'database', load: () => import('./sql.js')},
];
const HIDDEN_STUDENT = [
  {key: 'conversation', parent: 'conversations', load: () => import('./conversations.js'), fn: 'renderFull'},
];
const TEACHER = [
  {key: 'summary', label: '汇总', icon: 'layout', load: () => import('./teacher.js'), fn: 'renderSummary'},
  {key: 'questions', label: '全班提问', icon: 'chat', load: () => import('./teacher.js'), fn: 'renderQuestions'},
  {key: 'uploads', label: '学生上传', icon: 'upload', badge: c => c.new_uploads, load: () => import('./teacher.js'), fn: 'renderUploads'},
  {key: 'notices', label: '下发记录', icon: 'send', load: () => import('./teacher.js'), fn: 'renderNotices'},
  {key: 'members', label: '成员', icon: 'users', load: () => import('./teacher.js'), fn: 'renderMembers'},
];

const routes = () => state.me?.portal === 'teacher' ? TEACHER : STUDENT;

export function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const [path, query] = raw.split('?');
  const [key, ...rest] = path.split('/');
  return {key, args: rest, params: Object.fromEntries(new URLSearchParams(query || ''))};
}

function drawSidebar() {
  const me = state.me;
  const side = document.getElementById('sidebar');
  clear(side);
  const demo = me.demo;
  const currentRole = demo?.roles?.find(r => r.slug === demo.current);
  const name = currentRole?.name || me.name || 'StudyVault';
  const sw = h('button', {class: 'ws' + (demo ? '' : ' static')},
    h('span', {class: 'ws-avatar'}, name.slice(-1)),
    h('span', {class: 'ws-name'}, name),
    demo ? icon('chevrons-updown', 'ws-chev') : null);
  if (demo) {
    sw.dataset.popAnchor = 'closed';
    sw.onclick = () => {
      if (document.querySelector('.popover .ws-menu')) { closePopover(); return; }
      const list = h('div', {class: 'menu ws-menu'},
        h('div', {class: 'menu-header'}, 'StudyVault'),
        demo.roles.map(r => h('div', {class: 'menu-item ws-item', onclick: () => {
          document.cookie = `sv_role=${encodeURIComponent(r.slug)}; path=/`;
          location.reload();
        }}, h('span', {class: 'ws-avatar sm'}, r.name.slice(-1)), h('span', {class: 'menu-label'}, r.name),
        r.slug === demo.current ? icon('check', 'menu-check') : null)));
      popover(sw, list, {width: 240, offset: 2});
    };
  }
  side.append(h('div', {class: 'side-top'}, sw));
  const nav = h('nav', {class: 'side-nav'});
  const cur = parseHash().key;
  const curRoute = [...routes(), ...HIDDEN_STUDENT].find(r => r.key === cur);
  const activeKey = curRoute?.parent || cur;
  for (const r of routes()) {
    if (r.gap) { nav.append(h('div', {class: 'side-gap'})); continue; }
    const c = me.counts || {};
    const count = r.count?.(c);
    const badge = r.badge?.(c);
    nav.append(h('a', {class: 'side-item' + (r.key === activeKey ? ' active' : ''), href: '#/' + r.key},
      icon(r.icon), h('span', {class: 'side-label'}, r.label),
      badge ? h('span', {class: 'side-badge'}, String(badge)) : count ? h('span', {class: 'side-count'}, String(count)) : null));
  }
  side.append(nav);
  const foot = h('div', {class: 'side-foot'});
  if (me.portal !== 'teacher') {
    foot.append(h('div', {class: 'side-meta', title: '分析用的模型'}, icon('sparkle'),
      h('span', null, me.llm?.enabled ? (me.llm.model || '模型') : '本机规则')));
  }
  if (me.group) foot.append(h('div', {class: 'side-meta'}, icon('users'), h('span', null, me.group.group_name)));
  if (foot.childElementCount) side.append(foot);
}

let cleanup = null;
async function route() {
  closePopover();
  closePeek();
  const {key, args, params} = parseHash();
  const list = [...routes(), ...(state.me.portal === 'teacher' ? [] : HIDDEN_STUDENT)].filter(r => !r.gap);
  const r = list.find(x => x.key === key);
  if (!r) { location.replace('#/' + list[0].key); return; }
  drawSidebar();
  const root = document.getElementById('view');
  if (typeof cleanup === 'function') { try { cleanup(); } catch {} }
  cleanup = null;
  const token = route.token = Symbol();
  try {
    const mod = await r.load();
    if (token !== route.token) return;
    cleanup = await mod[r.fn || 'render'](root, {args, params});
  } catch (e) {
    console.error(e);
    clear(root);
    root.append(h('div', {class: 'page'}, errorState(e)));
  }
}

async function boot() {
  const root = document.getElementById('view');
  root.append(h('div', {class: 'page'}, loadingState()));
  try { await loadMe(); }
  catch (e) {
    setTop([{label: 'StudyVault'}]);
    clear(root);
    root.append(h('div', {class: 'page'}, errorState(e)));
    return;
  }
  document.body.dataset.portal = state.me.portal;
  onMe(() => drawSidebar());
  window.addEventListener('hashchange', route);
  route();
}

boot();
