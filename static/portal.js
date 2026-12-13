/* 侧栏实时计数 + 导入后 STEP 5 挑重点与滤闲聊（Notion 扁平文档风格）。 */
(() => {
  const esc = escapeHtml;
  let wbSeq = 0;
  let lastAnalysis = null;
  let analyzing = false;
  let selectedLimit = 5;

  function setSidebarBadge(view, text, hot = false) {
    document.querySelectorAll(`.topnav .nav[data-view="${view}"]`).forEach(btn => {
      let badge = btn.querySelector('.nav-badge');
      if (!text) {
        if (badge) badge.remove();
        return;
      }
      if (!badge) {
        badge = document.createElement('span');
        badge.className = 'nav-badge';
        btn.append(badge);
      }
      badge.textContent = String(text);
      badge.classList.toggle('hot', Boolean(hot));
    });
  }

  async function refreshWorkbench() {
    if (document.documentElement.dataset.portal === 'teacher') return;
    const seq = ++wbSeq;
    let d;
    try {
      d = await api('/api/workbench');
    } catch {
      return;
    }
    if (seq !== wbSeq) return;
    setSidebarBadge('data', d.conversations || '');
    setSidebarBadge('mistakes', (d.pending_candidates || 0) + (d.open_mistakes || 0) || '', (d.pending_candidates || 0) > 0);
    const scNeed = (d.selfcheck?.owed || 0) + (d.selfcheck?.relapsed || 0);
    setSidebarBadge('selfcheck', scNeed || '', scNeed > 0);
    setSidebarBadge('group', d.confirmed_errata || '');
    setSidebarBadge('review', d.due_cards || '');
  }

  /* ———— 导入页：STEP 5 挑重点、滤闲聊 ———— */
  function renderImportLab() {
    const host = $('#ai-import-lab');
    if (!host) return;
    const llm = window.studyDemo?.llm;
    const note = llm?.enabled ? `先在本机隐去学号邮箱，再交给 ${llm.model} 整理` : '当前没连模型，按本机规则整理';
    let body = `<p class="muted">导入聊天记录后，可以让 STEP 5 把里面的课程重点词挑出来、滤掉客套话，再看看有没有 AI 讲偏或者当时没听懂的地方；挑出来的会先放到错题本顶部等你确认。</p>`;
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
          <h2>导入后挑重点、滤闲聊 <span class="ai-source-note${llm?.enabled ? ' is-llm' : ''}">${esc(note)}</span></h2>
        </div>
        <div class="imp-controls">
          <label class="gc-filter">范围 <select id="imp-limit">${[3, 5, 8].map(n => `<option value="${n}" ${selectedLimit === n ? 'selected' : ''}>最近 ${n} 段对话</option>`).join('')}</select></label>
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
