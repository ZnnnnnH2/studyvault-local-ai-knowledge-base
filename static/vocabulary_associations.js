/* Structured vocabulary associations are separate from the ranked text passages. */
(() => {
  const endpoint = '/api/knowledge/term-associations';
  const library = document.getElementById('library');
  const h = escapeHtml, size = 8;
  let sequence = 0, pending = Promise.resolve(), origin = null;
  let criteriaAtRender = null, controller = null;
  const signature = criteria => JSON.stringify(criteria);
  const current = () => window.savedSearches.currentCriteria();
  const strip = () => document.getElementById('vocabulary-association-status');

  function shortLabel(term) { return (term.kind === 'tag' ? '标签' : '知识点') + '「' + term.name + '」'; }
  function label(term) {
    return (term.kind === 'point' ? term.course_name + ' · ' : '') + shortLabel(term)
      + (term.alias ? '（别名「' + term.spelling + '」）' : '');
  }
  function lookup(criteria, kind, offset, limit, signal) {
    return api(endpoint, {method:'POST', headers:{'Content-Type':'application/json'}, signal,
      body:JSON.stringify({criteria, kind, offset, limit})});
  }
  function place() {
    const existing = strip();
    if (existing) return existing;
    const section = document.createElement('div');
    section.id = 'vocabulary-association-status';
    section.className = 'knowledge-search-status';
    section.setAttribute('role','status');
    library.querySelector('.library-sub').after(section);
    return section;
  }
  function render(query) {
    const token = ++sequence;
    controller?.abort();
    const criteria = current();
    if (signature(criteriaAtRender) !== signature(criteria)) strip()?.remove();
    criteriaAtRender = criteria;
    if (!query?.trim()) { pending = Promise.resolve(); return; }
    controller = new AbortController();
    pending = lookup(criteria, 'all', 0, 0, controller.signal).then(result => {
      if (sequence !== token || signature(criteria) !== signature(current())) return;
      if (!result.term_count) { strip()?.remove(); return; }
      const section = place();
      const restoreFocus = section.contains(document.activeElement);
      const empty = library.querySelector('#conversation-list .list-empty');
      if (empty) empty.textContent = '会话内容匹配 0 条。词库关联按已保存的名称和别名单独查找。';
      section.innerHTML = `<span><b>词库精确匹配</b> · ${h(label(result.terms[0]))}${result.term_count > 1 ? ` 等 ${result.term_count} 个词条` : ''}</span>
        <button class="text-button" type="button" data-open-associations aria-haspopup="dialog">查看关联会话（${result.total}）</button>`;
      const button = section.querySelector('button');
      button.onclick = () => open(criteria, button);
      if (restoreFocus) button.focus({preventScroll:true});
    }).catch(error => {
      if (sequence !== token || error.name === 'AbortError') return;
      const section = place();
      section.innerHTML = '<span>词库关联暂时无法读取。</span><button type="button" class="text-button">重试词库关联</button>';
      section.querySelector('button').onclick = () => render(criteria.q);
    });
  }
  function dropStale() {
    if (criteriaAtRender && signature(criteriaAtRender) !== signature(current())) {
      sequence++; controller?.abort(); strip()?.remove(); criteriaAtRender = null;
    }
  }
  library.addEventListener('input', dropStale);
  library.addEventListener('change', dropStale);

  async function open(criteria, trigger, snapshot = {}) {
    const dialog = document.createElement('dialog');
    dialog.className = 'knowledge-dialog knowledge-results-dialog vocabulary-association-dialog';
    dialog.setAttribute('aria-labelledby','vocab-association-title');
    dialog.innerHTML = `<div class="panel-head"><h2 id="vocab-association-title">词库关联会话</h2><button type="button" class="small-button" data-close>关闭</button></div>
      <p data-terms></p><p class="muted">按当前筛选和已保存的词条关联查找，最近更新的会话排在前面。</p>
      <label data-kind-label hidden>词条类型<select data-kind><option value="all">全部词条</option><option value="tag">只看标签</option><option value="point">只看知识点</option></select></label>
      <p data-count role="status" tabindex="-1"></p><div data-result-rows></div>
      <nav class="pagination" aria-label="关联会话分页"><button type="button" class="small-button" data-prev>上一页</button><button type="button" class="small-button" data-next>下一页</button></nav>
      <p role="alert"></p><button type="button" class="text-button" data-retry hidden>重试</button>`;
    const el = selector => dialog.querySelector(selector);
    const rows = el('[data-result-rows]'), count = el('[data-count]'), select = el('[data-kind]');
    const prev = el('[data-prev]'), next = el('[data-next]'), retry = el('[data-retry]');
    let offset = Number.isSafeInteger(snapshot.offset) ? Math.max(0, snapshot.offset) : 0;
    select.value = ['all','tag','point'].includes(snapshot.kind) ? snapshot.kind : 'all';
    let serial = 0, request, openingSource = false;
    const routeAtOpen = location.hash;
    function forgetClosedDialog() {
      if (openingSource || location.hash !== routeAtOpen || !history.state?.viewContext?.association) return;
      const {association, ...rest} = history.state.viewContext;
      history.replaceState({...history.state, viewContext:rest}, '');
    }
    const closeRoute = () => { if (dialog.open) dialog.close(); };
    window.addEventListener('hashchange', closeRoute);
    dialog.addEventListener('cancel', forgetClosedDialog);
    dialog.addEventListener('close', () => {
      serial++; request?.abort();
      forgetClosedDialog();
      window.removeEventListener('hashchange', closeRoute);
      dialog.remove();
      (trigger.isConnected ? trigger : strip()?.querySelector('button'))?.focus({preventScroll:true});
    }, {once:true});
    el('[data-close]').onclick = () => dialog.close();
    document.body.append(dialog); dialog.showModal();
    async function load(focusId) {
      const serialAtStart = ++serial;
      request?.abort(); request = new AbortController();
      el('[role="alert"]').textContent = '';
      retry.hidden = true; rows.inert = true; next.disabled = prev.disabled = true;
      count.textContent = '正在读取关联会话…';
      try {
        const data = await lookup(criteria, select.value, offset, size, request.signal);
        if (!dialog.open || serialAtStart !== serial) return;
        offset = data.offset;
        if (select.value !== 'all' && !data.kinds.includes(select.value)) {
          select.value = 'all'; await load(focusId); return;
        }
        el('[data-kind-label]').hidden = data.kinds.length < 2;
        el('[data-terms]').textContent = data.terms.map(label).join('、')
          + (data.selected_term_count > data.terms.length ? ` 等 ${data.selected_term_count} 个词条` : '');
        rows.innerHTML = data.items.map(item => `<article>
          <button type="button" class="text-button" data-linked-cid="${Number(item.conversation_id)}">${h(item.title)}</button>
          <small>${h(item.course_name)} · ${h(item.platform_name)}</small>
          <p>${h(item.matches.map(shortLabel).join('、'))}</p></article>`).join('');
        rows.scrollTop = 0; rows.inert = false;
        count.textContent = data.total ? `共 ${data.total} 个会话 · 第 ${Math.floor(offset / size) + 1} / ${Math.ceil(data.total / size)} 页`
          : data.term_count ? '当前筛选内没有关联会话。' : '词库已更新，当前名称已没有精确匹配。';
        prev.disabled = offset === 0;
        next.disabled = offset + size >= data.total;
        el('nav').hidden = data.total <= size;
        rows.querySelectorAll('[data-linked-cid]').forEach(button => {
          button.onclick = run(async () => {
            openingSource = true;
            origin = {offset, kind:select.value, cid:Number(button.dataset.linkedCid), criteria:signature(criteria)};
            try {
              const reading = openLibraryMessage(origin.cid);
              dialog.close(); await reading;
            } finally { origin = null; }
          });
        });
        if (focusId) (rows.querySelector(`[data-linked-cid="${Number(focusId)}"]`) || rows.querySelector('button') || count).focus();
        else if (focusId === 0) count.focus();
      } catch (error) {
        if (!dialog.open || serialAtStart !== serial) return;
        count.textContent = '';
        rows.replaceChildren(); rows.inert = false;
        el('[role="alert"]').textContent = error.message || '暂时无法读取关联会话';
        retry.hidden = false;
      }
    }
    select.onchange = () => { offset = 0; load(0); };
    prev.onclick = () => { offset = Math.max(0, offset - size); load(0); };
    next.onclick = () => { offset += size; load(0); };
    retry.onclick = () => load(0);
    await load(snapshot.cid);
  }
  window.vocabularyAssociations = {render, capture:()=>origin, async restore(snapshot) {
    await pending;
    const trigger = strip()?.querySelector('[data-open-associations]'), criteria = current();
    if (trigger && snapshot.criteria === signature(criteria)) await open(criteria, trigger, snapshot);
    else document.getElementById('query').focus({preventScroll:true});
  }};
})();
