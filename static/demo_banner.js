/* 双端演示身份条：顶部清晰区分「教师/助教教研端」与「学生操作台」，支持一键切换身份。
   本机单独使用时 /api/demo 返回 role=null，不渲染切换条但仍注入 LLM 状态供工作台展示。 */
(() => {
  const ROLES = [
    {slug: 'ta', label: '助教 · 教研台', portal: 'teacher'},
    {slug: 'hu', label: '小胡 · 学生台', portal: 'student'},
    {slug: 'zhang', label: '小张 · 学生台', portal: 'student'},
    {slug: 'wang', label: '小王 · 学生台', portal: 'student'},
  ];

  const initialHash = location.hash;

  function switchRole(slug) {
    document.cookie = `sv_role=${slug}; path=/; max-age=2592000; samesite=lax`;
    location.href = '/';
  }

  (async () => {
    const info = await api('/api/demo').catch(() => ({role: null, slug: null, portal: null, llm: null}));
    window.studyDemo = info;
    if (info.portal) {
      document.documentElement.dataset.portal = info.portal;
    }
    if (info.slug) {
      document.documentElement.dataset.role = info.slug;
    }

    // 顶栏品牌副标题
    const wordmark = document.querySelector('.wordmark');
    if (wordmark && info.portal && !wordmark.querySelector('.portal-subtitle')) {
      const sub = document.createElement('span');
      sub.className = 'portal-subtitle';
      sub.textContent = info.portal === 'teacher' ? '教研端' : '学生台';
      wordmark.append(sub);
    }

    if (info.role) {
      const isTeacher = info.portal === 'teacher';
      const bar = document.createElement('div');
      bar.className = 'demo-bar';
      const llmHtml = info.llm?.enabled
        ? `<span class="demo-llm-tag">${escapeHtml(info.llm.model || 'STEP 5')}</span>`
        : '';
      const buttons = ROLES.map((r, idx) => {
        const active = r.slug === info.slug || (!info.slug && r.label.startsWith(info.role));
        const sep = idx === 1 ? '<span class="demo-role-sep">|</span>' : '';
        return `${sep}<button type="button" class="demo-role-btn${active ? ' active' : ''}" data-switch-role="${r.slug}">${r.label}</button>`;
      }).join('');
      bar.innerHTML = `<div class="demo-bar-inner">
        <div class="demo-bar-brand">
          <span class="demo-portal-badge${isTeacher ? ' is-teacher' : ''}">${isTeacher ? '教师 / 助教端' : `学生操作台 · ${escapeHtml(info.role)}`}</span>
          ${llmHtml}
        </div>
        <div class="demo-switchers" role="navigation" aria-label="演示身份切换">
          ${buttons}
          <span class="demo-role-sep">|</span>
          <a class="demo-portal-link" href="/__demo/">双端门户</a>
        </div>
      </div>`;
      bar.querySelectorAll('[data-switch-role]').forEach(btn => {
        btn.addEventListener('click', () => switchRole(btn.dataset.switchRole));
      });
      document.body.prepend(bar);
    }

    // 等待主应用与 usability.js 偏好恢复全部完成（window.studyReady）后再落地默认门户视图
    for (let i = 0; i < 120 && !window.studyReady; i++) {
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (info.portal === 'teacher' && typeof switchView === 'function' && !initialHash) {
      await switchView('group');
      const title = document.querySelector('#page-title');
      if (title) title.textContent = '教研与学情台';
    } else {
      window.studyPortal?.refreshWorkbench();
      window.studyPortal?.renderImportLab();
    }
  })();
})();
