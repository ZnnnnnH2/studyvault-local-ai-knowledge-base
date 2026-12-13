/* Notion 风格左侧边栏角色切换器 + 顶部极简面包屑条。
   没有叠两层顶栏：身份切换直接嵌在左侧边栏最上方，像 Notion 的工作区切换。 */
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

  function keepSidebarOpen() {
    if (window.innerWidth >= 900) {
      document.querySelectorAll('.topnav .nav-group').forEach(g => {
        g.removeAttribute('name');
        g.open = true;
      });
    } else {
      document.querySelectorAll('.topnav .nav-group').forEach(g => {
        g.setAttribute('name', 'main-navigation');
      });
    }
  }

  function ensureBreadcrumb(info) {
    const main = document.querySelector('#main-content');
    if (!main || document.querySelector('.notion-crumb')) return;
    const bar = document.createElement('div');
    bar.className = 'notion-crumb';
    const who = info.role ? (info.portal === 'teacher' ? '助教' : info.role) : '个人库';
    bar.innerHTML = `<div class="notion-crumb-path"><span>StudyVault</span><span>/</span><span>${escapeHtml(who)}</span><span>/</span><b id="notion-crumb-page">错题本</b></div>
      <div class="notion-crumb-right">${info.role ? '<a class="notion-crumb-btn" href="/__demo/">切换身份页</a>' : ''}</div>`;
    main.parentNode.insertBefore(bar, main);
  }

  (async () => {
    const info = await api('/api/demo').catch(() => ({role: null, slug: null, portal: null, llm: null}));
    window.studyDemo = info;
    if (info.portal) document.documentElement.dataset.portal = info.portal;
    if (info.slug) document.documentElement.dataset.role = info.slug;

    // 品牌旁加极简身份标签
    const wordmark = document.querySelector('.wordmark');
    if (wordmark && info.role && !wordmark.querySelector('.portal-subtitle')) {
      const sub = document.createElement('span');
      sub.className = 'portal-subtitle';
      sub.textContent = info.portal === 'teacher' ? '助教' : info.role;
      wordmark.append(sub);
    }

    // 把角色切换器直接放进左侧边栏顶部（仿 Notion Workspace Switcher）
    if (info.role) {
      const inner = document.querySelector('.topbar-inner');
      if (inner && !inner.querySelector('.sb-switcher-wrap')) {
        const wrap = document.createElement('div');
        wrap.className = 'sb-switcher-wrap';
        const buttons = ROLES.map(r => {
          const active = r.slug === info.slug || (!info.slug && r.label === info.role);
          return `<button type="button" class="sb-role-btn${active ? ' active' : ''}" data-switch-role="${r.slug}">${r.label}</button>`;
        }).join('');
        const llm = info.llm?.enabled ? `<span class="sb-llm-dot">${escapeHtml(info.llm.model || 'step-5')}</span>` : '<span>离线规则</span>';
        wrap.innerHTML = `<div class="sb-role-box" role="navigation" aria-label="切换身份">${buttons}</div>
          <div class="sb-portal-meta">${llm}<a href="/__demo/">选身份页</a></div>`;
        wrap.querySelectorAll('[data-switch-role]').forEach(btn => {
          btn.addEventListener('click', () => switchRole(btn.dataset.switchRole));
        });
        inner.prepend(wrap);
      }
    }

    ensureBreadcrumb(info);
    keepSidebarOpen();
    window.addEventListener('resize', keepSidebarOpen);

    // 同步面包屑当前页名
    const syncCrumb = () => {
      const crumb = document.querySelector('#notion-crumb-page');
      const title = document.querySelector('#page-title');
      if (crumb && title) crumb.textContent = title.textContent;
    };
    const titleEl = document.querySelector('#page-title');
    if (titleEl) {
      new MutationObserver(syncCrumb).observe(titleEl, {childList: true, characterData: true, subtree: true});
    }

    for (let i = 0; i < 120 && !window.studyReady; i++) {
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    keepSidebarOpen();
    if (info.portal === 'teacher' && typeof switchView === 'function' && !initialHash) {
      await switchView('group');
      const title = document.querySelector('#page-title');
      if (title) title.textContent = '小组学情与勘误';
      syncCrumb();
    } else {
      window.studyPortal?.refreshWorkbench();
      window.studyPortal?.renderImportLab();
      syncCrumb();
    }
  })();
})();
