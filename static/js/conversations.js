// 会话库: conversation table + reader (side peek or full page).
import {h, clear, icon, tag, nameTag, colorFor, empty, props, fmtTime, truncate, toast, toastError, confirmDialog, busy, button,
  iconButton, menu, popover, closePopover, pageTitle, loadingState, errorState, outcomeTag, OUTCOME, spinner} from './ui.js';
import {get, post, patch, del} from './api.js';
import {setTop, page} from './layout.js';
import {DbView} from './db.js';
import {openPeek} from './peek.js';
import {renderMarkdown, highlight} from './render.js';
import {courses, pointsOf, refreshMe} from './state.js';
import {courseValue, pointValue, pickCourse, pickPoint} from './fields.js';
import {openCardPeek, cardTitle} from './cardpeek.js';

export async function render(root, {params}) {
  setTop([{label: '会话库', icon: 'chat'}]);
  const el = page(root, {wide: true});
  el.append(pageTitle('会话库'));
  const initial = {};
  for (const k of ['course_id', 'point_id', 'tag_id', 'platform']) if (params[k]) initial[k] = params[k];

  const view = new DbView({
    tabs: [
      {key: '', label: '全部', icon: 'table'},
      {key: '0', label: '未分析', icon: 'sparkle'},
      {key: '1', label: '已分析', icon: 'check'},
    ],
    tab: params.analyzed ?? '',
    initialFilters: initial,
    filters: [
      {key: 'course_id', label: '课程', icon: 'book', options: async () => (await courses()).map(c => ({value: c.course_id, label: c.course_name}))},
      {key: 'point_id', label: '知识点', icon: 'target', dependsOn: 'course_id',
        options: async f => pointsOf(await courses(), f.course_id).map(p => ({value: p.point_id, label: p.point_name}))},
      {key: 'tag_id', label: '标签', icon: 'tag', options: async () => (await get('/api/tags')).map(t => ({value: t.tag_id, label: t.tag_name}))},
      {key: 'platform', label: '平台', icon: 'monitor', options: async () => (await get('/api/sources')).map(s => ({value: s.platform, label: s.platform, color: 'gray'}))},
    ],
    columns: [
      {key: 'title', title: '标题', icon: 'text', width: 300, primary: true, sort: r => r.title, render: (r, v) => r.snippet
        ? h('div', null, r.title || '无标题', snippetNode(r.snippet, v.q)) : (r.title || '无标题')},
      {key: 'platform', title: '平台', icon: 'select', width: 96, sort: r => r.platform, render: r => r.platform ? tag(r.platform, 'gray') : ''},
      {key: 'point', title: '知识点', icon: 'target', width: 140, sort: r => r.point_name, render: r => nameTag(r.point_name)},
      {key: 'tags', title: '标签', icon: 'list', width: 192, render: r => h('div', {class: 'tags'}, (r.tags || []).map(t => tag(t.tag_name, colorFor(t.tag_name))))},
      {key: 'messages', title: '消息', icon: 'number', width: 72, align: 'right', sort: r => r.messages, render: r => r.messages ?? ''},
      {key: 'cards', title: '卡片', icon: 'number', width: 72, align: 'right', sort: r => r.cards, render: r => r.cards ?? ''},
      {key: 'started_at', title: '开始时间', icon: 'calendar', width: 136, sort: r => r.started_at, render: r => h('span', {class: 'muted'}, fmtTime(r.started_at, {time: false}))},
    ],
    rowKey: r => r.conversation_id,
    emptyText: '暂无会话',
    newButton: {label: '导入', onClick: () => { location.hash = '#/import'; }},
    fetch: ({tab, filters, q, page, size}) => get('/api/conversations', {analyzed: tab, q, page, size, ...filters}),
    onOpen: (r, v) => openPeek({
      key: r.conversation_id,
      expand: `#/conversation/${r.conversation_id}${v.q ? '?q=' + encodeURIComponent(v.q) : ''}`,
      build: pg => buildReader(pg, r.conversation_id, {mark: v.q, onChange: c => v.updateRow({...r, ...c})}),
    }),
  });
  el.append(view.el);
  view.load();
}

