(() => {
  const apiPath = '/api/study';
  const kindLabel = {conversation:'会话', material:'资料', point_note:'知识点笔记', annotation:'消息批注', message:'消息', card:'复习卡'};
  const esc = escapeHtml;
  const pickedQA = new Map(), pickedGroup = new Map();
  let qaPicker, groupPicker, qaVersion = 0, draftVersion = 0, memberVersion = 0;
  let reviewEditor, reviewTimer, feed, lastPreview = null, members = [], activeMember = null, createRequest = null, replacement = null;
  let displayedTurn = null, returningCitation = null, pendingQuestion = null, citationReader, materialEditor, evidenceExport;
  let pendingPublication=null;
  const key = item => item.kind + ':' + item.id;
  const sourceRef = ({kind,id,source_key}) => ({kind,id,source_key});
  const requestId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), n=>n.toString(16).padStart(2,'0')).join('');
  function showMatch(value, query) {
    if (!query) return esc(value);
    const at = value.toLowerCase().indexOf(query.toLowerCase());
    if (at < 0 || value.slice(at,at+query.length).toLowerCase() !== query.toLowerCase()) return esc(value);
    return esc(value.slice(0,at)) + '<mark>' + esc(value.slice(at,at+query.length)) + '</mark>' + esc(value.slice(at+query.length));
  }
  function chooseAskMode(mode, focus = false) {
    const selected = mode === 'sql' ? 'sql' : 'material';
    for (const tab of $$('#ask [data-ask-mode]')) {
      const active = tab.dataset.askMode === selected;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      document.getElementById(tab.getAttribute('aria-controls')).hidden = !active;
      if (active && focus) tab.focus();
    }
    try {sessionStorage.setItem('studyvault.ask.mode', selected);} catch {}
  }
  function bindAskTabs() {
    const tabs = $$('#ask [data-ask-mode]');
    let saved = 'material';
    try {saved = sessionStorage.getItem('studyvault.ask.mode');} catch {}
    chooseAskMode(saved);
    tabs.forEach((tab, index) => {
      tab.onclick = () => chooseAskMode(tab.dataset.askMode);
      tab.onkeydown = e => {
        const target = {Home:0,End:tabs.length-1,ArrowLeft:(index+tabs.length-1)%tabs.length,ArrowRight:(index+1)%tabs.length}[e.key];
        if (target == null) return;
        e.preventDefault();
        chooseAskMode(tabs[target].dataset.askMode, true);
      };
    });
  }

  function picker(host, prefix, kinds, selected, onChange, maximum) {
    let offset = 0, version = 0, pageItems = [], loading = false;
    host.innerHTML = `<div class="ss-search"><select aria-label="内容类型" id="${prefix}-kind">${kinds.map(k => `<option value="${k}">${kindLabel[k]}</option>`).join('')}</select>
      <input type="search" id="${prefix}-query" maxlength="160" placeholder="搜索标题或正文" aria-label="搜索个人库"><button class="button ghost" type="button" data-search>搜索</button></div>
      <div class="ss-candidates" id="${prefix}-items"></div><div class="ss-pages"><span data-page role="status"></span><button type="button" class="text-button" data-prev>上一页</button><button type="button" class="text-button" data-next>下一页</button></div>
      <div class="ss-selection-tools"><span data-count role="status"></span>${prefix==='qa' ? '<button type="button" class="text-button" data-choose-page></button>' : ''}</div>
      <div class="ss-chosen" aria-label="已选内容" id="${prefix}-chosen"></div>`;
    const find = s => host.querySelector(s);
    function redrawChosen() {
      find('.ss-chosen').innerHTML = [...selected.values()].map(item => `<button type="button" class="ss-chip" data-remove="${esc(key(item))}" aria-label="移除 ${esc(item.title)}">${kindLabel[item.kind]} · ${esc(item.title)} <span aria-hidden="true">×</span></button>`).join('');
      host.querySelectorAll('[data-index]').forEach(input => {input.checked = selected.has(key(pageItems[Number(input.dataset.index)]));});
      find('[data-count]').textContent = `已选 ${selected.size} / ${maximum} 项`;
      const bulk = find('[data-choose-page]');
      if (bulk) {
        const available = pageItems.filter(item => !selected.has(key(item))).length;
        const space = maximum - selected.size;
        bulk.hidden = !pageItems.length;
        bulk.disabled = loading || Boolean(available && !space);
        bulk.textContent = !available ? '移除本页所选' : available > space && space ? `选择本页前 ${space} 项` : '选择本页';
      }
    }
    function change() {redrawChosen(); onChange();}
    host.addEventListener('change', run(async e => {
      if (e.target.matches('select')) {offset = 0; await load(); return;}
      if (!e.target.matches('[data-index]')) return;
      const item = pageItems[Number(e.target.dataset.index)];
      if (e.target.checked && selected.size >= maximum) {e.target.checked = false; toast(`每次最多选择 ${maximum} 项`); return;}
      if (e.target.checked) selected.set(key(item), item); else selected.delete(key(item));
      change();
    }));
    host.addEventListener('click', run(async e => {
      const button = e.target.closest('button');
      if (!button) return;
      if (button.hasAttribute('data-source-index')) {await showMaterial(pageItems[Number(button.dataset.sourceIndex)]); return;}
      if (button.hasAttribute('data-remove')) {
        const next = button.nextElementSibling?.dataset.remove || button.previousElementSibling?.dataset.remove;
        selected.delete(button.dataset.remove); change();
        (next ? find(`[data-remove="${next}"]`) : find('input[type=search]')).focus();
        return;
      }
      if (button.hasAttribute('data-choose-page')) {
        const remaining = pageItems.filter(item => !selected.has(key(item)));
        if (!remaining.length) pageItems.forEach(item => selected.delete(key(item)));
        else remaining.slice(0,maximum-selected.size).forEach(item => selected.set(key(item),item));
        change();
        return;
      }
      if (button.hasAttribute('data-search')) offset = 0;
      else if (button.hasAttribute('data-prev')) offset = Math.max(0, offset - 8);
      else if (button.hasAttribute('data-next')) offset += 8;
      else return;
      await load();
    }));
    find('input[type=search]').addEventListener('keydown', run(async e => {
      if (e.key === 'Enter' && !e.isComposing) {e.preventDefault(); offset = 0; await load();}
    }));
    async function load() {
      const current = ++version;
      loading = true;
      const list = find('.ss-candidates');
      list.inert = true; list.setAttribute('aria-busy','true');
      find('[data-prev]').disabled = find('[data-next]').disabled = true;
      const bulk = find('[data-choose-page]');
      if (bulk) bulk.disabled = true;
      const term = find('input[type=search]').value.trim();
      const query = new URLSearchParams({q:term, kind:find('select').value, limit:8, offset});
      let data;
      try {
        data = await api(apiPath + '/sources?' + query);
      } catch (error) {
        if (current !== version) return;
        loading = false; pageItems = [];
        list.inert = false; list.removeAttribute('aria-busy');
        list.innerHTML = '<p class="muted">无法加载列表</p>';
        find('[data-page]').textContent = '请重新搜索';
        redrawChosen();
        throw error;
      }
      if (current !== version) return;
      if (!data.items.length && offset && data.total <= offset) {offset = 0; return load();}
      loading = false;
      list.inert = false; list.removeAttribute('aria-busy');
      pageItems = data.items;
      find('.ss-candidates').innerHTML = data.items.map((item, index) => `<div class="ss-source-row"><label class="ss-candidate"><input type="checkbox" data-index="${index}"><span><strong>${showMatch(item.title,term)}</strong><small>${showMatch(item.snippet,term)}</small></span></label>${item.kind==='material' ? `<button type="button" class="text-button" data-source-index="${index}" aria-label="查看 ${esc(item.title)}">查看</button>` : ''}</div>`).join('') || '<p class="muted">没有找到内容</p>';
      find('[data-prev]').disabled = offset === 0;
      find('[data-next]').disabled = offset + data.items.length >= data.total;
      find('[data-page]').textContent = data.total ? `${offset + 1}–${offset + data.items.length} / ${data.total} 项` : '0 项';
      redrawChosen();
    }
    return {load, redrawChosen, async selectKind(kind) {find('select').value = kind; find('input[type=search]').value = ''; offset = 0; await load();}};
  }

  async function showMaterial(item) {
    if (!materialEditor) {
      const {createMaterialEditor}=await import('/static/material_editor.js');
      async function removeFromPickers(id) {
        const itemKey='material:'+id;
        if (pickedQA.delete(itemKey)) {pendingQuestion=null;window.qaBranches?.resetParent();}
        if (pickedGroup.delete(itemKey)) invalidateDraft();
        await Promise.all([qaPicker?.load(),groupPicker?.load()]);
      }
      materialEditor ||= createMaterialEditor(api,toast,async(record,removedId)=>{
        if (removedId!==null) await removeFromPickers(removedId);
        for (const selected of [pickedQA,pickedGroup]) {
          const existing=selected.get(key(record));
          if (existing) existing.title=record.title;
        }
        const groupItem=pickedGroup.get(key(record));
        if (groupItem?.source_version && groupItem.source_version!==record.source_fingerprint) {
          reviewFailure({message:'原文已更新，请重新选择要分享的文字',detail:{code:'SOURCE_CHANGED',kind:'material',id:record.id}});
        }
        await Promise.all([qaPicker?.load(),groupPicker?.load()]);
      },removeFromPickers,requestId);
    }
    await materialEditor.open(item.id,item.source_key);
  }

  function clearAnswer() {
    qaVersion++; displayedTurn = null; pendingQuestion = null;
    $('#qa-response').replaceChildren();
    $('#qa-submit').disabled = false;
  }
  function answerHtml(answer, citations) {
    return esc(answer).replace(/\[(\d+)\]/g, (label, number) => {
      const index = Number(number)-1;
      return citations[index] ? `<button type="button" class="ss-ref" data-citation="${index}" aria-label="查看引用 ${Number(number)}">${label}</button>` : label;
    });
  }
  function bindReferences(host,turn) {
    for (const button of host?.querySelectorAll('[data-citation]') || []) {
      const index=Number(button.dataset.citation);
      button.onclick=run(()=>openCitation(turn.citations[index],{turnId:turn.turn_id,turnKey:turn.turn_key,index}));
    }
  }
  function renderCitedAnswer(host,turn) {
    host.innerHTML=answerHtml(turn.answer,turn.citations);
    bindReferences(host,turn);
  }
  function addCitationExport(host,turn) {
    if (!turn.citations.length) return;
    const b=document.createElement('button');b.type='button';b.className='text-button';
    b.textContent='导出引文清单';b.dataset.citationExport='';
    b.onclick=run(async()=>{
      if (!evidenceExport) {
        const {createCitationExport}=await import('/static/citation_export.js');
        evidenceExport ||= createCitationExport();
      }
      evidenceExport.open(turn);
    });
    host.append(b);
  }
  async function openCitation(citation, pointer = null) {
    if (!citationReader) {
      const {createCitationReader,highlightMessage} = await import('/static/citation_reader.js');
      citationReader ||= createCitationReader($('#qa-original'),api,async(source,match,location)=>{
        returningCitation = location;
        try {
          await openLibraryMessage(source.conversation_id,source.message_id);
          await highlightMessage(source,match,api);
        } catch (error) {showError(error);}
        finally {returningCitation = null;}
      });
    }
    return citationReader.open(citation,pointer);
  }
  async function displayAnswer(data) {
    const box=$('#qa-response');
    displayedTurn=data;
    const label = data.mode === 'model' ? 'AI 回答 · ' + data.model : data.mode === 'insufficient' ? '依据不足' : '相关原文';
    const covered = new Set(data.citations.map(key)).size;
    const coverage = `引用 ${data.citations.length} 处 · 来自 ${covered} / ${data.sources.length} 项所选内容`;
    box.innerHTML = `<h3>${esc(label)}</h3>${data.notice ? `<p class="field-hint">${esc(data.notice)}</p>` : ''}<div class="ss-answer"></div>
      ${data.citations.length ? `<details class="ss-citation-index"><summary>${coverage}</summary><div class="ss-citations">${data.citations.map((c,i) => `<button type="button" class="text-button" data-citation="${i}">[${i+1}] ${esc(c.title)}${c.seq_no ? ` · #${c.seq_no}` : ''}</button>`).join('')}</div></details>` : ''}`;
    renderCitedAnswer(box.querySelector('.ss-answer'),data);
    bindReferences(box.querySelector('.ss-citation-index'),data);
    const actions=document.createElement('div');actions.className='ss-tools';box.append(actions);
    addCitationExport(actions,data);
    try {await window.qaBranches?.answered(data,actions);}
    catch {toast('回答已保存，刷新页面后可在问答历史中查看');}
  }
  function buildQA() {
    bindAskTabs();
    const host = $('#grounded-qa');
    host.classList.add('panel','ss-area');
    host.innerHTML = `<div class="panel-head"><div><h2>资料问答</h2></div></div>
      <details class="ss-material"><summary>添加资料</summary><form id="qa-material-form" class="ss-form">
      <label>文件（可选）<input type="file" id="qa-file" accept=".txt,.md,.markdown,text/plain,text/markdown"></label>
      <label>标题<input id="qa-material-title" maxlength="160" required></label>
      <label>正文<textarea id="qa-material-content" rows="5" maxlength="300000" required></textarea></label>
      <button class="button ghost">保存到个人库</button><small class="field-hint" data-material-status role="status"></small></form></details>
      <div class="ss-qa-grid"><div><h3>选择内容</h3><div id="qa-picker"></div></div>
      <div><h3>你的问题</h3><form id="qa-question-form" class="ss-form">
      <textarea id="qa-question" aria-label="你的问题" maxlength="1500" rows="4" required placeholder="例如：外键如何维护参照完整性？"></textarea>
      <label>回答方式<select id="qa-model"><option value="">摘录原文</option></select></label>
      <small class="muted" id="qa-model-note">只搜索所选内容</small>
      <button class="button" id="qa-submit">提问</button></form><div id="qa-response" aria-live="polite"></div></div></div>
      <dialog class="ss-dialog" id="qa-original" aria-labelledby="qa-source-title"><div class="panel-head"><h2 id="qa-source-title">引用原文</h2><button class="button ghost" type="button" data-close>关闭</button></div><h3></h3>
      <p class="field-hint" data-status aria-live="polite"></p><blockquote class="ss-quote"></blockquote><div data-candidates hidden></div><div class="ss-full" tabindex="0" aria-label="引用和上下文"></div>
      <details class="ss-manual-search" data-manual hidden><summary>在全文中搜索</summary>
      <form class="ss-search"><label>关键词<input type="search" maxlength="160" placeholder="输入字词或 SQL 片段"></label>
      <button type="submit" class="small-button">搜索</button></form>
      <div class="ss-tools"><button class="text-button" type="button" data-prev>上一处</button>
      <span role="status"></span><button class="text-button" type="button" data-next>下一处</button></div>
      <div data-current-text tabindex="0" aria-label="打开时的全文"></div></details>
      <div class="ss-tools"><button class="text-button" data-full type="button">展开全文</button><button class="small-button" data-message type="button">打开会话</button></div></dialog>`;
    qaPicker = picker($('#qa-picker'), 'qa', ['conversation','material','point_note','annotation'], pickedQA, () => {
      window.qaBranches?.resetParent(); clearAnswer();
    }, 32);
    window.qaBranches?.mount(host, sources => {
      clearAnswer();
      pickedQA.clear();
      sources.forEach(item => pickedQA.set(key(item), item));
      qaPicker.redrawChosen();
    });
    const addForm=$('#qa-material-form'), fileInput=$('#qa-file'), titleInput=$('#qa-material-title'), bodyInput=$('#qa-material-content');
    const addStatus=addForm.querySelector('[data-material-status]'), addButton=addForm.querySelector('button');
    let fileDraft=null, adding=null;
    fileInput.onchange = run(async () => {
      const file = fileInput.files[0];fileDraft=null;addStatus.textContent='';
      if (!file) return;
      if (file.size > 600003) {fileInput.value='';addStatus.textContent='资料最多 15 万字';return;}
      let body;
      try {body=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());}
      catch {if(file===fileInput.files[0]) {fileInput.value='';addStatus.textContent='无法读取文件，请将文件另存为 UTF-8 编码后重试';}return;}
      if (file!==fileInput.files[0]) return;
      if (Array.from(body).length>150000) {fileInput.value='';addStatus.textContent='资料最多 15 万字';return;}
      bodyInput.value=body;titleInput.value=Array.from(file.name).slice(0,160).join('');
      fileDraft={original:body,display:bodyInput.value};
    });
    addForm.onsubmit = run(async e => {
      e.preventDefault();
      if(addButton.disabled) return;
      const content=bodyInput.value===fileDraft?.display ? fileDraft.original : bodyInput.value;
      if (!content.trim() || !titleInput.value.trim()) {addStatus.textContent='请填写标题和正文';return;}
      if(Array.from(content).length>150000) {addStatus.textContent='资料最多 15 万字';return;}
      const writing={title:titleInput.value.trim(),content}, signature=JSON.stringify(writing);
      if(adding?.signature!==signature) adding={signature,id:requestId()};
      addButton.disabled=fileInput.disabled=titleInput.readOnly=bodyInput.readOnly=true;
      let value;
      try {value=await post(apiPath+'/materials',{...writing,request_id:adding.id});}
      catch(error) {
        if(error.status===410) adding=null;
        addStatus.textContent=error.status ? error.message : '无法确认是否已保存，请重新保存';return;
      } finally {addButton.disabled=fileInput.disabled=titleInput.readOnly=bodyInput.readOnly=false;}
      adding=null;fileDraft=null;addStatus.textContent='';
      if (pickedQA.size < 32) pickedQA.set(key(value), value);
      window.qaBranches?.resetParent();
      addForm.reset();
      host.querySelector('.ss-material').open = false;
      clearAnswer();
      await qaPicker.selectKind('material');
      toast('已保存');
    });
    $('#qa-original [data-close]').onclick = () => $('#qa-original').close();
    $('#qa-question').oninput = clearAnswer;
    $('#qa-model').onchange = () => {
      clearAnswer();
      $('#qa-model-note').textContent = $('#qa-model').value ? '问题和匹配的片段会发送给本机 Ollama' : '只搜索所选内容';
    };
    $('#qa-question-form').onsubmit = run(async e => {
      e.preventDefault();
      if (!pickedQA.size) throw Error('请先选择内容');
      const current = ++qaVersion, box = $('#qa-response');
      const payload = {question:$('#qa-question').value,model:$('#qa-model').value,parent_turn_id:window.qaBranches?.parent() || null,
        parent_turn_key:window.qaBranches?.parentKey() || null,sources:[...pickedQA.values()].map(sourceRef)};
      const signature = JSON.stringify(payload);
      if (pendingQuestion?.signature !== signature) pendingQuestion = {signature,id:requestId()};
      const attempt = pendingQuestion;
      $('#qa-submit').disabled = true;
      box.textContent = $('#qa-model').value ? '生成回答中…' : '搜索中…';
      try {
        const data = await post(apiPath + '/ask', {...payload,request_id:attempt.id});
        if (current !== qaVersion) return;
        if (pendingQuestion === attempt) pendingQuestion = null;
        await displayAnswer(data);
      } catch (err) {
        if (current === qaVersion) {
          box.textContent = err.status ? err.message : '无法获取回答，请重新提交';
        }
      }
      finally {if (current === qaVersion) $('#qa-submit').disabled = false;}
    });
  }
  async function loadQA() {
    if (!$('#grounded-qa')) return;
    if (!qaPicker) buildQA();
    await Promise.all([qaPicker.load(), window.qaBranches?.refresh(), (async () => {
      const data = await api(apiPath + '/models'), select = $('#qa-model'), saved = select.value;
      select.innerHTML = '<option value="">摘录原文</option>' + data.models.map(name => `<option value="${esc(name)}">本机 · ${esc(name)}</option>`).join('');
      if (data.models.includes(saved)) select.value = saved;
    })()]);
  }
  async function askConversation(id) {
    window.qaBranches?.resetParent();
    const item = await api(`${apiPath}/source/conversation/${Number(id)}`);
    if (pickedQA.size >= 32 && !pickedQA.has('conversation:' + id)) {toast('已选满 32 项，请先移除一项'); return;}
    pickedQA.set('conversation:' + id, {kind:'conversation',id:item.id,title:item.title,source_key:item.source_key});
    await switchView('ask');
    chooseAskMode('material');
    qaPicker?.redrawChosen();
    clearAnswer();
    $('#qa-question').focus();
  }

  function invalidateDraft() {
    draftVersion++; lastPreview = null; clearTimeout(reviewTimer);
    if (!pickedGroup.size) pendingPublication=null;
    reviewEditor?.clear();
    $('#ss-publish').disabled = true;
    $('#ss-review').disabled = !pickedGroup.size;
    $('#ss-review-status').textContent = pickedGroup.size ? `已选 ${pickedGroup.size} 项，请核对分享内容` : '请选择要分享的内容';
  }
  function draftEntries() {
    return [...pickedGroup.values()].map(item => ({kind:item.kind,id:item.id,scope:item.scope || 'whole',fragments:item.fragments || [],
      decisions:item.decisions || {},source_key:item.source_key,source_version:item.source_version}));
  }
  function reviewFailure(error) {
    const status=$('#ss-review-status'),detail=error.detail;
    if (!['SOURCE_CHANGED','SOURCE_REMOVED'].includes(detail?.code)) return false;
    lastPreview=null;$('#ss-publish').disabled=true;status.textContent=error.message+' ';
    const item=pickedGroup.get(key(detail));
    if (!item) return true;
    const button=document.createElement('button');button.type='button';button.className='small-button';
    button.textContent=detail.code==='SOURCE_CHANGED' ? '加载最新原文' : '移除失效条目';
    status.append(button);
    button.onclick=run(async()=>{
      if (detail.code==='SOURCE_REMOVED') {
        pickedGroup.delete(key(item));groupPicker.redrawChosen();invalidateDraft();await groupPicker.load();return;
      }
      const version=++draftVersion;button.disabled=true;
      try {
        const fresh=await post(apiPath+'/preview',{entries:[{kind:item.kind,id:item.id,scope:'whole',source_key:item.source_key}],known:{}});
        if (version!==draftVersion || !pickedGroup.has(key(item))) return;
        reviewEditor.restart(fresh.items[0]);
        status.textContent='已加载最新原文。请重新选择片段，或点击「恢复全文」。';
      } catch (e) {if(version===draftVersion && !reviewFailure(e)) throw e;}
      finally {button.disabled=false;}
    });
    return true;
  }
  function draftPayload() {
    const payload={entries:draftEntries()};
    if (activeMember) {payload.destination=activeMember.membership_id;payload.destination_key=activeMember.membership_key;}
    if (replacement) payload.target={membership_id:activeMember.membership_id,entry_id:replacement.entry_id,
      version:replacement.version,entry_key:replacement.entry_key};
    return payload;
  }
  function setReplacement(item) {
    replacement=item;
    const host=$('#ss-edit-target'); host.hidden=!item;
    $('#ss-publish').textContent=item ? '替换这条分享' : '分享到小组';
    if (!item) {host.replaceChildren(); return;}
    host.innerHTML=`<div class="ss-tools"><b>替换分享 · 第 ${item.version} 版</b><button type="button" class="text-button" data-cancel>取消替换</button></div>
      <details><summary>查看小组中的正文</summary><p class="ss-answer"></p></details><p class="field-hint">从个人库选择新内容，核对后替换</p>
      <button type="button" class="small-button" data-latest hidden>加载小组中的最新版本</button>`;
    host.querySelector('.ss-answer').textContent=item.content;
    host.querySelector('[data-cancel]').onclick=()=>{setReplacement(null);invalidateDraft();};
    host.querySelector('[data-latest]').onclick=run(async()=>{
      const group=activeMember;
      const query=new URLSearchParams({membership_key:group.membership_key});
      if (item.entry_key) query.set('entry_key',item.entry_key);
      const latest=await api(`${apiPath}/groups/${group.membership_id}/entries/${item.entry_id}?${query}`);
      if (activeMember?.membership_key!==group.membership_key || replacement!==item) return;
      setReplacement(latest); invalidateDraft();
      host.querySelector('details').open=true;
      $('#ss-review-status').textContent='已加载最新版本，请重新核对要替换的内容';
    });
  }
  function queuePreview() {
    ++draftVersion; lastPreview = null; clearTimeout(reviewTimer);
    $('#ss-publish').disabled = true;
    const empty = [...pickedGroup.values()].some(item => item.scope === 'fragments' && !item.fragments?.length);
    if (empty) {$('#ss-review-status').textContent = '请选择要分享的文字，或点击「恢复全文」'; return;}
    $('#ss-review-status').textContent = '核对中…';
    reviewTimer = setTimeout(previewDraft,160);
  }
  async function previewDraft() {
    if (!pickedGroup.size) return;
    clearTimeout(reviewTimer);
    const current = ++draftVersion;
    $('#ss-publish').disabled = true; lastPreview = null;
    $('#ss-review-status').textContent = '核对中…';
    try {
      const data = await post(apiPath + '/preview', {...draftPayload(),known:reviewEditor.known()});
      if (current !== draftVersion) return;
      reviewEditor.render(data.items);
      lastPreview = data;
      $('#ss-review-status').textContent = !data.size_ok ? '每项分享限 1–12000 字，请从原文中选择片段' : data.pending ? `请核对 ${data.pending} 项个人信息` : activeMember ? `将以「${activeMember.alias}」分享到「${activeMember.name}」` : '请先创建或加入小组';
      $('#ss-publish').disabled = !data.ready || !activeMember;
    } catch (error) {
      if (current === draftVersion && !reviewFailure(error)) $('#ss-review-status').textContent = `${error.message}，请重新点击「核对分享内容」`;
    }
  }
  function buildGroup() {
    const host = $('#group');
    host.innerHTML = `<div class="ss-area">
      <section class="ta-masthead" id="ta-masthead" hidden></section>
      <section class="panel ai-alerts-panel" id="ta-ai-alerts" aria-labelledby="ta-alerts-title" hidden></section>
      <section class="panel br" id="br-panel" aria-labelledby="br-title" hidden></section>
      <section class="panel er" id="er-panel" aria-labelledby="er-title" hidden></section>
      <section class="panel gc" id="gc-panel" aria-labelledby="gc-title" hidden></section>
      <section class="panel" id="ss-membership-card"><div class="panel-head"><h2>小组连接</h2><button type="button" class="text-button" id="ss-refresh">刷新</button></div>
      <div id="ss-groups"></div><details id="ss-membership-form" class="ss-material"><summary>创建或加入小组</summary>
      <form id="ss-join" class="ss-form"><label>操作<select id="ss-action"><option value="create">创建小组</option><option value="join">用邀请码加入</option></select></label>
      <label><span id="ss-group-label">小组名称</span><input id="ss-name" required maxlength="60" placeholder="例如：数据库期末互助组"></label>
      <label>组内昵称<input id="ss-alias" required maxlength="60" placeholder="其他成员会看到这个昵称"></label>
      <button id="ss-join-btn" class="button">创建小组</button><small class="field-hint">小组服务启动命令：<code>uv run uvicorn group_server:app --host 127.0.0.1 --port 8766</code></small></form></details></section>
      <section class="panel ss-share-student" id="ss-feed-panel"><div class="panel-head"><h2>小组分享</h2><div class="ss-sync"><small class="muted" data-sync role="status"></small><button type="button" class="text-button" data-updates hidden>查看最新</button></div></div><div class="ss-search"><input id="ss-feed-query" type="search" aria-label="搜索小组分享" placeholder="搜索内容或成员昵称"><button id="ss-feed-search" class="button ghost">搜索</button></div><div id="ss-feed" aria-live="polite"></div></section>
      <section class="panel ss-share-student"><div class="panel-head"><div><h2>从个人库分享</h2><p class="muted">小组只会收到分享预览中的正文和你的组内昵称</p></div></div>
      <div id="ss-edit-target" hidden></div><div id="ss-picker"></div><div class="ss-tools"><button id="ss-review" class="button ghost" disabled>核对分享内容</button></div><div id="ss-preview"></div>
      <p id="ss-review-status" class="field-hint" role="status"></p><button id="ss-publish" class="button" disabled>分享到小组</button></section></div>`;
    groupPicker = picker($('#ss-picker'), 'ss', ['message','annotation','point_note','card','material'], pickedGroup, invalidateDraft, 12);
    $('#ss-action').onchange = () => {
      const joining = $('#ss-action').value === 'join';
      $('#ss-group-label').textContent = joining ? '邀请码' : '小组名称';
      $('#ss-name').value = ''; $('#ss-name').placeholder = joining ? '粘贴成员发给你的邀请码' : '例如：数据库期末互助组';
      $('#ss-name').maxLength = joining ? 100 : 60; $('#ss-join-btn').textContent = joining ? '加入小组' : '创建小组';
    };
    $('#ss-join').onsubmit = run(async e => {
      e.preventDefault();
      const joining = $('#ss-action').value === 'join', alias = $('#ss-alias').value.trim(), value = $('#ss-name').value.trim();
      $('#ss-join-btn').disabled = true;
      try {
        if (!joining && (!createRequest || createRequest.name !== value || createRequest.alias !== alias)) {
          createRequest = {alias,name:value,request_id:requestId()};
        }
        const data = await post(apiPath + '/groups' + (joining ? '/join' : ''), joining ? {alias,invite:value} : createRequest);
        createRequest = null;
        $('#ss-membership-form').open = false;
        await loadMembers(data.membership_id);
        toast(joining ? '已加入小组' : '已创建小组');
      } finally {$('#ss-join-btn').disabled = false;}
    });
    $('#ss-refresh').onclick = run(() => loadMembers(activeMember?.membership_id));
    feed = window.shareFeed.create($('#ss-feed-panel'), item => {setReplacement(item); invalidateDraft(); $('#ss-edit-target').scrollIntoView({block:'center'});});
    $('#ss-review').onclick = run(() => previewDraft());
    reviewEditor = window.shareReview.create($('#ss-preview'),pickedGroup,queuePreview);
    $('#ss-publish').onclick = run(async () => {
      if (!lastPreview?.ready || !activeMember) return;
      const memberId = activeMember.membership_id, version = draftVersion, target = replacement;
      $('#ss-publish').disabled = true;
      const action = target ? `entries/${target.entry_id}/replace` : 'publish';
      const payload={...draftPayload(),receipt:lastPreview.receipt};
      if (!target) {
        if (pendingPublication?.receipt!==payload.receipt) pendingPublication={receipt:payload.receipt,id:requestId()};
        payload.request_id=pendingPublication.id;
      }
      try {
        const data = await post(`${apiPath}/groups/${memberId}/${action}`,payload);
        if (payload.request_id && pendingPublication?.id===payload.request_id) pendingPublication=null;
        if (version === draftVersion) {pickedGroup.clear(); groupPicker.redrawChosen(); setReplacement(null); invalidateDraft();}
        const note=data.replayed?`已分享 ${data.active} 项，另有 ${data.withdrawn} 项已撤回`:
          `已分享 ${data.added} 项，已存在 ${data.duplicates} 项`;
        toast(target ? (data.changed ? `已替换为第 ${data.version} 版` : '小组里已经是这一版本') : note);
        await feed.load();
      } catch (err) {
        if (version !== draftVersion) return;
        if (reviewFailure(err)) return;
        lastPreview = null;
        $('#ss-review-status').textContent = /请/.test(err.message) ? err.message : `${err.message}，请重试`;
        if (target && (err.status===404 || err.detail?.code==='ENTRY_REPLACED')) {
          $('#ss-review-status').textContent='要替换的分享已撤回或已被替换。请点击「取消替换」，然后重新分享。';
          $('#ss-edit-target [data-latest]').hidden=true;
        } else if (target && err.status === 409) $('#ss-edit-target [data-latest]').hidden = false;
      }
    });
    invalidateDraft();
  }
  async function loadMembers(preferred) {
    const version = ++memberVersion;
    const data = await api(apiPath + '/groups');
    if (version !== memberVersion) return;
    members = data.items;
    await showMembership(preferred);
  }
  async function showMembership(preferred) {
    const previous = activeMember?.membership_key;
    activeMember = members.find(m => m.membership_id === preferred) || members[0] || null;
    if (activeMember?.membership_key !== previous) {setReplacement(null); invalidateDraft();}
    $('#ss-membership-form').open = !members.length;
    $('#ss-groups').innerHTML = activeMember ? `<div class="ss-search"><label>小组 <select id="ss-active">${members.map(m => `<option value="${m.membership_id}" ${m.membership_id === activeMember.membership_id ? 'selected' : ''}>${esc(m.name)}</option>`).join('')}</select></label><span class="muted">组内昵称 · ${esc(activeMember.alias)}</span></div><details class="ss-invite"><summary>邀请成员</summary><label>邀请码 <input readonly value="${esc(activeMember.invite)}" aria-label="小组邀请码"></label></details>` : '<p class="muted">你还没有加入小组。可以创建小组，或用成员的邀请码加入。</p>';
    if ($('#ss-active')) {
      $('#ss-active').onchange = run(async e => {
        ++memberVersion;
        const changing = showMembership(Number(e.target.value));
        $('#ss-active')?.focus();
        await changing;
      });
      const leave = document.createElement('button');
      leave.type = 'button'; leave.className = 'text-button'; leave.textContent = '退出小组';
      leave.onclick = run(async () => {
        const group = activeMember;
        if (!confirm(`退出「${group.name}」？你分享的内容会保留在小组中，之后可以用邀请码重新加入。`)) return;
        leave.disabled = true;
        try {await post(`${apiPath}/groups/${group.membership_id}/leave?membership_key=${group.membership_key}`,{}); await loadMembers(); toast('已退出小组');}
        finally {leave.disabled = false;}
      });
      $('#ss-groups').append(leave);
    }
    await Promise.all([feed.setGroup(activeMember), window.groupIssues?.setGroup(activeMember), window.groupErrata?.setGroup(activeMember)]);
  }
  async function loadGroup() {
    if (!$('#group')) return;
    if (!groupPicker) buildGroup();
    await Promise.all([loadMembers(activeMember?.membership_id),groupPicker.load()]);
  }
  async function shareMessage(id) {
    const item = await api(`${apiPath}/source/message/${Number(id)}`);
    if (pickedGroup.size >= 12 && !pickedGroup.has('message:' + id)) {toast('已选满 12 项，请先移除一项'); return;}
    pickedGroup.set('message:' + id,{kind:'message',id:item.id,title:item.title,source_key:item.source_key});
    await switchView('group');
    groupPicker.redrawChosen();
    invalidateDraft();
    await previewDraft();
    $('#ss-preview').scrollIntoView({block:'start'});
  }
  function captureViewState(view) {
    if (view==='group') return activeMember ? {membershipId:activeMember.membership_id,membershipKey:activeMember.membership_key} : null;
    if (view!=='ask' || !qaPicker) return null;
    return {mode:$('#ask [role=tab][aria-selected=true]')?.dataset.askMode || 'material',
      turnId:displayedTurn?.turn_id || null,turnKey:displayedTurn?.turn_key || null,
      selection:[...pickedQA.values()].map(sourceRef),citation:returningCitation,history:window.qaBranches?.capture()};
  }
  async function restoreViewState(snapshot,view) {
    if (!snapshot || !['ask','group'].includes(view)) return;
    if (view==='group') {
      if (groupPicker && snapshot.membershipKey && activeMember?.membership_key!==snapshot.membershipKey) {
        const matched=members.find(m=>m.membership_key===snapshot.membershipKey);
        if (matched) await showMembership(matched.membership_id);
      }
      return;
    }
    if (!qaPicker) return;
    chooseAskMode(snapshot.mode);
    const current=++qaVersion;
    const isCurrent=()=>current===qaVersion && state.view==='ask';
    const savedTurn=(id,key)=>api(`${apiPath}/turns/${id}?turn_key=${encodeURIComponent(key)}`);
    try {
      if (Number.isSafeInteger(snapshot.turnId) && !snapshot.turnKey) {
        throw Object.assign(Error('旧浏览记录缺少问答身份。'),{status:409});
      }
      const turn=snapshot.turnKey && Number.isSafeInteger(snapshot.turnId) ? await savedTurn(snapshot.turnId,snapshot.turnKey) : null;
      if (!isCurrent()) return;
      const selection=Array.isArray(snapshot.selection)?snapshot.selection.slice(0,32).filter(s=>s.source_key):[];
      const rows=selection.length ? (await post(apiPath+'/sources/labels',{sources:selection})).items : [];
      if (!isCurrent()) return;
      pickedQA.clear();rows.forEach(row=>pickedQA.set(key(row),row));qaPicker.redrawChosen();
      if (turn && displayedTurn?.turn_key!==turn.turn_key) {
        $('#qa-question').value=turn.question;
        await displayAnswer(turn);
      } else if (!turn && displayedTurn) {
        displayedTurn=null;pendingQuestion=null;$('#qa-response').replaceChildren();$('#qa-submit').disabled=false;
      }
      if (isCurrent() && snapshot.history) await window.qaBranches?.restore(snapshot.history,isCurrent);
      if (!isCurrent()) return;
      const pointer=snapshot.citation;
      if (pointer?.turnKey && Number.isSafeInteger(pointer.turnId) && Number.isSafeInteger(pointer.index)) {
        const cited=turn?.turn_key===pointer.turnKey ? turn : await savedTurn(pointer.turnId,pointer.turnKey);
        if (isCurrent() && cited.citations[pointer.index]) await openCitation(cited.citations[pointer.index],pointer);
      }
    } catch (error) {
      if (!isCurrent()) return;
      if ([404,409].includes(error.status)) {
        clearAnswer();pickedQA.clear();qaPicker.redrawChosen();window.qaBranches?.resetParent();window.qaBranches?.clearHistory();
        $('#qa-response').textContent='无法恢复这条问答，请从问答历史重新打开';
      }
      else throw error;
    }
  }
  window.studyShare = {loadQA,loadGroup,askConversation,shareMessage,openCitation,renderCitedAnswer,addCitationExport,captureViewState,restoreViewState};
})();
