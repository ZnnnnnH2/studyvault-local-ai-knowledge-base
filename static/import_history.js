(() => {
  const endpoint = '/api/history';
  let offset = 0, listRequest = 0;
  let query = '', archiveFilter = '';
  const pageSize = 12;
  const selected = new Set();
  const dialog = document.createElement('dialog');
  dialog.className = 'history-dialog';
  dialog.setAttribute('aria-labelledby', 'history-dialog-title');
  document.body.append(dialog);
  let dialogRequest = 0, returnFocus = null;

  function show(title, content, back = null, preferredReturn = '') {
    if (!dialog.open) {
      const opener = document.activeElement;
      const marker = ['data-history-detail','data-history-action','data-card-trace','data-history-branches'].find(key => opener?.hasAttribute(key));
      const value = marker && opener.getAttribute(marker);
      returnFocus = () => {
        const replacement = (preferredReturn && document.querySelector(preferredReturn)) ||
          (marker && document.querySelector(`[${marker}="${CSS.escape(value)}"]`));
        const target = replacement && !replacement.disabled ? replacement : opener?.isConnected && !opener.disabled && opener !== document.body ? opener : $('#history-query');
        target?.focus({preventScroll:true});
      };
    }
    dialog.innerHTML = `<div class="panel-head"><h2 id="history-dialog-title" tabindex="-1">${escapeHtml(title)}</h2>
      <button type="button" class="small-button" data-history-close>关闭</button></div>
      ${back ? '<button type="button" class="text-button history-back" data-history-back>← 返回上一层</button>' : ''}${content}`;
    dialog.querySelector('[data-history-close]').onclick = () => dialog.close();
    if (back) dialog.querySelector('[data-history-back]').onclick = run(back);
    if (!dialog.open) dialog.showModal();
    dialog.querySelector('h2').focus({preventScroll:true});
    dialog.scrollTop = 0;
  }
  dialog.addEventListener('keydown', event => event.stopPropagation());
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    dialogRequest++; returnFocus?.(); returnFocus = null;
  });
  async function jump(cid, mid, annotationId) {
    returnFocus = null;
    dialog.close();
    await openLibraryMessage(cid, mid);
    const target = (annotationId && $(`#detail [data-annotation="${Number(annotationId)}"]`)?.closest('.annotation'))
      || (mid && $(`#detail [data-message-id="${Number(mid)}"]`)) || $('#detail');
    if (target) {target.tabIndex = -1; target.focus({preventScroll:true}); target.scrollIntoView({block:'nearest'});}
  }
  function paging(start, size, total, prefix) {
    if (total <= size) return '';
    return `<div class="history-actions"><button class="small-button" data-${prefix}-prev ${start ? '' : 'disabled'}>上一页</button>
      <span class="muted">${start + 1}–${Math.min(total, start + size)} / ${total}</span>
      <button class="small-button" data-${prefix}-next ${start + size < total ? '' : 'disabled'}>下一页</button></div>`;
  }
  function bindPager(root, prefix, start, step, go) {
    const prev = root.querySelector(`[data-${prefix}-prev]`), next = root.querySelector(`[data-${prefix}-next]`);
    if (prev) prev.onclick = run(() => go(Math.max(0, start - step)));
    if (next) next.onclick = run(() => go(start + step));
  }
  async function detail(id, start = 0, back = null) {
    const request = ++dialogRequest;
    const data = await api(`${endpoint}/batches/${id}?limit=20&offset=${start}`);
    if (request !== dialogRequest) return;
    const s = data.summary;
    show(`批次 #${id} · ${data.label}`, `<p class="muted">${escapeHtml(data.created_at)} UTC · ${data.archived ? '已归档' : '在用'}</p>
      <div class="stat-strip"><span>${s.messages} 条来源消息</span>
        <button class="text-button" data-records="annotations" ${s.annotations ? '' : 'disabled'}>${s.annotations} 条批注</button>
        <button class="text-button" data-records="cards" ${s.cards ? '' : 'disabled'}>${s.cards} 张复习卡</button>
        ${data.total>1 || data.writes>1 ? '<button class="text-button" data-batch-changes>查看整批变化</button>' : ''}</div>
      <ul class="history-items">${data.items.map(i => `<li><button type="button" class="text-button" data-cid="${i.conversation_id}">${escapeHtml(i.title)}</button>
        <small>${escapeHtml(i.file_name)} · ${i.messages} 条消息 · ${i.annotations} 条批注 · ${i.cards} 张卡
        <button type="button" class="text-button" data-item-changes="${i.item_id}">查看导入明细</button></small></li>`).join('')}</ul>
      ${paging(start, 20, data.total, 'histdetail')}`, back, `[data-history-detail="${Number(id)}"]`);
    dialog.querySelectorAll('[data-cid]').forEach(b => b.onclick = run(() => jump(b.dataset.cid)));
    dialog.querySelectorAll('[data-item-changes]').forEach(b => b.onclick = run(() =>
      showChanges(`${endpoint}/items/${b.dataset.itemChanges}/changes`,()=>detail(id,start,back))));
    const changes=dialog.querySelector('[data-batch-changes]');
    if (changes) changes.onclick=run(()=>batchChanges(id,()=>detail(id,start,back)));
    dialog.querySelectorAll('[data-records]').forEach(b => b.onclick = run(() => records(id, b.dataset.records, 0, '', () => detail(id, start, back))));
    bindPager(dialog, 'histdetail', start, 20, start => detail(id, start, back));
  }
  async function records(id, kind, start, term, back) {
    const request = ++dialogRequest;
    const size = 16, params = new URLSearchParams({kind, offset:start, limit:size, q:term});
    const data = await api(`${endpoint}/batches/${id}/records?${params}`);
    if (request !== dialogRequest) return;
    const cards = kind === 'cards';
    const names = {NOTE:'笔记', QUESTION:'疑问', IMPORTANT:'重点', CORRECTION:'纠错', ACTIVE:'复习中', SUSPENDED:'已暂停', COMPLETED:'已完成'};
    show(`批次 #${id} 的${cards ? '复习卡' : '批注'}`, `<form class="history-search" data-record-search>
      <input type="search" maxlength="180" aria-label="搜索批次内的学习记录" placeholder="搜索内容或会话标题" value="${escapeHtml(term)}">
      <button class="small-button">搜索</button></form><p class="muted">${data.total} 条记录</p>
      <ul class="history-items">${data.items.map(r => `<li><button type="button" class="text-button" data-record="${r.id}">${escapeHtml(r.text)}</button>
        <small>${names[r.type] || escapeHtml(r.type)} · ${escapeHtml(r.title)} · 消息 #${r.seq_no}</small></li>`).join('') || '<li class="muted">没有匹配的记录。</li>'}</ul>
      ${paging(start, size, data.total, 'recordpage')}`, back);
    const current = () => records(id, kind, start, term, back);
    dialog.querySelector('[data-record-search]').onsubmit = run(e => {
      e.preventDefault(); return records(id, kind, 0, e.currentTarget.querySelector('input').value.trim(), back);
    });
    dialog.querySelectorAll('[data-record]').forEach((b, i) => b.onclick = run(() => {
      const r = data.items[i];
      return cards ? card(r.id, current) : jump(r.conversation_id, r.message_id, r.id);
    }));
    bindPager(dialog, 'recordpage', start, size, step => records(id, kind, step, term, back));
  }
  async function card(id, back = null) {
    const request = ++dialogRequest;
    const data = await api(`${endpoint}/cards/${id}`);
    if (request !== dialogRequest) return;
    const source = data.annotation || (data.from_annotation ? '来源批注已移除或不可访问。' : '这张卡直接关联原消息，未记录来源批注。');
    show('复习卡来源', `<ol class="history-chain"><li><strong>复习卡</strong><p>${escapeHtml(data.question)}</p></li>
      <li><strong>批注</strong><p>${escapeHtml(source)}</p></li>
      <li><strong>原消息 · #${data.seq_no}</strong><p>${escapeHtml(data.message)}</p><button class="text-button" data-jump>打开「${escapeHtml(data.title)}」</button>
      <button type="button" class="text-button" data-card-message-sources>查看这条消息的导入来源</button></li>
      <li><strong>来源文件与批次</strong><ul>${data.origins.map(o => `<li>${escapeHtml(o.file_name)} · ${escapeHtml(data.platform_name)}
      <button class="text-button" data-batch="${o.batch_id}">批次 #${o.batch_id} · ${escapeHtml(o.label)}</button></li>`).join('') || '<li>暂无导入记录。</li>'}</ul></li></ol>`, back, `[data-card-trace="${Number(id)}"]`);
    dialog.querySelector('[data-jump]').onclick = run(() => jump(data.conversation_id, data.message_id, data.annotation_id));
    const sources=dialog.querySelector('[data-card-message-sources]');
    sources.onclick=run(()=>messageSources(data.message_id,sources,async()=>{
      await card(id,back); dialog.querySelector('[data-card-message-sources]')?.focus({preventScroll:true});
    }));
    dialog.querySelectorAll('[data-batch]').forEach(b => b.onclick = run(() => detail(b.dataset.batch, 0, () => card(id, back))));
  }
  async function branches(id) {
    const request = ++dialogRequest;
    const data = await api(`${endpoint}/branches/${id}?compact=true`);
    if (request !== dialogRequest) return;
    const byKey = new Map(data.nodes.map(n => [n.key, n]));
    const children = new Map();
    data.nodes.forEach(n => {
      const p = byKey.has(n.parent) && n.key !== n.parent ? n.parent : null;
      if (!children.has(p)) children.set(p, []);
      children.get(p).push(n);
    });
    const visited = new Set(), rows = [];
    const stack = (children.get(null) || []).slice().reverse().map(n => [n, 0]);
    while (stack.length) {
      const [node, level] = stack.pop();
      if (visited.has(node.key)) continue;
      visited.add(node.key);
      rows.push([node, level]);
      const next = children.get(node.key) || [];
      for (let i = next.length - 1; i >= 0; i--) stack.push([next[i], level + (next.length > 1 ? 1 : 0)]);
    }
    const leaves = data.nodes.filter(n => !children.has(n.key)).length;
    const size = 32;
    const fullText = new Map();
    function draw(filter, start, term='') {
      const needle=term.trim().toLowerCase();
      const visible = rows.filter(([n]) => (filter !== 'side' || !n.active || (children.get(n.key) || []).length > 1)
        && (filter !== 'main' || n.active) && (!needle || `#${n.seq_no} ${n.content}`.toLowerCase().includes(needle)));
      const pageRows = visible.slice(start,start+size);
      show('对话分支树', `<p class="muted">${data.type === 'linear' ? '此来源提供线性记录，以下按消息顺序排列。' : `导出中共有 ${leaves} 条路径。展开节点可查看该回答。`}</p>
        ${data.inferred_tip ? `<p class="muted">文件未指定有效的当前节点。默认路径取最近的可见末尾消息${byKey.get(data.inferred_tip)?.seq_no ? ' #'+byKey.get(data.inferred_tip).seq_no : ''}，同一时间优先较长路径。</p>` : ''}
        ${rows.length > size || leaves > 1 ? `<form class="history-search" data-tree-filter>
          <input type="search" aria-label="搜索节点摘要或消息编号" placeholder="搜索消息开头或 #编号" value="${escapeHtml(term)}">
          ${leaves>1 ? '<select aria-label="分支范围"><option value="">全部节点</option><option value="main">当前主线</option><option value="side">分岔和备选节点</option></select>' : ''}
          <button class="small-button">查找</button></form>` : ''}
        <div class="history-tree">${pageRows.map(([n, level],i) => `<details data-node="${i}" style="--branch-level:${Math.min(level,5)}"><summary>
          <strong>${n.speaker === 'user' ? '你' : 'AI'}</strong> #${n.seq_no || '—'} · ${escapeHtml(n.content)} ${n.active ? '' : '<span class="pill">备选分支</span>'}</summary>
          <small class="muted">${byKey.get(n.parent)?.seq_no ? `接消息 #${byKey.get(n.parent).seq_no}` : '起始节点'}</small>
          <p>${escapeHtml(n.content)}</p>${n.message_id ? `<button class="text-button" data-mid="${n.message_id}">定位原消息</button>
          <button type="button" class="text-button" data-tree-sources="${n.message_id}">查看导入来源</button>` : ''}</details>`).join('') || '<p class="muted">没有匹配的节点。</p>'}</div>
        ${paging(start,size,visible.length,'treepage')}`,null,'[data-history-branches]');
      const form = dialog.querySelector('[data-tree-filter]');
      if (form) {
        const select=form.querySelector('select'),input=form.querySelector('input');
        if (select) {select.value=filter; select.onchange=()=>draw(select.value,0,input.value);}
        form.onsubmit=e=>{e.preventDefault();draw(select?.value || '',0,input.value);};
      }
      dialog.querySelectorAll('[data-node]').forEach(el => el.ontoggle=run(async () => {
        const n=pageRows[Number(el.dataset.node)][0];
        if (!el.open || !n.message_id || !n.length || [...n.content].length >= n.length) return;
        if (!fullText.has(n.message_id)) {
          const full=await api(`${endpoint}/branches/${id}/messages/${n.message_id}`);
          fullText.set(n.message_id,full.content);
        }
        if (el.isConnected) el.querySelector('p').textContent=fullText.get(n.message_id);
      }));
      dialog.querySelectorAll('[data-mid]').forEach(b=>b.onclick=run(()=>jump(id,b.dataset.mid)));
      dialog.querySelectorAll('[data-tree-sources]').forEach(b=>b.onclick=run(()=>messageSources(b.dataset.treeSources,b,()=>{
        draw(filter,start,term);
        const source=dialog.querySelector(`[data-tree-sources="${b.dataset.treeSources}"]`);
        if(source) {source.closest('details').open=true; source.focus();}
      })));
      bindPager(dialog,'treepage',start,size,n=>draw(filter,n,term));
    }
    draw('',0);
  }
  function mountConversation(data) {
    const host = $('#detail .panel-head');
    if (!host || host.querySelector('[data-history-branches]')) return;
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'small-button'; button.dataset.historyBranches = '';
    button.textContent = '对话分支树';
    button.onclick = run(() => branches(data.conversation.conversation_id));
    host.append(button);
    for (const message of data.messages) {
      if (!message.review_card) continue;
      const entry = host.closest('#detail').querySelector(`[data-message-id="${message.message_id}"] .review-entry`);
      if (entry) entry.insertAdjacentHTML('beforeend', ` <button type="button" class="text-button" data-card-trace="${message.review_card.review_card_id}">来源追踪</button>`);
    }
  }
  async function previewDelete() {
    const ids = [...selected];
    const data = await post(`${endpoint}/delete-preview`, {batch_ids: ids});
    show('核对整批删除范围', `<p>选中批次 #${ids.join('、#')}。确认后将永久删除这些批次的独有记录。</p>
      <ul><li>${data.conversations} 个会话，${data.messages} 条消息</li>
      <li>${data.annotations} 条批注，${data.cards} 张卡，${data.review_logs} 条复习历史</li>
      <li>${data.comparisons} 次答案对比，${data.folder_entries} 条专题夹收录关系</li>
        <li>${data.source_items} 项文件来源，${data.writes} 次导入写入明细</li>
        ${data.rehearsal_entries ? `<li>${data.rehearsal_entries} 道自测题将失去关联的复习卡。已有作答结果保留。</li>` : ''}
      <li>保留其他批次也收录的 ${data.shared_messages} 条消息</li></ul>
      ${data.branch_fallbacks ? `<details class="delta-tail"><summary>${data.branch_fallbacks} 个保留会话将切换分支来源</summary>
        <ul>${data.branch_examples.map(r=>`<li>${escapeHtml(r.title)} · ${r.batch_id ? '使用批次 #'+r.batch_id+' 的 '+escapeHtml(r.file_name) : '按保留消息的顺序阅读'}</li>`).join('')}</ul>
        ${data.branch_fallbacks>data.branch_examples.length ? '<small>上方列出前 5 个会话。</small>' : ''}</details>` : ''}
      <p class="history-error" role="alert"></p>
      <div class="history-actions"><button class="small-button" data-cancel>取消</button><button class="button history-danger" data-confirm>确认永久删除</button></div>`, null, '[data-history-action="delete"]');
    dialog.querySelector('[data-cancel]').onclick = () => dialog.close();
    dialog.querySelector('[data-cancel]').focus();
    dialog.querySelector('[data-confirm]').onclick = run(async event => {
      const button = event.currentTarget; button.disabled = true;
      try {
        await post(`${endpoint}/delete`, {batch_ids: ids, confirmation: data.confirmation});
        selected.clear(); offset = 0;
        await Promise.all([load(), loadSummary()]); dialog.close(); toast('所选批次已删除');
        $('#history-query')?.focus({preventScroll:true});
      } catch (error) {
        dialog.querySelector('.history-error').textContent = error.message;
        if (error.status === 409) {
          button.textContent = '重新核对删除范围'; button.onclick = run(previewDelete);
        }
      } finally { button.disabled = false; }
    });
  }
  function selectionState(host) {
    host.querySelectorAll('[data-history-action]').forEach(b => b.disabled = !selected.size);
    host.querySelector('[data-selection-count]').textContent = `已选 ${selected.size} 批`;
    const all = host.querySelector('[data-history-all]');
    if (all) {
      const boxes = [...host.querySelectorAll('[data-history-select]')];
      all.checked = boxes.length > 0 && boxes.every(b => b.checked);
      all.indeterminate = !all.checked && boxes.some(b => b.checked);
    }
  }
  async function load() {
    const host = $('#import-history');
    if (!host) return;
    const request = ++listRequest;
    const params = new URLSearchParams({limit:pageSize, offset, q:query});
    if (archiveFilter) params.set('archived', archiveFilter);
    const lists=host.querySelector('[data-history-results]'), key=params.toString();
    if(lists && host.dataset.listKey!==key) {
      lists.setAttribute('aria-busy','true');
      lists.innerHTML='<p class="muted" role="status">正在查找批次…</p>';
    }
    let data;
    try {data=await api(`${endpoint}/batches?${params}`);}
    catch(error) {
      if(request!==listRequest) return;
      if(lists?.hasAttribute('aria-busy')) {
        lists.removeAttribute('aria-busy');
        lists.innerHTML='<p role="status">批次列表暂时无法读取。</p><button class="small-button" type="button">重新读取</button>';
        lists.querySelector('button').onclick=run(load);
      }
      throw error;
    }
    if (request !== listRequest) return;
    if (offset > 0 && !data.items.length) {
      offset = Math.max(0, Math.floor((data.total - 1) / pageSize) * pageSize); return load();
    }
    host.dataset.listKey=key;
    host.innerHTML = `<div class="panel-head"><h2>导入批次</h2><span class="pill">${data.total} 批</span></div>
      <form class="history-search" id="history-filters"><input type="search" id="history-query" aria-label="搜索导入批次"
      placeholder="文件名、会话标题、日期或批次号" maxlength="180" value="${escapeHtml(query)}">
      <select aria-label="批次归档状态"><option value="">全部批次</option><option value="false">在用</option><option value="true">已归档</option></select>
      <button class="small-button" type="submit">查找</button>${query || archiveFilter ? '<button type="button" data-history-clear class="text-button">清除筛选</button>' : ''}</form>
      <div data-history-results>${data.total ? `<div class="table-scroll"><table><thead><tr><th><input type="checkbox" data-history-all aria-label="全选本页批次"></th><th>批次</th><th>来源</th><th>状态</th></tr></thead><tbody>
      ${data.items.map(b => `<tr><td><input type="checkbox" aria-label="选择批次 ${b.batch_id}" data-history-select="${b.batch_id}" ${selected.has(b.batch_id) ? 'checked' : ''}></td>
      <td><button class="text-button" data-history-detail="${b.batch_id}">#${b.batch_id} · ${escapeHtml(b.label)}</button><br><small>${escapeHtml(b.first_file || '')}${b.files > 1 ? ` 等 ${b.files} 个文件` : ''}</small><br><small>${escapeHtml(b.created_at)} UTC</small></td>
      <td>${b.uploads !== b.files ? `${b.uploads} 个上传文件 · ${b.files} 份会话文档` : `${b.files} 文件`} · ${b.conversations} 会话 · ${b.messages} 消息</td><td>${b.archived ? '已归档' : '在用'}</td></tr>`).join('')}</tbody></table></div>
      ${paging(offset, pageSize, data.total, 'batchlist')}<div class="history-actions"><span data-selection-count></span>
      <button class="small-button" data-history-action="archive">归档</button><button class="small-button" data-history-action="restore">恢复显示</button>
      <button class="small-button history-remove" data-history-action="delete">预览整批删除</button></div>` : `<p class="empty-state">${query || archiveFilter ? '当前条件下没有匹配的批次。' : '导入会话后，可在这里追踪文件、批注和卡片。'}</p>`}</div>`;
    const form = host.querySelector('#history-filters'), select = form.querySelector('select');
    select.value = archiveFilter;
    async function filter(nextQuery, nextState) {
      query = nextQuery; archiveFilter = nextState; offset = 0; selected.clear();
      await load(); $('#history-query')?.focus({preventScroll:true});
    }
    form.onsubmit = run(e => {e.preventDefault(); return filter(form.querySelector('input').value.trim(), select.value);});
    select.onchange = run(() => filter(form.querySelector('input').value.trim(), select.value));
    const clear = form.querySelector('[data-history-clear]');
    if (clear) clear.onclick = run(() => filter('', ''));
    if (!data.total) return;
    selectionState(host);
    host.querySelector('[data-history-all]').onchange = event => {
      const checked = event.currentTarget.checked;
      host.querySelectorAll('[data-history-select]').forEach(box => {
        box.checked = checked;
        if (checked) selected.add(Number(box.dataset.historySelect)); else selected.delete(Number(box.dataset.historySelect));
      });
      selectionState(host);
    };
    host.querySelectorAll('[data-history-select]').forEach(box => box.onchange = () => {
      const id = Number(box.dataset.historySelect);
      if (box.checked) selected.add(id); else selected.delete(id);
      selectionState(host);
    });
    host.querySelectorAll('[data-history-detail]').forEach(b => b.onclick = run(() => detail(b.dataset.historyDetail)));
    host.querySelectorAll('[data-history-action]').forEach(b => b.onclick = run(async () => {
      const action = b.dataset.historyAction;
      if (action === 'delete') return previewDelete();
      host.querySelectorAll('[data-history-action],[data-history-select],[data-history-all]').forEach(control => control.disabled = true);
      try {
        await post(`${endpoint}/archive`, {batch_ids: [...selected], archived: action === 'archive'});
        selected.clear(); await load(); toast(action === 'archive' ? '已归档所选批次' : '已恢复显示');
        $('#history-query')?.focus({preventScroll:true});
      } finally {
        host.querySelectorAll('[data-history-select],[data-history-all]').forEach(control => control.disabled = false);
        if (host.querySelector('[data-selection-count]')) selectionState(host);
      }
    }));
    bindPager(host, 'batchlist', offset, pageSize, start => { offset = start; return load(); });
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-card-trace]');
    if (button) run(() => card(button.dataset.cardTrace))();
  });
  function reset() {
    selected.clear(); offset = 0; query = archiveFilter = '';
    if (dialog.open) dialog.close();
    return load();
  }
  const changeNames = {ADDED:'新增', MATCHED:'已匹配', RETAINED:'库中保留', UNALIGNED:'待核对', SOURCE:'来源消息', BRANCH:'分支变化',IDENTITY:'补录消息标识',MODEL:'补录来源模型'};
  const roleName = role => ({user:'你',assistant:'AI'}[role] || '原消息');
  async function batchChanges(id,back,category='',term='',start=0) {
    const request=++dialogRequest,size=16;
    const params=new URLSearchParams({category,q:term,offset:start,limit:size});
    const data=await api(`${endpoint}/batches/${id}/changes?${params}`);
    if(request!==dialogRequest) return;
    const s=data.summary;
    const options=[['','全部写入与来源'],['ADDED','有新增消息'],['MATCHED','有已匹配消息'],['BRANCH','有分支变化'],['RETAINED','有库中保留消息'],['SOURCE','仅有历史来源']];
    if(s.identities) options.push(['IDENTITY','补录消息标识']);
    if(s.models) options.push(['MODEL','补录来源模型']);
    if(s.state_changes) options.push(['STATE','记录来源归档状态']);
    show(`批次 #${id} 的变化`,`<p>共 ${s.writes} 次写入 · 新增 ${s.added} 次 · 匹配已有消息 ${s.matched} 次 · 分支变化 ${s.branch} 次</p>
      ${s.legacy ? `<p class="muted">另有 ${s.legacy} 项历史来源，仅记录文件包含哪些消息。</p>` : ''}
      <form class="history-search" data-batch-change-search><input type="search" aria-label="搜索变化涉及的文件或会话" maxlength="180" placeholder="文件名或会话标题" value="${escapeHtml(term)}">
      <select aria-label="筛选整批变化">${options.map(([key,label])=>`<option value="${key}" ${key===category ? 'selected' : ''}>${label}</option>`).join('')}</select><button class="small-button">查找</button></form>
      <p class="muted">找到 ${data.total} 项</p><ul class="history-items">${data.items.map((r,i)=>`<li>
      <button type="button" class="text-button" data-batch-change="${i}">${escapeHtml(r.title)}</button>
      <small>${escapeHtml(r.file_name)} · ${r.legacy ? '仅记录来源' : `新增 ${r.added} · 已匹配 ${r.matched}${r.branch ? ' · 分支变化 '+r.branch : ''}${r.identities ? ' · 补录消息标识 '+r.identities : ''}${r.models ? ' · 补录来源模型 '+r.models : ''}${r.state_changes ? ' · 记录来源归档状态' : ''}`}</small></li>`).join('') || '<li class="muted">没有匹配的记录。</li>'}</ul>
      ${paging(start,size,data.total,'batchchanges')}`,back);
    const form=dialog.querySelector('[data-batch-change-search]'), select=form.querySelector('select'), input=form.querySelector('input');
    const filter=async focus=>{await batchChanges(id,back,select.value,input.value,0); dialog.querySelector('[data-batch-change-search] '+focus)?.focus({preventScroll:true});};
    form.onsubmit=run(e=>{e.preventDefault();return filter('input');});
    select.onchange=run(()=>filter('select'));
    const here=()=>batchChanges(id,back,category,term,start);
    dialog.querySelectorAll('[data-batch-change]').forEach(b=>b.onclick=run(()=>{
      const row=data.items[Number(b.dataset.batchChange)];
      return showChanges(`${endpoint}/items/${row.item_id}/changes`,here,category==='STATE' ? '' : category,0,row.receipt_id);
    }));
    bindPager(dialog,'batchchanges',start,size,step=>batchChanges(id,back,category,term,step));
  }
  function pathLabel(r) {
    let branch = '';
    if (r.before_main===1 && r.after_main===0) branch='主线转为备选';
    else if (r.before_main===0 && r.after_main===1) branch='备选成为主线';
    else if (r.after_main===0) branch='备选节点';
    if (r.parent_changed) branch += (branch ? ' · ' : '')+'父节点已变化';
    return branch;
  }
  async function messageSources(mid,opener=null,back=null,start=0) {
    const request=++dialogRequest,size=12, standalone=!dialog.open;
    const data=await api(`${endpoint}/messages/${Number(mid)}/sources?offset=${start}&limit=${size}`);
    if(request!==dialogRequest) return;
    const m=data.message;
    show(`消息 #${m.seq_no} 的导入来源`,`<p><strong>${escapeHtml(m.title)}</strong>
      <small class="delta-source">${escapeHtml(m.platform)} · ${roleName(m.speaker)} · ${data.source_documents} 项文件来源，分布在 ${data.source_batches} 个批次</small></p>
      <p>${escapeHtml(m.excerpt)}</p>
      <details class="delta-tail"><summary>原始会话与消息标识</summary><p>会话编号 <code>${escapeHtml(m.source_conversation_id)}</code></p>
      ${m.model_name ? `<p>来源模型 <code>${escapeHtml(m.model_name)}</code></p>` : ''}
      ${m.external_key ? `<p>消息标识 <code>${escapeHtml(m.external_key)}</code></p>` : '<p class="muted">此来源未提供消息标识。</p>'}</details>
      <ol class="history-items delta-events">${data.items.map((r,i)=>`<li><strong>${changeNames[r.outcome]} · ${escapeHtml(r.file_name)}</strong>
      <small>批次 #${r.batch_id} · ${escapeHtml(r.label)}${r.upload_position ? ' · 第 '+r.upload_position+' 个上传文件' : ''} · ${escapeHtml(r.created_at)} UTC${r.archived ? ' · 已归档' : ''}</small>
      ${r.outcome==='RETAINED' ? '<p>此次导出未收录这条消息，原消息仍在库中。</p>' : ''}
      ${r.identity_added ? '<p>此次导出为已有消息补录了原始标识。</p>' : ''}
      ${r.model_added ? `<p>此次导出补录了来源模型 <code>${escapeHtml(r.model_added)}</code>。</p>` : ''}
      ${r.source_archived!=null ? `<p>导出时在 ChatGPT ${r.source_archived ? '已归档' : '未归档'}。</p>` : ''}
      ${pathLabel(r) ? `<p>${pathLabel(r)}</p>` : ''}
      <button type="button" class="text-button" data-source-event="${i}">${r.receipt_id ? '定位当次写入' : '定位历史来源'}</button></li>`).join('') || '<li>没有保存来源记录。</li>'}</ol>
      ${paging(start,size,data.total,'sourceevents')}`,back);
    if(standalone && opener instanceof HTMLElement) {
      returnFocus=()=>{
        if(opener.isConnected && opener.getClientRects().length && !opener.disabled) {opener.focus({preventScroll:true}); return;}
        const message=$(`#detail [data-message-id="${m.message_id}"]`);
        if(message) {message.tabIndex=-1; message.focus({preventScroll:true});}
      };
    }
    dialog.querySelectorAll('[data-source-event]').forEach(b=>b.onclick=run(()=>{
      const r=data.items[Number(b.dataset.sourceEvent)];
      const here=async()=>{
        await messageSources(mid,opener,back,start);
        dialog.querySelector(`[data-source-event="${b.dataset.sourceEvent}"]`)?.focus();
      };
      return showChanges(`${endpoint}/items/${r.item_id}/changes`,here,'',0,r.receipt_id,m.message_id);
    }));
    bindPager(dialog,'sourceevents',start,size,n=>messageSources(mid,opener,back,n));
  }
  function changeItem(r) {
    const parts = [r.position ? `文件第 ${r.position} 条` : '',r.seq_no ? `原消息 #${r.seq_no}` : '',roleName(r.speaker)].filter(Boolean);
    if(r.identity_added) parts.push('补录原始标识');
    if(r.model_added) parts.push('补录来源模型 '+escapeHtml(r.model_added));
    const branch=pathLabel(r);
    return `<li><div class="delta-line"><strong>${changeNames[r.outcome]}</strong><small>${parts.join(' · ')}</small></div>
       ${branch ? `<small class="delta-path">${branch}</small>` : ''}
       <p>${r.excerpt!=null ? escapeHtml(r.excerpt)+(r.length>[...r.excerpt].length ? '…' : '') : '原消息已移除。'}</p>
       ${r.message_id ? `<button type="button" class="text-button" data-change-message="${r.message_id}">打开原消息</button>` : ''}</li>`;
  }
  function conflictBody(c) {
    const prev = c.previous_position ? `文件第 ${c.previous_position} 条` : `库中原消息 #${c.previous_seq}`;
    const examples = [[prev,c.before,c.difference?.before],[`文件第 ${c.position} 条`,c.after,c.difference?.after]];
    return `<p>${escapeHtml(c.reason)}</p>${c.difference ? `<p class="muted">正文从第 ${c.difference.character} 个字符开始不同。下方从第 ${c.difference.context_start} 个字符展示上下文。</p>` : ''}
      <div class="delta-compare">${examples.map(([label,m,sample])=>`<section><strong>${label} · ${roleName(m?.speaker)}</strong>
        ${m?.model_name ? `<p>来源模型 <code>${escapeHtml(m.model_name)}</code></p>` : ''}
        <p>${escapeHtml(sample ?? m?.excerpt ?? '')}</p></section>`).join('')}</div>
      ${c.message_id ? `<button type="button" class="text-button" data-change-message="${c.message_id}">打开冲突的原消息</button>` : ''}`;
  }
  async function showChanges(url,back=null,category='',start=0,receiptId=null,focusMid=null) {
    const request=++dialogRequest, size=18;
    const params=new URLSearchParams({category,offset:start,limit:size});
    if (receiptId) params.set('receipt_id',receiptId);
    if (focusMid) params.set('focus_message_id',focusMid);
    const data=await api(`${url}?${params}`);
    if (request!==dialogRequest) return;
    start=data.offset;
    const names={PREVIEW:'核对导入变化',COMMITTED:'实际导入变化',LEGACY:'历史来源明细'};
    const counts=Object.entries(changeNames).filter(([key])=>data.counts[key]>0);
    const lead=data.phase==='LEGACY' ? '这批历史记录仅保留了来源范围，首次新增或重复的数量无法还原。' :
      data.phase==='PREVIEW' && !data.conflict ? '根据上传时的资料库核对。实际写入时会再次检查。' : '';
    const modes={CREATE:'新建会话',UPDATE:'续导',APPEND:'确认追加',SNAPSHOT:'快照恢复'};
    const writes=data.receipts||[], current=writes.find(w=>w.receipt_id===data.receipt_id);
    const tail=data.tail||[];
    const all=Object.entries(data.counts).reduce((sum,[key,n])=>sum+(['BRANCH','IDENTITY','MODEL'].includes(key) ? 0 : n),0);
    show(data.conflict ? '核对来源冲突' : names[data.phase],`<p><strong>${escapeHtml(data.title)}</strong>
      <small class="delta-source">${escapeHtml(data.platform)} · ${escapeHtml(data.file_name)}${data.upload_position ? ' · 第 '+data.upload_position+' 个上传文件' : ''}${data.batch_id ? ' · 批次 #'+data.batch_id : ''}</small></p>
      ${data.source_state ? `<p>导出时在 ChatGPT <strong>${data.source_state.reported ? '已归档' : '未归档'}</strong>。${data.source_state.previous!=null && data.source_state.previous!==data.source_state.reported ? `上次导入的文件记录为${data.source_state.previous ? '已归档' : '未归档'}。` : ''}</p>` : data.platform==='ChatGPT' ? '<small class="delta-source">来源归档状态未知</small>' : ''}
      ${lead ? `<p class="muted">${lead}</p>` : ''}
      ${data.same_source_count>1 ? `<p class="muted">本次上传含 ${data.same_source_count} 份相同编号的会话。按所选文件顺序导入，先写入的消息会在后续文件中成为已匹配项。</p>` : ''}
      ${writes.length>1 ? `<label>写入记录 <select data-change-receipt>${writes.map((w,i)=>`<option value="${w.receipt_id}" ${current===w ? 'selected' : ''}>第 ${writes.length-i} 次 · ${modes[w.mode]} · ${escapeHtml(w.created_at)} UTC</option>`).join('')}</select></label>` :
         current ? `<p class="muted">${modes[current.mode]} · ${escapeHtml(current.created_at)} UTC</p>` : ''}
      ${data.conflict ? conflictBody(data.conflict) : `
        ${data.alignment_position ? `<p>文件第 ${data.alignment_position} 条的原始消息标识与正文顺序对照不一致。已知标识会继续关联原消息，勾选后仅追加未能对齐的消息。</p>` : ''}
        ${tail.length ? `<details class="delta-tail" open><summary>原会话末尾 ${tail.length} 条</summary><ul>${tail.map(r=>`<li><button type="button" class="text-button" data-change-message="${r.message_id}">#${r.seq_no} · ${roleName(r.speaker)}</button> ${escapeHtml(r.excerpt)}</li>`).join('')}</ul></details>` : ''}
        <div class="delta-filters" aria-label="筛选变化"><button type="button" class="small-button" data-change-filter="" aria-pressed="${!category}">全部 ${all}</button>
        ${counts.map(([key,label])=>`<button type="button" class="small-button" data-change-filter="${key}" aria-pressed="${key===category}">${label} ${data.counts[key]}</button>`).join('')}</div>
        <ul class="history-items delta-items">${data.items.map(changeItem).join('') || '<li>没有匹配的消息。</li>'}</ul>${paging(start,size,data.total,'changes')}`}`,back);
    const detailUrl=data.item_id ? `${endpoint}/items/${data.item_id}/changes` : url;
    const reload=async (key,page,selector)=>{
      await showChanges(detailUrl,back,key,page,data.receipt_id);
      const action=dialog.querySelector(selector);
      if (action && !action.disabled) action.focus({preventScroll:true});
    };
    dialog.querySelectorAll('[data-change-filter]').forEach(b=>b.onclick=run(()=>reload(b.dataset.changeFilter,0,`[data-change-filter="${b.dataset.changeFilter}"]`)));
    dialog.querySelectorAll('[data-change-message]').forEach(b=>b.onclick=run(()=>jump(data.conversation_id,b.dataset.changeMessage)));
    const select=dialog.querySelector('[data-change-receipt]');
    if (select) select.onchange=run(()=>showChanges(detailUrl,back,'',0,select.value));
    bindPager(dialog,'changes',start,size,n=>reload(category,n,n>start && n+size<data.total ? '[data-changes-next]' : n===0 ? '[data-changes-next]' : '[data-changes-prev]'));
    if(focusMid) {
      const target=dialog.querySelector(`[data-change-message="${Number(focusMid)}"]`)?.closest('li');
      if(target) {target.classList.add('delta-located');target.tabIndex=-1;target.focus();target.scrollIntoView({block:'nearest'});}
    }
  }
  window.importHistory = {load, reset, mountConversation, card, detail, showChanges, messageSources};
})();