function snippetNode(snippet, q) {
  const s = h('span', {class: 'cell-snippet'}, String(snippet).replace(/\s+/g, ' '));
  if (q) highlight(s, q);
  return s;
}

export async function renderFull(root, {args, params}) {
  const id = args[0];
  setTop([{label: '会话库', icon: 'chat', href: '#/conversations'}, {label: '…'}]);
  const el = page(root);
  await buildReader(el, id, {mark: params.q, focus: params.m, full: true});
}

const SPEAKER = {user: '我', assistant: 'AI'};
const KIND = {note: ['笔记', 'gray'], question: ['疑问', 'blue'], correction: ['纠错', 'red']};

export async function buildReader(pg, id, {mark, focus, full, onChange} = {}) {
  clear(pg);
  pg.append(loadingState());
  let data;
  try { data = await get(`/api/conversations/${id}`); }
  catch (e) { clear(pg); pg.append(errorState(e)); return; }
  let conv = data.conversation;
  const cards = data.cards || [];
  if (full) setTop([{label: '会话库', icon: 'chat', href: '#/conversations'}, {label: conv.title || '无标题'}]);
  clear(pg);

  // Title (editable)
  const title = h('h1', {class: 'page-title', contenteditable: 'true', spellcheck: 'false', 'data-placeholder': '无标题'}, conv.title || '');
  title.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); title.blur(); } });
  title.addEventListener('blur', async () => {
    const t = title.textContent.trim();
    if (t === (conv.title || '')) return;
    try { conv = await patch(`/api/conversations/${id}`, {title: t}) || {...conv, title: t}; onChange?.(conv); }
    catch (e) { toastError(e); title.textContent = conv.title || ''; }
  });
  pg.append(h('div', {class: 'page-head'}, title));

  const propsBox = h('div');
  const save = async body => {
    try {
      const updated = await patch(`/api/conversations/${id}`, body);
      conv = updated && updated.conversation_id ? updated : {...conv, ...body};
      onChange?.(conv);
      drawProps();
    } catch (e) { toastError(e); }
  };
  const drawProps = () => {
    clear(propsBox);
    const analyzeBtn = conv.analyzed_at ? null : button('分析', {size: 'sm', icon: 'sparkle'});
    if (analyzeBtn) analyzeBtn.onclick = e => { e.stopPropagation(); busy(analyzeBtn, async () => {
      try {
        const res = await post('/api/analyze', {conversation_ids: [Number(id)]});
        const it = res.items?.[0];
        toast(it?.error ? `模型失败，已用本机规则：${it.error}` : `分析完成，${res.cards_added ?? 0} 张待确认`);
        refreshMe();
        buildReader(pg, id, {mark, focus, full, onChange});
      } catch (err) { toastError(err); }
    }); };
    propsBox.append(props([
      {icon: 'select', name: '平台', value: conv.platform ? tag(conv.platform, 'gray') : null},
      {icon: 'calendar', name: '开始时间', value: fmtTime(conv.started_at)},
      {icon: 'book', name: '课程', value: courseValue(conv), onClick: a => pickCourse(a, conv, save)},
      {icon: 'target', name: '知识点', value: pointValue(conv), onClick: a => pickPoint(a, conv, save)},
      {icon: 'list', name: '标签', value: tagsValue(), onClick: a => pickTags(a)},
      {icon: 'number', name: '消息', value: String(conv.messages ?? data.messages.length)},
      {icon: 'relation', name: '卡片', value: cards.length ? h('div', {class: 'tags wrap'}, cards.map(c =>
        h('a', {class: 'rel', href: 'javascript:void 0', onclick: e => { e.preventDefault(); openCardPeek(c); }}, icon('cards'), h('span', null, truncate(cardTitle(c), 24))))) : null},
      {icon: 'clock', name: '分析', value: conv.analyzed_at ? fmtTime(conv.analyzed_at) : h('div', {class: 'row'}, tag('未分析', 'default'), analyzeBtn)},
    ]));
  };
  const tagsValue = () => (conv.tags || []).length ? h('div', {class: 'tags wrap'}, conv.tags.map(t => {
    const x = h('span', {class: 'tag-x', title: '移除'}, icon('x'));
    x.onclick = async e => {
      e.stopPropagation();
      try { await del(`/api/conversations/${id}/tags/${t.tag_id}`); conv = {...conv, tags: conv.tags.filter(y => y.tag_id !== t.tag_id)}; onChange?.(conv); drawProps(); }
      catch (err) { toastError(err); }
    };
    return h('span', {class: `tag c-${colorFor(t.tag_name)}`}, t.tag_name, x);
  })) : null;
  const pickTags = async anchor => {
    let all = [];
    try { all = await get('/api/tags'); } catch {}
    const inp = h('input', {class: 'menu-search', placeholder: '添加标签'});
    const list = h('div', {class: 'menu-options'});
    const have = new Set((conv.tags || []).map(t => t.tag_name));
    const add = async name => {
      name = name.trim();
      if (!name || have.has(name)) return;
      try {
        const t = await post(`/api/conversations/${id}/tags`, {name});
        conv = {...conv, tags: [...(conv.tags || []), t]};
        onChange?.(conv);
        closePopover();
        drawProps();
      } catch (e) { toastError(e); }
    };
    const draw = () => {
      clear(list);
      const q = inp.value.trim().toLowerCase();
      for (const t of all.filter(t => !have.has(t.tag_name) && (!q || t.tag_name.toLowerCase().includes(q))).slice(0, 30)) {
        list.append(h('div', {class: 'menu-item', onclick: () => add(t.tag_name)}, tag(t.tag_name, colorFor(t.tag_name)), h('span', {class: 'menu-hint'}, String(t.conversations ?? ''))));
      }
      if (q && !all.some(t => t.tag_name.toLowerCase() === q)) list.append(h('div', {class: 'menu-item', onclick: () => add(inp.value)}, h('span', {class: 'menu-label', style: {flex: 'none'}}, '创建'), tag(inp.value.trim(), colorFor(inp.value.trim()))));
      if (!list.firstChild) list.append(h('div', {class: 'menu-empty'}, '无匹配'));
    };
    inp.oninput = draw;
    inp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); list.querySelector('.menu-item')?.click(); } };
    draw();
    popover(anchor, h('div', {class: 'menu'}, h('div', {class: 'menu-search-wrap'}, inp), list), {width: 280});
    inp.focus();
  };
  drawProps();
  pg.append(propsBox, h('div', {class: 'divider'}));

  // Messages
  const byQuestion = new Map(cards.map(c => [c.question_message_id, c]));
  const msgs = h('div', {class: 'msgs'});
  for (const m of data.messages) msgs.append(messageBlock(m, byQuestion.get(m.message_id), {mark, id}));
  pg.append(msgs);
  if (focus) {
    const target = msgs.querySelector(`[data-mid="${CSS.escape(String(focus))}"]`);
    if (target) { target.classList.add('focus'); setTimeout(() => target.scrollIntoView({block: 'center'}), 60); }
  }
}

