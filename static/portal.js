/* 学生操作台导引条 + 导入后 STEP 5 整理（关键词过滤与疑点抽取）。
   全部用自然平实的中文，不说官腔。 */
(() => {
  const esc = escapeHtml;
  let wbSeq = 0;
  let lastAnalysis = null;
  let analyzing = false;
  let selectedLimit = 5;

  const STUDENT_STEPS = [
    {view: 'data', num: '01', name: '导入对话', meta: d => `已有 <b>${d.conversations}</b> 段`},
    {view: 'mistakes', num: '02', name: '错题本', meta: d => d.pending_candidates
      ? `待确认 <b class="hot">${d.pending_candidates}</b> · 没弄懂 <b>${d.open_mistakes}</b>`
      : `没弄懂 <b>${d.open_mistakes}</b> 条`},
    {view: 'selfcheck', num: '03', name: '闭卷自测', meta: d => {
      const need = (d.selfcheck?.owed || 0) + (d.selfcheck?.relapsed || 0);
      return need ? `待测 <b class="hot">${need}</b> · 已过 <b>${d.selfcheck?.cleared || 0}</b>` : `已通过 <b>${d.selfcheck?.cleared || 0}</b> 项`;
    }},
    {view: 'group', num: '04', name: '小组勘误', meta: d => d.confirmed_errata
      ? `已确认 <b>${d.confirmed_errata}</b> · 已改 <b>${d.fixed_errata}</b>`
      : '去小组看看'},
  ];

  async function refreshWorkbench() {
    const rail = $('#student-workbench');
    if (!rail) return;
    if (document.documentElement.dataset.portal === 'teacher') {
      rail.hidden = true;
      return;
    }
    const showOn = new Set(['data', 'mistakes', 'library', 'selfcheck', 'group', 'review', 'overview']);
    if (!showOn.has(state.view)) {
      rail.hidden = true;
      return;
    }
    const seq = ++wbSeq;
    let data;
    try {
      data = await api('/api/workbench');
    } catch {
      rail.hidden = true;
      return;
    }
    if (seq !== wbSeq) return;
    const role = window.studyDemo?.role;
    const title = role ? `${role}的复习进度` : '我的复习进度';
    rail.hidden = false;
    rail.innerHTML = `<div class="wb-rail-head">
        <div class="wb-rail-title"><strong>${esc(title)}</strong><span>先导入聊天记录，挑出错题、自己闭卷写一遍，有勘误再回来改笔记</span></div>
      </div>
      <div class="wb-steps">${STUDENT_STEPS.map(s => `<button type="button" class="wb-step${state.view === s.view || (s.view === 'mistakes' && state.view === 'library') ? ' active' : ''}" data-wb-view="${s.view}">
        <span class="wb-step-head"><span class="wb-step-num">${s.num}</span><span class="wb-step-name">${s.name}</span></span>
        <span class="wb-step-meta">${s.meta(data)}</span>
      </button>`).join('')}</div>`;
    rail.querySelectorAll('[data-wb-view]').forEach(btn => {
      btn.onclick = run(() => switchView(btn.dataset.wbView));
    });
  }

  /* ———— 导入页：STEP 5 帮着滤掉闲聊、挑出重点和可疑错题 ———— */
  function renderImportLab() {
    const host = $('#ai-import-lab');
    if (!host) return;
    const llm = window.studyDemo?.llm;
    const note = llm?.enabled ? `会先在本机隐去学号邮箱，再交给 ${llm.model} 整理` : '当前没连模型，按本机规则整理';
    let body = `<p class="muted">导入对话之后，可以让 STEP 5 顺手把里面的课程关键词挑出来、滤掉客套话，再看看有没有 AI 讲偏或者你当时没听懂的地方；挑出来的会先放到错题本顶部等你确认。</p>`;
    if (analyzing) {
      body = `<p class="sv-loading-note">正在隐去个人信息并让 STEP 5 读这几段对话，大概需要 5–12 秒…</p>`;
    } else if (lastAnalysis) {
      const a = lastAnalysis;
      const s = a.summary;
      const sourceText = a.source === 'llm'
        ? `${a.model || 'step-5'} 整理完了`
        : `按本机规则整理完了${a.fallback_reason ? '（模型暂时没连上）' : ''}`;
      const keptHtml = a.global_keywords.length
        ? a.global_keywords.map(k => `<span class="kw-chip is-accent">${esc(k.term)}<b>×${k.count}</b></span>`).join('')
        : '<span class="muted">暂无</span>';
      const noiseHtml = a.global_noise.length
        ? a.global_noise.map(n => `<span class="kw-chip is-noise">${esc(n)}</span>`).join('')
        : '<span class="muted">这几段对话挺干净，没多少闲聊</span>';
      const itemsHtml = a.items.map(item => `
        <li class="imp-card">
          <div class="imp-card-head">
            <h4>${esc(item.title)}</h4>
            <span class="imp-score">干货占比 ${item.signal_score}% <i style="--p:${item.signal_score}%"></i></span>
          </div>
          <p class="eb-meta">${esc(item.course_name)} · ${esc(item.point_name)} · ${item.message_count} 条消息</p>
          <p class="imp-summary">${esc(item.ai_summary)}</p>
          <div class="imp-kw-list">
            ${item.kept_keywords.map(k => `<span class="kw-chip is-accent">${esc(k)}</span>`).join('')}
            ${item.filtered_noise.map(n => `<span class="kw-chip is-noise">${esc(n)}</span>`).join('')}
          </div>
          ${item.teaching_signal ? `<p class="imp-signal">可以顺手提醒助教：${esc(item.teaching_signal)}</p>` : ''}
          ${item.findings.length ? `<ul class="imp-findings">${item.findings.map(f => `
            <li class="imp-finding">
              <div class="imp-finding-main">
                <span class="eb-kind ${f.annotation_type === 'CORRECTION' ? 'kind-correction' : 'kind-question'}" style="--kind:var(--${f.annotation_type === 'CORRECTION' ? 'ai-wrong' : 'stuck'});--kind-soft:var(--${f.annotation_type === 'CORRECTION' ? 'ai-wrong-soft' : 'stuck-soft'})">${f.annotation_type === 'CORRECTION' ? 'AI 可能讲偏' : '还没弄懂'}</span>
                <span>${esc(f.suggestion)}</span>
                ${f.added ? '<span class="ln-tag ok">已放进待确认</span>' : ''}
              </div>
              <button type="button" class="text-button" data-imp-open="${item.conversation_id}:${f.message_id}">看原对话</button>
            </li>`).join('')}</ul>` : ''}
        </li>`).join('');
      body = `<div class="gc-stats">
          <div><strong>${s.conversations}</strong><span>整理了对话</span></div>
          <div><strong>${s.kept_keywords}</strong><span>留下的重点词</span></div>
          <div><strong>${s.filtered_noise}</strong><span>滤掉的闲聊词</span></div>
          <div class="${s.extracted_findings ? 'wrong' : ''}"><strong>${s.extracted_findings}</strong><span>挑出的疑点</span></div>
        </div>
        <div class="imp-kw-grid">
          <div class="imp-kw-box"><h3>留下的知识点和关键词</h3><div class="imp-kw-list">${keptHtml}</div></div>
          <div class="imp-kw-box"><h3>滤掉的客套话和废话</h3><div class="imp-kw-list">${noiseHtml}</div></div>
        </div>
        <div class="imp-toolbar-row">
          <span class="muted">${esc(sourceText)}${s.added_candidates ? ` · 往错题本待确认里放了 ${s.added_candidates} 条` : ''}</span>
          <div class="imp-controls">
            <button type="button" class="small-button" id="imp-go-mistakes">去错题本确认 →</button>
            <button type="button" class="small-button" id="imp-go-group">去小组看看 →</button>
          </div>
        </div>
        <ol class="imp-cards">${itemsHtml}</ol>`;
    }

    host.innerHTML = `<div class="panel-head">
        <div>
          <h2>导入后用 AI 挑重点、滤闲聊 <span class="ai-source-note${llm?.enabled ? ' is-llm' : ''}">${esc(note)}</span></h2>
        </div>
        <div class="imp-controls">
          <label class="gc-filter">整理范围 <select id="imp-limit">${[3, 5, 8].map(n => `<option value="${n}" ${selectedLimit === n ? 'selected' : ''}>最近 ${n} 段对话</option>`).join('')}</select></label>
          <button type="button" class="button" id="imp-run-ai" ${analyzing ? 'disabled' : ''}>${analyzing ? '整理中…' : '帮我挑重点和错题'}</button>
        </div>
      </div>
      <div id="imp-ai-body">${body}</div>`;

    const runBtn = $('#imp-run-ai');
    if (runBtn) {
      runBtn.onclick = run(async () => {
        selectedLimit = Number($('#imp-limit')?.value || 5);
        await runImportAnalysis({limit: selectedLimit});
      });
    }
    $('#imp-go-mistakes')?.addEventListener('click', run(() => switchView('mistakes')));
    $('#imp-go-group')?.addEventListener('click', run(() => switchView('group')));
    host.querySelectorAll('[data-imp-open]').forEach(btn => {
      btn.onclick = run(() => {
        const [cid, mid] = btn.dataset.impOpen.split(':');
        return openLibraryMessage(cid, mid);
      });
    });
  }

  async function runImportAnalysis(opts = {}) {
    analyzing = true;
    renderImportLab();
    try {
      lastAnalysis = await post('/api/ai/import-analyze', {
        limit: opts.limit || 5,
        conversation_ids: opts.conversation_ids || null,
        apply_candidates: true,
        use_llm: true,
      });
      toast(lastAnalysis.source === 'llm'
        ? `整理好了：留下 ${lastAnalysis.summary.kept_keywords} 个重点词，挑出 ${lastAnalysis.summary.extracted_findings} 处疑点`
        : `按规则整理好了：留下 ${lastAnalysis.summary.kept_keywords} 个重点词`);
      await refreshWorkbench();
    } finally {
      analyzing = false;
      renderImportLab();
    }
  }

  window.studyPortal = {
    refreshWorkbench,
    renderImportLab,
    runImportAnalysis,
  };
})();
