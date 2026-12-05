/* 错题本：按知识点收拢疑问、AI 答错和常错卡。数据全部来自 /api/mistakes。 */
(() => {
  const KIND = {question: '疑问', correction: 'AI 答错', card: '常错卡'};
  const filters = {status: 'open', kind: '', course: ''};
  const RULE = {
    pushback_admitted: 'AI 承认答错',
    self_corrected: 'AI 自行更正',
    ends_confused: '会话结束时仍有疑问',
    repeated_confusion: '多次表示不理解',
    group_recheck: '其他成员发现过相同错误',
  };
  const INBOX_SHOWN = 3;
  let sequence = 0, inboxSequence = 0;

  function day(value) {
    if (!value) return '';
    const date = new Date(value.includes('T') ? value : value.replace(' ', 'T') + 'Z');
    return Number.isNaN(date.getTime()) ? '' : `${date.getMonth() + 1} 月 ${date.getDate()} 日`;
  }
  function dueText(item) {
    if (item.card_status === 'COMPLETED') return '已完成';
    const due = new Date(item.due_at.replace(' ', 'T') + 'Z');
    const days = Math.round((due - Date.now()) / 86400000);
    if (item.overdue) return days <= -1 ? `逾期 ${-days} 天` : '今天到期';
    return days <= 1 ? '明天复习' : `${days} 天后复习`;
  }
  function itemHtml(item) {
    const source = `<button class="eb-source text-button" type="button" data-cid="${item.conversation_id}" data-mid="${item.message_id}">《${escapeHtml(item.title)}》#${item.seq_no}</button>`;
    let meta, actions;
    if (item.kind === 'card') {
      meta = `答错 ${item.lapse_count} 次 · 连续答对 ${Math.min(item.review_count, 3)}/3 · <span class="${item.overdue && !item.is_resolved ? 'eb-due' : ''}">${dueText(item)}</span>`;
      actions = item.overdue && !item.is_resolved ? '<button class="small-button eb-review" type="button">去复习</button>' : '';
    } else {
      meta = `${day(item.created_at)}添加${item.is_resolved ? ` · ${day(item.updated_at)}掌握` : ''}`;
      actions = `<button class="small-button eb-resolve" type="button" data-id="${item.id}" data-resolved="${item.is_resolved ? 1 : 0}">${item.is_resolved ? '标为未掌握' : '标为已掌握'}</button>`
        + (item.has_card ? '<span class="eb-has-card">已有复习卡</span>' : `<button class="text-button eb-card" type="button" data-id="${item.id}">生成复习卡</button>`);
    }
    return `<li class="eb-item kind-${item.kind}${item.is_resolved ? ' done' : ''}">
      <span class="eb-kind">${KIND[item.kind]}</span>
      <div class="eb-body"><p class="eb-text">${escapeHtml(item.content)}</p><p class="eb-meta">${source} · ${meta}</p></div>
      <div class="eb-actions">${actions}</div>
    </li>`;
  }
  function groupHtml(group, top) {
    const counts = Object.entries(group.counts).filter(([, n]) => n).map(([kind, n]) => `${KIND[kind]} ${n}`).join(' · ');
    const width = top ? Math.max(4, Math.round(group.priority / top * 100)) : 0;
    return `<section class="eb-group">
      <header class="eb-group-head">
        <div><h2>${escapeHtml(group.point_name)}</h2><p class="muted">${escapeHtml(group.course_name)} · ${counts}</p></div>
        ${group.priority ? `<div class="eb-priority"><span>优先级 ${group.priority}</span><i style="--w:${width}%"></i></div>` : ''}
      </header>
      ${group.priority && group.priority === top ? '<details class="eb-why"><summary>排序规则</summary>优先级 = 未掌握的疑问 ×3 + 未掌握的 AI 答错 ×2 + 未掌握的常错卡 ×2 + 逾期的复习卡 ×1</details>' : ''}
      ${group.point_id === null ? '<p class="eb-unclassified">这些会话还没有归入知识点 <button class="text-button eb-classify" type="button">用 AI 建议知识点</button></p>' : ''}
      <ol class="eb-items">${group.items.map(itemHtml).join('')}</ol>
    </section>`;
  }
  function summaryHtml(s) {
    const cell = (value, label, extra = '') => `<div class="eb-stat${extra}"><strong>${value}</strong><span>${label}</span></div>`;
    return cell(s.question, '未掌握的疑问', ' q') + cell(s.correction, '未掌握的 AI 答错', s.correction ? ' warn' : '') + cell(s.card, '未掌握的常错卡', ' c')
      + cell(s.points, '涉及的知识点')
      + `<p class="eb-week">近 7 天新增 ${s.week.new} 条，掌握 ${s.week.mastered} 条，累计掌握 ${s.mastered} 条</p>`;
  }
  async function load() {
    const current = ++sequence;
    const params = new URLSearchParams({status: filters.status});
    if (filters.kind) params.set('kind', filters.kind);
    if (filters.course) params.set('course_id', filters.course);
    $('#eb-groups').setAttribute('aria-busy', 'true');
    let data, courses;
    try {
      [data, courses] = await Promise.all([api(`/api/mistakes?${params}`), state.courses ? Promise.resolve(state.courses) : api('/api/courses'), loadInbox()]);
    } finally { if (current === sequence) $('#eb-groups').setAttribute('aria-busy', 'false'); }
    if (current !== sequence) return;
    const select = $('#eb-course');
    if (select.options.length <= 1) select.innerHTML = '<option value="">全部课程</option>' + courses.filter(c => c.course_code !== 'GEN').map(c => `<option value="${c.course_id}">${escapeHtml(c.course_name)}</option>`).join('');
    $('#eb-summary').innerHTML = summaryHtml(data.summary);
    const top = Math.max(0, ...data.groups.map(g => g.priority));
    const empty = filters.status === 'mastered' ? '还没有已掌握的错题' : '没有未掌握的错题<br><span class="muted">阅读会话时，可以在消息下方记录疑问或标记 AI 答错</span><br><button class="text-button eb-go-library" type="button">去会话库</button>';
    $('#eb-groups').innerHTML = data.groups.length ? data.groups.map(g => groupHtml(g, top)).join('') : `<div class="empty-state">${empty}</div>`;
    $('#eb-groups').setAttribute('aria-busy', 'false');
    $$('#eb-groups .eb-source').forEach(button => button.onclick = run(() => openLibraryMessage(button.dataset.cid, button.dataset.mid)));
    $$('#eb-groups .eb-go-library').forEach(button => button.onclick = run(() => switchView('library')));
    $$('#eb-groups .eb-review').forEach(button => button.onclick = run(() => switchView('review')));
    $$('#eb-groups .eb-resolve').forEach(button => button.onclick = run(async () => {
      button.disabled = true;
      const resolved = button.dataset.resolved !== '1';
      try {
        await api(`/api/annotations/${button.dataset.id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({is_resolved: resolved})});
      } finally { button.disabled = false; }
      toast(resolved ? '已标为已掌握' : '已标为未掌握');
      await load();
    }));
    $$('#eb-groups .eb-classify').forEach(button => button.onclick = run(async () => {
      button.disabled = true; button.textContent = '分析中…';
      try {
        const result = await post('/api/classify/unclassified');
        toast(`已为 ${result.conversations} 个会话生成 ${result.proposed} 条知识点建议${result.course_suggestions ? `和 ${result.course_suggestions} 条课程建议` : ''}，请在会话中确认`);
        await load();
      } finally { button.disabled = false; }
    }));
    $$('#eb-groups .eb-card').forEach(button => button.onclick = run(async () => {
      button.disabled = true;
      try { await post(`/api/mistakes/${button.dataset.id}/card`, {}); } finally { button.disabled = false; }
      toast('已生成复习卡');
      await load();
    }));
  }

  /* ———— 导入体检：规则从对话里找出的候选，学生确认后才算错题 ———— */
  // What the student reads first: the finding itself, without the rule's boilerplate prefix.
  function candidateText(c) {
    if (c.rule === 'pushback_admitted') {
      const [said, admitted] = c.suggestion.replace(/^学生指出：/, '').split('\nAI 随后承认：');
      return `<span class="eb-said">你：${escapeHtml(said)}</span>${admitted ? `<span class="eb-said">AI：${escapeHtml(admitted)}</span>` : ''}`;
    }
    if (c.rule === 'self_corrected') return `<span class="eb-said">AI 更正：${escapeHtml(c.suggestion.replace(/^AI 在后面自己更正：/, ''))}</span>`;
    if (c.rule === 'group_recheck') return escapeHtml(c.suggestion.replace(/^小组里有人发现 AI 在这个知识点说错过，这条回答可能也有同样的问题：/, '其他成员发现：'));
    return escapeHtml(c.evidence);
  }
  function candidateHtml(c) {
    const kind = c.annotation_type === 'CORRECTION' ? 'correction' : 'question';
    const where = [c.course_name, c.point_name].filter(Boolean).map(escapeHtml).join(' · ');
    const said = '查看原文';
    return `<li class="eb-item eb-cand kind-${kind}" data-id="${c.candidate_id}">
      <span class="eb-kind">${KIND[kind]}</span>
      <div class="eb-body">
        <p class="eb-text">${candidateText(c)}</p>
        <p class="eb-meta">${RULE[c.rule] || c.rule} · <button class="eb-source text-button" type="button" data-cid="${c.conversation_id}" data-mid="${c.message_id}">《${escapeHtml(c.title)}》#${c.seq_no}</button>${where ? ` · ${where}` : ''}</p>
        <details class="eb-evidence"><summary>${said}</summary><p>${escapeHtml(c.excerpt)}${c.length > 260 ? '…' : ''}</p></details>
        <div class="eb-edit" hidden><textarea rows="3" maxlength="2000" aria-label="加入错题本时的笔记">${escapeHtml(c.suggestion)}</textarea></div>
      </div>
      <div class="eb-actions" role="group" aria-label="处理这条待确认的错题">
        <button class="button" type="button" data-decide="confirm">加入错题本</button>
        <button class="text-button" type="button" data-decide="edit">编辑</button>
        <button class="text-button" type="button" data-decide="reject">忽略</button>
      </div>
    </li>`;
  }
  function inboxHead(data, scanned) {
    const decided = data.confirmed + data.rejected;
    const history = decided ? `已加入 ${data.confirmed} 条，忽略 ${data.rejected} 条` : '';
    if (!data.total) {
      return `<header class="eb-inbox-head"><div>
        <h2 id="eb-inbox-title" tabindex="-1">${scanned ? '没有待确认的错题' : '导入体检'}</h2>
        <p>${scanned ? history : '检测会话中 AI 承认答错、以及到会话结束仍有疑问的地方'}</p></div>
        <div class="eb-inbox-tools"><button class="small-button" type="button" data-scan>${scanned ? '重新检测' : '开始检测'}</button>${scanned ? '<button class="text-button" type="button" data-close>收起</button>' : ''}</div></header>`;
    }
    return `<header class="eb-inbox-head"><div>
      <h2 id="eb-inbox-title" tabindex="-1">待确认的错题 <span id="eb-inbox-count" class="pill">${data.total}</span></h2>
      <p>导入时自动检测，加入后才计入错题本</p></div>
      <div class="eb-inbox-tools"><button class="small-button" type="button" data-scan>重新检测</button></div></header>`;
  }
  let inboxClosed = false;
  async function loadInbox(scanned = false) {
    const current = ++inboxSequence;
    const box = $('#eb-inbox');
    const data = await api(`/api/mistakes/candidates?limit=${INBOX_SHOWN}`);
    if (current !== inboxSequence) return;
    const never = !data.total && !data.confirmed && !data.rejected;
    box.hidden = inboxClosed || (!data.total && !never && !scanned);
    if (box.hidden) return;
    const more = data.total - data.items.length;
    box.innerHTML = inboxHead(data, scanned || !never)
      + (data.items.length ? `<ol class="eb-items">${data.items.map(candidateHtml).join('')}</ol>` : '')
      + (more > 0 ? `<p class="eb-inbox-more muted">另有 ${more} 条</p>` : '');
    wireInbox(box);
  }
  function wireInbox(box) {
    box.querySelector('[data-scan]').onclick = run(async event => {
      const button = event.currentTarget;
      button.disabled = true; button.textContent = '检测中…';
      let result;
      try { result = await post('/api/mistakes/scan', {}); } finally { button.disabled = false; }
      inboxClosed = false;
      toast(result.added ? `新增 ${result.added} 条待确认` : '没有新的待确认项');
      await loadInbox(true);
      $('#eb-inbox-title')?.focus({preventScroll: true});
    });
    const close = box.querySelector('[data-close]');
    if (close) close.onclick = () => { inboxClosed = true; box.hidden = true; };
    box.querySelectorAll('.eb-source').forEach(button => button.onclick = run(() => openLibraryMessage(button.dataset.cid, button.dataset.mid)));
    box.querySelectorAll('[data-decide]').forEach(button => button.onclick = run(() => decide(button.closest('.eb-cand'), button.dataset.decide, button)));
  }
  async function decide(li, decision, button) {
    if (decision === 'edit') {
      const edit = li.querySelector('.eb-edit');
      edit.hidden = !edit.hidden;
      button.textContent = edit.hidden ? '编辑' : '取消编辑';
      if (!edit.hidden) edit.querySelector('textarea').focus();
      return;
    }
    const id = li.dataset.id;
    const edit = li.querySelector('.eb-edit');
    const content = !edit.hidden ? edit.querySelector('textarea').value.trim() : '';
    li.querySelectorAll('button').forEach(b => b.disabled = true);
    try {
      await post(`/api/mistakes/candidates/${id}/${decision}`, decision === 'confirm' && content ? {content} : {});
    } catch (error) { li.querySelectorAll('button').forEach(b => b.disabled = false); throw error; }
    // Animate the row away, then hand focus to the next candidate so keyboard users keep their place.
    const next = li.nextElementSibling || li.previousElementSibling;
    li.classList.add('leaving');
    await new Promise(resolve => setTimeout(resolve, matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 200));
    toast(decision === 'confirm' ? '已加入错题本' : '已忽略');
    await (decision === 'confirm' ? load() : loadInbox());
    const target = next && $(`#eb-inbox .eb-cand[data-id="${next.dataset.id}"] [data-decide="confirm"]`);
    (target || $('#eb-inbox-title') || $('#page-title'))?.focus({preventScroll: true});
  }
  $$('#eb-status input').forEach(input => input.onchange = run(async () => { filters.status = input.value; await load(); }));
  $$('#eb-kind input').forEach(input => input.onchange = run(async () => { filters.kind = input.value; await load(); }));
  $('#eb-course').onchange = run(async event => { filters.course = event.target.value; await load(); });
  window.errorbook = {load, loadInbox};
})();
