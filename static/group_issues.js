/* 小组 · 共性问题汇总：各成员同步错题本后，按知识点看几个人卡住、大家问得最多的问题、
   AI 在多人那里说错的地方；可以用组里发现的 AI 错误回查自己的对话，也能导出给老师的 Markdown。
   数据来自 /api/study/groups/{mid}/issues/*（个人库代理小组服务，成员昵称不出现在汇总里）。 */
(() => {
  const esc = escapeHtml;
  const KIND = {question: '疑问', correction: 'AI 答错', card: '常错卡'};
  let member = null, data = null, course = '', courseChosen = false, selected = null, sequence = 0, preview = null;
  // Notes are typed in Markdown-ish chat style; the summary reads better without the markup.
  const tidy = text => String(text ?? '').replace(/\*\*|__|`/g, '')
    .replace(/^你：|^对话结束时还没弄懂：|^这段对话里 ?\d+ ?次说没懂，最后一次：|^学生指出：/, '').replace('\nAI 随后承认：', '\nAI：');

  const base = () => `/api/study/groups/${member.membership_id}/issues`;
  const keyed = (path, params = {}) => `${base()}${path}?${new URLSearchParams({...params, membership_key: member.membership_key})}`;
  function when(value) {
    if (!value) return '';
    const date = new Date(value.includes('T') ? value : value.replace(' ', 'T') + 'Z');
    if (Number.isNaN(date.getTime())) return '';
    return `${date.getMonth() + 1}/${date.getDate()} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
  }
  function host() { return $('#gc-panel'); }

  function stats(d) {
    const t = d.totals;
    const cell = (n, label, cls = '') => `<div class="${cls}"><strong>${n}</strong><span>${label}</span></div>`;
    return `<div class="gc-stats">${cell(t.shared_topics, '多人未掌握的知识点', 'stuck')}${cell(t.shared_errors, '多人遇到的 AI 答错', 'wrong')}`
      + `${cell(t.open, '未掌握的错题')}${cell(t.topics, '涉及的知识点')}</div>`;
  }
  function topicRow(t) {
    const label = t.me === 'stuck' ? '，你未掌握' : t.me === 'cleared' ? '，你已掌握' : '';
    return `<tr data-topic="${esc(t.topic_key)}" class="${t.me === 'stuck' ? 'is-me' : ''}" aria-selected="${t.topic_key === selected}" tabindex="0"
        aria-label="${esc(t.point || '未归类')}：未掌握 ${t.stuck} 人，已掌握 ${t.cleared} 人${label}">
      <th scope="row">${esc(t.point || '未归类')}<small>${esc(t.course)} · ${KIND.question} ${t.question} · ${KIND.correction} ${t.correction} · ${KIND.card} ${t.card}</small></th>
      <td class="gc-num stuck">${t.stuck}</td><td class="gc-num ok">${t.cleared}</td>
      <td><span class="gc-bar" style="--s:${t.stuck};--r:${t.cleared};--t:${Math.max(data.members, t.members)}" aria-hidden="true"><i></i><i></i><i></i></span></td>
    </tr>`;
  }
  function clusterCard(c, withTopic = false) {
    const who = c.members > 1 ? `<b>${c.members} 人</b>遇到` : '1 人遇到';
    const open = c.open_members ? `，${c.open_members} 人未掌握` : '，都已掌握';
    const where = withTopic ? ` · ${esc(c.point || '未归类')}` : '';
    const variants = c.variants.length ? `<details><summary>其他说法（${c.variants.length}）</summary><ul>${c.variants.map(v => `<li>${esc(tidy(v))}</li>`).join('')}</ul></details>` : '';
    return `<li class="gc-card ${c.family}"><p class="gc-text" style="white-space:pre-line">${esc(tidy(c.text))}</p>
      <p class="gc-meta">${who}${open}${where}${c.mine ? '<span class="gc-mine">· 包括你</span>' : ''}</p>${variants}</li>`;
  }
  function detail(topic) {
    if (!topic) return '<p class="gc-empty">选择左侧的知识点查看详情</p>';
    const questions = topic.clusters.filter(c => c.family === 'question');
    const wrong = topic.clusters.filter(c => c.family === 'correction');
    const more = topic.more_clusters ? `<p class="gc-empty">另有 ${topic.more_clusters} 个只出现一次的问题</p>` : '';
    return `<h3>${esc(topic.point || '未归类')}：常见疑问</h3>
      ${questions.length ? `<ol class="gc-list">${questions.map(c => clusterCard(c)).join('')}</ol>` : '<p class="gc-empty">这个知识点没有疑问，只有常错卡或数量统计</p>'}
      ${wrong.length ? `<h3>AI 答错</h3><ol class="gc-list">${wrong.map(c => clusterCard(c)).join('')}</ol>` : ''}${more}`;
  }
  function render() {
    const d = data;
    const topic = d.topics.find(t => t.topic_key === selected) || d.topics[0];
    selected = topic?.topic_key ?? null;
    const multi = d.topics.filter(t => t.members >= 2);
    const shared = multi.length ? multi : d.topics, lone = multi.length ? d.topics.filter(t => t.members < 2) : [];
    const sync = d.my_sync ? `你上次同步：${when(d.my_sync.synced_at)}，${d.my_sync.item_count} 条` : '你还没有同步错题本';
    const courses = d.courses.length > 1 || course
      ? `<label class="gc-filter">课程 <select id="gc-course"><option value="">全部</option>${d.courses.map(c => `<option ${c.course === course ? 'selected' : ''}>${esc(c.course)}</option>`).join('')}</select></label>` : '';
    host().innerHTML = `<div class="panel-head"><div><p class="eyebrow">${esc(member.name)} · 成员 ${d.members} · 已同步 ${d.synced_members}${d.last_synced_at ? ` · 最近同步 ${when(d.last_synced_at)}` : ''}</p>
        <h2 id="gc-title">共性问题汇总</h2><p class="muted">汇总中不显示成员昵称 · ${sync}</p></div>
        <div class="gc-actions">${courses}<button type="button" class="button" id="gc-sync-open" aria-haspopup="dialog">同步错题本…</button>
          <button type="button" class="small-button" id="gc-export">导出 Markdown</button></div></div>
      ${d.totals.topics ? stats(d) + `<div class="gc-grid">
        <div><h3>按知识点统计</h3><table class="gc-points"><caption class="sr-only">各知识点未掌握和已掌握的人数，选择一行查看详情</caption>
          <thead><tr><th scope="col">知识点</th><th scope="col">未掌握</th><th scope="col">已掌握</th><th scope="col"><span class="sr-only">分布</span></th></tr></thead>
          <tbody>${shared.map(topicRow).join('')}</tbody></table>
          ${lone.length ? `<details class="gc-more"><summary>另有 ${lone.length} 个知识点只有 1 人记录</summary><table class="gc-points"><caption class="sr-only">只有 1 人记录的知识点</caption><tbody>${lone.map(topicRow).join('')}</tbody></table></details>` : ''}</div>
        <div id="gc-detail" aria-live="polite">${detail(topic)}</div></div>
        ${d.shared_errors.length ? `<section class="gc-recheck" aria-labelledby="gc-recheck-title"><h3 id="gc-recheck-title">多人遇到的 AI 答错</h3>
          <p class="muted">在你的会话中搜索与成员发现的 AI 答错相似的回答</p>
          <ol class="gc-list">${d.shared_errors.slice(0, 3).map(c => clusterCard(c, true)).join('')}</ol>
          ${d.shared_errors.length > 3 ? `<details class="gc-more"><summary>另有 ${d.shared_errors.length - 3} 条</summary><ol class="gc-list">${d.shared_errors.slice(3).map(c => clusterCard(c, true)).join('')}</ol></details>` : ''}
          <button type="button" class="small-button" id="gc-recheck">回查你的会话</button><div id="gc-recheck-result" aria-live="polite"></div></section>`
          : `<section class="gc-recheck"><h3>回查你的会话</h3><p class="muted">在你的会话中搜索与成员发现的 AI 答错相似的回答</p>
          <button type="button" class="small-button" id="gc-recheck">回查你的会话</button><div id="gc-recheck-result" aria-live="polite"></div></section>`}`
      : `<p class="gc-empty">还没有成员同步错题本。你同步后，请其他成员在各自的 StudyVault 中同步。</p>`}`;
    wire();
  }
  function wire() {
    $('#gc-sync-open').onclick = run(openSync);
    $('#gc-export').onclick = run(exportReport);
    $('#gc-course')?.addEventListener('change', run(async e => { course = e.target.value; courseChosen = true; selected = null; await load(); }));
    $('#gc-recheck')?.addEventListener('click', run(recheck));
    $$('#gc-panel .gc-points tbody tr[data-topic]').forEach(row => {
      const pick = () => {
        selected = row.dataset.topic;
        $$('#gc-panel .gc-points tbody tr').forEach(r => r.setAttribute('aria-selected', String(r === row)));
        $('#gc-detail').innerHTML = detail(data.topics.find(t => t.topic_key === selected));
      };
      row.onclick = pick;
      row.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } };
    });
  }
  async function load() {
    if (!member) return;
    const current = ++sequence;
    const panel = host();
    panel.setAttribute('aria-busy', 'true');
    try {
      let result = await api(keyed('/summary', course ? {course} : {}));
      // A group usually studies one course together: open on the course most members have notes in.
      if (!courseChosen && !course && result.courses.length > 1 && result.courses[0].members >= 2) {
        course = result.courses[0].course;
        result = await api(keyed('/summary', {course}));
      }
      if (current !== sequence) return;
      data = result;
      render();
    } catch (error) {
      if (current !== sequence) return;
      panel.innerHTML = `<div class="panel-head"><h2 id="gc-title">共性问题汇总</h2></div><p class="gc-empty">${esc(error.message || '无法加载汇总')}。请确认小组服务已启动，然后刷新页面。</p>`;
    } finally { if (current === sequence) panel.setAttribute('aria-busy', 'false'); }
  }

  /* ———— 同步：先预览将发送的每一条，可去掉不想给组里看的 ———— */
  function syncDialog() {
    let dialog = $('#gc-sync');
    if (dialog) return dialog;
    dialog = document.createElement('dialog');
    dialog.id = 'gc-sync'; dialog.className = 'gc-sync';
    dialog.setAttribute('aria-labelledby', 'gc-sync-title');
    document.body.append(dialog);
    return dialog;
  }
  function previewBody(p) {
    const c = p.counts;
    const items = p.items.map(i => `<li><label><input type="checkbox" data-key="${i.issue_key}" checked>
      <span class="eb-kind kind-${i.kind}" style="--kind:var(--${i.kind === 'question' ? 'stuck' : i.kind === 'correction' ? 'ai-wrong' : 'shaky'})">${KIND[i.kind]}</span>
      <span>${i.content ? esc(i.content) : '<i class="muted">（只同步数量）</i>'}<small>${esc(i.course)}${i.point ? ' · ' + esc(i.point) : ''}${i.resolved ? ' · 已掌握' : ''}</small>
      ${i.hidden.length ? `<span class="gc-hidden">已隐去：${i.hidden.map(esc).join('、')}</span>` : ''}</span></label></li>`).join('');
    return `<h2 id="gc-sync-title">同步错题本到「${esc(p.group)}」</h2>
      <p class="muted">只同步勾选的条目，不含会话标题和原文。汇总中不显示你的昵称「${esc(p.alias)}」。</p>
      <fieldset class="seg" style="margin-top:12px"><legend class="sr-only">同步方式</legend>
        <label><input type="radio" name="gc-mode" value="text" ${p.mode === 'text' ? 'checked' : ''}><span>同步内容</span></label>
        <label><input type="radio" name="gc-mode" value="count" ${p.mode === 'count' ? 'checked' : ''}><span>只同步数量</span></label></fieldset>
      <p class="gc-diff"><span>共 <b>${c.total}</b> 条</span><span>疑问 <b>${c.question}</b></span><span>AI 答错 <b>${c.correction}</b></span><span>常错卡 <b>${c.card}</b></span><span>未掌握 <b>${c.open}</b></span>${c.hidden ? `<span>已隐去个人信息 <b>${c.hidden}</b></span>` : ''}</p>
      ${p.items.length ? `<ol>${items}</ol>` : '<p class="gc-empty">错题本中没有错题。同步后，汇总会把你计为 0 条。</p>'}
      <form method="dialog" class="dialog-actions"><span class="muted" id="gc-sync-count" role="status"></span>
        <button value="" class="small-button" type="submit">取消</button><button value="sync" class="button" type="submit" id="gc-sync-go">同步</button></form>`;
  }
  function countChosen(dialog) {
    const boxes = [...dialog.querySelectorAll('input[data-key]')];
    const chosen = boxes.filter(b => b.checked).length;
    dialog.querySelector('#gc-sync-count').textContent = boxes.length ? `已选 ${chosen} / ${boxes.length} 条` : '';
  }
  async function fillPreview(dialog, mode) {
    preview = await api(keyed('/preview', {mode}));
    dialog.innerHTML = previewBody(preview);
    countChosen(dialog);
    dialog.querySelectorAll('input[data-key]').forEach(box => box.onchange = () => countChosen(dialog));
    dialog.querySelectorAll('input[name=gc-mode]').forEach(radio => radio.onchange = run(() => fillPreview(dialog, radio.value)));
  }
  async function openSync() {
    const dialog = syncDialog();
    await fillPreview(dialog, 'text');
    dialog.showModal();
    dialog.querySelector('#gc-sync-go')?.focus();
    dialog.onclose = run(async () => {
      if (dialog.returnValue !== 'sync') return;
      const exclude = [...dialog.querySelectorAll('input[data-key]:not(:checked)')].map(b => b.dataset.key);
      try {
        const result = await post(`${base()}/sync`, {mode: preview.mode, receipt: preview.receipt, exclude, membership_key: member.membership_key});
        const changes = [result.added && `新增 ${result.added}`, result.updated && `更新 ${result.updated}`, result.removed && `撤回 ${result.removed}`].filter(Boolean).join('、');
        toast(`已同步 ${result.sent} 条${changes ? `（${changes}）` : '，没有变化'}`);
      } catch (error) {
        if (error.detail?.code === 'ISSUES_CHANGED') toast('错题本已更改，请重新同步', {error: true});
        else throw error;
      }
      await load();
    });
  }

  async function exportReport() {
    const response = await fetch(keyed('/report', course ? {course} : {}));
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || '无法导出，请重试');
    const name = decodeURIComponent((response.headers.get('content-disposition') || '').split('filename=')[1] || 'group-issues.md');
    const link = Object.assign(document.createElement('a'), {href: URL.createObjectURL(await response.blob()), download: name});
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    toast(`已导出 ${name}`);
  }

  /* ———— 回查：组里发现的 AI 错误，在我同一知识点的 AI 回答里找相似说法 ———— */
  async function recheck() {
    const button = $('#gc-recheck'), out = $('#gc-recheck-result');
    button.disabled = true; button.textContent = '回查中…';
    let result;
    try { result = await api(keyed('/recheck')); } finally { button.disabled = false; button.textContent = '重新回查'; }
    if (!result.items.length) {
      out.innerHTML = `<p class="gc-empty">没有找到相似的回答。已比对成员发现的 AI 答错 ${result.findings} 条、你的 AI 回答 ${result.checked_answers} 条。</p>`;
      return;
    }
    out.innerHTML = `<p class="muted" style="margin-top:12px">在你的会话中找到 ${result.items.length} 处相似的回答（共比对 ${result.findings} 条 AI 答错）。核对原文后，可以把确实答错的回答加入待确认的错题。</p>
      <ol class="gc-list">${result.items.map((f, n) => `<li class="gc-card correction"><p class="gc-text" style="white-space:pre-line">${esc(tidy(f.text))}</p>
        <p class="gc-meta"><b>${f.members} 人</b>在「${esc(f.point || '未归类')}」遇到</p>
        ${f.matches.map(m => `<div class="gc-match"><p><b>《${esc(m.title)}》#${m.seq_no}</b> AI：${esc(tidy(m.excerpt))}</p>
          <span><button type="button" class="text-button" data-open="${m.conversation_id}:${m.message_id}">查看原文</button>
          <button type="button" class="small-button" data-flag="${m.message_id}" data-finding="${n}">加入待确认</button></span></div>`).join('')}</li>`).join('')}</ol>`;
    out.querySelectorAll('[data-open]').forEach(b => b.onclick = run(() => { const [cid, mid] = b.dataset.open.split(':'); return openLibraryMessage(cid, mid); }));
    out.querySelectorAll('[data-flag]').forEach(b => b.onclick = run(async () => {
      const finding = result.items[Number(b.dataset.finding)];
      b.disabled = true;
      try {
        await post(`${base()}/recheck/flag`, {message_id: Number(b.dataset.flag), text: finding.text.slice(0, 400), members: finding.members, membership_key: member.membership_key});
      } catch (error) { b.disabled = false; throw error; }
      b.textContent = '已加入待确认';
      toast('已加入待确认的错题');
    }));
  }

  async function setGroup(next) {
    const panel = host();
    if (!panel) return;
    if (member?.membership_key !== next?.membership_key) { course = ''; courseChosen = false; selected = null; }
    member = next;
    panel.hidden = !member;
    if (member) await load();
  }
  window.groupIssues = {setGroup, load};
})();
