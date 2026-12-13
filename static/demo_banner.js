/* 公网演示：顶部显示当前身份，可以切换身份。本机使用时 /api/demo 返回空，不显示。 */
(async () => {
  const {role} = await api('/api/demo').catch(() => ({role: null}));
  if (!role) return;
  const bar = document.createElement('div');
  bar.className = 'demo-bar';
  bar.innerHTML = `<span>演示数据 · 你现在是<b>${escapeHtml(role)}</b></span><a href="/__demo/">切换身份</a>`;
  document.body.prepend(bar);
})();
