// 班级 (student): join, upload cards with preview, notice inbox (errata / supplements).
import {h, clear, icon, tag, nameTag, outcomeTag, button, busy, toast, toastError, confirmDialog, fmtTime, truncate, props, empty,
  pageTitle, callout, heading, input, field, checkbox, loadingState, errorState, emptyState, iconButton, menu} from './ui.js';
import {get, post, del} from './api.js';
import {setTop, page} from './layout.js';
import {DbView} from './db.js';
import {openPeek, closePeek} from './peek.js';
import {renderMarkdown, highlight} from './render.js';
import {state, refreshMe, courses, pointsOf} from './state.js';
import {openCardPeek, cardTitle} from './cardpeek.js';
import {OUTCOME} from './ui.js';

export const KIND = {erratum: ['勘误', 'red'], supplement: ['补充', 'blue']};
export const kindTag = k => tag(...(KIND[k] || [k, 'gray']));
const NOTICE_STATE = {new: ['未处理', 'yellow'], applied: ['已处理', 'green'], undone: ['已撤销', 'gray'], no_match: ['无对应卡片', 'default']};

export async function render(root, {params}) {
  setTop([{label: '班级', icon: 'users'}]);
  const el = page(root, {wide: true});
  el.append(loadingState());
  let g;
  try { g = await get('/api/group'); }
  catch (e) { clear(el); el.append(errorState(e)); return; }
  clear(el);
  if (!g) return joinForm(el);

  const more = iconButton('more', '更多', () => menu(more, [{label: '退出班级', icon: 'logout', danger: true, onClick: async () => {
    if (!await confirmDialog({text: `退出「${g.group_name}」？本机的卡片不受影响，之后收不到下发。`, ok: '退出'})) return;
    try { await del('/api/group'); refreshMe(); render(root, {params}); } catch (e) { toastError(e); }
  }}], {align: 'right'}));
  setTop([{label: '班级', icon: 'users', href: '#/group'}, {label: g.group_name}], [more]);
  el.append(pageTitle(g.group_name));
  el.append(props([
    {icon: 'person', name: '昵称', value: g.alias},
    {icon: 'link', name: '服务地址', value: h('span', {class: 'muted'}, g.server_url || '')},
    {icon: 'calendar', name: '加入时间', value: fmtTime(g.joined_at)},
  ]));

  const tab = params.tab === 'notices' ? 'notices' : (params.tab === 'upload' ? 'upload' : ((state.me?.counts?.new_notices) ? 'notices' : 'upload'));
  const holder = h('div', {class: 'mt16'});
  el.append(holder);
  if (tab === 'notices') noticesView(holder);
  else uploadView(holder);
}

function tabsSwitch(active) {
  return [
    {key: 'upload', label: '上传', icon: 'upload'},
    {key: 'notices', label: '下发', icon: 'send', count: state.me?.counts?.new_notices || ''},
  ].map(t => ({...t, key: t.key}));
}

function joinForm(el) {
  el.append(pageTitle('班级'));
  const code = input({autocomplete: 'off'});
  const alias = input({value: state.me?.name || ''});
  const server = input({placeholder: 'http://127.0.0.1:8766'});
  const err = h('div', {class: 'form-error'});
  const go = button('加入', {kind: 'blue', type: 'submit'});
  const form = h('form', {class: 'form'}, field('邀请码', code), field('昵称', alias), field('服务地址', server), err, h('div', {class: 'form-actions'}, go));
  form.onsubmit = e => {
    e.preventDefault();
    err.textContent = '';
    if (!code.value.trim()) { code.focus(); return; }
    busy(go, async () => {
      try {
        await post('/api/group/join', {invite_code: code.value.trim(), alias: alias.value.trim(), server_url: server.value.trim() || undefined});
        await refreshMe();
        location.hash = '#/group';
        dispatchEvent(new HashChangeEvent('hashchange'));
      } catch (ex) { err.textContent = ex.message; }
    });
  };
  el.append(form);
  code.focus();
}

