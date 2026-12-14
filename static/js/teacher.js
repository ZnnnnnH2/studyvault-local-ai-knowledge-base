// Teacher portal: 汇总, 全班提问, 学生上传, 下发记录, 成员.
import {h, clear, icon, tag, nameTag, outcomeTag, button, busy, toast, toastError, fmtTime, truncate, props, pageTitle, callout,
  heading, input, textarea, field, checkbox, loadingState, errorState, emptyState, iconButton, menu, OUTCOME, spinner} from './ui.js';
import {get, post} from './api.js';
import {setTop, page, topLink} from './layout.js';
import {DbView} from './db.js';
import {openPeek, closePeek} from './peek.js';
import {renderMarkdown, copyText} from './render.js';
import {state, refreshMe} from './state.js';
import {kindTag} from './group.js';
import {simpleTable} from './stats.js';

const avatar = name => h('span', {class: 'row', style: {gap: '6px', flexWrap: 'nowrap'}}, h('span', {class: 'ws-avatar sm'}, String(name || '?').slice(-1)), h('span', null, name || ''));
const firstLine = s => truncate((String(s || '').split('\n').find(l => l.trim()) || '').replace(/^#+\s*/, ''), 80) || '无标题';

function needGroup(el, label) {
  if (state.me?.group) return false;
  setTop([{label, icon: {'汇总': 'layout', '全班提问': 'chat', '学生上传': 'upload', '下发记录': 'send'}[label]}]);
  el.append(pageTitle(label), h('div', {class: 'empty-block'}, h('span', null, '未创建班级'), button('创建班级', {kind: 'blue', onClick: () => { location.hash = '#/members'; }})));
  return true;
}

let summaryCache = null;
async function summary(course) {
  const s = await get('/api/teacher/summary', {course});
  if (!course) summaryCache = s;
  return s;
}
const courseOptions = async () => {
  const s = summaryCache || await summary();
  return [...new Set((s.points || []).map(p => p.course).filter(Boolean))].map(c => ({value: c, label: c}));
};
const pointOptions = async f => {
  const s = summaryCache || await summary();
  return [...new Set((s.points || []).filter(p => !f.course || p.course === f.course).map(p => p.point).filter(Boolean))].map(p => ({value: p, label: p}));
};
let membersCache = null;
const members = async (force) => (membersCache && !force) ? membersCache : (membersCache = await get('/api/teacher/members'));

// ---------- 汇总 ----------
export async function renderSummary(root, {params}) {
  let course = params.course || '';
  setTop([{label: '汇总', icon: 'layout'}], [topLink('导出 Markdown', '/api/teacher/export.md' + (course ? '?course=' + encodeURIComponent(course) : ''), 'download')]);
  const el = page(root, {wide: true});
  if (needGroup(el, '汇总')) return;
  el.append(pageTitle('汇总'));
  const statsBox = h('div');
  el.append(statsBox);
  const view = new DbView({
    search: false,
    filters: [{key: 'course', label: '课程', icon: 'book', options: courseOptions}],
    initialFilters: course ? {course} : {},
    columns: [
      {key: 'point', title: '知识点', icon: 'target', width: 160, primary: true, sort: r => r.point, render: r => r.point || '未分类'},
      {key: 'course', title: '课程', icon: 'book', width: 140, sort: r => r.course, render: r => nameTag(r.course)},
      {key: 'students', title: '学生', icon: 'number', width: 74, align: 'right', sort: r => r.students},
      {key: 'cards', title: '卡片', icon: 'number', width: 74, align: 'right', sort: r => r.cards},
      {key: 'stuck', title: '没懂', icon: 'number', width: 74, align: 'right', sort: r => r.stuck, render: r => r.stuck ? h('span', {class: 'tag c-orange'}, String(r.stuck)) : '0'},
      {key: 'ai_wrong', title: 'AI 答错', icon: 'number', width: 92, align: 'right', sort: r => r.ai_wrong, render: r => r.ai_wrong ? h('span', {class: 'tag c-red'}, String(r.ai_wrong)) : '0'},
      {key: 'students_with_problems', title: '有问题的学生', icon: 'number', width: 124, align: 'right', sort: r => r.students_with_problems},
      {key: 'notices', title: '已下发', icon: 'send', width: 84, align: 'right', sort: r => r.notices},
      {key: 'last_upload', title: '最近上传', icon: 'clock', width: 136, sort: r => r.last_upload, render: r => h('span', {class: 'muted'}, fmtTime(r.last_upload))},
    ],
    rowKey: r => `${r.course}|${r.point}`,
    emptyText: '暂无上传',
    fetch: async ({filters}) => {
      course = filters.course || '';
      setTop([{label: '汇总', icon: 'layout'}], [topLink('导出 Markdown', '/api/teacher/export.md' + (course ? '?course=' + encodeURIComponent(course) : ''), 'download')]);
      const s = await summary(course);
      drawStats(s);
      return s.points || [];
    },
    onOpen: r => { location.hash = `#/uploads?course=${encodeURIComponent(r.course || '')}&point=${encodeURIComponent(r.point || '')}`; },
  });
  function drawStats(s) {
    clear(statsBox);
    const st = (label, value, ic) => h('div', {class: 'stat'}, h('div', {class: 'stat-label'}, icon(ic), label), h('div', {class: 'stat-value'}, String(value ?? 0)));
    statsBox.append(h('div', {class: 'stat-row', style: {marginBottom: '24px'}},
      st('学生', s.members?.students, 'users'), st('已上传的学生', s.members?.uploaded, 'upload'),
      st('卡片', s.totals?.cards, 'cards'), st('没懂', s.totals?.stuck, 'info'), st('AI 答错', s.totals?.ai_wrong, 'alert')));
  }
  el.append(view.el);
  view.load();
}

// ---------- 全班提问 ----------
// 把全班上传的提问按“在问同一件事”归类；归类结果由本机服务记着，新的上传进来后标出来。
export async function renderQuestions(root, {params}) {
  setTop([{label: '全班提问', icon: 'chat'}]);
  const el = page(root, {wide: true});
  if (needGroup(el, '全班提问')) return;
  el.append(pageTitle('全班提问'));
  const info = h('div', {class: 'questions-info'});
  el.append(info);
  let regrouping = false;
  const num = (v, color) => v ? h('span', {class: `tag c-${color}`}, String(v)) : '0';
  const view = new DbView({
    search: false,
    filters: [{key: 'course', label: '课程', icon: 'book', options: courseOptions}],
    initialFilters: params.course ? {course: params.course} : {},
    newButton: {label: '归类', onClick: btn => regroup(btn)},
    columns: [
      {key: 'title', title: '在问什么', icon: 'text', width: 320, primary: true, sort: r => r.title},
      {key: 'points', title: '知识点', icon: 'target', width: 170, render: r => h('div', {class: 'tags'}, r.points.map(p => nameTag(p)))},
      {key: 'students', title: '学生', icon: 'number', width: 74, align: 'right', sort: r => r.students},
      {key: 'questions', title: '提问', icon: 'number', width: 74, align: 'right', sort: r => r.questions},
      {key: 'stuck_cards', title: '没懂', icon: 'number', width: 74, align: 'right', sort: r => r.stuck_cards, render: r => num(r.stuck_cards, 'orange')},
      {key: 'ai_wrong', title: 'AI 答错', icon: 'number', width: 92, align: 'right', sort: r => r.ai_wrong, render: r => num(r.ai_wrong, 'red')},
      {key: 'stuck', title: '卡在哪', icon: 'text', width: 300, render: r => r.stuck ? truncate(r.stuck, 70) : ''},
    ],
    rowKey: r => `${r.course}|${r.items[0]?.upload_id}`,
    emptyText: '还没归类',
    fetch: async ({filters}) => {
      const course = filters.course || null;
      const r = regrouping ? await post('/api/teacher/questions', {course}) : await get('/api/teacher/questions', {course});
      drawInfo(r);
      return r.result?.groups || [];
    },
    onOpen: g => openGroup(g, view),
  });
  function drawInfo(r) {
    clear(info);
    const main = view.el.querySelector('.newbtn-main');
    if (main) main.textContent = r.result ? '重新归类' : '归类';
    const res = r.result;
    if (!res) return;
    const source = res.source === 'rule' ? tag('按知识点', 'default') : tag(res.model || '模型', 'purple');
    info.append(h('span', null, `${res.uploads} 张卡`), h('span', null, `${fmtTime(res.created_at)} 归类`), source);
    if (res.uploads < res.total) info.append(h('span', null, `只取了最近 ${res.uploads} 张，共 ${res.total} 张`));
    if (r.stale) info.append(h('span', {class: 'tag c-orange'}, '之后有新的上传或撤回'));
    if (res.error) info.append(h('span', {class: 'form-error', title: res.error}, '模型出错，按知识点分了'));
  }
  async function regroup(btn) {
    if (regrouping) return;
    regrouping = true;
    clear(info);
    const t0 = Date.now();
    const sec = h('span', {class: 'faint'}, '0 s');
    const timer = setInterval(() => { sec.textContent = `${Math.round((Date.now() - t0) / 1000)} s`; }, 1000);
    info.append(h('div', {class: 'draft-loading'}, spinner(), h('span', null, '归类中'), sec));
    btn.disabled = true;
    try { await view.reload(); }
    finally { clearInterval(timer); regrouping = false; btn.disabled = false; }
  }
  el.append(view.el);
  view.load();
}

function openGroup(g, view) {
  openPeek({key: `q|${g.course}|${g.items[0]?.upload_id}`, build: pg => {
    pg.append(h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, g.title)));
    const editorBox = h('div');
    const point = g.points.length === 1 && g.points[0] !== '未分类' ? g.points[0] : '';
    const supBtn = button('补充卡', {kind: 'blue', icon: 'plus'});
    supBtn.onclick = () => { noticeEditor(editorBox, {kind: 'supplement', upload: {course: g.course, point}, front: g.title, onSent: () => view.reload()}); editorBox.scrollIntoView({behavior: 'smooth', block: 'start'}); };
    pg.append(h('div', {class: 'peek-actions'}, supBtn));
    pg.append(props([
      {icon: 'book', name: '课程', value: nameTag(g.course)},
      {icon: 'target', name: '知识点', value: h('div', {class: 'tags wrap'}, g.points.map(p => nameTag(p)))},
      {icon: 'users', name: '学生', value: String(g.students)},
      {icon: 'number', name: '提问', value: String(g.questions)},
      {icon: 'info', name: '没懂', value: String(g.stuck_cards)},
      {icon: 'alert', name: 'AI 答错', value: String(g.ai_wrong)},
      {icon: 'text', name: '卡在哪', value: g.stuck || null},
    ]));
    pg.append(heading('提问', 3));
    for (const u of g.items) {
      pg.append(h('div', {class: 'match'}, h('div', {class: 'match-body'},
        h('div', {class: 'match-front'}, h('a', {href: 'javascript:void 0', onclick: () => openUpload(u, view)}, firstLine(u.question))),
        u.stuck ? h('div', {class: 'match-sentence'}, u.stuck) : null,
        h('div', {class: 'match-meta'}, avatar(u.alias), outcomeTag(u.outcome), nameTag(u.point), h('span', null, fmtTime(u.asked_at || u.uploaded_at))))));
    }
    pg.append(editorBox);
  }});
}

