const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const state = {view: 'mistakes', selected: null, offset: 0, limit: 20, total: 0, items: [], cursor: -1,
  listSeq: 0, detailSeq: 0, summarySeq: 0, reviewSeq: 0, statsSeq: 0, loading: false,
  searchQuery: '', historySeq: 0, historyOffset: 0};

async function api(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let message = `无法完成请求（${response.status}）`, detail = null;
    try {
      const error = await response.json();
      detail = error.detail ?? null;
      if (typeof detail === 'string') message = detail;
      else if (detail && typeof detail.message === 'string') message = detail.message;
    } catch {}
    const problem = new Error(message);
    problem.status = response.status;
    problem.detail = detail;
    throw problem;
  }
  return response.json();
}
function post(url, payload) {
  return api(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
    ...(payload === undefined ? {} : {body: JSON.stringify(payload)})});
}
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'}[c]));
}
function highlightHtml(value, query = state.searchQuery) {
  const text = String(value ?? ''), needle = String(query || '');
  if (!needle) return escapeHtml(text);
  let output = '', cursor = 0, index;
  while ((index = text.toLowerCase().indexOf(needle.toLowerCase(), cursor)) !== -1) {
    output += escapeHtml(text.slice(cursor, index)) + '<mark>' + escapeHtml(text.slice(index, index + needle.length)) + '</mark>';
    cursor = index + needle.length;
  }
  return output + escapeHtml(text.slice(cursor));
}
// One live toast. A new message restarts its timer (the old one used to close the next toast early);
// hovering or focusing it pauses the countdown; errors stay until dismissed.
let toastTimer = 0;
function toast(text, {error = false} = {}) {
  const box = $('#toast');
  clearTimeout(toastTimer);
  box.classList.toggle('is-error', error);
  box.querySelector('[data-toast-text]').textContent = text;
  box.classList.add('show');
  const arm = () => { clearTimeout(toastTimer); if (!error) toastTimer = setTimeout(() => box.classList.remove('show'), 3200); };
  box.onpointerenter = box.onfocusin = () => clearTimeout(toastTimer);
  box.onpointerleave = box.onfocusout = arm;
  arm();
}
function showError(error) {
  const message = error.message || '无法完成操作，请重试';
  $('#app-status').textContent = message;
  // The status line sits at the top of the page; far down a long list it is out of sight.
  if (window.scrollY > 160) toast(message, {error: true});
}
function run(action) { return async event => { try { $('#app-status').textContent = ''; await action(event); } catch (error) { showError(error); } }; }
function updateSelection() {
  $$('.conversation-item').forEach(item => {
    const selected = item.dataset.id === String(state.selected);
    item.classList.toggle('active', selected);
    item.setAttribute('aria-pressed', String(selected));
  });
}
function clearDetail() {
  state.selected = null;
  $('#library').classList.remove('reading-open');
  state.detailSeq++;
  $('#detail').classList.add('empty');
  $('#detail').innerHTML = '<div class="empty-state">选择一个会话查看全文</div>';
  updateSelection();
}
function closeReader() {
  const selected = state.selected;
  clearDetail();
  window.studyNavigation?.visit('library', null, null, true);
  const item = selected ? $('#conversation-list [data-id="' + selected + '"]') : null;
  (item || $('#query')).focus({preventScroll:true});
  if (matchMedia('(max-width: 920px)').matches) (item || $('#query')).scrollIntoView({block:'center'});
  window.usability?.savePreferences();
}
function filterFeedback() {
  const active = ['#course-filter','#source-filter','#point-filter','#tag-filter','#annotation-filter','#review-filter']
    .filter(key => $(key).value).length;
  $('#filter-toggle').textContent = active ? `筛选条件 · ${active}` : '筛选条件';
  $('#clear-library-filters').classList.toggle('hidden', !active && !$('#favorites-only').checked && !$('#query').value);
}
function conversationItemHtml(item) {
  const unread = !item.last_opened_at;
  const fav = Number(item.is_favorite) === 1;
  const readMark = unread
    ? '<span class="tag tag-new">未读</span>'
    : (item.last_read_seq ? `<span class="tag tag-read">读到 #${item.last_read_seq}</span>` : '');
  const openMark = item.unresolved_count > 0 ? `<span class="tag tag-open">未解决 ${item.unresolved_count}</span>` : '';
  return `<div class="conversation-item${unread ? ' unread' : ''}" role="button" tabindex="0" data-id="${item.conversation_id}" data-match="${item.matched_message_id || ''}" aria-pressed="false">
    <span class="dot" aria-hidden="true"></span>
    <button class="fav-star${fav ? ' on' : ''}" type="button" aria-pressed="${fav}" aria-label="${fav ? '取消收藏' : '收藏'}" title="f">${fav ? '★' : '☆'}</button>
    <strong>${highlightHtml(item.title)}</strong>
    <span class="meta"><span>${escapeHtml(item.course_name)}</span><span>${escapeHtml(item.platform_name)}</span><span>${item.message_count} 条</span>${readMark}${openMark}</span>
    ${item.match_snippet ? `<span class="match-snippet">#${item.match_seq_no}：${highlightHtml(item.match_snippet)}</span>` : ''}
    ${item.matched_by?.length ? `<small class="match-snippet">${item.rank ? '第 ' + Number(item.rank) + ' 名 · ' : ''}${escapeHtml(item.matched_by.join(' · '))}</small>` : ''}
  </div>`;
}
async function toggleFavorite(id, makeFavorite, star) {
  await post('/api/library/favorite', {conversation_id: Number(id), is_favorite: makeFavorite});
  if (star) {
    star.classList.toggle('on', makeFavorite);
    star.setAttribute('aria-pressed', String(makeFavorite));
    star.setAttribute('aria-label', makeFavorite ? '取消收藏' : '收藏');
    star.textContent = makeFavorite ? '★' : '☆';
  }
  const item = (state.items || []).find(i => String(i.conversation_id) === String(id));
  if (item) item.is_favorite = makeFavorite ? 1 : 0;
  if ($('#favorites-only')?.checked) await loadConversations();
  toast(makeFavorite ? '已收藏' : '已取消收藏');
}
function cursorRows() { return $$('#conversation-list .conversation-item'); }
function moveCursor(delta) {
  const rows = cursorRows();
  if (!rows.length) { state.cursor = -1; return; }
  state.cursor = Math.max(0, Math.min(rows.length - 1, (state.cursor < 0 ? 0 : state.cursor) + delta));
  rows.forEach((row, index) => row.classList.toggle('cursor', index === state.cursor));
  previewCursor();
  if (delta !== 0) rows[state.cursor].scrollIntoView({block: 'nearest'});
}
function previewCursor() {
  if (state.selected || !state.items[state.cursor]) return;
  const item = state.items[state.cursor], node = $('#detail');
  node.classList.add('empty');
  node.innerHTML = `<div class="reading-preview"><p class="eyebrow">阅读预览</p><h2>${escapeHtml(item.title)}</h2>
    <p class="meta">${escapeHtml(item.course_name)} · ${escapeHtml(item.platform_name)} · ${item.message_count} 条消息</p>
    ${item.match_snippet || item.preview_summary ? `<p class="preview-excerpt">${highlightHtml(item.match_snippet || item.preview_summary)}</p>` : ''}
    <button class="button" type="button" id="preview-open">${item.last_read_seq ? '从第 '+item.last_read_seq+' 条继续阅读' : '阅读全文'}</button></div>`;
  $('#preview-open').onclick=run(openCursor);
}
function openCursor() { const rows = cursorRows(); if (rows[state.cursor]) rows[state.cursor].click(); }
function favCursor() {
  const rows = cursorRows(); const row = rows[state.cursor];
  if (!row) return;
  const star = row.querySelector('.fav-star');
  if (star) star.click();
}
function updatePagination() {
  const pages = Math.max(1, Math.ceil(state.total / state.limit));
  $('#page-info').textContent = state.loading ? '加载中…' : `第 ${state.total ? Math.floor(state.offset / state.limit) + 1 : 0} / ${state.total ? pages : 0} 页 · 共 ${state.total} 条`;
  $('#previous-page').disabled = state.loading || state.offset === 0;
  $('#next-page').disabled = state.loading || state.offset + state.limit >= state.total;
  $('#conversation-list').setAttribute('aria-busy', String(state.loading));
}
const VIEWS = {mistakes: '错题本', overview: '总览', library: '会话库', review: '复习', stats: '统计', vocab: '词库', ask: '问答', data: '导入', knowledge: '知识整理', prep: '备考', compare: '答案对比', group: '小组库', selfcheck: '闭卷验证'};
const topnav = $('.topnav');
const navGroups = [...topnav.querySelectorAll('.nav-group')];
let hoverPreview = null;
function reflectNavGroup(group) {
  group.querySelector('summary').setAttribute('aria-expanded', String(group.open));
}
function isDesktopSidebar() {
  return window.innerWidth >= 900;
}
function setNavGroup(group, returnFocus = false) {
  if (isDesktopSidebar()) return;
  hoverPreview = null;
  const previous = topnav.querySelector('.nav-group[open]');
  if (previous && previous !== group) {
    if (returnFocus) previous.querySelector('summary').focus({preventScroll: true});
    previous.open = false;
    reflectNavGroup(previous);
  }
  if (group) {
    group.open = true;
    reflectNavGroup(group);
  }
}
for (const group of navGroups) {
  reflectNavGroup(group);
  group.addEventListener('toggle', () => reflectNavGroup(group));
  let mouseVisited = false;
  group.addEventListener('pointermove', event => {
    // Collapsing a panel can put another summary under a stationary pointer.
    if (mouseVisited || event.pointerType !== 'mouse' || !matchMedia('(hover: hover)').matches) return;
    mouseVisited = true;
    if (group.open) return;
    setNavGroup(group);
    hoverPreview = group;
  });
  group.addEventListener('pointerleave', () => {
    mouseVisited = false;
    if (hoverPreview === group && !group.querySelector('.nav-panel').contains(document.activeElement)) setNavGroup(null);
  });
}
topnav.addEventListener('click', event => {
  if (isDesktopSidebar()) {
    if (event.target.closest('.nav-toggle')) event.preventDefault();
    return;
  }
  const toggle = event.target.closest('.nav-toggle');
  if (toggle) {
    // A click pins a hover preview. Subsequent clicks use the native disclosure.
    if (event.detail > 0 && hoverPreview === toggle.parentElement && toggle.parentElement.open) event.preventDefault();
    hoverPreview = null;
  } else if (event.target.closest('.nav-panel button, .nav-panel a')) {
    setNavGroup(null, true);
  }
});
for (const type of ['pointerdown', 'focusin']) {
  document.addEventListener(type, event => {
    const open = topnav.querySelector('.nav-group[open]');
    if (open && !open.contains(event.target)) setNavGroup(null);
  });
}
document.addEventListener('keydown', event => {
  const open = topnav.querySelector('.nav-group[open]');
  if (event.key === 'Escape' && open) {
    event.preventDefault();
    setNavGroup(null, open.contains(document.activeElement));
  }
});
topnav.addEventListener('keydown', event => {
  const group = event.target.closest('.nav-group');
  if (!group) return;
  if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
  event.preventDefault();
  setNavGroup(group);
  const items = [...group.querySelectorAll('.nav-panel button:enabled, .nav-panel a[href]')];
  if (!items.length) return;
  const index = items.indexOf(document.activeElement);
  const next = index < 0 ? (event.key === 'ArrowDown' ? 0 : items.length - 1)
    : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
  items[next].focus();
});
async function switchView(view, {record = true, viewContext = null} = {}) {
  if (!VIEWS[view]) view = 'mistakes';  // e.g. a saved preference pointing at the retired 待办 view
  if (record) window.studyNavigation?.visit(view, view === 'library' ? state.selected : null);
  if (state.view === 'library' && view !== 'library') state.detailSeq++;
  const changed = state.view !== view;
  state.view = view;
  $$('.view').forEach(element => element.classList.toggle('hidden', element.id !== view));
  $$('.nav').forEach(element => {
    const current = element.dataset.view === view;
    element.classList.toggle('active', current);
    if (current) element.setAttribute('aria-current', 'page');
    else element.removeAttribute('aria-current');
  });
  $$('.nav-toggle').forEach(toggle => toggle.classList.toggle('active', !!toggle.parentElement.querySelector('.nav.active')));
  const openGroup = topnav.querySelector('.nav-group[open]');
  if (window.studyReady && openGroup) setNavGroup(null, openGroup.contains(document.activeElement));
  document.title = VIEWS[view] + ' · StudyVault';
  $('#page-title').textContent = (view === 'group' && document.documentElement.dataset.portal === 'teacher') ? '小组学情与勘误' : VIEWS[view];
  if (changed) window.scrollTo(0,0);
  if (view === 'mistakes') await window.errorbook?.load();
  if (view === 'library') await loadConversations();
  if (view === 'review') await Promise.all([loadReviews(), loadReviewHistory(), window.usability?.loadCards()]);
  if (view === 'stats') await Promise.all([loadStats(), window.learningLab?.analytics(viewContext)]);
  if (view === 'vocab') await window.vocabulary?.load();
  if (view === 'ask') await Promise.all([window.askData?.load(), window.studyShare?.loadQA()]);
  if (view === 'knowledge') await window.knowledge?.load();
  if (view === 'data') { window.studyPortal?.renderImportLab(); await Promise.all([window.importHistory?.load(), window.importTransfer?.enter()]); }
  if (view === 'group') await window.studyShare?.loadGroup();
  if (view === 'selfcheck') await window.selfCheck?.load();
  if (view === 'prep') await window.learningLab?.prep(viewContext);
  if (view === 'compare') await window.learningLab?.compare();
  if (view === 'overview') await loadSummary();
  window.studyPortal?.refreshWorkbench();
  window.usability?.savePreferences();
}
async function loadSummary() {
  const sequence = ++state.summarySeq;
  const data = await api('/api/summary');
  if (sequence !== state.summarySeq) return;
  const labels = [['conversations','会话','打开会话库'],['messages','消息','搜索消息'],
    ['open_tasks','未解决的批注','查看疑问、AI 答错和重点'],['due','到期的复习卡','查看到期的复习卡']];
  $('#cards').innerHTML = labels.map(([key,label,action]) => `<button type="button" class="card" data-count="${key}" title="${action}" aria-label="${label} ${data.counts[key]}，${action}"><span class="value">${data.counts[key]}</span><span class="label">${label}</span><span class="card-arrow" aria-hidden="true">↗</span></button>`).join('');
  $('#cards [data-count=conversations]').onclick=run(() => switchView('library'));
  $('#cards [data-count=messages]').onclick=run(async () => { await switchView('library'); if (state.view==='library') $('#query').focus(); });
  $('#cards [data-count=due]').onclick=run(() => { dueOffset=0; $('#due-course').value=''; window.rehearsal?.scheduled(); return switchView('review'); });
  const openTasks=$('#cards [data-count=open_tasks]');
  openTasks.setAttribute('aria-controls','overview-todos'); openTasks.setAttribute('aria-expanded',String(!$('#overview-todos').classList.contains('hidden')));
  openTasks.onclick=run(() => showOverviewTodos(0,true));
  $('#overview-close-todos').onclick=() => { overviewTodoRequest++; $('#overview-todos').classList.add('hidden'); openTasks.setAttribute('aria-expanded','false'); openTasks.focus(); };
  $('#overview-exams').innerHTML=data.upcoming.map(t => `<button class="recent-item" type="button" data-plan-task="${t.task_id}"><span><strong>${escapeHtml(t.chapter)} · ${escapeHtml(t.activity)}</strong><small>${escapeHtml(t.course_name)} · ${escapeHtml(t.title)} · ${t.study_date} · ${t.minutes} 分钟</small></span>
    <span class="pill">${t.study_date<data.today?'已逾期':t.study_date===data.today?'今天':'待学习'}</span></button>`).join('') || '<p class="muted">没有待完成的备考任务</p>';
  for (const [i,button] of $$('#overview-exams button').entries()) button.onclick=run(() => window.learningLab.openPlanTask(data.upcoming[i]));
  $('#recent').innerHTML = data.recent.length ? data.recent.map(item => `<button class="recent-item" data-id="${item.conversation_id}"><span><strong>${escapeHtml(item.title)}</strong><small>${escapeHtml(item.course_name)} · ${escapeHtml(item.platform_name)} · ${item.message_count} 条消息</small></span><span class="pill">打开</span></button>`).join('') : '<div class="empty-state">还没有会话。可以在“导入”页上传会话文件或载入课堂示例。</div>';
  $$('#recent .recent-item').forEach(item => item.onclick = run(() => openLibraryMessage(item.dataset.id)));
  await window.usability?.loadRecent();
}
let overviewTodoRequest=0, overviewTodoOffset=0;
async function showOverviewTodos(offset, focus=false) {
  const seq=++overviewTodoRequest, size=8;
  const data=await api('/api/todos?status=open&limit='+size+'&offset='+offset);
  if(seq!==overviewTodoRequest || state.view!=='overview') return;
  if(!data.items.length && offset) return showOverviewTodos(Math.max(0,offset-size),focus);
  overviewTodoOffset=offset;
  $('#overview-todos').classList.remove('hidden'); $('#cards [data-count=open_tasks]').setAttribute('aria-expanded','true');
  $('#overview-todo-items').innerHTML=data.items.map(a => `<button type="button" class="recent-item" data-id="${a.conversation_id}" data-mid="${a.message_id}"><span><strong>${escapeHtml(a.content)}</strong><small>${escapeHtml(ANNOTATION_LABEL[a.annotation_type])} · ${escapeHtml(a.title)} · 消息 #${a.seq_no}</small></span><span class="pill">查看原文</span></button>`).join('') || '<p class="muted">没有未解决的批注</p>';
  for(const b of $$('#overview-todo-items button')) b.onclick=run(() => openLibraryMessage(b.dataset.id,b.dataset.mid));
  $('#overview-todo-prev').disabled=offset===0; $('#overview-todo-next').disabled=offset+size>=data.total;
  $('#overview-todo-count').textContent=(data.total ? offset+1 : 0)+'–'+Math.min(data.total,offset+size)+' / '+data.total;
  $('#overview-todo-prev').onclick=run(() => showOverviewTodos(offset-size)); $('#overview-todo-next').onclick=run(() => showOverviewTodos(offset+size));
  if(focus) $('#overview-todos h2').focus();
}
window.overviewPage={
  captureViewState() {
    return {todos:!$('#overview-todos').classList.contains('hidden'), offset:overviewTodoOffset,
      message:document.activeElement?.closest('#overview-todo-items button')?.dataset.mid};
  },
  async restoreViewState(saved) {
    if(!saved.todos) return;
    await showOverviewTodos(saved.offset || 0);
    if(saved.message) $('#overview-todo-items [data-mid="'+Number(saved.message)+'"]')?.focus({preventScroll:true});
  }
};
function renderPointOptions(points) {
  const current = $('#point-filter').value;
  $('#point-filter').innerHTML = '<option value="">全部知识点</option>' + points.map(item => `<option value="${item.point_id}">${escapeHtml(item.point_name)}</option>`).join('');
  if (points.some(item => String(item.point_id) === current)) $('#point-filter').value = current;
}
async function loadPointOptions() {
  const course = $('#course-filter').value;
  renderPointOptions(await api(`/api/knowledge-points${course ? `?course_id=${course}` : ''}`));
}
async function loadFilters() {
  const [courses, sources, points] = await Promise.all([api('/api/courses'), api('/api/sources'), api('/api/knowledge-points')]);
  renderPointOptions(points);
  state.courses = courses;
  $('#course-filter').innerHTML = '<option value="">全部课程</option>' + courses.map(item => `<option value="${item.course_id}">${escapeHtml(item.course_name)}</option>`).join('');
  $('#source-filter').innerHTML = '<option value="">全部来源</option>' + sources.map(item => `<option value="${item.source_id}">${escapeHtml(item.platform_name)}</option>`).join('');
}
async function loadConversations() {
  const sequence = ++state.listSeq;
  state.loading = true;
  filterFeedback();
  updatePagination();
  $$('.conversation-item').forEach(item => item.disabled = true);
  const params = new URLSearchParams({q: $('#query').value || '', limit: state.limit, offset: state.offset});
  const course = $('#course-filter').value;
  if (course) params.set('course_id', course);
  if ($('#source-filter').value) params.set('source_id', $('#source-filter').value);
  if ($('#favorites-only').checked) params.set('favorites_only', 'true');
  [['point_id', '#point-filter'], ['tag_id','#tag-filter'], ['annotation_status', '#annotation-filter'], ['review_status', '#review-filter']].forEach(([key, selector]) => { if ($(selector).value) params.set(key, $(selector).value); });
  $('#course-export').classList.toggle('hidden', !course);
  if (course) $('#course-export').href = `/api/export/course/${course}.md`;
  try {
    const path = $('#search-mode').value === 'hybrid' && params.get('q') ? '/api/knowledge/search' : '/api/conversations';
    let data;
    while (true) {
      data = await api(`${path}?${params}`);
      if (sequence !== state.listSeq) return;
      if (!state.offset || state.offset < data.total) break;
      // A second window may have resolved or removed the last page while the
      // reader was open. Move to a page that still exists before rendering it.
      state.offset = Math.max(0,Math.floor((data.total-1) / state.limit)*state.limit);
      if (!data.total) break;
      params.set('offset',state.offset);
    }
    state.searchQuery = params.get('q');
    window.savedSearches?.sync();
    window.knowledge?.renderSearchStatus?.(data, state.searchQuery);
    state.total = data.total;
    state.items = data.items;
    state.cursor = data.items.length ? 0 : -1;
    if (!data.items.some(item => String(item.conversation_id) === String(state.selected))) clearDetail();
    $('#conversation-list').innerHTML = data.items.length ? data.items.map(conversationItemHtml).join('') : '<div class="list-empty">没有找到匹配的会话</div>';
    $$('.conversation-item').forEach(item => {
      item.onclick = run(() => { state.cursor = cursorRows().indexOf(item); moveCursor(0); return openConversation(item.dataset.id, item.dataset.match); });
      item.onkeydown = event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); item.click(); } };
      const star = item.querySelector('.fav-star');
      if (star) star.onclick = run(async event => {
        event.stopPropagation();
        await toggleFavorite(item.dataset.id, star.getAttribute('aria-pressed') !== 'true', star);
      });
    });
    updateSelection();
    moveCursor(0);
    window.studyNavigation?.rememberFilters();
    window.usability?.savePreferences();
  } catch (error) {
    if (sequence === state.listSeq) {
      clearDetail();
      $('#conversation-list').innerHTML = '<div class="panel empty-state">无法加载会话列表，请重试</div>';
      showError(error);
    }
  } finally {
    if (sequence === state.listSeq) { state.loading = false; updatePagination(); }
  }
}
const POINT_STATUS = {PROPOSED: '待确认', CONFIRMED: '已确认', REJECTED: '已拒绝'};
function pointChip(point) {
  const status = point.status || 'CONFIRMED';
  const actions = (status === 'PROPOSED' ? `<button class="text-button point-decision" type="button" data-point="${point.point_id}" data-status="CONFIRMED">确认</button><button class="text-button point-decision" type="button" data-point="${point.point_id}" data-status="REJECTED">拒绝</button>` : '') +
    `<button class="text-button point-remove" type="button" data-point="${point.point_id}">移除</button>`;
  const origin = point.source === 'llm' ? 'AI 建议' : point.source === 'rule' ? '关键词' : '';
  const title = point.evidence ? ` title="${escapeHtml((origin ? origin + '：' : '') + point.evidence.replace(/^\[|\]$/g, ''))}"` : '';
  return `<span class="point-chip ${status.toLowerCase()}"${title}><button class="text-button point-notes-link" type="button" data-point="${point.point_id}" title="查看知识点笔记">${escapeHtml(point.point_name)}</button> · ${status === 'PROPOSED' && origin ? origin + '，' : ''}${POINT_STATUS[status] || status}${actions}</span>`;
}
const TODO_TYPES = new Set(['QUESTION', 'CORRECTION', 'IMPORTANT']);
const ANNOTATION_LABEL = {NOTE: '笔记', QUESTION: '疑问', CORRECTION: 'AI 答错', IMPORTANT: '重点'};
function jsonList(value) { try { const result = JSON.parse(value || '[]'); return Array.isArray(result) ? result : []; } catch { return []; } }
function pointChoiceList(points, selected = []) {
  const chosen = new Set((selected || []).map(Number));
  if (!points.length) return '<span class="muted">本课程暂无知识点</span>';
  return points.map(point => `<label class="point-choice"><input type="checkbox" name="point_ids" value="${point.point_id}" ${chosen.has(Number(point.point_id)) ? 'checked' : ''}> ${escapeHtml(point.point_name)}</label>`).join('');
}
function annotationPointSummary(points) {
  if (!points?.length) return '<div class="annotation-points muted">未关联知识点</div>';
  return `<div class="annotation-points">知识点：${points.map(point => `<button type="button" class="text-button note-point-link" data-point="${point.point_id}" title="查看知识点笔记">${escapeHtml(point.point_name)}</button>`).join('、')}</div>`;
}
async function openLibraryMessage(id, focusMessageId = null) {
  window.studyNavigation?.visit('library', id, focusMessageId);
  if (state.view !== 'library') await switchView('library', {record:false});
  if (state.view === 'library') await openConversation(id, focusMessageId, {record:false});
}
async function openConversation(id, focusMessageId = null, {record = true, path = null, start = null, resume = true} = {}) {
  const sequence = ++state.detailSeq;
  state.selected = String(id);
  $('#library').classList.add('reading-open');
  updateSelection();
  $('#detail').classList.remove('empty');
  $('#detail').innerHTML = '<div class="empty-state">加载中…</div>';
  try {
    if (!state.courses) await loadFilters();
    const params = new URLSearchParams({window_size:30,resume});
    if (focusMessageId) params.set('focus_message_id',focusMessageId);
    if (path) params.set('path_message_id',path);
    if (start !== null) params.set('window_start',start);
    const data = await api(`/api/conversations/${id}?${params}`);
    if (sequence !== state.detailSeq) return;
    const conversation = data.conversation, manual = data.manual_annotation;
    const coursePoints = await api(`/api/knowledge-points?course_id=${conversation.course_id}`);
    if (sequence !== state.detailSeq) return;
    const segment = data.window;
    if (start !== null) focusMessageId=data.messages[0]?.message_id;
    if (record && state.view === 'library') window.studyNavigation?.visit('library', id, focusMessageId,false,segment?.path_message_id);
    const topics = manual ? jsonList(manual.topics_json) : [];
    const manualHtml = manual ? `<div class="manual-review"><strong>深读标注（导入时附带，只读）</strong><p>${escapeHtml(manual.summary_manual)}</p><div class="meta">意图：${escapeHtml(manual.intent)} · 质量：${escapeHtml(manual.quality)} · 置信度：${escapeHtml(manual.confidence)}</div><p>主题：${topics.length ? topics.map(topic => `<span class="topic-chip">${escapeHtml(topic)}<button type="button" class="text-button adopt-topic" data-topic="${escapeHtml(topic)}" title="填入标签编辑器">加入标签</button></span>`).join('') : '无'}<br>关键点：${jsonList(manual.key_points_json).map(escapeHtml).join('；') || '无'}<br>未解决：${jsonList(manual.unresolved_questions_json).map(escapeHtml).join('；') || '无'}<br>待办：${jsonList(manual.action_items_json).map(escapeHtml).join('；') || '无'}</p></div>` : '';
    $('#detail').innerHTML = `<div class="panel-head"><div><p class="eyebrow">${escapeHtml(conversation.platform_name)} · ${escapeHtml(conversation.course_name)}</p><h2>${escapeHtml(conversation.title)}</h2><p class="muted">会话 ID：${escapeHtml(conversation.source_conversation_id)}</p></div><span class="pill">${data.messages.length} 条消息</span></div>${manualHtml}<div class="detail-summary"><strong>摘要</strong><p>${escapeHtml(conversation.summary || '暂无摘要')}</p></div><div class="meta detail-meta">知识点：${data.points.map(pointChip).join('') || '待归类'}<button class="text-button suggest-points" type="button" title="会把标题、摘要和前几条消息发送给 AI 模型">AI 建议</button>　标签：${(data.tags || []).map(escapeHtml).join('、') || '暂无'}</div><div class="vocab-editors"><section class="vocab-editor-block"><div class="vocab-editor-head"><h3>标签</h3><button type="button" class="text-button" data-vocab-link="tags">管理词库</button></div><div id="tag-editor"></div></section><section class="vocab-editor-block"><div class="vocab-editor-head"><h3>知识点</h3><button type="button" class="text-button" data-vocab-link="points">管理词库</button></div><div id="point-editor"></div></section></div><div>${data.messages.map(message => `<section class="message ${message.speaker}" data-message-id="${message.message_id}"><div class="speaker">${message.speaker === 'user' ? '你' : 'AI'} · #${message.seq_no}</div><div class="message-content">${escapeHtml(message.content)}</div>${message.annotations.map(note => `<div class="annotation type-${note.annotation_type.toLowerCase()}${note.is_resolved ? ' resolved' : ''}"><strong>${ANNOTATION_LABEL[note.annotation_type] || escapeHtml(note.annotation_type)}</strong> · ${escapeHtml(note.content)}${TODO_TYPES.has(note.annotation_type) ? ` <button class="small-button resolve-annotation" type="button" data-annotation="${note.annotation_id}" data-resolved="${note.is_resolved ? 1 : 0}" data-message="${message.message_id}">${note.is_resolved ? '标为未解决' : '标为已解决'}</button>` : ''}${annotationPointSummary(note.points)}<details class="annotation-point-edit"><summary>编辑关联知识点</summary><form class="annotation-points-form" data-annotation="${note.annotation_id}"><div class="point-choice-list">${pointChoiceList(coursePoints, (note.points || []).map(point => point.point_id))}</div><button class="small-button" type="submit">保存关联</button></form></details></div>`).join('')}<form class="annotation-form" data-message="${message.message_id}"><select aria-label="批注类型"><option value="NOTE">笔记</option><option value="QUESTION">疑问</option><option value="CORRECTION">AI 答错</option><option value="IMPORTANT">重点</option></select><input aria-label="批注内容" placeholder="记录疑问、AI 答错或笔记" required><details class="annotation-point-edit"><summary>关联知识点（可多选）</summary><div class="point-choice-list">${pointChoiceList(coursePoints)}</div></details><button class="small-button" type="submit">保存批注</button></form><div class="review-entry">${message.review_card ? '<span class="pill added-review">已有复习卡</span>' : `<button class="small-button add-review" type="button">创建复习卡</button><form class="review-form hidden" data-message="${message.message_id}"><label>复习问题<textarea name="question" required placeholder="输入要复习的问题"></textarea></label><label>参考答案<textarea name="answer" required>${escapeHtml(message.content)}</textarea></label><button class="button" type="submit">保存复习卡</button></form>`}</div></section>`).join('')}</div>`;
    $$('#detail .message-content').forEach(element => { StudyRender.render(element, element.textContent, state.searchQuery); });
    window.vocabulary?.mountTagEditor($('#tag-editor'), id, data.tag_items || [], () => openConversation(id));
    window.vocabulary?.mountPointEditor($('#point-editor'), id, conversation.course_id, data.points || [], () => openConversation(id));
    $$('#detail [data-vocab-link]').forEach(button => button.onclick = run(async () => {
      await switchView('vocab');
      await window.vocabulary?.selectTab(button.dataset.vocabLink, conversation.course_id);
    }));
    $$('#detail .adopt-topic').forEach(button => button.onclick = () => {
      window.vocabulary?.focusTag(button.dataset.topic);
      toast(`已将“${button.dataset.topic}”填入标签编辑器`);
    });
    $('#detail .detail-summary').insertAdjacentHTML('afterend', `<details class="curation-editor"><summary>编辑会话信息</summary><form id="curation-form"><label>课程<select name="course_id">${state.courses.map(course => `<option value="${course.course_id}" ${course.course_id === conversation.course_id ? 'selected' : ''}>${escapeHtml(course.course_name)}</option>`).join('')}</select></label><label>摘要<textarea name="summary" required>${escapeHtml(conversation.summary || '')}</textarea></label><label>标签<input name="tags" list="tag-vocabulary" value="${escapeHtml((data.tags || []).join('、'))}" placeholder="多个标签用逗号或顿号分隔"><span id="curation-tag-hint" class="field-hint">输入时会列出已有标签，名称相近时会提醒</span></label><label class="inline-check"><input type="checkbox" name="tags_allow_similar"> 允许创建与已有标签相近的新标签</label><button class="button" type="submit">保存</button></form></details><p class="curation-provenance muted">${data.curation ? `最后编辑：${escapeHtml(data.curation.actor_name)} · ${escapeHtml(data.curation.created_at)} UTC` : '未手动编辑'}</p>`);
    window.vocabulary?.wireCurationInput($('#curation-form'));
    $('#curation-form').onsubmit = run(async event => {
      event.preventDefault();
      const form = event.currentTarget;
      const summary = form.elements.summary.value.trim();
      if (!summary) throw new Error('摘要不能为空');
      const tags = [...new Set(form.elements.tags.value.split(/[,，、\n]/).map(value => value.trim()).filter(Boolean))];
      const button = form.querySelector('button'); button.disabled = true;
      try {
        await api(`/api/conversations/${id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({course_id: Number(form.elements.course_id.value), summary, tags, tags_allow_similar: form.elements.tags_allow_similar.checked})});
        window.vocabulary?.refreshTagVocabulary();
        await loadConversations();
        if (state.selected === String(id)) await openConversation(id);
        await loadSummary(); toast('已保存');
      } catch (error) {
        if (error.status === 409) {
          form.elements.tags_allow_similar.checked = false;
          $('#curation-tag-hint').textContent = `${error.message} 要使用新名称，请勾选“允许创建与已有标签相近的新标签”后重新保存。`;
        }
        throw error;
      } finally { button.disabled = false; }
    });
    $$('.annotation-form').forEach(form => form.onsubmit = run(async event => {
      event.preventDefault();
      const content = form.querySelector('input').value.trim();
      if (!content) throw new Error('批注内容不能为空');
      const point_ids = [...form.querySelectorAll('input[name="point_ids"]:checked')].map(input => Number(input.value));
      const button = form.querySelector('button'); button.disabled = true;
      try {
        await post('/api/annotations', {message_id: Number(form.dataset.message), annotation_type: form.querySelector('select').value, content, point_ids});
        if (state.selected === String(id)) await openConversation(id, form.dataset.message);
        await loadSummary(); toast('批注已保存');
      } finally { button.disabled = false; }
    }));
    $('#detail .suggest-points').onclick = run(async event => {
      const button = event.currentTarget; button.disabled = true; button.textContent = '分析中…';
      try {
        const result = await post(`/api/conversations/${id}/suggest-points`);
        if (result.course_suggestion) {
          const target = result.course_suggestion;
          if (confirm(`AI 建议把这个会话归入《${target.course_name}》，目前属于《${conversation.course_name}》。\n理由：${result.points.map(p => p.evidence).filter(Boolean)[0] || '无'}\n\n要更改课程吗？更改后再点击“AI 建议”，会按新课程建议知识点。`)) {
            await api(`/api/conversations/${id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({course_id: target.course_id})});
            await loadConversations();
          }
        } else {
          toast(result.added ? `已生成 ${result.added} 条知识点建议，请确认` : '没有新的建议');
        }
        if (state.selected === String(id)) await openConversation(id);
      } finally { button.disabled = false; button.textContent = 'AI 建议'; }
    });
    $$('.annotation-points-form').forEach(form => form.onsubmit = run(async event => {
      event.preventDefault();
      const point_ids = [...form.querySelectorAll('input[name="point_ids"]:checked')].map(input => Number(input.value));
      const button = form.querySelector('button'); button.disabled = true;
      try {
        await api(`/api/annotations/${form.dataset.annotation}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({point_ids})});
        if (state.selected === String(id)) await openConversation(id);
        toast(point_ids.length ? `已关联 ${point_ids.length} 个知识点` : '已取消关联知识点');
      } finally { button.disabled = false; }
    }));
    $$('.note-point-link').forEach(button => button.onclick = run(async () => {
      await switchView('vocab');
      await window.vocabulary?.openPointNotes(button.dataset.point);
    }));
    $$('.point-decision').forEach(button => button.onclick = run(async () => {
      button.disabled = true;
      await post(`/api/conversations/${id}/points/${button.dataset.point}`, {status: button.dataset.status});
      if (state.selected === String(id)) await openConversation(id);
      toast(button.dataset.status === 'CONFIRMED' ? '知识点已确认' : '知识点已拒绝');
    }));
    $$('.point-remove').forEach(button => button.onclick = run(async () => {
      button.disabled = true;
      await api(`/api/conversations/${id}/points/${button.dataset.point}`, {method: 'DELETE'});
      if (state.selected === String(id)) await openConversation(id);
      toast('已移除知识点');
    }));
    $$('.point-notes-link').forEach(button => button.onclick = run(async () => {
      await switchView('vocab');
      await window.vocabulary?.openPointNotes(button.dataset.point);
    }));
    $$('.resolve-annotation').forEach(button => button.onclick = run(async () => {
      button.disabled = true;
      await api(`/api/annotations/${button.dataset.annotation}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({is_resolved: button.dataset.resolved !== '1'})});
      if (state.selected === String(id)) await openConversation(id, button.dataset.message);
      await loadSummary(); toast(button.dataset.resolved === '1' ? '已标为未解决' : '已标为已解决');
    }));
    $$('.add-review').forEach(button => button.onclick = () => {
      const form = button.parentElement.querySelector('.review-form');
      form.classList.toggle('hidden');
      if (!form.classList.contains('hidden')) form.querySelector('[name="question"]').focus();
    });
    $$('.review-form').forEach(form => form.onsubmit = run(async event => {
      event.preventDefault();
      const question = form.elements.question.value.trim(), answer = form.elements.answer.value.trim();
      if (!question || !answer) throw new Error('问题和答案不能为空');
      const button = form.querySelector('button'); button.disabled = true;
      try {
        await post('/api/reviews', {message_id: Number(form.dataset.message), question, answer});
        if (state.selected === String(id)) await openConversation(id, form.dataset.message);
        await loadSummary(); toast('已创建复习卡');
      } finally { button.disabled = false; }
    }));
    window.knowledge?.mountMessageTools($('#detail'));
    window.importHistory?.mountConversation(data);
    if (segment?.path_message_id) {
      const main = document.createElement('button'); main.type='button'; main.className='small-button';
      main.textContent='返回主线'; main.onclick=run(() => openConversation(id,null,{resume:false}));
      $('#detail .panel-head').append(main);
    }
    if (segment && segment.total > segment.limit) {
      const header=$('#detail .panel-head');
      header.querySelector('.pill').textContent=segment.total+' 条消息';
      const pageCount=Math.ceil(segment.total/segment.limit);
      const pageNo=Math.floor(segment.start/segment.limit)+1;
      for(const place of ['top','bottom']) {
        const pager=document.createElement('form');
        pager.className='reader-pages'; pager.setAttribute('aria-label',place==='top' ? '顶部分段导航' : '底部分段导航');
        pager.innerHTML=`<span>第 ${segment.start+1}–${segment.start+data.messages.length} 条</span>
          <button type="button" class="small-button" data-prev>上一段</button><button type="button" class="small-button" data-next>下一段</button>
          <label>跳到第 <input type="number" name="page" min="1" max="${pageCount}" value="${pageNo}" required> / ${pageCount} 段</label>
          <button class="text-button" type="submit">前往</button>`;
        for(const [selector, mid] of [['[data-prev]',segment.previous_message_id],['[data-next]',segment.next_message_id]]) {
          const action=pager.querySelector(selector); action.disabled=!mid;
          action.onclick=run(() => openConversation(id,mid,{path:segment.path_message_id}));
        }
        pager.onsubmit=run(event => { event.preventDefault(); return openConversation(id,null,
          {start:(Number(pager.elements.page.value)-1)*segment.limit,path:segment.path_message_id,resume:false}); });
        if(place==='top') header.after(pager); else $('#detail').append(pager);
      }
    }
    const returnView = history.state?.returnView;
    if (returnView && VIEWS[returnView]) {
      const back = document.createElement('button');
      back.type='button'; back.className='text-button source-return'; back.textContent='返回'+VIEWS[returnView];
      back.onclick=() => history.go(-(history.state?.sourceSteps || 1)); $('#detail').prepend(back);
    }
    for (const message of $$('#detail .message')) {
      const link = document.createElement('button');
      link.type = 'button'; link.className = 'text-button message-permalink'; link.textContent = '复制链接';
      link.setAttribute('aria-label', '复制第 ' + message.querySelector('.speaker').textContent.split('#').pop() + ' 条消息的链接');
      link.onclick = run(async () => {
        await StudyRender.copyText(window.studyNavigation.messageURL(id, message.dataset.messageId,segment?.path_message_id));
        toast('已复制链接');
      });
      message.querySelector('.speaker').append(link);
    }
    if (window.studyShare) {
      const askButton = document.createElement('button');
      askButton.type = 'button'; askButton.className = 'small-button'; askButton.textContent = '用这个会话提问';
      askButton.onclick = run(() => window.studyShare.askConversation(Number(id)));
      $('#detail .detail-meta').append(askButton);
      for (const message of $$('#detail .message')) {
        const share = document.createElement('button');
        share.type = 'button'; share.className = 'text-button'; share.textContent = '分享片段';
        share.onclick = run(() => window.studyShare.shareMessage(Number(message.dataset.messageId)));
        message.append(share);
      }
    }
    const wanted = Number(focusMessageId || (resume && data.reading_state?.last_message_id));
    const targetMessage = data.messages.some(m => m.message_id === wanted) ? wanted : null;
    if (!targetMessage && matchMedia('(max-width: 920px)').matches) $('#close-reader').scrollIntoView({block:'start'});
    if (targetMessage) {
      const message = $(`#detail .message[data-message-id="${Number(targetMessage)}"]`);
      if (message) {
        message.classList.add('search-hit');
        const detail = $('#detail');
        detail.scrollTop += message.getBoundingClientRect().top - detail.getBoundingClientRect().top - 12;
        if (matchMedia('(max-width: 920px)').matches) message.scrollIntoView({block:'start'});
      }
    }
    window.usability?.trackConversation(data, Number(targetMessage) || null);
    window.usability?.savePreferences();
  } catch (error) {
    if (sequence === state.detailSeq) { $('#detail').innerHTML = '<div class="empty-state">无法加载会话，请刷新页面重试</div>'; showError(error); }
  }
}
let dueOffset=0;
for(const selector of ['#due-course','#due-limit']) $(selector).onchange=run(async () => { dueOffset=0; await loadReviews(); });
$('#due-prev').onclick=run(() => { dueOffset=Math.max(0,dueOffset-Number($('#due-limit').value)); return loadReviews(); });
$('#due-next').onclick=run(() => { dueOffset+=Number($('#due-limit').value); return loadReviews(); });
async function loadReviews() {
  const sequence = ++state.reviewSeq;
  $('#review-list').textContent = '加载中…';
  try {
    const course=$('#due-course');
    if (course.options.length===1 && state.courses) {
      for(const c of state.courses) course.add(new Option(c.course_name,c.course_id));
    }
    const params=new URLSearchParams({limit:$('#due-limit').value,offset:dueOffset});
    if(course.value) params.set('course_id',course.value);
    const queue = await api('/api/reviews/queue?'+params);
    if (sequence !== state.reviewSeq) return;
    const data=queue.items; dueOffset=queue.offset;
    $('#due-count').textContent = `${queue.total} 张`;
    $('#due-pager').classList.toggle('hidden',queue.total<=queue.limit);
    $('#due-page').textContent=`第 ${Math.floor(queue.offset/queue.limit)+1} / ${Math.max(1,Math.ceil(queue.total/queue.limit))} 页`;
    $('#due-prev').disabled=queue.offset===0; $('#due-next').disabled=queue.offset+queue.limit>=queue.total;
    $('#review-list').innerHTML = data.length ? data.map(item => `<article class="review-card"><h3>${escapeHtml(item.question)}</h3><button class="small-button reveal-answer" type="button">显示答案（空格）</button><div class="review-answer hidden"></div><div class="meta">${escapeHtml(item.course_name)} · ${escapeHtml(item.title)} · 连续答对 ${item.review_count} 次</div><div class="review-actions hidden"><button class="small-button" data-review="${item.review_card_id}" data-grade="correct">答对，延后复习（2）</button><button class="small-button" data-review="${item.review_card_id}" data-grade="wrong">答错，明天复习（1）</button></div></article>`).join('') : '<div class="empty-state">没有到期的复习卡</div>';
    $$('.review-card').forEach((card, index) => {
      const item=data[index]; card.tabIndex=-1;
      card.dataset.queueId=item.review_card_id;
      const source=document.createElement('button'); source.type='button'; source.className='text-button review-source';
      source.textContent='查看原文'; source.onclick=run(() => openLibraryMessage(item.conversation_id,item.message_id));
      card.querySelector('.meta').append(' · ',source);
      card.querySelector('.reveal-answer').onclick = () => {
        const answer = card.querySelector('.review-answer'); answer.classList.remove('hidden');
        StudyRender.render(answer, data[index].answer);
        card.querySelector('.review-actions').classList.remove('hidden');
        card.querySelector('.reveal-answer').classList.add('hidden');
        card.focus({preventScroll:true});
      };
    });
    $$('[data-review]').forEach(button => button.onclick = run(async () => {
      button.parentElement.querySelectorAll('button').forEach(item => item.disabled = true);
      try {
        const card=data.find(item => item.review_card_id===Number(button.dataset.review));
        const attempt=new URLSearchParams({grade:button.dataset.grade,expected_log_id:card.last_log_id,expected_due:card.due_at});
        await post(`/api/reviews/${card.review_card_id}/complete?`+attempt);
        state.historyOffset = 0;
        await Promise.all([loadReviews(), loadSummary(), loadReviewHistory()]); toast('已记录复习结果');
        window.reviewGrades?.showLast(card.review_card_id);
        await window.usability?.loadCards();
      } catch (error) {
        if (error.status===409) await Promise.all([loadReviews(),loadReviewHistory(),loadSummary()]);
        button.parentElement.querySelectorAll('button').forEach(item => item.disabled = false); throw error;
      }
    }));
  } catch (error) { if (sequence === state.reviewSeq) { $('#review-list').textContent = '无法加载复习队列，请刷新页面重试'; showError(error); } }
}
window.reviewPage={
  captureViewState() {
    const practice=window.rehearsal?.snapshot(); if(practice) return {practice};
    const card=document.activeElement?.closest('.review-card');
    return {course:$('#due-course').value,limit:$('#due-limit').value,offset:dueOffset,card:card?.dataset.queueId,
      revealed:card && !card.querySelector('.review-answer').classList.contains('hidden')};
  },
  async restoreViewState(saved) {
    if(saved.practice) { await window.rehearsal?.restore(saved.practice); return; }
    window.rehearsal?.scheduled();
    $('#due-course').value=saved.course || ''; $('#due-limit').value=saved.limit || '10'; dueOffset=saved.offset || 0;
    await loadReviews();
    const card=$('.review-card[data-queue-id="'+Number(saved.card)+'"]');
    if(card && saved.revealed) card.querySelector('.reveal-answer').click();
    if(card) card.querySelector('.review-source').focus({preventScroll:true});
  }
};
async function loadReviewHistory() {
  const sequence = ++state.historySeq;
  $('#history-previous').disabled = $('#history-next').disabled = true;
  try {
    const data = await api(`/api/reviews/history?limit=20&offset=${state.historyOffset}`);
    if (sequence !== state.historySeq) return;
    $('#history-info').textContent = `第 ${data.total ? Math.floor(data.offset / 20) + 1 : 0} / ${Math.ceil(data.total / 20)} 页 · 共 ${data.total} 次`;
    $('#review-history').innerHTML = data.items.length ? `<div class="table-scroll"><table><thead><tr><th>复习问题</th><th>结果</th><th>间隔变化</th><th>连续答对</th><th>复习时间（UTC）</th></tr></thead><tbody>${data.items.map(item => `<tr><td>${escapeHtml(item.question)}</td><td>${item.grade === 'correct' ? '答对' : '答错'}</td><td>${item.interval_before} → ${item.interval_after} 天</td><td>${item.streak_before} → ${item.streak_after}</td><td>${escapeHtml(item.reviewed_at)}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty-state">还没有复习记录</div>';
    window.reviewGrades?.bind(data.items);
    $('#history-previous').disabled = data.offset === 0;
    $('#history-next').disabled = data.offset + data.limit >= data.total;
  } catch (error) { if (sequence === state.historySeq) { $('#review-history').textContent = '无法加载复习记录，请刷新页面重试'; showError(error); } }
}
async function loadStats() {
  const sequence = ++state.statsSeq;
  const data = await api('/api/stats');
  if (sequence !== state.statsSeq) return;
  const render = (items, label) => items.length ? items.map(item => `<div class="stat-row"><span>${escapeHtml(item[label])}</span><strong>${item.conversations}</strong></div>`).join('') : '<div class="empty-state">暂无数据</div>';
  $('#course-stats').innerHTML = render(data.course, 'course_name');
  $('#source-stats').innerHTML = render(data.source, 'platform_name');
  $('#point-stats').innerHTML = render(data.points.map(p => ({...p, label: p.course_name ? p.course_name + ' · ' + p.point_name : p.point_name})), 'label');
  const weeks = (await api('/api/mistakes/weekly?weeks=12')).filter((w, i, all) => w.noted || w.settled || w.reviews || all.slice(0, i).some(x => x.noted || x.settled || x.reviews));
  if (sequence !== state.statsSeq) return;
  $('#weekly-stats').innerHTML = weeks.length ? `<div class="table-scroll"><table class="weekly"><thead><tr><th>周（周一起）</th><th>新增错题</th><th>已掌握</th><th>复习次数</th><th>复习答对率</th></tr></thead><tbody>${weeks.map(w => `<tr><td>${escapeHtml(w.week_start.slice(5).replace('-', ' 月 '))} 日</td><td>${w.noted}</td><td>${w.settled}</td><td>${w.reviews}</td><td>${w.reviews ? Math.round(w.correct / w.reviews * 100) + '%' : '—'}</td></tr>`).join('')}</tbody></table></div><p class="muted">错题包括疑问和 AI 答错两类批注，已掌握按标记日期所在的周统计</p>` : '<div class="empty-state">还没有错题和复习记录</div>';
  $('#review-stats').textContent = `累计复习 ${data.reviews.total} 次 · 答对 ${data.reviews.correct} 次 · 答错 ${data.reviews.wrong} 次`;
}
async function showResultsPage(offset) {
  state.offset = offset;
  clearDetail();
  window.studyNavigation?.visit('library',null,null,true);
  await loadConversations();
}
async function resetSearch() { await showResultsPage(0); }
$$('[data-view]').forEach(button => button.onclick = run(() => switchView(button.dataset.view)));
$('#search-button').onclick = run(resetSearch);
$('#query').onkeydown = run(async event => { if (event.key === 'Enter') { event.preventDefault(); await resetSearch(); } });
$('#course-filter').onchange = run(async () => { await loadPointOptions(); await resetSearch(); });
['#point-filter', '#annotation-filter', '#review-filter'].forEach(selector => $(selector).onchange = run(resetSearch));
$('#source-filter').onchange = run(resetSearch);
$('#search-mode').onchange = run(resetSearch);
$('#close-reader').onclick = closeReader;
function setFiltersVisible(visible) {
  $('#library-filters').classList.toggle('hidden', !visible);
  $('#filter-toggle').setAttribute('aria-expanded', String(visible));
}
setFiltersVisible(!matchMedia('(max-width: 720px)').matches);
$('#filter-toggle').onclick = () => setFiltersVisible($('#filter-toggle').getAttribute('aria-expanded') !== 'true');
$('#clear-library-filters').onclick = run(async () => {
  for (const field of ['#query','#course-filter','#source-filter','#point-filter','#annotation-filter','#review-filter']) $(field).value = '';
  $('#favorites-only').checked = false;
  await window.libraryTagFilter?.set(null);
  await loadPointOptions(); await resetSearch(); $('#query').focus();
});
$('#previous-page').onclick = run(() => showResultsPage(Math.max(0, state.offset - state.limit)));
$('#next-page').onclick = run(() => showResultsPage(state.offset + state.limit));
$('#history-previous').onclick = run(async () => { state.historyOffset = Math.max(0, state.historyOffset - 20); await loadReviewHistory(); });
$('#history-next').onclick = run(async () => { state.historyOffset += 20; await loadReviewHistory(); });
$('#scan').onclick = run(async () => {
  const button = $('#scan'); button.disabled = true; button.textContent = '扫描中…';
  try {
    const data = await post('/api/import/scan');
    toast(`扫描完成 · 新增 ${data.imported} · 跳过 ${data.skipped} · 失败 ${data.failed}`);
    await loadSummary(); if (state.view === 'library') await resetSearch();
  } finally { button.disabled = false; button.textContent = '扫描本机会话'; }
});
function isTyping(element) {
  return element && (element.tagName === 'INPUT' || element.tagName === 'TEXTAREA' || element.tagName === 'SELECT' || element.isContentEditable);
}
document.addEventListener('keydown', event => {
  if (state.view !== 'library' || event.defaultPrevented || event.isComposing || event.metaKey || event.ctrlKey || event.altKey || document.querySelector('dialog[open]')) return;
  if (isTyping(event.target)) { if (event.key === 'Escape') event.target.blur(); return; }
  if (event.target.closest('button,a,summary,[role=button]') && ['Enter',' ','ArrowDown','ArrowUp'].includes(event.key)) return;
  switch (event.key) {
    case 'j': case 'ArrowDown': event.preventDefault(); moveCursor(1); break;
    case 'k': case 'ArrowUp': event.preventDefault(); moveCursor(-1); break;
    case 'o': case 'Enter': event.preventDefault(); openCursor(); break;
    case 'f': event.preventDefault(); favCursor(); break;
    case '/': event.preventDefault(); $('#query').focus(); break;
    case 'Escape': if (state.selected) closeReader(); break;
  }
});
// usability.js 依赖这个 Promise：初始化完成后才解锁导航、恢复偏好。
const initialLoad = Promise.all([loadSummary(), loadFilters()]).then(() => switchView('mistakes'));
initialLoad.catch(showError);

// 演示模式：投影时整体放大一档。只改根字号，所以用 rem 写的字号和间距一起放大。
(() => {
  const button = $('#present-toggle');
  if (!button) return;
  const apply = on => {
    document.documentElement.toggleAttribute('data-present', on);
    button.setAttribute('aria-pressed', String(on));
    try { localStorage.setItem('sv-present', on ? '1' : ''); } catch {}
  };
  let saved = false;
  try { saved = localStorage.getItem('sv-present') === '1'; } catch {}
  apply(saved);
  button.onclick = () => apply(!document.documentElement.hasAttribute('data-present'));
})();