// ---------- upload ----------
function uploadView(holder) {
  const view = new DbView({
    tabs: tabsSwitch(),
    tab: 'upload',
    selectable: true,
    filters: [
      {key: 'uploaded', label: '上传', icon: 'upload', options: async () => [{value: '0', label: '未上传', color: 'gray'}, {value: '1', label: '已上传', color: 'blue'}],
        valueLabel: v => v === '1' ? '已上传' : '未上传'},
      {key: 'outcome', label: '结果', icon: 'select', options: async () => Object.entries(OUTCOME).map(([k, [l, c]]) => ({value: k, label: l, color: c})), valueLabel: v => OUTCOME[v]?.[0] || v},
      {key: 'course_id', label: '课程', icon: 'book', options: async () => (await courses()).map(c => ({value: c.course_id, label: c.course_name}))},
      {key: 'point_id', label: '知识点', icon: 'target', dependsOn: 'course_id', options: async f => pointsOf(await courses(), f.course_id).map(p => ({value: p.point_id, label: p.point_name}))},
    ],
    initialFilters: {uploaded: '0'},
    columns: [
      {key: 'front', title: '提问', icon: 'text', width: 360, primary: true, sort: r => r.front, render: r => cardTitle(r)},
      {key: 'outcome', title: '结果', icon: 'select', width: 104, sort: r => r.outcome, render: r => outcomeTag(r.outcome)},
      {key: 'stuck', title: '卡在哪', icon: 'text', width: 240, render: r => r.stuck ? truncate(r.stuck, 60) : ''},
      {key: 'point', title: '知识点', icon: 'target', width: 150, sort: r => r.point_name, render: r => nameTag(r.point_name)},
      {key: 'uploaded_at', title: '上传时间', icon: 'upload', width: 140, sort: r => r.uploaded_at, render: r => r.uploaded_at ? h('span', {class: 'muted'}, fmtTime(r.uploaded_at)) : ''},
    ],
    rowKey: r => r.card_id,
    bulkActions: [
      {label: '预览上传', icon: 'eyeoff', onClick: ids => openPreview(ids, view)},
      {label: '撤回上传', icon: 'undo', danger: true, onClick: (ids, rows, btn) => withdraw(rows, btn, view)},
    ],
    newButton: {label: '预览上传', onClick: (btn, v) => {
      if (!v.selected.size) { toast('先勾选卡片'); return; }
      openPreview([...v.selected], v);
    }},
    emptyText: '暂无可上传的卡片',
    fetch: ({filters, q, page, size}) => get('/api/cards', {status: 'active', q, page, size, ...filters}),
    onOpen: r => openCardPeek(r, {onChange: c => view.updateRow(c)}),
  });
  patchTabs(view, holder);
  holder.append(view.el);
  view.load();
}

function patchTabs(view, holder) {
  // Tabs switch between upload and notices inside the same page.
  view.drawTabs = function () {
    const tabs = clear(this.tabsEl);
    for (const t of tabsSwitch()) {
      tabs.append(h('button', {class: 'dbtab' + (t.key === this.tab ? ' active' : ''), onclick: () => {
        if (t.key === this.tab) return;
        closePeek();
        clear(holder);
        history.replaceState(null, '', `#/group?tab=${t.key}`);
        t.key === 'upload' ? uploadView(holder) : noticesView(holder);
      }}, icon(t.icon), h('span', null, t.label), t.count ? h('span', {class: 'side-badge', style: {marginLeft: '2px'}}, String(t.count)) : null));
    }
  };
  view.drawTabs();
}

async function withdraw(rows, btn, view) {
  const uploaded = rows.filter(r => r.uploaded_at);
  if (!uploaded.length) { toast('所选卡片都没有上传过'); return; }
  if (!await confirmDialog({text: `撤回 ${uploaded.length} 张卡片的上传？老师那边会删掉这些卡，已经下发的勘误和补充不受影响。`, ok: '撤回'})) return;
  busy(btn, async () => {
    try {
      const r = await post('/api/group/upload/withdraw', {card_ids: uploaded.map(r => r.card_id)});
      toast(`已撤回 ${r?.withdrawn ?? uploaded.length} 张`);
      view.selected.clear();
      view.reload();
    } catch (e) { toastError(e); }
  });
}

function openPreview(ids, view) {
  openPeek({build: async pg => {
    pg.append(h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, '上传预览')), loadingState());
    let res;
    try { res = await post('/api/group/upload/preview', {card_ids: ids}); }
    catch (e) { pg.lastChild.replaceWith(errorState(e)); return; }
    pg.lastChild.remove();
    const items = res.items || [];
    const hiddenN = items.filter(i => i.hidden?.length).length;
    const send = button(`上传 ${items.length} 张`, {kind: 'blue', icon: 'upload'});
    send.onclick = () => busy(send, async () => {
      try {
        const r = await post('/api/group/upload', {card_ids: ids});
        toast(`已上传 ${r?.uploaded ?? items.length} 张`);
        closePeek();
        view.selected.clear();
        view.reload();
      } catch (e) { toastError(e); }
    });
    pg.append(props([
      {icon: 'number', name: '卡片', value: String(items.length)},
      {icon: 'eyeoff', name: '已隐藏', value: hiddenN ? `${hiddenN} 张含隐藏内容` : '无'},
    ]), h('div', {class: 'peek-actions'}, send, button('取消', {onClick: closePeek})));
    for (const it of items) {
      pg.append(h('div', {class: 'preview-item'},
        h('div', {class: 'preview-head'}, h('span', {class: 'preview-key'}, it.card_key), it.course ? nameTag(it.course) : null, it.point ? nameTag(it.point) : null, outcomeTag(it.outcome),
          ...(it.hidden || []).map(x => h('span', {class: 'tag c-red hidden-tag'}, icon('eyeoff'), `已隐藏：${x}`))),
        h('div', {class: 'preview-label'}, '提问'), h('div', {class: 'preview-text'}, it.question || ''),
        h('div', {class: 'preview-label'}, 'AI 回答'), h('div', {class: 'preview-text'}, it.answer || ''),
        it.stuck ? [h('div', {class: 'preview-label'}, '卡在哪'), h('div', {class: 'preview-text'}, it.stuck)] : null));
    }
  }});
}