// ---------- 学生上传 ----------
export async function renderUploads(root, {params}) {
  setTop([{label: '学生上传', icon: 'upload'}]);
  const el = page(root, {wide: true});
  if (needGroup(el, '学生上传')) return;
  el.append(pageTitle('学生上传'));
  const initial = {};
  for (const k of ['course', 'point', 'outcome', 'member_id']) if (params[k]) initial[k] = params[k];
  const view = new DbView({
    search: false,
    initialFilters: initial,
    filters: [
      {key: 'course', label: '课程', icon: 'book', options: courseOptions},
      {key: 'point', label: '知识点', icon: 'target', dependsOn: 'course', options: pointOptions},
      {key: 'outcome', label: '结果', icon: 'select', options: async () => Object.entries(OUTCOME).map(([k, [l, c]]) => ({value: k, label: l, color: c})), valueLabel: v => OUTCOME[v]?.[0] || v},
      {key: 'member_id', label: '学生', icon: 'person', plain: true, options: async () => (await members()).filter(m => m.role !== 'teacher').map(m => ({value: m.member_id, label: m.alias})),
        valueLabel: v => membersCache?.find(m => String(m.member_id) === String(v))?.alias || v},
    ],
    columns: [
      {key: 'question', title: '提问', icon: 'text', width: 340, primary: true, sort: r => r.question, render: r => firstLine(r.question)},
      {key: 'alias', title: '学生', icon: 'person', width: 110, sort: r => r.alias, render: r => avatar(r.alias)},
      {key: 'outcome', title: '结果', icon: 'select', width: 104, sort: r => r.outcome, render: r => outcomeTag(r.outcome)},
      {key: 'stuck', title: '卡在哪', icon: 'text', width: 240, render: r => r.stuck ? truncate(r.stuck, 60) : ''},
      {key: 'point', title: '知识点', icon: 'target', width: 140, sort: r => r.point, render: r => nameTag(r.point)},
      {key: 'notices', title: '已下发', icon: 'send', width: 110, render: r => h('div', {class: 'tags'}, (r.notices || []).map(n => kindTag(n.kind)))},
      {key: 'uploaded_at', title: '上传时间', icon: 'clock', width: 140, sort: r => r.uploaded_at, render: r => h('span', {class: 'muted'}, fmtTime(r.uploaded_at))},
    ],
    rowKey: r => r.upload_id,
    emptyText: '暂无上传',
    fetch: ({filters, page, size}) => get('/api/teacher/uploads', {...filters, page, size}),
    onOpen: r => openUpload(r, view),
  });
  el.append(view.el);
  await view.load();
  refreshMe();
}

