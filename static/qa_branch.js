(() => {
  let history, rootList, tree, saved, continuation, setSources, parent = null, parentKey = null, offset = 0;
  let rootsRequest = 0, treeRequest = 0, turnRequest = 0;
  let viewedRoot=null, viewedTurn=null, pagedTree=null;
  const prefix = '/api/study';
  function resetParent() {
    parent = null; parentKey = null;
    if (continuation) continuation.replaceChildren();
  }
  function resume(turn) {
    if (turn.sources.some(source=>!source.source_key)) {
      resetParent();setSources([]);
      toast('这条旧回答缺少来源身份，请重新勾选资料另起问答。');return;
    }
    setSources(turn.sources);
    parent = turn.turn_id;
    parentKey = turn.turn_key;
    $('#qa-question').value = '';
    continuation.innerHTML = `<span>追问「${escapeHtml(turn.question)}」</span> <button type="button" class="text-button">另起问答</button>`;
    continuation.querySelector('button').onclick = () => {
      resetParent(); $('#qa-question').focus();
    };
    $('#qa-question').focus();
  }
  async function answered(turn, host) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'small-button'; button.dataset.qaContinue = turn.turn_id;
    button.textContent = '从此回答追问';
    button.onclick = () => resume(turn);
    host.append(button);
    resetParent();
    offset = 0;
    await refresh();
    if (history.open) {
      const root=rootList.querySelector(`[data-root="${Number(turn.root_id)}"]`);
      if (root) await drawTree(turn.root_id,root.dataset.turnKey);
    }
  }
  function mount(host, restoreSelection) {
    setSources = restoreSelection;
    continuation = document.createElement('p');
    continuation.className = 'field-hint'; continuation.id = 'qa-continuation';
    $('#qa-question-form').prepend(continuation);
    history = document.createElement('details');
    history.className = 'ss-material'; history.id = 'qa-branches';
    history.innerHTML = '<summary>问答历史与分支</summary><div data-qa-roots></div><div data-qa-tree></div><div data-qa-saved></div>';
    host.append(history);
    rootList = history.querySelector('[data-qa-roots]');
    tree = history.querySelector('[data-qa-tree]');
    saved = history.querySelector('[data-qa-saved]');saved.id='qa-history-answer';
  }
  async function refresh() {
    if (!rootList) return;
    const request = ++rootsRequest;
    const data = await api(`${prefix}/threads?offset=${offset}&limit=8`);
    if (request !== rootsRequest) return;
    rootList.innerHTML = data.items.length ? `<ul class="history-items">
      ${data.items.map(row => `<li><button type="button" class="text-button" data-root="${row.turn_id}" data-turn-key="${row.turn_key}">${escapeHtml(row.question)}</button>
      <small>${row.turns} 轮问答 · ${escapeHtml(row.created_at)} UTC</small></li>`).join('')}</ul>` : '<p class="muted">完成一次资料问答后，会在此保存回答、引用和后续追问。</p>';
    rootList.querySelectorAll('[data-root]').forEach(b => b.onclick = run(() => drawTree(b.dataset.root,b.dataset.turnKey)));
    if (data.total > 8) {
      rootList.insertAdjacentHTML('beforeend', `<div class="history-actions"><button class="small-button" data-prev ${offset ? '' : 'disabled'}>上一页</button>
        <span>${offset + 1}–${Math.min(offset+8, data.total)} / ${data.total}</span>
        <button class="small-button" data-next ${offset + 8 < data.total ? '' : 'disabled'}>下一页</button></div>`);
      rootList.querySelector('[data-prev]').onclick = run(() => {offset = Math.max(0, offset-8); return refresh();});
      rootList.querySelector('[data-next]').onclick = run(() => {offset += 8; return refresh();});
    }
  }
  async function drawTree(root,key,initial={}) {
    const request = ++treeRequest;
    ++turnRequest;
    const data = await api(`${prefix}/threads/${root}?turn_key=${encodeURIComponent(key)}&compact=true`);
    if (request !== treeRequest) return;
    saved.replaceChildren();viewedTurn=null;pagedTree=null;viewedRoot={id:Number(root),key};
    const current=()=>request===treeRequest;
    const read=(id,turnKey)=>showTurn(id,turnKey,current);
    if (data.browse) {
      const {browseTree}=await import('/static/qa_outline.js');
      if (request!==treeRequest) return;
      const browser=await browseTree(tree,{id:Number(root),key,total:data.total},read,current,initial);
      if (current()) pagedTree=browser;
      return;
    }
    const children = new Map();
    data.nodes.forEach(n => {
      if (!children.has(n.parent_id)) children.set(n.parent_id, []);
      children.get(n.parent_id).push(n);
    });
    const rows = [], pending = (children.get(null) || []).map(n => [n, 0]);
    while (pending.length) {
      const [n, depth] = pending.pop();
      rows.push(`<li style="margin-inline-start:${Math.min(depth,6)*13}px">
        <button class="text-button" data-turn="${n.turn_id}" data-turn-key="${n.turn_key}">${n.parent_id ? '↳ ' : ''}${escapeHtml(n.question)}</button></li>`);
      const next = children.get(n.turn_id) || [];
      for (let i=next.length-1;i>=0;i--) pending.push([next[i],depth+1]);
    }
    tree.innerHTML = `<h3>问答分支</h3><ul class="history-items">${rows.join('')}</ul>`;
    tree.querySelectorAll('[data-turn]').forEach(b => b.onclick = run(() => read(b.dataset.turn,b.dataset.turnKey)));
  }
  async function showTurn(id,key,current=()=>true,focus=true) {
    if (!current()) return;
    const request = ++turnRequest;
    const turn = await api(`${prefix}/turns/${id}?turn_key=${encodeURIComponent(key)}`);
    if (request !== turnRequest || !current() || turn.root_id!==viewedRoot?.id) return;
    viewedTurn={id:turn.turn_id,key:turn.turn_key};
    saved.innerHTML = `<h3 tabindex="-1">${escapeHtml(turn.question)}</h3><div class="ss-answer"></div>
      <p class="muted">资料范围：${turn.sources.map(s => escapeHtml(s.title)).join('、')}</p>
      <ol class="history-chain">${turn.citations.map((c,i) => `<li><strong>${escapeHtml(c.title)}</strong><p>${escapeHtml(c.quote)}</p><button type="button" class="text-button" data-cited="${i}">查看引用原文 →</button></li>`).join('')}</ol>
      <div class="ss-tools"><button type="button" class="small-button" data-qa-fork>从此处分支追问</button>
      <button type="button" class="text-button" data-qa-return>返回分支列表</button></div>`;
    window.studyShare.renderCitedAnswer(saved.querySelector('.ss-answer'),turn);
    window.studyShare.addCitationExport(saved.querySelector('.ss-tools'),turn);
    saved.querySelector('[data-qa-fork]').onclick = () => resume(turn);
    const entry=()=>tree.querySelector(`[data-turn="${turn.turn_id}"]`);
    tree.querySelectorAll('[aria-current]').forEach(el=>el.removeAttribute('aria-current'));
    entry()?.setAttribute('aria-current','true');
    saved.querySelector('[data-qa-return]').onclick=()=>{(entry() || tree.querySelector('input,button'))?.focus();};
    saved.querySelectorAll('[data-cited]').forEach(b => b.onclick = run(() => window.studyShare.openCitation(
      turn.citations[Number(b.dataset.cited)], {turnId:turn.turn_id,turnKey:turn.turn_key,index:Number(b.dataset.cited)})));
    if (focus) saved.querySelector('h3').focus();
  }
  function capture() {
    if (!history?.open || !viewedRoot) return null;
    let branch=pagedTree?.capture() || {};
    if (branch.searching) branch=viewedTurn ? {focusId:viewedTurn.id,focusKey:viewedTurn.key,offset:0} : {};
    return {rootId:viewedRoot.id,rootKey:viewedRoot.key,turnId:viewedTurn?.id,turnKey:viewedTurn?.key,branch};
  }
  async function restore(snapshot,current) {
    if (!snapshot?.rootKey || !Number.isSafeInteger(snapshot.rootId)) return;
    history.open=true;
    await drawTree(snapshot.rootId,snapshot.rootKey,snapshot.branch || {});
    if (current() && snapshot.turnKey && Number.isSafeInteger(snapshot.turnId)) {
      await showTurn(snapshot.turnId,snapshot.turnKey,current,false);
    }
  }
  function clearHistory() {
    ++treeRequest;++turnRequest;viewedRoot=viewedTurn=pagedTree=null;
    tree?.replaceChildren();saved?.replaceChildren();
  }
  window.qaBranches = {mount,resetParent,parent:()=>parent,parentKey:()=>parentKey,answered,refresh,capture,restore,clearHistory};
})();