// ---------- notices ----------
function noticesView(holder) {
  const view = new DbView({
    tabs: tabsSwitch(),
    tab: 'notices',
    search: false,
    columns: [
      {key: 'kind', title: '类型', icon: 'select', width: 84, sort: r => r.kind, render: r => kindTag(r.kind)},
      {key: 'claim', title: '内容', icon: 'text', width: 330, primary: true, render: r => r.kind === 'erratum' ? (r.wrong_claim || r.body) : (r.front || r.body)},
      {key: 'point', title: '知识点', icon: 'target', width: 150, sort: r => r.point, render: r => nameTag(r.point)},
      {key: 'author', title: '老师', icon: 'person', width: 100, render: r => r.author || ''},
      {key: 'state', title: '状态', icon: 'select', width: 120, sort: r => r.state, render: r => tag(...(NOTICE_STATE[r.state] || [r.state, 'gray']))},
      {key: 'cards_changed', title: '改卡', icon: 'number', width: 72, align: 'right', render: r => r.cards_changed ?? ''},
      {key: 'created_at', title: '时间', icon: 'clock', width: 140, sort: r => r.created_at, render: r => h('span', {class: 'muted'}, fmtTime(r.created_at))},
    ],
    rowKey: r => r.notice_key,
    emptyText: '暂无下发',
    fetch: async () => { const r = await get('/api/group/notices'); refreshMe().then(() => view.drawTabs()); return r; },
    onOpen: r => openNotice(r, view),
  });
  patchTabs(view, holder);
  holder.append(view.el);
  view.load();
}

function openNotice(n, view) {
  openPeek({key: n.notice_key, build: pg => drawNotice(pg, n, view)});
}