function openUpload(u, view) {
  openPeek({key: u.upload_id, build: pg => {
    pg.append(h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, firstLine(u.question))));
    const editorBox = h('div');
    const errBtn = button('写勘误', {kind: 'blue', icon: 'pencil'});
    const supBtn = button('补充', {icon: 'plus'});
    errBtn.onclick = () => { noticeEditor(editorBox, {kind: 'erratum', upload: u, onSent: () => view.reload()}); editorBox.scrollIntoView({behavior: 'smooth', block: 'start'}); };
    supBtn.onclick = () => { noticeEditor(editorBox, {kind: 'supplement', upload: u, onSent: () => view.reload()}); editorBox.scrollIntoView({behavior: 'smooth', block: 'start'}); };
    pg.append(h('div', {class: 'peek-actions'}, errBtn, supBtn));
    pg.append(props([
      {icon: 'person', name: '学生', value: avatar(u.alias)},
      {icon: 'book', name: '课程', value: nameTag(u.course)},
      {icon: 'target', name: '知识点', value: nameTag(u.point)},
      {icon: 'select', name: '结果', value: outcomeTag(u.outcome)},
      {icon: 'text', name: '卡在哪', value: u.stuck},
      {icon: 'calendar', name: '提问时间', value: fmtTime(u.asked_at)},
      {icon: 'clock', name: '上传时间', value: fmtTime(u.uploaded_at)},
      {icon: 'send', name: '已下发', value: (u.notices || []).length ? h('div', {class: 'tags'}, u.notices.map(n => kindTag(n.kind))) : null},
    ]));
    pg.append(heading('提问', 3), renderMarkdown(u.question), heading('AI 回答', 3), renderMarkdown(u.answer), editorBox);
  }});
}

