/* 小组 · 学情简报与 AI 勘误。
   简报：卡住人数最多的知识点、影响人数最多的 AI 错误、还没整理成勘误的多人 AI 答错，可导出给老师。
   勘误：成员提交 → 组内确认 → 每人在本机回扫自己的会话，看由这条错误回答派生出的批注、复习卡、专题夹，
   一次修订全部，可撤销。小组只收到数量。数据来自 /api/study/groups/{mid}/errata/*。 */
(() => {
  const esc = escapeHtml;
  const STATUS = {confirmed: '已确认', pending: '待确认', disputed: '有异议'};
  let member = null, errata = [], brief = null, days = 7, scans = {}, sequence = 0, draft = null;
  let alertsData = null, alertsLoading = false, alertsSeq = 0;

  const base = () => `/api/study/groups/${member.membership_id}/errata`;
  const keyed = (path = '', params = {}) => `${base()}${path}?${new URLSearchParams({...params, membership_key: member.membership_key})}`;
  const tidy = text => String(text ?? '').replace(/\*\*|__|`|\$/g, '').replace(/\\to\b/g, '→').replace(/^(你|AI|AI 更正|其他成员发现|小组勘误)：/, '');
  function day(value) {
    if (!value) return '';
    const date = new Date(value.includes('T') ? value : value.replace(' ', 'T') + 'Z');
    return Number.isNaN(date.getTime()) ? '' : `${date.getMonth() + 1} 月 ${date.getDate()} 日`;
  }

  /* ———— 教师 / 助教教研页头 + STEP 5 智能教学提醒 ———— */
  function mastheadHtml(b) {
    const isTeacher = document.documentElement.dataset.portal === 'teacher' || b.role === 'owner';
    if (!isTeacher) return '';
    return `<div>
        <span class="ta-privacy-pill">隐私边界：学生聊天原文留在本机 · 教研端仅聚合统计与口径勘误</span>
        <h2>${esc(b.group)} · 教研与学情台</h2>
        <p>面向主讲教师与助教：自动汇总班内高频卡点、AI 口径偏差提醒，确认勘误后同步反哺学生本机回扫修订。</p>
      </div>
      <div class="ta-anchor-bar">
        <button type="button" class="ta-anchor" data-jump="#ta-ai-alerts">STEP 5 提醒</button>
        <button type="button" class="ta-anchor" data-jump="#br-panel">学情简报</button>
        <button type="button" class="ta-anchor" data-jump="#er-panel">AI 勘误 (${errata.length})</button>
        <button type="button" class="ta-anchor" data-jump="#gc-panel">共性分布</button>
      </div>`;
  }

  function alertsHtml() {
    const llm = window.studyDemo?.llm;
    const isLlm = alertsData?.source === 'llm';
    const tagText = alertsLoading
      ? 'STEP 5 分析中…'
      : isLlm
        ? `${alertsData.model || 'step-5'} 实时生成${alertsData.cached ? ' · 已缓存' : ''}`
        : (llm?.enabled ? '规则摘要 · 可点击 STEP 5 深化' : '本机规则聚合');
    let body = '';
    if (alertsLoading && !alertsData) {
      body = '<p class="sv-loading-note">正在汇总匿名学情并生成教研提醒…</p>';
    } else if (alertsData) {
      const a = alertsData;
      const kws = (a.focus_keywords || []).map(k => `<span class="kw-chip">${esc(k)}</span>`).join('');
      const cards = (a.alerts || []).map((item, idx) => `
        <li class="ta-alert-card prio-${esc(item.priority || 'medium')}">
          <div class="ta-alert-meta">
            <span class="ta-alert-cat">${esc(item.category || '教学提醒')}</span>
            <span class="ta-alert-affected">${esc(item.affected || '')}</span>
          </div>
          <h3>${esc(item.title)}</h3>
          <p class="ta-alert-detail">${esc(item.detail)}</p>
          <div class="ta-alert-action">
            <span>建议：${esc(item.suggested_action || '')}</span>
            ${item.erratum_draft ? `<button type="button" class="small-button" data-adopt-alert="${idx}">采纳为勘误草稿</button>` : ''}
          </div>
        </li>`).join('');
      body = `${a.lecture_brief ? `<div class="ta-brief-box">
          <p><small>课前 3 分钟讲评提要</small>${esc(a.lecture_brief)}</p>
          <button type="button" class="small-button" id="ta-copy-brief">复制提要</button>
        </div>` : ''}
        ${kws ? `<div class="ta-kw-row"><span class="ta-kw-label">本期聚焦关键词</span>${kws}</div>` : ''}
        <ol class="ta-alert-grid">${cards}</ol>`;
    }
    return `<div class="ai-alerts-head">
        <div>
          <p class="eyebrow">面向教师与助教 · 仅基于匿名聚合学情</p>
          <h2 id="ta-alerts-title">AI 教研提醒与口径预警 <span class="ai-source-tag${isLlm ? ' is-llm' : ''}">${esc(tagText)}</span></h2>
        </div>
        <div class="gc-actions">
          <button type="button" class="button" id="ta-run-step5" ${alertsLoading ? 'disabled' : ''}>${alertsLoading ? 'STEP 5 分析中…' : (isLlm ? 'STEP 5 重新分析' : '用 STEP 5 生成教研提醒')}</button>
        </div>
      </div>${body}`;
  }

  async function loadAlerts({useLlm = false, force = false} = {}) {
    if (!member) return;
    const mine = ++alertsSeq;
    alertsLoading = true;
    const box = $('#ta-ai-alerts');
    if (box) { box.hidden = false; box.innerHTML = alertsHtml(); bindAlerts(); }
    try {
      const res = await post(`${base()}/ai-alerts`, {days, force, use_llm: useLlm, membership_key: member.membership_key});
      if (mine !== alertsSeq) return;
      alertsData = res;
      if (useLlm && res.source === 'llm') toast(`STEP 5 已生成 ${res.alerts.length} 条教研提醒`);
    } catch (err) {
      if (mine === alertsSeq) showError(err);
    } finally {
      if (mine === alertsSeq) {
        alertsLoading = false;
        if (box) { box.innerHTML = alertsHtml(); bindAlerts(); }
      }
    }
  }

  function bindAlerts() {
    const box = $('#ta-ai-alerts');
    if (!box) return;
    $('#ta-run-step5')?.addEventListener('click', run(() => loadAlerts({useLlm: true, force: true})));
    $('#ta-copy-brief')?.addEventListener('click', run(async () => {
      if (!alertsData?.lecture_brief) return;
      await navigator.clipboard?.writeText(alertsData.lecture_brief);
      toast('已复制课前讲评提要');
    }));
    box.querySelectorAll('[data-adopt-alert]').forEach(btn => {
      btn.onclick = () => {
        const item = alertsData?.alerts?.[Number(btn.dataset.adoptAlert)];
        if (!item?.erratum_draft) return;
        const d = item.erratum_draft;
        draft = {
          course: d.course || '数据库系统概论',
          point: d.point || '',
          wrong_claim: d.wrong_claim || '',
          correct_claim: d.correct_claim || '',
          basis: d.basis || '',
        };
        render();
        $('#er-form [name=wrong_claim]')?.focus();
        $('#er-panel')?.scrollIntoView({block: 'start'});
        toast('已按教研提醒预填勘误草稿，核对后提交即可生效');
      };
    });
  }

  /* ———— 学情简报 ———— */
  function briefHtml(b) {
    const stuck = b.top_stuck.length ? `<ol class="br-list">${b.top_stuck.map(t => `<li><b>${esc(t.point || '未归类')}</b>
        <span class="br-num stuck">${t.stuck} 人未掌握</span>${t.example ? `<small>${esc(tidy(t.example))}</small>` : ''}</li>`).join('')}</ol>`
      : '<p class="gc-empty">还没有成员同步错题本</p>';
    const wrong = b.top_errata.length ? `<ol class="br-list">${b.top_errata.map(e => `<li><b>${esc(e.wrong_claim)}</b>
        <span class="br-num wrong">${e.hit_members} 人的 AI 回答里有</span><small>正确：${esc(e.correct_claim)} · ${e.hit_cards} 张复习卡受影响 · ${e.fixed_members} 人已修订</small></li>`).join('')}</ol>`
      : '<p class="gc-empty">还没有已确认的勘误</p>';
    const todo = b.untriaged.length ? `<ul class="br-todo">${b.untriaged.map((c, i) => `<li><span>${c.members} 人 · ${esc(c.point || '未归类')}：${esc(tidy(c.text).slice(0, 80))}</span>
        <button type="button" class="text-button" data-triage="${i}">整理成勘误</button></li>`).join('')}</ul>` : '';
    return `<div class="panel-head"><div><p class="eyebrow">${esc(b.group)} · 成员 ${b.members} · 已同步 ${b.synced_members}</p><h2 id="br-title">学情简报</h2>
        <p class="muted">只统计人数，不显示成员昵称 · 近 ${b.days} 天有 ${b.recent.members} 人更新错题本</p></div>
      <div class="gc-actions"><div class="seg" role="radiogroup" aria-label="统计范围">${[7, 30].map(d => `<label><input type="radio" name="br-days" value="${d}" ${d === days ? 'checked' : ''}><span>近 ${d} 天</span></label>`).join('')}</div>
        <button type="button" class="small-button" id="br-export">导出简报</button></div></div>
      <div class="br-grid"><section><h3>卡住人数最多的知识点</h3>${stuck}</section><section><h3>AI 最常说错的地方</h3>${wrong}</section></div>
      ${todo ? `<section class="br-pending"><h3>多人遇到、还没整理成勘误的 AI 答错</h3>${todo}</section>` : ''}`;
  }

  /* ———— 勘误列表 ———— */
  function lineageHtml(hit) {
    const g = hit.lineage, m = g.message, c = g.counts;
    const nodes = [];
    if (g.batch) nodes.push(`<li class="ln-node"><span class="ln-kind">导入</span>${esc(g.batch.label)}<small>${day(g.batch.created_at)}</small></li>`);
    nodes.push(`<li class="ln-node"><span class="ln-kind">会话</span>《${esc(m.title)}》${m.favorite ? '<span class="ln-tag">已收藏</span>' : ''}<small>${day(m.started_at)}</small></li>`);
    nodes.push(`<li class="ln-node ln-root"><span class="ln-kind">AI 回答 #${m.seq_no}</span><q>${esc(hit.excerpt)}</q>
      ${hit.confirmed === true ? '<span class="ln-tag wrong">AI 核对：说了这句</span>' : hit.confirmed === false ? '<span class="ln-tag">AI 核对：没有这样说</span>' : ''}</li>`);
    const kids = [
      ...g.notes.map(n => `<li class="ln-node"><span class="ln-kind">你的批注</span>${esc(tidy(n.content).slice(0, 80))}<small>${day(n.created_at)}</small></li>`),
      ...g.cards.map(k => `<li class="ln-node ${k.correct ? 'ln-hot' : ''}"><span class="ln-kind">复习卡</span>${esc(k.question.slice(0, 60))}
          <small>${k.correct ? `按这个答案答对过 <b>${k.correct}</b> 次` : '还没复习过'}${k.first_reviewed_at ? `，从 ${day(k.first_reviewed_at)}开始` : ''}</small></li>`),
      ...g.folders.map(f => `<li class="ln-node"><span class="ln-kind">专题夹</span>${esc(f.name)}</li>`)];
    return `<ol class="ln-chain">${nodes.join('')}${kids.length ? `<li class="ln-branch"><ul>${kids.join('')}</ul></li>` : ''}</ol>
      <p class="ln-sum">由它派生：批注 ${c.notes} · 复习卡 ${c.cards} · 专题夹 ${c.folders}${c.correct_reviews ? ` · 按错误答案答对过 ${c.correct_reviews} 次` : ''}</p>`;
  }

  function scanHtml(e) {
    const s = scans[e.erratum_key];
    if (!s) return '';
    if (!s.items.length) return '<p class="gc-empty">你的会话里没有找到这种说法</p>';
    const open = s.items.filter(h => !h.lineage.fix && h.confirmed !== false);
    return `<div class="er-scan"><p class="er-scan-head">你的会话里有 <b>${s.counts.answers}</b> 处这样说${s.counts.cards ? `，牵连 <b>${s.counts.cards}</b> 张复习卡` : ''}${s.counts.correct_reviews ? `，你已按错误答案答对 <b>${s.counts.correct_reviews}</b> 次` : ''}</p>
      <ol class="er-hits">${s.items.map(h => `<li class="er-hit${h.lineage.fix ? ' fixed' : ''}${h.confirmed === false ? ' dismissed' : ''}">
        <div class="er-hit-head">${!h.lineage.fix && h.confirmed !== false ? `<label><input type="checkbox" data-pick="${h.message_id}" checked> 修订这一处</label>` : h.lineage.fix ? `<span class="ln-tag ok">已修订 · ${day(h.lineage.fix.applied_at)}</span>` : ''}
          <button type="button" class="text-button" data-open="${h.conversation_id}:${h.message_id}">查看原文</button>
          ${h.lineage.fix ? `<button type="button" class="text-button" data-undo="${h.lineage.fix.fix_id}">撤销修订</button>` : ''}</div>
        ${lineageHtml(h)}</li>`).join('')}</ol>
      <div class="er-scan-actions">${open.length ? `<button type="button" class="button" data-fix="${e.erratum_key}">修订选中的回答</button>` : ''}
        ${s.verified ? '' : `<button type="button" class="small-button" data-verify="${e.erratum_key}">让 AI 核对</button>`}
        <small class="field-hint">修订：给回答加 AI 答错批注，受影响的复习卡写上正确说法并重新开始复习，可撤销</small></div></div>`;
  }

  function erratumHtml(e) {
    const voted = e.my_vote ? `<span class="muted">你已${e.my_vote === 'agree' ? '同意' : '提出异议'}</span>` : '';
    const reach = e.status === 'confirmed' ? ` · ${e.hit_members} 人的 AI 回答里有 · ${e.fixed_members} 人已修订` : '';
    return `<li class="er-item ${e.status}" data-key="${e.erratum_key}">
      <div class="er-head"><span class="er-status">${STATUS[e.status]}</span><span class="muted">${esc(e.point || e.course)} · ${day(e.created_at)}提交${e.mine ? ' · 你提交的' : ''}</span></div>
      <p class="er-claim wrong"><span>错误</span>${esc(e.wrong_claim)}</p>
      <p class="er-claim right"><span>正确</span>${esc(e.correct_claim)}</p>
      ${e.basis ? `<p class="er-basis">依据：${esc(e.basis)}</p>` : ''}
      <p class="gc-meta">同意 ${e.agree} · 异议 ${e.dispute}${reach}</p>
      <div class="er-actions">
        ${e.my_vote !== 'agree' ? '<button type="button" class="small-button" data-vote="agree">同意</button>' : ''}
        ${e.my_vote !== 'dispute' && !e.mine ? '<button type="button" class="text-button" data-vote="dispute">有异议</button>' : ''}${voted}
        ${e.status === 'confirmed' ? `<button type="button" class="button" data-scan>${scans[e.erratum_key] ? '重新回扫' : '回扫你的会话'}</button>` : ''}
        ${e.mine ? '<button type="button" class="text-button" data-withdraw>撤回</button>' : ''}</div>
      <div class="er-result" aria-live="polite">${scanHtml(e)}</div></li>`;
  }

  function formHtml() {
    const d = draft || {};
    return `<form id="er-form" class="er-form"><div class="er-form-row"><label>课程<input name="course" required maxlength="60" value="${esc(d.course || '数据库系统概论')}"></label>
        <label>知识点<input name="point" maxlength="60" value="${esc(d.point || '')}" placeholder="可不填"></label></div>
      <label>AI 的错误说法<textarea name="wrong_claim" required minlength="4" maxlength="200" rows="2" placeholder="照抄 AI 的原话最好，回扫时更容易找到">${esc(d.wrong_claim || '')}</textarea></label>
      <label>正确说法<textarea name="correct_claim" required minlength="4" maxlength="400" rows="2">${esc(d.correct_claim || '')}</textarea></label>
      <label>依据<input name="basis" maxlength="200" placeholder="例如：教材第 11 章 11.4 节" value="${esc(d.basis || '')}"></label>
      <div class="er-actions"><button class="button">提交勘误</button><button type="button" class="text-button" id="er-cancel">取消</button>
        <small class="field-hint">提交后再有一名成员同意，或小组创建者同意，即为已确认</small></div></form>`;
  }

  function render() {
    const head = $('#ta-masthead');
    if (head) {
      const html = brief ? mastheadHtml(brief) : '';
      head.hidden = !html;
      head.innerHTML = html;
      head.querySelectorAll('[data-jump]').forEach(b => {
        b.onclick = () => document.querySelector(b.dataset.jump)?.scrollIntoView({behavior: 'smooth', block: 'start'});
      });
    }
    const alertsBox = $('#ta-ai-alerts');
    if (alertsBox) {
      const showAlerts = Boolean(brief) && (document.documentElement.dataset.portal === 'teacher' || brief.role === 'owner');
      alertsBox.hidden = !showAlerts;
      if (showAlerts) {
        alertsBox.innerHTML = alertsHtml();
        bindAlerts();
      }
    }
    $('#br-panel').innerHTML = brief ? briefHtml(brief) : '';
    $('#er-panel').innerHTML = `<div class="panel-head"><div><h2 id="er-title">AI 勘误</h2>
        <p class="muted">组里确认过的 AI 口径偏差与错误说法。回扫只在学生本机进行，小组只收到统计数量</p></div>
        <button type="button" class="button" id="er-new" ${draft ? 'hidden' : ''}>提交勘误</button></div>
      ${draft ? formHtml() : ''}
      ${errata.length ? `<ol class="er-list">${errata.map(erratumHtml).join('')}</ol>` : '<p class="gc-empty">还没有勘误。发现 AI 口径与教材不一致时，可提交一条供助教与组内确认</p>'}`;
    bind();
  }

  async function act(key, fn) {
    try { await fn(); } finally { await load(false); }
    document.querySelector(`.er-item[data-key="${key}"]`)?.scrollIntoView({block: 'nearest'});
  }

  function bind() {
    const br = $('#br-panel'), er = $('#er-panel');
    br.querySelectorAll('[name=br-days]').forEach(r => r.onchange = run(async () => { days = Number(r.value); await load(false); }));
    $('#br-export')?.addEventListener('click', run(exportBrief));
    br.querySelectorAll('[data-triage]').forEach(b => b.onclick = () => {
      const c = brief.untriaged[Number(b.dataset.triage)];
      draft = {course: c.course, point: c.point, wrong_claim: tidy(c.text).replace(/^AI 说「?/, '').split(/」|，不对|\n/)[0].slice(0, 200), correct_claim: ''};
      render();
      $('#er-form [name=wrong_claim]').focus();
      $('#er-panel').scrollIntoView({block: 'start'});
    });
    $('#er-new')?.addEventListener('click', () => { draft = {}; render(); $('#er-form [name=wrong_claim]').focus(); });
    $('#er-cancel')?.addEventListener('click', () => { draft = null; render(); });
    $('#er-form')?.addEventListener('submit', run(async ev => {
      ev.preventDefault();
      const form = new FormData(ev.target), body = Object.fromEntries(form);
      const made = await post(base(), {...body, membership_key: member.membership_key});
      draft = null;
      toast(made.created ? (made.status === 'confirmed' ? '已提交并确认' : '已提交，等待其他成员确认') : '组里已有这条勘误，已记为同意');
      await load(false);
    }));
    er.querySelectorAll('.er-item').forEach(li => {
      const key = li.dataset.key, e = errata.find(x => x.erratum_key === key);
      li.querySelectorAll('[data-vote]').forEach(b => b.onclick = run(() => act(key, () =>
        post(`${base()}/${key}/vote`, {verdict: b.dataset.vote, membership_key: member.membership_key}))));
      li.querySelector('[data-withdraw]')?.addEventListener('click', run(() => {
        if (!confirm('撤回这条勘误？其他成员将不再看到它')) return;
        return act(key, () => post(keyed(`/${key}/withdraw`), {}));
      }));
      li.querySelector('[data-scan]')?.addEventListener('click', run(() => scan(e)));
      li.querySelector('[data-verify]')?.addEventListener('click', run(() => scan(e, true)));
      li.querySelectorAll('[data-open]').forEach(b => b.onclick = run(() => { const [cid, mid] = b.dataset.open.split(':'); return openLibraryMessage(cid, mid); }));
      li.querySelector('[data-fix]')?.addEventListener('click', run(() => fix(e, li)));
      li.querySelectorAll('[data-undo]').forEach(b => b.onclick = run(async () => {
        if (!confirm('撤销这次修订？复习卡会恢复成修订前的答案和进度，添加的批注会删除')) return;
        await post(keyed(`/fixes/${b.dataset.undo}/undo`), {});
        toast('已撤销修订');
        await scan(e);
      }));
    });
  }

  async function scan(e, verify = false) {
    const li = document.querySelector(`.er-item[data-key="${e.erratum_key}"]`);
    const button = li?.querySelector(verify ? '[data-verify]' : '[data-scan]');
    if (button) { button.disabled = true; button.textContent = verify ? '核对中…' : '回扫中…'; }
    try {
      scans[e.erratum_key] = await api(keyed(`/${e.erratum_key}/scan`, verify ? {verify: 1} : {}));
    } finally { await load(false); }
    document.querySelector(`.er-item[data-key="${e.erratum_key}"] .er-result`)?.scrollIntoView({block: 'nearest'});
  }

  async function fix(e, li) {
    const ids = [...li.querySelectorAll('[data-pick]:checked')].map(b => Number(b.dataset.pick));
    if (!ids.length) { toast('请选择要修订的回答', {error: true}); return; }
    const s = scans[e.erratum_key], cards = s.items.filter(h => ids.includes(h.message_id)).reduce((n, h) => n + h.lineage.counts.cards, 0);
    if (!confirm(`修订 ${ids.length} 处回答？${cards ? `${cards} 张复习卡会写上正确说法并重新开始复习。` : ''}可以撤销`)) return;
    const result = await post(`${base()}/${e.erratum_key}/fix`, {message_ids: ids, membership_key: member.membership_key});
    toast(`已修订 ${result.items.length} 处，复习卡 ${result.items.reduce((n, i) => n + i.cards, 0)} 张`);
    await scan(e);
  }

  async function exportBrief() {
    const response = await fetch(keyed('/brief/report', {days}));
    if (!response.ok) throw new Error('导出失败');
    const name = decodeURIComponent((response.headers.get('content-disposition') || '').split('filename=')[1] || 'group-brief.md');
    const link = Object.assign(document.createElement('a'), {href: URL.createObjectURL(await response.blob()), download: name});
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    toast(`已导出 ${name}`);
  }

  async function load(reset = true) {
    if (!member) return;
    const mine = ++sequence;
    if (reset) scans = {};
    const [list, b] = await Promise.all([api(keyed()), api(keyed('/brief', {days}))]);
    if (mine !== sequence) return;
    errata = list.items; brief = b;
    render();
    if (document.documentElement.dataset.portal === 'teacher' || b.role === 'owner') {
      if (!alertsData) loadAlerts({useLlm: false, force: false});
    }
  }

  async function setGroup(next) {
    const panels = [$('#br-panel'), $('#er-panel')];
    if (!panels[0]) return;
    if (member?.membership_key !== next?.membership_key) { scans = {}; draft = null; alertsData = null; }
    member = next;
    panels.forEach(p => { p.hidden = !member; });
    const head = $('#ta-masthead'), alertsBox = $('#ta-ai-alerts');
    if (!member) { if (head) head.hidden = true; if (alertsBox) alertsBox.hidden = true; }
    if (member) await load(false);
  }
  window.groupErrata = {setGroup, load};
})();