function messageBlock(m, card, {mark}) {
  const role = m.speaker === 'user' ? 'user' : 'assistant';
  const annos = h('div', {class: 'annos'});
  const block = h('div', {class: `msg ${role}`, dataset: {mid: m.message_id}});
  const addBtn = button('批注', {icon: 'comment', size: 'sm'});
  const cardBtn = button('做成卡片', {icon: 'cards', size: 'sm'});
  addBtn.onclick = () => openEditor(null);
  cardBtn.onclick = () => menu(cardBtn, [{header: '结果'}, ...Object.entries(OUTCOME).map(([k, [label, color]]) => ({
    node: tag(label, color), onClick: async () => {
      try {
        const c = await post('/api/cards', {message_id: m.message_id, outcome: k});
        toast('已做成卡片', {action: {label: '打开', onClick: () => openCardPeek(c)}});
        refreshMe();
      } catch (e) { toastError(e); }
    }}))], {align: 'right', width: 180});
  block.append(
    h('div', {class: 'msg-head'}, h('span', {class: 'msg-who'}, SPEAKER[m.speaker] || m.speaker), m.created_at ? h('span', null, fmtTime(m.created_at)) : null,
      card ? h('a', {href: 'javascript:void 0', onclick: e => { e.preventDefault(); openCardPeek(card); }, title: '卡片'}, outcomeTag(card.outcome)) : null,
      h('div', {class: 'msg-actions'}, addBtn, cardBtn)),
    renderMarkdown(m.content, {mark}), annos);

  let list = [...(m.annotations || [])];
  const drawAnnos = () => {
    clear(annos);
    for (const a of list) annos.append(annoNode(a));
  };
  const annoNode = a => {
    const [label, color] = KIND[a.kind] || [a.kind, 'gray'];
    const tools = h('div', {class: 'anno-tools'},
      iconButton('pencil', '编辑', () => openEditor(a)),
      iconButton('trash', '删除', async () => {
        if (!await confirmDialog({text: '删除这条批注？', ok: '删除'})) return;
        try { await del(`/api/annotations/${a.annotation_id}`); list = list.filter(x => x !== a); drawAnnos(); }
        catch (e) { toastError(e); }
      }));
    return h('div', {class: `anno k-${a.kind}`}, tag(label, color),
      h('div', {class: 'anno-body'}, a.content, h('div', {class: 'anno-meta'}, [a.author === 'teacher' ? '老师' : '我', fmtTime(a.created_at)].filter(Boolean).join(' · '))),
      tools);
  };
  const openEditor = existing => {
    annos.querySelector('.anno-editor')?.remove();
    let kind = existing?.kind || 'note';
    const ta = h('textarea', {class: 'field', rows: 2, placeholder: '写批注', value: existing?.content || ''});
    const kinds = h('div', {class: 'anno-kinds'});
    const drawKinds = () => { clear(kinds); for (const [k, [label]] of Object.entries(KIND)) kinds.append(h('button', {type: 'button', class: `k-${k}` + (k === kind ? ' on' : ''), onclick: () => { kind = k; drawKinds(); }}, label)); };
    drawKinds();
    const saveBtn = button('保存', {kind: 'blue', size: 'sm'});
    const cancel = button('取消', {size: 'sm', kind: 'ghost'});
    const ed = h('div', {class: 'anno-editor'}, ta, h('div', {class: 'anno-editor-bar'}, kinds, h('span', {class: 'spacer'}), cancel, saveBtn));
    cancel.onclick = () => { ed.remove(); if (existing) drawAnnos(); };
    saveBtn.onclick = () => busy(saveBtn, async () => {
      const content = ta.value.trim();
      if (!content) { ta.focus(); return; }
      try {
        if (existing) {
          const upd = await patch(`/api/annotations/${existing.annotation_id}`, {kind, content});
          Object.assign(existing, upd && upd.annotation_id ? upd : {kind, content});
        } else {
          const a = await post('/api/annotations', {message_id: m.message_id, kind, content});
          list.push(a && a.annotation_id ? a : {kind, content, author: 'student', created_at: null});
        }
        drawAnnos();
      } catch (e) { toastError(e); }
    });
    ta.onkeydown = e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) saveBtn.click(); if (e.key === 'Escape') cancel.click(); };
    if (existing) {
      const node = [...annos.children][list.indexOf(existing)];
      node ? node.replaceWith(ed) : annos.append(ed);
    } else annos.append(ed);
    ta.focus();
  };
  drawAnnos();
  return block;
}