// Erratum / supplement editor. upload optional (from 下发记录 "新建").
function noticeEditor(box, {kind, upload, front: frontText, onSent}) {
  clear(box);
  const isErr = kind === 'erratum';
  const wrong = textarea({rows: 2});
  const front = textarea({rows: 2});
  if (frontText) front.value = frontText;
  const body = textarea({rows: 5});
  const basis = input();
  const course = input({value: upload?.course || ''});
  const point = input({value: upload?.point || ''});
  const err = h('div', {class: 'form-error'});
  const status = h('div');
  let everyone = true;
  const chosen = new Set();
  const recBox = h('div');
  const drawRecipients = async () => {
    clear(recBox);
    const seg = h('div', {class: 'seg'},
      h('button', {type: 'button', class: everyone ? 'on' : '', onclick: () => { everyone = true; drawRecipients(); }}, '全班学生'),
      h('button', {type: 'button', class: everyone ? '' : 'on', onclick: () => { everyone = false; drawRecipients(); }}, '选择学生'));
    recBox.append(seg);
    if (!everyone) {
      const list = h('div', {class: 'recipients'}, spinner());
      recBox.append(list);
      try {
        const ms = (await members()).filter(m => m.role !== 'teacher');
        clear(list);
        if (upload?.member_id && !chosen.size) chosen.add(upload.member_id);
        for (const m of ms) list.append(h('label', null, checkbox(chosen.has(m.member_id), on => on ? chosen.add(m.member_id) : chosen.delete(m.member_id)), m.alias));
        if (!ms.length) list.append(h('span', {class: 'faint'}, '暂无学生'));
      } catch (e) { clear(list); list.append(h('span', {class: 'form-error'}, e.message)); }
    }
  };
  drawRecipients();
  const send = button('下发', {kind: 'blue', icon: 'send'});
  const cancel = button('取消', {onClick: () => clear(box)});
  const form = h('div', {class: 'form', style: {maxWidth: 'none'}},
    status,
    isErr ? field('AI 的说法', wrong) : field('正面', front),
    field(isErr ? '正确说法' : '背面', body),
    field('依据', basis),
    h('div', {class: 'row', style: {gap: '12px', alignItems: 'flex-start', flexWrap: 'nowrap'}}, h('div', {style: {flex: 1}}, field('课程', course)), h('div', {style: {flex: 1}}, field('知识点', point))),
    h('div', {class: 'form-row'}, h('span', {class: 'form-label'}, '收件人'), recBox),
    err, h('div', {class: 'form-actions'}, send, cancel));
  box.append(h('div', {class: 'editor-block'}, h('div', {class: 'divider'}), heading(isErr ? '写勘误' : '补充卡', 2), form));

  if (isErr && upload) {
    const t0 = Date.now();
    const sec = h('span', null, '0 s');
    const timer = setInterval(() => { sec.textContent = `${Math.round((Date.now() - t0) / 1000)} s`; }, 1000);
    status.append(h('div', {class: 'draft-loading'}, spinner(), h('span', null, '生成草稿'), h('span', {class: 'faint'}, sec)));
    for (const f of [wrong, body, basis, send]) f.disabled = true;
    post('/api/teacher/draft', {upload_id: upload.upload_id}).then(d => {
      clearInterval(timer);
      clear(status);
      if (!box.isConnected) return;
      wrong.value = d.wrong_claim || '';
      body.value = d.body || '';
      basis.value = d.basis || '';
      status.append(h('div', {class: 'row', style: {fontSize: '13px'}}, h('span', {class: 'faint'}, '草稿'), tag(d.source === 'llm' ? (d.model || '模型') : '本机规则', d.source === 'llm' ? 'purple' : 'default')));
    }).catch(e => { clearInterval(timer); clear(status); status.append(h('div', {class: 'form-error'}, `草稿失败：${e.message}`)); })
      .finally(() => { for (const f of [wrong, body, basis, send]) f.disabled = false; (wrong.value ? body : wrong).focus(); });
  } else (isErr ? wrong : front).focus();

  send.onclick = () => busy(send, async () => {
    err.textContent = '';
    if (isErr && !wrong.value.trim()) { wrong.focus(); return; }
    if (!isErr && !front.value.trim()) { front.focus(); return; }
    if (!body.value.trim()) { body.focus(); return; }
    if (!course.value.trim()) { course.focus(); return; }
    if (!everyone && !chosen.size) { err.textContent = '至少选一名学生'; return; }
    try {
      await post('/api/teacher/notices', {
        kind, course: course.value.trim(), point: point.value.trim() || null,
        wrong_claim: isErr ? wrong.value.trim() : null, front: isErr ? null : front.value.trim(),
        body: body.value.trim(), basis: basis.value.trim() || null,
        upload_id: upload?.upload_id ?? null, member_ids: everyone ? [] : [...chosen],
      });
      toast(isErr ? '勘误已下发' : '补充卡已下发');
      clear(box);
      onSent?.();
    } catch (e) { err.textContent = e.message; }
  });
}