async function drawNotice(pg, n, view) {
  clear(pg);
  const isErr = n.kind === 'erratum';
  pg.append(h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, isErr ? truncate(n.wrong_claim || '勘误', 60) : truncate(n.front || '补充', 60))));
  pg.append(props([
    {icon: 'select', name: '类型', value: kindTag(n.kind)},
    {icon: 'book', name: '课程', value: nameTag(n.course)},
    {icon: 'target', name: '知识点', value: nameTag(n.point)},
    {icon: 'person', name: '老师', value: n.author},
    {icon: 'clock', name: '时间', value: fmtTime(n.created_at)},
    {icon: 'select', name: '状态', value: tag(...(NOTICE_STATE[n.state] || [n.state, 'gray']))},
    n.cards_changed ? {icon: 'number', name: '改卡', value: String(n.cards_changed)} : null,
  ]));
  if (isErr) {
    const wrong = callout('alert', h('div', {class: 'callout-meta'}, 'AI 的说法'), h('div', {class: 'notice-claim'}, n.wrong_claim || ''));
    wrong.classList.add('red');
    pg.append(wrong, h('div', {class: 'heading h4'}, h('span', null, '正确说法')), renderMarkdown(n.body));
    if (n.basis) pg.append(h('div', {class: 'heading h4'}, h('span', null, '依据')), renderMarkdown(n.basis));
  } else if (n.state === 'applied') {
    pg.append(h('div', {class: 'heading h4'}, h('span', null, '提问')), renderMarkdown(n.front), h('div', {class: 'heading h4'}, h('span', null, '讲解')), renderMarkdown(n.body));
  }
  const area = h('div', {class: 'mt16'}, loadingState());
  if (isErr || n.state === 'applied') pg.append(h('div', {class: 'divider mt24'}));
  pg.append(area);

  const after = async () => { const res = await get('/api/group/notices'); const fresh = (res.items || []).find(x => x.notice_key === n.notice_key); if (fresh) { Object.assign(n, fresh); view.updateRow({...fresh}); } refreshMe().then(() => view.drawTabs()); drawNotice(pg, n, view); };

  if (n.state === 'applied' && isErr) {
    // Show changed cards with undo.
    clear(area);
    area.append(heading('已改的卡片', 3));
    try {
      const res = await get('/api/cards', {outcome: 'ai_wrong', size: 100});
      const changed = (res.items || []).filter(c => c.change && (c.change.notice_key === n.notice_key || c.notice_key === n.notice_key));
      if (!changed.length) area.append(h('div', {class: 'faint', style: {fontSize: '14px'}}, '暂无'));
      for (const c of changed) {
        const undo = button('撤销', {icon: 'undo', size: 'sm'});
        undo.onclick = () => busy(undo, async () => {
          if (!await confirmDialog({text: '这张卡恢复成勘误前的内容，老师的纠错批注也会删掉。', ok: '撤销'})) return;
          try { await post(`/api/group/changes/${c.change.change_id}/undo`); toast('已撤销'); after(); } catch (e) { toastError(e); }
        });
        area.append(h('div', {class: 'match'}, h('div', {class: 'match-body'},
          h('div', {class: 'match-front'}, h('a', {href: 'javascript:void 0', onclick: () => openCardPeek(c)}, cardTitle(c))),
          h('div', {class: 'match-meta'}, nameTag(c.point_name), h('span', null, `改于 ${fmtTime(c.change.applied_at)}`))), undo));
      }
    } catch (e) { area.append(errorState(e)); }
    return;
  }
  if (n.state === 'applied' && !isErr) { clear(area); area.append(callout('check', '已加入复习')); return; }

  let pv;
  try { pv = await post(`/api/group/notices/${encodeURIComponent(n.notice_key)}/preview`); }
  catch (e) { clear(area); area.append(errorState(e)); return; }
  clear(area);
  if (isErr) {
    const matches = pv.matches || [];
    area.append(heading(`匹配的卡片（${matches.length}）`, 3));
    if (!matches.length) {
      area.append(emptyState('本机没有对应的卡片'));
      const mark = button('标记为已处理', {});
      mark.onclick = () => busy(mark, async () => { try { await post(`/api/group/notices/${encodeURIComponent(n.notice_key)}/apply`, {card_ids: []}); after(); } catch (e) { toastError(e); } });
      area.append(h('div', {class: 'row'}, mark));
      return;
    }
    const chosen = new Set(matches.map(m => m.card.card_id));
    const apply = button('应用', {kind: 'blue', icon: 'check'});
    const drawApply = () => { apply.lastChild.textContent = `应用到 ${chosen.size} 张卡片`; apply.disabled = !chosen.size; };
    for (const m of matches) {
      const back = String(m.card.back || '').replace(/[#*_`>]/g, '').replace(/\s+/g, ' ').trim();
      const sent = h('div', {class: 'match-sentence'});
      const at = m.sentence ? back.indexOf(m.sentence) : -1;
      if (at >= 0) {
        const from = Math.max(0, at - 60), to = Math.min(back.length, at + m.sentence.length + 60);
        sent.append(from ? '…' : '', back.slice(from, at), h('mark', null, m.sentence), back.slice(at + m.sentence.length, to), to < back.length ? '…' : '');
      } else if (m.sentence) sent.append(h('mark', null, m.sentence));
      area.append(h('div', {class: 'match'},
        checkbox(true, on => { on ? chosen.add(m.card.card_id) : chosen.delete(m.card.card_id); drawApply(); }),
        h('div', {class: 'match-body'},
          h('div', {class: 'match-front'}, h('a', {href: 'javascript:void 0', onclick: () => openCardPeek(m.card)}, cardTitle(m.card))),
          sent,
          h('div', {class: 'match-meta'}, nameTag(m.card.point_name), outcomeTag(m.card.outcome), m.score != null ? h('span', null, `相似度 ${Math.round(m.score * 100)}%`) : null))));
    }
    drawApply();
    apply.onclick = () => busy(apply, async () => {
      try {
        const r = await post(`/api/group/notices/${encodeURIComponent(n.notice_key)}/apply`, {card_ids: [...chosen]});
        toast(`已改 ${r?.changed ?? chosen.size} 张卡片`);
        after();
      } catch (e) { toastError(e); }
    });
    area.append(h('div', {class: 'row mt12'}, apply), h('div', {class: 'faint mt8', style: {fontSize: '13px'}}, '应用后卡片回答改成正确说法，结果改为 AI 答错，重新排进复习；可以撤销。'));
  } else {
    const c = pv.card || {};
    area.append(h('div', {class: 'review-face'},
      h('div', {class: 'review-meta', style: {margin: '0 0 10px'}}, nameTag(c.course), nameTag(c.point)),
      h('div', {class: 'face-label'}, '正面'), renderMarkdown(c.front),
      h('div', {class: 'face-label mt16'}, '背面'), renderMarkdown(c.back)));
    const add = button('加入复习', {kind: 'blue', icon: 'plus'});
    add.onclick = () => busy(add, async () => {
      try { await post(`/api/group/notices/${encodeURIComponent(n.notice_key)}/apply`); toast('已加入复习'); after(); }
      catch (e) { toastError(e); }
    });
    area.append(h('div', {class: 'row mt12'}, add));
  }
}
