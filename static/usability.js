/* Additional local workflows; persistence lives in SQLite, not only this browser. */
(() => {
  let initializing = true, restoring = false, preferenceTimer, progressTimer, activeReading = null, scrollIntent = 0;
  let cardOffset = 0, cardSeq = 0, restoreRequest = 0, safetyRequest = 0;
  const patch = (url, payload) => api(url, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
  function preferenceValues() {
    return {view: state.view, ...window.studyNavigation.filters(), conversation_id: Number(state.selected) || null};
  }
  function savePreferences() {
    if (initializing || restoring) return;
    clearTimeout(preferenceTimer);
    preferenceTimer = setTimeout(() => post('/api/preferences', preferenceValues()).catch(showError), 200);
  }
  function pager(prefix, data) {
    $(`#${prefix}-info`).textContent = `第 ${data.total ? Math.floor(data.offset / 20) + 1 : 0} / ${Math.ceil(data.total / 20)} 页 · 共 ${data.total} 条`;
    $(`#${prefix}-previous`).disabled = data.offset === 0;
    $(`#${prefix}-next`).disabled = data.offset + data.limit >= data.total;
  }
  async function jumpToMessage(cid, mid) {
    await openLibraryMessage(cid, mid);
  }
  async function loadRecent() {
    const data = await api('/api/library/recent');
    $('#reading-recent').innerHTML = data.length ? data.map(item => `<button class="recent-item reading-item" data-cid="${item.conversation_id}" data-mid="${item.last_message_id || ''}"><span><strong>${escapeHtml(item.title)}</strong><small>上次阅读：${escapeHtml(item.last_opened_at)}</small></span><span class="pill">继续阅读</span></button>`).join('') : '<p class="muted">打开会话后，这里会记录最近阅读位置。</p>';
    $$('.reading-item').forEach(button => button.onclick = run(() => jumpToMessage(button.dataset.cid, button.dataset.mid)));
  }
  function trackConversation(data, target) {
    clearTimeout(progressTimer);
    const cid = data.conversation.conversation_id;
    let favorite = Boolean(data.reading_state?.is_favorite);
    const button = document.createElement('button'); button.type = 'button'; button.className = 'small-button favorite-toggle';
    const update = () => { button.textContent = favorite ? '★ 已收藏' : '☆ 收藏'; button.setAttribute('aria-pressed', String(favorite)); };
    update(); $('#detail .panel-head').append(button);
    button.onclick = run(async () => {
      await post('/api/library/favorite', {conversation_id: cid, is_favorite: !favorite});
      favorite = !favorite; update();
      if ($('#favorites-only').checked) await loadConversations();
    });
    activeReading = {conversation_id: cid, message_id: target || data.messages[0]?.message_id || null};
    post('/api/library/progress', activeReading).then(loadRecent).catch(showError);
    scrollIntent = 0;
    $('#detail').onwheel = $('#detail').ontouchmove = () => { scrollIntent = Date.now(); };
    $('#detail').onpointerdown = event => { if (event.target === $('#detail')) scrollIntent = Date.now(); };
    $('#detail').onscroll = () => {
      if (Date.now() - scrollIntent > 2000) return;
      clearTimeout(progressTimer);
      progressTimer = setTimeout(() => {
        if (String(state.selected) !== String(cid) || restoring) return;
        const viewport = $('#detail').getBoundingClientRect();
        const elements = $$('#detail .message');
        const message = elements.map(item => { const rect = item.getBoundingClientRect(); return {item, visible: Math.max(0, Math.min(rect.bottom, viewport.bottom) - Math.max(rect.top, viewport.top))}; }).sort((a,b) => b.visible-a.visible)[0];
        if (message?.visible) {
          activeReading = {conversation_id: cid, message_id: Number(message.item.dataset.messageId)};
          post('/api/library/progress', activeReading).catch(showError);
        }
      }, 250);
    };
  }
  function localDate(value) {
    if (!value) return '';
    const date = new Date(value.includes('T') ? value : value.replace(' ', 'T') + 'Z');
    if (Number.isNaN(date.getTime())) return '';
    return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }
  const savingCards=new Set();
  const cardLabels={question:'问题',answer:'答案',status:'状态',due_at:'下次复习时间'};
  const cardStates={ACTIVE:'正常复习',SUSPENDED:'已暂停',COMPLETED:'已完成'};
  function cardBusy(form,busy) {
    for(const field of form.elements) field.disabled=busy;
    form.querySelector('button').disabled=busy || Boolean(form.cardConflict);
  }
  function showCardConflict(form,detail,focus=true) {
    form.cardConflict=detail;
    form.querySelector('[data-edit-conflict]')?.remove();
    const panel=document.createElement('section');
    panel.dataset.editConflict='';
    panel.className='card-edit-conflict';
    panel.innerHTML=`<p role="alert">${escapeHtml(detail.message)}</p>`;
    for(const [name,record] of Object.entries(detail.fields||{})) {
      const row=document.createElement('div'), field=form.elements.namedItem(name);
      const value=name==='due_at' ? localDate(record.value) : record.value;
      row.setAttribute('role','group'); row.setAttribute('aria-label',cardLabels[name]+'的版本选择');
      row.innerHTML=`<strong>${cardLabels[name]} · 当前已保存</strong><p tabindex="0" aria-label="${cardLabels[name]}的已保存内容">${escapeHtml(name==='status'?cardStates[value]:value)}</p>
        <button type="button" class="small-button" data-use-current>采用已保存内容</button>
        <button type="button" class="text-button" data-keep-draft>保留我的填写</button>`;
      function resolve(keepDraft) {
        const draft=field.value;
        if(field instanceof HTMLSelectElement) for(const option of field.options) option.defaultSelected=option.value===value;
        else field.defaultValue=value;
        field.value=keepDraft?draft:value;
        form.cardGuard.versions[name]=record.version;
        delete detail.fields[name];
        row.remove();
        if(!Object.keys(detail.fields).length) {
          panel.remove(); form.cardConflict=null;
          form.querySelector('button').disabled=false;
          form.querySelector('button').focus();
        } else panel.querySelector('button').focus();
      }
      row.querySelector('[data-use-current]').onclick=()=>resolve(false);
      row.querySelector('[data-keep-draft]').onclick=()=>resolve(true);
      panel.append(row);
    }
    form.append(panel);
    form.querySelector('button').disabled=true;
    if(focus) {
      panel.tabIndex=-1;
      panel.focus();
    }
  }
  function changedCardFields(form) {
    const changes={};
    for(const name of ['question','answer','status','due_at']) {
      const field=form.elements.namedItem(name);
      const original=field instanceof HTMLSelectElement ? [...field.options].find(o=>o.defaultSelected)?.value : field.defaultValue;
      if(field.value!==original) changes[name]=field.value;
    }
    return changes;
  }
  async function loadCards() {
    const sequence = ++cardSeq;
    const params = new URLSearchParams({limit: 20, offset: cardOffset,editable:true});
    if ($('#card-status').value) params.set('status', $('#card-status').value);
    const data = await api(`/api/reviews/cards?${params}`);
    if (sequence !== cardSeq) return;
    const drafts=new Map(), active=document.activeElement;
    for(const details of document.querySelectorAll('#card-manager .managed-card[open]')) {
      const form=details.querySelector('form'), focused=details.contains(active);
      drafts.set(form.dataset.id,{
        key:form.cardGuard.key,versions:form.cardGuard.versions,changes:changedCardFields(form),conflict:form.cardConflict,
        focus:focused ? (active.name || (active.matches('summary') ? 'summary' : active.matches('[data-card-trace]') ? 'source' : 'save')) : null,
        selection:focused && active instanceof HTMLTextAreaElement ? [active.selectionStart,active.selectionEnd] : null
      });
    }
    $('#card-manager').innerHTML = data.items.length ? data.items.map(card => `<details class="managed-card"><summary>${escapeHtml(card.question)} <span class="pill">${{ACTIVE:'正常复习',SUSPENDED:'已暂停',COMPLETED:'已完成'}[card.status]}</span></summary><p class="muted">下次复习：${escapeHtml(card.due_at)} UTC · 连续答对 ${card.review_count} 次</p><form class="card-edit-form data-form" data-id="${card.review_card_id}"><label>问题<textarea name="question" required>${escapeHtml(card.question)}</textarea></label><label>答案<textarea name="answer" required>${escapeHtml(card.answer)}</textarea></label><label>状态<select name="status">${['ACTIVE','SUSPENDED','COMPLETED'].map(status => `<option value="${status}" ${card.status === status ? 'selected' : ''}>${{ACTIVE:'正常复习',SUSPENDED:'已暂停',COMPLETED:'已完成'}[status]}</option>`).join('')}</select></label><label>下次复习（本地时间）<input type="datetime-local" name="due_at" value="${localDate(card.due_at)}" required></label><button class="button">保存卡片</button></form></details>`).join('') : '<p class="empty-state">当前条件下没有复习卡。</p>';
    $$('.card-edit-form').forEach((form,index) => {
      const source = document.createElement('button');
      source.type = 'button'; source.className = 'text-button'; source.dataset.cardTrace = form.dataset.id;
      source.textContent = '查看来源链'; form.before(source);
      form.cardGuard=data.items[index].edit_guard;
      cardBusy(form,savingCards.has(form.cardGuard.key));
      const draft=drafts.get(form.dataset.id);
      if(draft && draft.key===form.cardGuard.key) {
        const details=form.closest('details');
        details.open=true;
        for(const [name,value] of Object.entries(draft.changes)) {
          form.elements.namedItem(name).value=value;
          form.cardGuard.versions[name]=draft.versions[name];
        }
        if(draft.conflict) showCardConflict(form,draft.conflict,false);
        const target=draft.focus==='source' ? source : draft.focus==='save' ? form.querySelector('button') :
          draft.focus==='summary' ? details.querySelector('summary') : draft.focus && form.elements.namedItem(draft.focus);
        if(target) {target.focus({preventScroll:true}); if(draft.selection) target.setSelectionRange(...draft.selection);}
      }
    });
    $$('.card-edit-form').forEach(form => form.onsubmit = run(async event => {
      event.preventDefault();
      const id=form.dataset.id, key=form.cardGuard.key,changes=changedCardFields(form);
      if(savingCards.has(key) || form.cardConflict) return;
      if(!Object.keys(changes).length) {toast('卡片内容没有变化');return;}
      if(changes.due_at) changes.due_at=new Date(changes.due_at).toISOString();
      const versions=Object.fromEntries(Object.keys(changes).map(name=>[name,form.cardGuard.versions[name]]));
      savingCards.add(key); cardBusy(form,true);
      try {
        await patch(`/api/reviews/cards/${id}`,{...changes,guard:{key,versions}});
        const current=$(`#card-manager form[data-id="${id}"]`);
        if(current?.cardGuard.key===key) current.closest('details').open=false;
        await Promise.all([loadCards(), loadReviews(), loadSummary()]); toast('卡片已保存，复习历史保持不变');
      } catch(error) {
        const current=$(`#card-manager form[data-id="${id}"]`);
        if(error.status!==409 || !['card_changed','card_replaced'].includes(error.detail?.code) || current?.cardGuard.key!==key) throw error;
        showCardConflict(current,error.detail);
      } finally {
        savingCards.delete(key);
        const current=$(`#card-manager form[data-id="${id}"]`);
        if(current?.cardGuard.key===key) cardBusy(current,false);
      }
    }));
    pager('cards', data);
  }
  const backupNames = {conversation:'会话',message:'消息',annotation:'消息批注',annotation_point:'批注知识点关联',point_note:'知识点笔记',
    review_card:'复习卡',review_log:'复习记录',conversation_state:'收藏与阅读记录',user_preference:'界面设置',import_batch:'导入批次',
    message_origin:'消息来源关联',study_material:'个人学习资料',qa_turn:'资料问答记录',topic_folder:'专题夹',topic_folder_message:'专题夹摘录',
    saved_library_search:'已保存检索',answer_comparison:'答案对比',exam_plan:'备考计划',exam_task:'备考任务',
    exam_source_question:'备考题目',rehearsal_round:'练习场次',local_group_membership:'本机小组关系'};
  function backupChangeNames(keys) {
    const extra={course:'课程',knowledge_point:'知识点',knowledge_point_alias:'知识点别名',conversation_tag:'会话主题词',
      conversation_annotation:'会话标注',conversation_point:'知识点关联',tag:'主题词',tag_alias:'同义词',
      message_model:'回答来源模型',import_job:'导入记录',import_item:'导入文件',audit_log:'操作历史',
      syllabus_chapter:'章节',syllabus_conversation:'章节收录',rehearsal_item:'自测题目'};
    const names=[...new Set(keys.filter(k=>k!=='audit_log'||keys.length===1).map(k=>backupNames[k]||extra[k]||'关联记录'))];
    return '（'+names.slice(0,5).map(escapeHtml).join('、')+(names.length>5?'等':'')+'）';
  }
  function describeCounts(counts) {
    const visible=Object.entries(counts).filter(([key,n])=>n || ['conversation','message','annotation','review_card','review_log'].includes(key));
    return `<dl class="backup-counts">${visible.map(([key,value]) => `<div><dt>${backupNames[key] || escapeHtml(key)}</dt><dd>${value.toLocaleString('zh-CN')}</dd></div>`).join('')}</dl>`;
  }
  function countsComparison(current,proposed) {
    const all=Object.keys(proposed),changed=all.filter(k=>current[k]!==proposed[k]),same=all.filter(k=>current[k]===proposed[k]);
    const number=n=>n.toLocaleString('zh-CN');
    const table=keys=>`<table class="backup-diff"><thead><tr><th>记录</th><th>当前库</th><th>备份内</th><th>数量变化</th></tr></thead><tbody>${keys.map(k=>{
      const delta=proposed[k]-current[k];
      return `<tr data-backup-record="${escapeHtml(k)}"><th scope="row">${backupNames[k] || escapeHtml(k)}</th>
        <td>${number(current[k])}</td><td>${number(proposed[k])}</td><td>${delta>0 ? '+' : ''}${number(delta)}</td></tr>`;
    }).join('')}</tbody></table>`;
    return `<p>${changed.length ? `有 ${changed.length} 类记录的数量将变化。` : '各类记录的数量相同。'}按预览时的条数核对，恢复会替换完整内容。</p>
      ${changed.length ? table(changed) : ''}${same.length ? `<details class="backup-same"><summary>查看数量相同的 ${same.length} 类记录</summary>${table(same)}</details>` : ''}`;
  }
  $('#favorites-only').onchange = run(async () => { state.offset = 0; await loadConversations(); });
  $('#card-status').onchange = run(async () => { cardOffset = 0; await loadCards(); });
  $('#cards-previous').onclick = run(async () => { cardOffset = Math.max(0, cardOffset - 20); await loadCards(); });
  $('#cards-next').onclick = run(async () => { cardOffset += 20; await loadCards(); });
  document.addEventListener('keydown', event => {
    if (state.view === 'library' && ['PageDown','PageUp','ArrowDown','ArrowUp','Home','End',' '].includes(event.key) && !event.target.closest('input,textarea,select,button')) scrollIntent = Date.now();
    if (event.repeat || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || state.view !== 'review' || $('#scheduled-pane').classList.contains('hidden') ||
        document.querySelector('dialog[open]') || event.target.closest('input,textarea,select,button,[contenteditable="true"]')) return;
    const card = event.target.closest('.review-card') || $('.review-card'); if (!card) return;
    if (event.code === 'Space') { event.preventDefault(); card.querySelector('.reveal-answer:not(.hidden)')?.click(); }
    if (['1','2'].includes(event.key) && !card.querySelector('.review-actions').classList.contains('hidden')) {
      event.preventDefault(); const button = card.querySelector(`[data-grade="${event.key === '1' ? 'wrong' : 'correct'}"]`); if (!button.disabled) button.click();
    }
  });
  const dropzone = $('#import-dropzone');
  dropzone.ondragover = event => { event.preventDefault(); dropzone.classList.add('dragging'); };
  dropzone.ondragleave = () => dropzone.classList.remove('dragging');
  dropzone.ondrop = event => { event.preventDefault(); dropzone.classList.remove('dragging'); $('#import-files').files = event.dataTransfer.files; };
  $('#import-form').onsubmit = run(event => window.importTransfer.preview(event));
  const previousBackup=document.createElement('section');
  previousBackup.id='last-safety-backup'; previousBackup.hidden=true; $('#restore-result').after(previousBackup);
  async function latestBackup() {
    const request=++safetyRequest, data=await api('/api/backup/safety');
    if(request!==safetyRequest) return;
    const item=data.latest;
    previousBackup.hidden=!item;
    if(!item) {previousBackup.replaceChildren();return;}
    const when=new Date(item.created_at).toLocaleString('zh-CN',{hour12:false});
    const immediate=$('#restore-result a')?.getAttribute('href')===item.download_url;
    previousBackup.innerHTML=`<h3>最近一次恢复前的安全快照</h3><p class="muted">${escapeHtml(when)} · ${(item.bytes/1024/1024).toFixed(1)} MB</p>
      <div class="history-actions"><button type="button" class="small-button" id="preview-last-safety">核对此快照</button>
      ${immediate ? '' : `<a class="text-button" href="${escapeHtml(item.download_url)}">下载安全快照</a>`}</div>`;
    $('#preview-last-safety').onclick=run(e=>readBackup(e.currentTarget,
      ()=>post(`/api/backup/safety/${item.id}/preview`,{}),`安全快照 · ${when}`));
  }
  async function readBackup(button,read,label) {
    if(restoring) return;
    const request=++restoreRequest;button.disabled=true;
    try {
      $('#restore-result').replaceChildren();
      $('#restore-preview').textContent = '正在校验备份…';
      const data=await read();
      if(request!==restoreRequest) return;
      $('#restore-preview').innerHTML = `<h3 tabindex="-1">备份内容预览</h3><small class="delta-source">${escapeHtml(label)}</small>
        ${data.changed_since_preview ? `<p role="alert">预览后当前库又有修改。请重新核对${backupChangeNames(data.changed_since_preview)}，再决定是否恢复。</p>` : ''}
        ${countsComparison(data.current_counts,data.counts)}
        <label class="restore-confirm"><input type="checkbox" id="confirm-restore-check"> 我确认用这份备份替换当前库。恢复前会自动保存安全快照。</label><button class="button" id="confirm-restore" disabled>确认恢复此备份</button>`;
      $('#restore-preview h3').focus({preventScroll:true});
      $('#confirm-restore-check').onchange = () => $('#confirm-restore').disabled = !$('#confirm-restore-check').checked;
      $('#confirm-restore').onclick = run(async () => {
        if (!$('#confirm-restore-check').checked) return;
        $('#confirm-restore').disabled = true; restoring = true;
        clearTimeout(preferenceTimer); clearTimeout(progressTimer); activeReading = null;
        try {
          const result = await post('/api/backup/restore', {token: data.token});
          cardSeq++; cardOffset=0; $('#card-manager').replaceChildren();
          state.offset = 0; clearDetail(); window.qaBranches?.resetParent(); window.importTransfer.reset(); window.rehearsal?.reset();
          await Promise.all([loadFilters(), loadSummary(), window.importHistory?.reset()]);
          $('#restore-preview').innerHTML = '';
          $('#restore-result').innerHTML = `<h3>恢复完成</h3>${describeCounts(result.counts)}<a class="button ghost" href="${result.safety_backup_url}">下载恢复前备份</a><p class="muted">重新打开页面可恢复备份中的阅读设置。</p>`;
          latestBackup().catch(showError);
          toast('完整备份已恢复');
        } catch (error) {
          if(error.detail?.code==='live_backup_changed') {
            restoring=false;
            await readBackup(button,()=>Promise.resolve(error.detail.preview),label);
            return;
          }
          if(error.status===410 || error.status===404) {
            $('#restore-preview').textContent='此预览已失效，请重新核对备份。';
            button.focus();
          } else {$('#confirm-restore').disabled=false;}
          throw error;
        }
        finally { restoring = false; }
      });
    } catch (error) { if(request===restoreRequest) $('#restore-preview').textContent = '无法读取这份备份。'; throw error; }
    finally { button.disabled = false; }
  }
  $('#restore-form').onsubmit = run(event=>{
    event.preventDefault();
    const file=$('#restore-file').files[0],body=new FormData();
    body.append('file',file);return readBackup(event.currentTarget.querySelector('button'),
      ()=>api('/api/backup/preview',{method:'POST',body}),file.name);
  });
  window.studyBackup={refresh:latestBackup};
  window.addEventListener('pagehide', () => {
    if (initializing || restoring) return;
    navigator.sendBeacon('/api/preferences', new Blob([JSON.stringify(preferenceValues())], {type:'application/json'}));
    if (activeReading) navigator.sendBeacon('/api/library/progress', new Blob([JSON.stringify(activeReading)], {type:'application/json'}));
  });
  window.usability = {loadCards, loadRecent, trackConversation, savePreferences};
  $$('[data-view]').forEach(button => button.disabled = true);
  initialLoad.then(async () => {
    const preferences = await api('/api/preferences');
    await window.studyNavigation.restore(preferences, true);
    await loadRecent();
    await window.studyNavigation.finishStartup(preferences);
    const taskId = sessionStorage.getItem('studyvault-import-task');
    if (taskId) window.importTransfer.poll(taskId).catch(error => { sessionStorage.removeItem('studyvault-import-task'); showError(error); });
  }).catch(showError).finally(() => { initializing = false; window.studyReady = true; $$('[data-view]').forEach(button => button.disabled = false); });
})();