// ---------- 下发记录 ----------
export async function renderNotices(root) {
  setTop([{label: '下发记录', icon: 'send'}]);
  const el = page(root, {wide: true});
  if (needGroup(el, '下发记录')) return;
  el.append(pageTitle('下发记录'));
  const newNotice = kind => openPeek({build: pg => {
    pg.append(h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, kind === 'erratum' ? '新勘误' : '新补充卡')));
    const box = h('div');
    pg.append(box);
    noticeEditor(box, {kind, onSent: () => { closePeek(); view.reload(); }});
    box.querySelector('.divider')?.remove();
    box.querySelector('.heading')?.remove();
  }});
  const view = new DbView({
    search: false,
    filters: [{key: 'kind', label: '类型', icon: 'select', options: async () => [{value: 'erratum', label: '勘误', color: 'red'}, {value: 'supplement', label: '补充', color: 'blue'}],
      valueLabel: v => v === 'erratum' ? '勘误' : '补充'}],
    columns: [
      {key: 'kind', title: '类型', icon: 'select', width: 80, sort: r => r.kind, render: r => kindTag(r.kind)},
      {key: 'claim', title: '内容', icon: 'text', width: 290, primary: true, render: r => firstLine(r.kind === 'erratum' ? r.wrong_claim || r.body : r.front || r.body)},
      {key: 'point', title: '知识点', icon: 'target', width: 140, sort: r => r.point, render: r => nameTag(r.point)},
      {key: 'recipients', title: '收件人', icon: 'users', width: 90, align: 'right', sort: r => r.recipients},
      {key: 'seen', title: '已查看', icon: 'number', width: 90, align: 'right', sort: r => r.seen},
      {key: 'applied', title: '已处理', icon: 'number', width: 90, align: 'right', sort: r => r.applied},
      {key: 'cards_changed', title: '改卡', icon: 'number', width: 76, align: 'right', sort: r => r.cards_changed},
      {key: 'created_at', title: '时间', icon: 'clock', width: 140, sort: r => r.created_at, render: r => h('span', {class: 'muted'}, fmtTime(r.created_at))},
    ],
    rowKey: r => r.notice_key,
    emptyText: '暂无下发',
    newButton: {label: '新建', onClick: btn => newNotice('erratum'), menu: btn => menu(btn, [
      {label: '勘误', icon: 'alert', onClick: () => newNotice('erratum')},
      {label: '补充卡', icon: 'plus', onClick: () => newNotice('supplement')},
    ], {align: 'right', width: 180})},
    fetch: async ({filters}) => {
      const r = await get('/api/teacher/notices');
      const items = (r.items || r || []).filter(n => !filters.kind || n.kind === filters.kind);
      return {items, total: items.length};
    },
    onOpen: r => openPeek({key: r.notice_key, build: async pg => {
      pg.append(h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, firstLine(r.kind === 'erratum' ? r.wrong_claim : r.front))), loadingState());
      let n;
      try { n = await get(`/api/teacher/notices/${encodeURIComponent(r.notice_key)}`); }
      catch (e) { pg.lastChild.replaceWith(errorState(e)); return; }
      pg.lastChild.remove();
      pg.append(props([
        {icon: 'select', name: '类型', value: kindTag(n.kind)},
        {icon: 'book', name: '课程', value: nameTag(n.course)},
        {icon: 'target', name: '知识点', value: nameTag(n.point)},
        {icon: 'person', name: '作者', value: n.author},
        {icon: 'clock', name: '时间', value: fmtTime(n.created_at)},
        {icon: 'users', name: '收件人', value: String(r.recipients ?? (n.receipts || []).length)},
      ]));
      if (n.kind === 'erratum') {
        const c = callout('alert', h('div', {class: 'callout-meta'}, 'AI 的说法'), h('div', null, n.wrong_claim || ''));
        c.classList.add('red');
        pg.append(c, h('div', {class: 'heading h4'}, h('span', null, '正确说法')), renderMarkdown(n.body));
      } else {
        pg.append(h('div', {class: 'heading h4'}, h('span', null, '正面')), renderMarkdown(n.front), h('div', {class: 'heading h4'}, h('span', null, '背面')), renderMarkdown(n.body));
      }
      if (n.basis) pg.append(h('div', {class: 'heading h4'}, h('span', null, '依据')), renderMarkdown(n.basis));
      pg.append(heading('回执', 3), simpleTable([
        {title: '学生', icon: 'person', width: 120, render: x => avatar(x.alias)},
        {title: '查看', icon: 'clock', width: 150, render: x => x.seen_at ? h('span', {class: 'muted'}, fmtTime(x.seen_at)) : h('span', {class: 'faint'}, '未查看')},
        {title: '处理', icon: 'clock', width: 150, render: x => x.applied_at ? h('span', {class: 'muted'}, fmtTime(x.applied_at)) : h('span', {class: 'faint'}, '未处理')},
        {title: '改卡', icon: 'number', width: 70, render: x => x.cards_changed ?? 0},
      ], n.receipts || [], '暂无回执'));
    }}),
  });
  el.append(view.el);
  view.load();
}

