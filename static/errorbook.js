/* 错题本：按知识点收拢疑问、AI 答错和常错卡。数据全部来自 /api/mistakes。 */
(() => {
  const KIND = {question: '疑问', correction: 'AI 答错', card: '常错卡'};
  const filters = {status: 'open', kind: '', course: ''};
  const RULE = {
    pushback_admitted: '你提出质疑后，AI 承认说错了',
    self_corrected: 'AI 在后面自己改口了',
    ends_confused: '对话结束时你还在说没懂',
    repeated_confusion: '同一段对话里你多次说没懂',
    group_recheck: '小组里别人在同一知识点发现过这个错',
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
      meta = `${day(item.created_at)}记下${item.is_resolved ? ` · ${day(item.updated_at)}弄懂` : ''}`;
      actions = `<button class="small-button eb-resolve" type="button" data-id="${item.id}" data-resolved="${item.is_resolved ? 1 : 0}">${item.is_resolved ? '其实还没懂' : '弄懂了'}</button>`
        + (item.has_card ? '<span class="eb-has-card">已有卡</span>' : `<button class="text-button eb-card" type="button" data-id="${item.id}">出一张卡</button>`);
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
        ${group.priority ? `<div class="eb-priority"><span>优先 ${group.priority}</span><i style="--w:${width}%"></i></div>` : ''}
      </header>
      ${group.priority && group.priority === top ? '<details class="eb-why"><summary>为什么排第一</summary>优先分 = 没懂的疑问 ×3 + 没核对的 AI 答错 ×2 + 还不稳的卡 ×2 + 逾期的卡 ×1。分数越高，越该先补。</details>' : ''}
      ${group.point_id === null ? '<p class="eb-unclassified">这些对话还没挂到知识点上，所以没法和同类的错放在一起。<button class="text-button eb-classify" type="button">让 AI 给没归类的对话提建议 →</button></p>' : ''}
      <ol class="eb-items">${group.items.map(itemHtml).join('')}</ol>
    </section>`;
  }
  function summaryHtml(s) {
    const cell = (value, label, extra = '') => `<div class="eb-stat${extra}"><strong>${value}</strong><span>${label}</span></div>`;
    return cell(s.question, '个疑问没弄懂', ' q') + cell(s.correction, '处 AI 答错待核对', s.correction ? ' warn' : '') + cell(s.card, '张卡还不稳', ' c')
      + cell(s.points, '个知识点有漏洞')
      + `<p class="eb-week">最近 7 天新记下 <b>${s.week.new}</b> 个错，弄懂 <b>${s.week.mastered}</b> 个；累计已攻克 ${s.mastered} 个。</p>`;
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
    const empty = filters.status === 'mastered' ? '还没有攻克的错题。' : '这里空着——要么真都懂了，要么还没在对话里标过疑问。读对话时遇到没懂的、发现 AI 说错的，在那条消息下记一笔就会出现在这里。';
    $('#eb-groups').innerHTML = data.groups.length ? data.groups.map(g => groupHtml(g, top)).join('') : `<div class="empty-state">${empty}</div>`;
    $('#eb-groups').setAttribute('aria-busy', 'false');
    $$('#eb-groups .eb-source').forEach(button => button.onclick = run(() => openLibraryMessage(button.dataset.cid, button.dataset.mid)));
    $$('#eb-groups .eb-review').forEach(button => button.onclick = run(() => switchView('review')));
    $$('#eb-groups .eb-resolve').forEach(button => button.onclick = run(async () => {
      button.disabled = true;
      const resolved = button.dataset.resolved !== '1';
      try {
        await api(`/api/annotations/${button.dataset.id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({is_resolved: resolved})});
      } finally { button.disabled = false; }
      toast(resolved ? '记为弄懂了' : '重新放回错题本');
      await load();
    }));
    $$('#eb-groups .eb-classify').forEach(button => button.onclick = run(async () => {
      button.disabled = true; button.textContent = '正在读这些对话…';
      try {
        const result = await post('/api/classify/unclassified');
        toast(`读了 ${result.conversations} 段对话，提出 ${result.proposed} 个知识点${result.course_suggestions ? `，${result.course_suggestions} 段可能放错了课` : ''}；去会话里确认`);
        await load();
      } finally { button.disabled = false; }
    }));
    $$('#eb-groups .eb-card').forEach(button => button.onclick = run(async () => {
      button.disabled = true;
      try { await post(`/api/mistakes/${button.dataset.id}/card`, {}); } finally { button.disabled = false; }
      toast('已出卡，复习队列里马上能做');
      await load();
    }));
  }

  /* ———— 导入体检：规则从对话里找出的候选，学生确认后才算错题 ———— */
  // What the student reads first: the finding itself, without the rule's boilerplate prefix.
  function candidateText(c) {
    if (c.rule === 'pushback_admitted') {
      const [said, admitted] = c.suggestion.replace(/^学生指出：/, '').split('\nAI 随后承认：');
      return `<span class="eb-said">你说：${escapeHtml(said)}</span>${admitted ? `<span class="eb-said">AI 承认：${escapeHtml(admitted)}</span>` : ''}`;
    }
    if (c.rule === 'self_corrected') return `<span class="eb-said">AI 改口：${escapeHtml(c.suggestion.replace(/^AI 在后面自己更正：/, ''))}</span>`;
    if (c.rule === 'group_recheck') return escapeHtml(c.suggestion.replace(/^小组里有人发现 AI 在这个知识点说错过，这条回答可能也有同样的问题：/, '组里发现过：'));
    return escapeHtml(c.evidence);
  }
  function candidateHtml(c) {
    const kind = c.annotation_type === 'CORRECTION' ? 'correction' : 'question';
    const where = [c.course_name, c.point_name].filter(Boolean).map(escapeHtml).join(' · ');
    const said = c.annotation_type === 'CORRECTION' ? '看 AI 当时的回答' : '看你当时的整句话';
    return `<li class="eb-item eb-cand kind-${kind}" data-id="${c.candidate_id}">
      <span class="eb-kind">${kind === 'correction' ? '可能答错' : '可能没懂'}</span>
      <div class="eb-body">
        <p class="eb-text">${candidateText(c)}</p>
        <p class="eb-meta">依据：${RULE[c.rule] || c.rule} · <button class="eb-source text-button" type="button" data-cid="${c.conversation_id}" data-mid="${c.message_id}">《${escapeHtml(c.title)}》#${c.seq_no}</button>${where ? ` · ${where}` : ''}</p>
        <details class="eb-evidence"><summary>${said}</summary><p>${escapeHtml(c.excerpt)}${c.length > 260 ? '…' : ''}</p></details>
        <div class="eb-edit" hidden><textarea rows="3" maxlength="2000" aria-label="收进错题本时的笔记">${escapeHtml(c.suggestion)}</textarea></div>
      </div>
      <div class="eb-actions" role="group" aria-label="处理这条候选">
        <button class="button" type="button" data-decide="confirm">收进错题本</button>
        <button class="text-button" type="button" data-decide="edit">改一下</button>
        <button class="text-button" type="button" data-decide="reject">不是</button>
      </div>
    </li>`;
  }
  function inboxHead(data, scanned) {
    const decided = data.confirmed + data.rejected;
    const rate = data.confirm_rate == null ? '' : `之前的提议里，你收下了 ${data.confirmed} 条、标了 ${data.rejected} 条“不是”（确认率 ${Math.round(data.confirm_rate * 100)}%）。`;
    if (!data.total) {
      return `<header class="eb-inbox-head"><div><p class="eyebrow">导入体检</p>
        <h2 id="eb-inbox-title" tabindex="-1">${scanned ? '这次没找到新的可疑之处' : '让 StudyVault 先帮你翻一遍对话'}</h2>
        <p>${scanned ? rate || '规则没在对话里看到“AI 被指出说错”或“到最后还没懂”的地方。' : '本机规则会找两类地方：你指出后 AI 承认说错的回答，以及你到最后还说没懂的提问。找到的只是候选，你点“收进错题本”才算数。'}</p></div>
        <div class="eb-inbox-tools"><button class="small-button" type="button" data-scan>${scanned ? '再体检一次' : '体检全部对话'}</button>${scanned ? '<button class="text-button" type="button" data-close>收起</button>' : ''}</div></header>`;
    }
    return `<header class="eb-inbox-head"><div><p class="eyebrow">导入体检 · 本机规则找出的候选，确认后才进错题本</p>
      <h2 id="eb-inbox-title" tabindex="-1">有 <span id="eb-inbox-count">${data.total}</span> 处可能没弄懂或 AI 答错的地方</h2>
      ${decided ? `<p>${rate}</p>` : ''}</div>
      <div class="eb-inbox-tools"><button class="small-button" type="button" data-scan>再体检一次</button></div></header>`;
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
      + (more > 0 ? `<p class="eb-inbox-more muted">还有 ${more} 条，处理完上面的会接着补上来。</p>` : '');
    wireInbox(box);
  }
  function wireInbox(box) {
    box.querySelector('[data-scan]').onclick = run(async event => {
      const button = event.currentTarget;
      button.disabled = true; button.textContent = '正在体检…';
      let result;
      try { result = await post('/api/mistakes/scan', {}); } finally { button.disabled = false; }
      inboxClosed = false;
      toast(`读了 ${result.conversations} 段对话，新发现 ${result.added} 处候选`);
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
      button.textContent = edit.hidden ? '改一下' : '不改了';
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
    toast(decision === 'confirm' ? '已收进错题本' : '已标为“不是”，下次体检不会再提这一处');
    await (decision === 'confirm' ? load() : loadInbox());
    const target = next && $(`#eb-inbox .eb-cand[data-id="${next.dataset.id}"] [data-decide="confirm"]`);
    (target || $('#eb-inbox-title') || $('#page-title'))?.focus({preventScroll: true});
  }
  $$('#eb-status input').forEach(input => input.onchange = run(async () => { filters.status = input.value; await load(); }));
  $$('#eb-kind input').forEach(input => input.onchange = run(async () => { filters.kind = input.value; await load(); }));
  $('#eb-course').onchange = run(async event => { filters.course = event.target.value; await load(); });
  window.errorbook = {load, loadInbox};
})();
