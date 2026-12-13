/* 双端门户控制器：学生四步操作台导引条 + 导入后 STEP 5 抽取与关键词过滤工作台。
   保持轻量无框架，不干扰现有视图与测试选择器。 */
(() => {
  const esc = escapeHtml;
  let wbSeq = 0;
  let lastAnalysis = null;
  let analyzing = false;
  let selectedLimit = 5;

  const STUDENT_STEPS = [
    {view: 'data', num: '01', name: '导入与 AI 抽取', meta: d => `已有 <b>${d.conversations}</b> 段会话`},
    {view: 'mistakes', num: '02', name: '错题本与会话', meta: d => d.pending_candidates
      ? `待确认 <b class="hot">${d.pending_candidates}</b> · 未掌握 <b>${d.open_mistakes}</b>`
      : `未掌握 <b>${d.open_mistakes}</b> 条`},
    {view: 'selfcheck', num: '03', name: '闭卷验证', meta: d => {
      const need = (d.selfcheck?.owed || 0) + (d.selfcheck?.relapsed || 0);
      return need ? `待验证 <b class="hot">${need}</b> · 已验 <b>${d.selfcheck?.cleared || 0}</b>` : `已验证 <b>${d.selfcheck?.cleared || 0}</b> 项`;
    }},
    {view: 'group', num: '04', name: '小组勘误回扫', meta: d => d.confirmed_errata
      ? `已确认 <b>${d.confirmed_errata}</b> · 已修订 <b>${d.fixed_errata}</b>`
      : '查看小组勘误'},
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
    const title = role ? `${role} · 学生操作台` : '学生操作台';
    const llmText = data.llm?.enabled ? `已接入 ${data.llm.model} 辅助抽取与核对` : '本机规则模式';
    rail.hidden = false;
    rail.innerHTML = `<div class="wb-rail-head">
        <div class="wb-rail-title"><strong>${esc(title)}</strong><span>从导入对话开始，经过脱敏抽取、错题整理、闭卷验证到小组回扫</span></div>
        <span class="ai-source-tag${data.llm?.enabled ? ' is-llm' : ''}">${esc(llmText)}</span>
      </div>
      <div class="wb-steps">${STUDENT_STEPS.map(s => `<button type="button" class="wb-step${state.view === s.view || (s.view === 'mistakes' && state.view === 'library') ? ' active' : ''}" data-wb-view="${s.view}">
        <span class="wb-step-num">${s.num}</span>
        <span class="wb-step-name">${s.name}</span>
        <span class="wb-step-meta">${s.meta(data)}</span>
      </button>`).join('')}</div>`;
    rail.querySelectorAll('[data-wb-view]').forEach(btn => {
      btn.onclick = run(() => switchView(btn.dataset.wbView));
    });
  }

  /* ———— 导入页：STEP 5 辅助抽取与关键词过滤工作台 ———— */
  function renderImportLab() {
    const host = $('#ai-import-lab');
    if (!host) return;
    const llm = window.studyDemo?.llm;
    const badge = llm?.enabled ? `${llm.model} 就绪` : '本机规则兜底';
    let body = `<p class="muted">上传或导入对话后，可调用 STEP 5 对近期会话做<strong>学科关键词过滤</strong>（剔除寒暄水话）、<strong>知识点抽取</strong>以及<strong>潜在 AI 口径偏差/未解疑问识别</strong>。抽取前先在本机隐去学号、邮箱等隐私信息，结果以“待确认”形式写入错题本。</p>`;
    if (analyzing) {
      body = `<p class="sv-loading-note">正在进行本机脱敏、关键词过滤与 STEP 5 语义抽取，通常需要 5–12 秒…</p>`;
    } else if (lastAnalysis) {
      const a = lastAnalysis;
      const s = a.summary;
      const sourceTag = a.source === 'llm'
        ? `<span class="ai-source-tag is-llm">${esc(a.model || 'step-5')} 抽取完成</span>`
        : `<span class="ai-source-tag">本机规则完成${a.fallback_reason ? '（模型暂不可用已回退）' : ''}</span>`;
      const keptHtml = a.global_keywords.length
        ? a.global_keywords.map(k => `<span class="kw-chip">${esc(k.term)}<b>×${k.count}</b></span>`).join('')
        : '<span class="muted">暂无</span>';
      const noiseHtml = a.global_noise.length
        ? a.global_noise.map(n => `<span class="kw-chip is-noise">${esc(n)}</span>`).join('')
        : '<span class="muted">未检出明显寒暄噪音</span>';
      const itemsHtml = a.items.map(item => `
        <li class="imp-card">
          <div class="imp-card-head">
            <h4>${esc(item.title)}</h4>
            <span class="imp-score">有效信号 ${item.signal_score}% <i style="--p:${item.signal_score}%"></i></span>
          </div>
          <p class="eb-meta">${esc(item.course_name)} · ${esc(item.point_name)} · ${item.message_count} 条消息</p>
          <p class="imp-summary">${esc(item.ai_summary)}</p>
          <div class="imp-kw-list">
            ${item.kept_keywords.map(k => `<span class="kw-chip">${esc(k)}</span>`).join('')}
            ${item.filtered_noise.map(n => `<span class="kw-chip is-noise">${esc(n)}</span>`).join('')}
          </div>
          ${item.teaching_signal ? `<p class="imp-signal">教研聚合信号（仅统计）：${esc(item.teaching_signal)}</p>` : ''}
          ${item.findings.length ? `<ul class="imp-findings">${item.findings.map(f => `
            <li class="imp-finding">
              <div class="imp-finding-main">
                <span class="eb-kind ${f.annotation_type === 'CORRECTION' ? 'kind-correction' : 'kind-question'}" style="--kind:var(--${f.annotation_type === 'CORRECTION' ? 'ai-wrong' : 'stuck'});--kind-soft:var(--${f.annotation_type === 'CORRECTION' ? 'ai-wrong-soft' : 'stuck-soft'})">${f.annotation_type === 'CORRECTION' ? 'AI 偏差' : '未解疑问'}</span>
                <span>${esc(f.suggestion)}</span>
                ${f.added ? '<span class="ln-tag ok">已加入待确认错题</span>' : ''}
              </div>
              <button type="button" class="text-button" data-imp-open="${item.conversation_id}:${f.message_id}">查看原文</button>
            </li>`).join('')}</ul>` : ''}
        </li>`).join('');
      body = `<div class="gc-stats">
          <div><strong>${s.conversations}</strong><span>已处理会话</span></div>
          <div><strong>${s.kept_keywords}</strong><span>保留学科关键词</span></div>
          <div><strong>${s.filtered_noise}</strong><span>过滤噪音词</span></div>
          <div class="${s.extracted_findings ? 'wrong' : ''}"><strong>${s.extracted_findings}</strong><span>抽取出疑点/偏差</span></div>
        </div>
        <div class="imp-kw-grid">
          <div class="imp-kw-box"><h3>保留的高价值学科关键词</h3><div class="imp-kw-list">${keptHtml}</div></div>
          <div class="imp-kw-box"><h3>自动过滤的寒暄与低信息噪音</h3><div class="imp-kw-list">${noiseHtml}</div></div>
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:10px">
          <div>${sourceTag}${s.added_candidates ? ` <span class="muted">已新增 ${s.added_candidates} 条待确认错题</span>` : ''}</div>
          <div class="imp-controls">
            <button type="button" class="small-button" id="imp-go-mistakes">去错题本确认 →</button>
            <button type="button" class="small-button" id="imp-go-group">去小组同步/回扫 →</button>
          </div>
        </div>
        <ol class="imp-cards">${itemsHtml}</ol>`;
    }

    host.innerHTML = `<div class="panel-head">
        <div>
          <p class="eyebrow">导入后智能处理 · 关键词过滤与疑点抽取</p>
          <h2>STEP 5 导入处理工作台 <span class="ai-source-tag${llm?.enabled ? ' is-llm' : ''}">${esc(badge)}</span></h2>
        </div>
        <div class="imp-controls">
          <label class="gc-filter">范围 <select id="imp-limit">${[3, 5, 8].map(n => `<option value="${n}" ${selectedLimit === n ? 'selected' : ''}>最近 ${n} 段会话</option>`).join('')}</select></label>
          <button type="button" class="button" id="imp-run-ai" ${analyzing ? 'disabled' : ''}>${analyzing ? '抽取分析中…' : '运行 STEP 5 抽取与过滤'}</button>
        </div>
      </div>
      <div class="imp-pipeline">
        <div class="imp-stage"><small>STEP 01</small><strong>解析与本机脱敏</strong><p>校验多平台 JSON/ZIP，学号姓名在本机隐去</p></div>
        <div class="imp-stage"><small>STEP 02</small><strong>关键词过滤去噪</strong><p>保留课程概念词，剔除寒暄与无意义追问</p></div>
        <div class="imp-stage"><small>STEP 03</small><strong>疑点与口径抽取</strong><p>定位 AI 偏差与未消化问题，进入错题本待确认</p></div>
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
        ? `STEP 5 处理完成：提取 ${lastAnalysis.summary.kept_keywords} 个关键词，发现 ${lastAnalysis.summary.extracted_findings} 处疑点`
        : `规则处理完成：提取 ${lastAnalysis.summary.kept_keywords} 个关键词`);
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