// ---------- 成员 ----------
export async function renderMembers(root) {
  setTop([{label: '成员', icon: 'users'}]);
  const el = page(root, {wide: true});
  let g;
  try { g = await get('/api/group'); } catch (e) { el.append(errorState(e)); return; }
  if (!g) {
    el.append(pageTitle('创建班级'));
    const name = input();
    const alias = input({value: state.me?.name || ''});
    const server = input({placeholder: 'http://127.0.0.1:8766'});
    const err = h('div', {class: 'form-error'});
    const go = button('创建', {kind: 'blue', type: 'submit'});
    const form = h('form', {class: 'form'}, field('班级名称', name), field('昵称', alias), field('服务地址', server), err, h('div', {class: 'form-actions'}, go));
    form.onsubmit = e => {
      e.preventDefault();
      if (!name.value.trim()) { name.focus(); return; }
      busy(go, async () => {
        try {
          await post('/api/group/create', {name: name.value.trim(), alias: alias.value.trim(), server_url: server.value.trim() || undefined});
          await refreshMe();
          renderMembers(root);
        } catch (ex) { err.textContent = ex.message; }
      });
    };
    el.append(form);
    name.focus();
    return;
  }
  setTop([{label: '成员', icon: 'users'}, {label: g.group_name}]);
  el.append(pageTitle(g.group_name));
  const copy = button('复制', {icon: 'copy', size: 'sm', kind: 'ghost'});
  copy.onclick = async () => { await copyText(g.invite_code || ''); toast('已复制邀请码'); };
  el.append(props([
    {icon: 'key', name: '邀请码', value: g.invite_code ? h('div', {class: 'row'}, h('span', {class: 'invite'}, g.invite_code), copy) : null},
    {icon: 'person', name: '我的昵称', value: g.alias},
    {icon: 'link', name: '服务地址', value: h('span', {class: 'muted'}, g.server_url || '')},
    {icon: 'calendar', name: '创建时间', value: fmtTime(g.joined_at)},
  ]));
  el.append(h('div', {class: 'db-title'}, '成员'));
  const view = new DbView({
    search: false,
    columns: [
      {key: 'alias', title: '昵称', icon: 'person', width: 200, sort: r => r.alias, render: r => avatar(r.alias)},
      {key: 'role', title: '身份', icon: 'select', width: 100, sort: r => r.role, render: r => r.role === 'teacher' ? tag('老师', 'purple') : tag('学生', 'gray')},
      {key: 'uploads', title: '上传', icon: 'number', width: 80, align: 'right', sort: r => r.uploads},
      {key: 'last_upload', title: '最近上传', icon: 'clock', width: 160, sort: r => r.last_upload, render: r => h('span', {class: 'muted'}, fmtTime(r.last_upload))},
    ],
    rowKey: r => r.member_id,
    emptyText: '暂无成员',
    fetch: async () => { const r = await members(true); return {items: r, total: r.length}; },
    onOpen: r => { if (r.role !== 'teacher') location.hash = `#/uploads?member_id=${r.member_id}`; },
  });
  el.append(view.el);
  view.load();
}
