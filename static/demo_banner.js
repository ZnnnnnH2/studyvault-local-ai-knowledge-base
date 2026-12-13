/* 演示身份切换条：纯白日浅色细条，像正常人说话一样简洁明了，支持一键切换身份。
   本机单独使用时 /api/demo 返回 role=null，不显示切换条。 */
(() => {
  const ROLES = [
    {slug: 'ta', label: '助教', portal: 'teacher'},
    {slug: 'hu', label: '小胡', portal: 'student'},
    {slug: 'zhang', label: '小张', portal: 'student'},
    {slug: 'wang', label: '小王', portal: 'student'},
  ];
  const initialHash = location.hash;

  function switchRole(slug) {
    document.cookie = `sv_role=${slug}; path=/; max-age=2592000; samesite=lax`;
    location.href = '/';
  }

  (async () => {
    const info = await api('/api/demo').catch(() => ({role: null, slug: null, portal: null, llm: null}));
    window.studyDemo = info;
    if (info.portal) document.documentElement.dataset.portal = info.portal;
    if (info.slug) document.documentElement.dataset.role = info.slug;

    const wordmark = document.querySelector('.wordmark');
    if (wordmark && info.portal && !wordmark.querySelector('.portal-subtitle')) {
      const sub = document.createElement('span');
      sub.className = 'portal-subtitle';
      sub.textContent = info.portal === 'teacher' ? '助教视角' : `${info.role || '学生'}的库`;
      wordmark.append(sub);
    }

    if (info.role) {
      const isTeacher = info.portal === 'teacher';
      const bar = document.createElement('div');
      bar.className = 'demo-bar';
      const llmHtml = info.llm?.enabled
        ? `<span class="demo-llm-tag">已连 ${escapeHtml(info.llm.model || 'step-5')}</span>`
        : '';
      const buttons = ROLES.map((r, idx) => {
        const active = r.slug === info.slug || (!info.slug && r.label === info.role);
        const sep = idx === 1 ? '<span class="demo-role-sep">|</span>' : '';
        return `${sep}<button type="button" class="demo-role-btn${active ? ' active' : ''}" data-switch-role="${r.slug}">${r.label}</button>`;
      }).join('');
      bar.innerHTML = `<div class="demo-bar-inner">
        <div class="demo-bar-brand">
          <span class="demo-portal-badge${isTeacher ? ' is-teacher' : ''}">正在看：${escapeHtml(info.role)}${isTeacher ? '（老师 / 助教）' : ''}</span>
          ${llmHtml}
        </div>
        <div class="demo-switchers" role="navigation" aria-label="切换演示身份">
          ${buttons}
          <span class="demo-role-sep">|</span>
          <a class="demo-portal-link" href="/__demo/">选身份页</a>
        </div>
      </div>`;
      bar.querySelectorAll('[data-switch-role]').forEach(btn => {
        btn.addEventListener('click', () => switchRole(btn.dataset.switchRole));
      });
      document.body.prepend(bar);
    }

    for (let i = 0; i < 120 && !window.studyReady; i++) {
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (info.portal === 'teacher' && typeof switchView === 'function' && !initialHash) {
      await switchView('group');
      const title = document.querySelector('#page-title');
      if (title) title.textContent = '小组学情与勘误';
    } else {
      window.studyPortal?.refreshWorkbench();
      window.studyPortal?.renderImportLab();
    }
  })();
})();
