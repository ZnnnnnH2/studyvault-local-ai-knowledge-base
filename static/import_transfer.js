(() => {
  const apiPath = '/api/import', size = 24, statusKey = 'studyvault-import-task';
  const taskLabels = {queued:'排队中', running:'导入中', completed:'导入完成', cancelled:'已停止导入'};
  let previewState = null, previewRequest = 0, pollRequest = 0, detailRequest = 0, discovery = 0, activeTask = '';

  function wait(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }
  function statusText(item) {
    if (item.needs_alignment) return item.partial_alignment ? '会话 ID 相同，部分消息无法对齐。勾选后会追加这些消息。' :
      '会话 ID 相同，但消息没有重叠。勾选后会把全部消息追加到已有会话。';
    if (item.status === 'UPDATE') {
      const changes=[];
      if(item.new_messages) changes.push(`新增 ${item.new_messages} 条消息`);
      if(item.new_identities) changes.push(`补录 ${item.new_identities} 个消息 ID`);
      if(item.new_models) changes.push(`补录 ${item.new_models} 条回答的来源模型`);
      if(item.source_state && item.source_state.previous!==item.source_state.reported) changes.push('更新来源归档状态');
      return '可续导，'+(changes.join('，') || '更新分支路径');
    }
    return {NEW:'可新增', DUPLICATE:'已存在，将跳过', INVALID:'无法导入'}[item.status];
  }
  function choiceCount() {
    const p = previewState;
    $('#import-choice-count').textContent = `已选 ${p.selected.size} 个会话`;
    $('#start-import').disabled = p.used || !p.selected.size;
  }
  function renderPreview(data) {
    const p = previewState, counts = p.counts, long = p.total > size;
    const host = $('#import-preview');
    host.innerHTML = `<p>新增 ${counts.NEW} · 续导 ${counts.UPDATE || 0} · 重复 ${counts.DUPLICATE - p.unaligned} · 待核对 ${p.unaligned} · 异常 ${counts.INVALID}</p>
      ${p.archives.map(a=>`<p class="muted archive-scope"><strong>${escapeHtml(a.name)}</strong> · 会话文件 ${a.members} 份 · 跳过其他文件 ${a.ignored_files} 份</p>`).join('')}
      ${long ? `<form class="history-search" id="import-page-filter"><input type="search" aria-label="搜索待导入的会话" placeholder="文件或会话标题" maxlength="200" value="${escapeHtml(p.q)}">
        <select aria-label="检查结果"><option value="">全部检查结果</option><option value="NEW">可新增</option><option value="UPDATE">可续导</option><option value="DUPLICATE">已重复</option><option value="UNALIGNED">待核对</option><option value="INVALID">异常</option></select><button class="small-button">搜索</button></form>` : ''}
      <div class="table-scroll"><table><thead><tr><th>选择</th><th>文件 / 会话</th><th>平台</th><th>消息</th><th>检查结果</th></tr></thead><tbody>
      ${data.candidates.map(item => `<tr><td><input type="checkbox" data-import-index="${item.index}" aria-label="选择 ${escapeHtml(item.file_name)} · ${escapeHtml(item.title || '')}" ${p.selected.has(item.index) ? 'checked' : ''} ${item.status === 'INVALID' || p.used ? 'disabled' : ''}></td>
        <td>${escapeHtml(item.file_name)}<br>${escapeHtml(item.title || '')}</td><td>${escapeHtml(item.platform || '未识别')}</td><td>${item.message_count}</td><td>
        ${statusText(item)} ${escapeHtml(item.error || '')}${item.same_source_count ? `<small class="history-cross-file">${item.same_source_count} 个文件的会话 ID 相同，按文件顺序处理</small>` : ''}
        ${item.inferred_path ? '<small class="history-cross-file">导出文件没有标明当前分支，将默认显示最新的分支</small>' : ''}
        ${item.source_state ? `<small class="history-cross-file">导出时在 ChatGPT 中${item.source_state.reported ? '已归档' : '未归档'}</small>` : ''}
        ${item.can_compare && !p.used ? `<button type="button" class="text-button" data-preview-changes="${item.index}">查看${item.status==='INVALID' ? '冲突' : '变化'}</button>` : ''}</td></tr>`).join('') || '<tr><td colspan="5">没有匹配的会话</td></tr>'}
      </tbody></table></div>
      ${long ? `<div class="history-actions"><button class="small-button" data-page-prev ${p.offset ? '' : 'disabled'}>上一页</button>
        <span>${data.total ? p.offset+1 : 0}–${Math.min(data.total,p.offset+size)} / ${data.total} 项</span><button class="small-button" data-page-next ${p.offset+size < data.total ? '' : 'disabled'}>下一页</button>
        <button class="text-button" data-recommended ${p.used ? 'disabled' : ''}>选择全部新增和续导</button><button class="text-button" data-deselect ${p.used ? 'disabled' : ''}>取消全部选择</button></div>` : ''}
      <div class="history-actions"><button id="start-import" class="button">导入所选会话</button><span id="import-choice-count" aria-live="polite"></span></div>`;
    host.querySelectorAll('[data-import-index]').forEach((box, i) => box.onchange = () => {
      const row = data.candidates[i];
      if (box.checked) {
        p.selected.add(row.index); if (row.needs_alignment) p.confirmed.add(row.index);
      } else {p.selected.delete(row.index); p.confirmed.delete(row.index);}
      choiceCount();
    });
    host.querySelectorAll('[data-preview-changes]').forEach(b=>b.onclick=run(() =>
      window.importHistory.showChanges(`${apiPath}/previews/${p.token}/candidates/${b.dataset.previewChanges}/changes`)));
    if (long) {
      const form = host.querySelector('#import-page-filter'), select = form.querySelector('select');
      select.value = p.status;
      const filter = () => {p.q = form.querySelector('input').value.trim(); p.status = select.value; return page(0);};
      form.onsubmit = run(e => {e.preventDefault(); return filter();});
      select.onchange = run(filter);
      host.querySelector('[data-page-prev]').onclick = run(() => page(p.offset-size));
      host.querySelector('[data-page-next]').onclick = run(() => page(p.offset+size));
      host.querySelector('[data-recommended]').onclick = () => {
        p.selected = new Set(p.recommended); p.confirmed.clear(); renderPreview(data);
      };
      host.querySelector('[data-deselect]').onclick = () => {p.selected.clear(); p.confirmed.clear(); renderPreview(data);};
    }
    $('#start-import').onclick = run(async () => {
      $('#start-import').disabled = true;
      const payload = {preview_token:p.token, request_id:p.requestId, append_without_overlap:[...p.confirmed]};
      if (p.selected.size <= 5000) payload.selected = [...p.selected].sort((a,b)=>a-b);
      else {
        payload.use_defaults = true;
        payload.selected = [...p.selected].filter(i => !p.recommended.has(i));
        payload.excluded = [...p.recommended].filter(i => !p.selected.has(i));
        if (payload.selected.length > 5000 || payload.excluded.length > 5000) {
          choiceCount();
          throw Error('手动更改的勾选超过 5000 项，请改用“选择全部新增和续导”或分批上传');
        }
      }
      try {
        const task = await post(apiPath + '/tasks', payload);
        p.used = true;
        if (previewState === p) renderPreview(data);
        await poll(task.task_id);
      } finally {if (p === previewState) choiceCount();}
    });
    choiceCount();
  }
  async function page(offset) {
    const p = previewState, request = ++previewRequest;
    const params = new URLSearchParams({offset, limit:size, q:p.q, status:p.status});
    const data = await api(`${apiPath}/previews/${p.token}?${params}`);
    if (request !== previewRequest || previewState !== p) return;
    p.offset = offset; renderPreview(data);
    $('#import-page-filter input')?.focus({preventScroll:true});
  }
  async function preview(event) {
    event.preventDefault();
    const button = event.currentTarget.querySelector('button'), request = ++previewRequest;
    button.disabled = true;
    const host = $('#import-preview');
    previewState = null; host.textContent = '正在检查文件…';
    try {
      const files = [...$('#import-files').files];
      if(files.length>20) throw Error('一次最多选择 20 个文件，请分批上传');
      if(files.reduce((sum,file)=>sum+file.size,0)>100*1024*1024)
        throw Error('所选文件超过 100 MiB，请从 ZIP 中取出会话 JSON 文件分批上传');
      const body = new FormData();
      files.forEach(file => body.append('files', file));
      body.append('platform', $('#import-platform').value); body.append('page_size', String(size));
      const data = await api(apiPath + '/preview', {method:'POST', body});
      if (request !== previewRequest) return;
      previewState = {token:data.token, counts:data.counts, total:data.total, unaligned:data.unaligned_count,archives:data.archives || [],
        recommended:new Set(data.default_selected), selected:new Set(data.default_selected), confirmed:new Set(), used:false,
        q:'', status:'', offset:0, requestId:crypto.randomUUID()};
      renderPreview(data);
      const previous=$('#transfer-title');
      if(previous?.textContent==='导入完成') previous.textContent='上次导入已完成';
    } catch (error) {
      if (request === previewRequest) host.textContent = `无法生成预览。${error.message}`;
      throw error;
    } finally {button.disabled = false;}
  }

  function outcome(row) {
    if (row.status === 'FAILED') return `失败 · ${row.error}`;
    if (row.status === 'SKIPPED') return '已跳过';
    if(row.result_code !== 'UPDATED') return `已新增 · ${row.messages} 条消息`;
    const changes=[`已续导 · 新增 ${row.messages} 条消息`];
    if(row.new_identities) changes.push(`补录 ${row.new_identities} 个消息 ID`);
    if(row.new_models) changes.push(`补录 ${row.new_models} 条回答的来源模型`);
    if(row.source_state && row.source_state.previous!==row.source_state.reported) changes.push('已记录来源归档状态');
    return changes.join(' · ');
  }
  function receiptLink(row) {
    if (row.receipt_id) return ` <button type="button" class="text-button" data-receipt="${row.receipt_id}">查看导入变化</button>`;
    if (row.conflict_index!=null) return ` <button type="button" class="text-button" data-outcome-conflict="${row.conflict_index}" data-import-task="${escapeHtml(activeTask)}">查看冲突</button>`;
    return '';
  }
  document.addEventListener('click',event=>{
    const button = event.target.closest('[data-receipt]');
    if (button) run(()=>window.importHistory.showChanges(`/api/history/receipts/${button.dataset.receipt}/changes`))();
    const conflict = event.target.closest('[data-outcome-conflict]');
    if (conflict) run(()=>window.importHistory.showChanges(`${apiPath}/tasks/${conflict.dataset.importTask}/results/${conflict.dataset.outcomeConflict}/changes`))();
  });
  async function resultPage(taskId, offset=0, status='') {
    const request = ++detailRequest, params = new URLSearchParams({offset, limit:20, status});
    const data = await api(`${apiPath}/tasks/${taskId}/results?${params}`);
    if (request !== detailRequest || taskId !== activeTask) return;
    const root = $('#transfer-results');
    root.innerHTML = `<label>结果筛选 <select aria-label="导入结果筛选"><option value="">全部结果</option>
      <option value="SUCCESS">成功</option><option value="SKIPPED">跳过</option><option value="FAILED">失败</option></select></label>
      <ul class="history-items">${data.items.map(r => `<li>${escapeHtml(r.title || r.file_name)}<small>${escapeHtml(r.file_name)} · ${escapeHtml(outcome(r))}${receiptLink(r)}</small></li>`).join('') || '<li class="muted">没有符合筛选条件的结果</li>'}</ul>
      <div class="history-actions"><button class="small-button" data-prev ${offset ? '' : 'disabled'}>上一页</button>
      <span>${data.total ? offset+1 : 0}–${Math.min(offset+20,data.total)} / ${data.total}</span><button class="small-button" data-next ${offset+20 < data.total ? '' : 'disabled'}>下一页</button></div>`;
    const select = root.querySelector('select'); select.value = status;
    select.onchange = run(() => resultPage(taskId, 0, select.value));
    root.querySelector('[data-prev]').onclick = run(() => resultPage(taskId, offset-20, status));
    root.querySelector('[data-next]').onclick = run(() => resultPage(taskId, offset+20, status));
  }
  async function recent() {
    const box = $('#transfer-jobs');
    if (!box) return;
    const data = await api(apiPath + '/tasks');
    if (!box.isConnected) return;
    if (data.items.length < 2) {box.replaceChildren(); return;}
    box.innerHTML = `<label>导入任务 <select aria-label="切换导入任务">${data.items.map(t => `<option value="${escapeHtml(t.task_id)}">${escapeHtml(t.file_name)} · ${taskLabels[t.status]} · ${t.processed}/${t.total}</option>`).join('')}</select></label>`;
    const select = box.querySelector('select'); select.value = activeTask;
    select.onchange = run(() => poll(select.value));
  }
  function mountProgress(taskId) {
    const host = $('#import-progress');
    host.innerHTML = `<div class="panel-head"><h3 id="transfer-title">加载中…</h3><div id="transfer-jobs"></div></div>
      <progress id="transfer-meter" aria-label="导入进度" value="0" max="1"></progress><p id="transfer-counts"></p><p class="muted" id="transfer-current"></p>
      <div class="history-actions"><button class="small-button" id="cancel-import" hidden>停止导入</button>
      <button class="button" id="retry-import" hidden>重试未完成和失败的项</button><button class="small-button" id="recheck-import" hidden>刷新进度</button></div>
      <details id="transfer-files"><summary>各文件进度</summary><ul class="history-items"></ul></details>
      <ul id="transfer-recent"></ul><details id="transfer-all"><summary>查看全部结果</summary><div id="transfer-results"></div></details>`;
    $('#cancel-import').onclick = run(async e => {
      const b = e.currentTarget; b.disabled = true;
      try {await post(`${apiPath}/tasks/${taskId}/cancel`); b.textContent = '将在当前会话导入后停止';}
      catch (error) {b.disabled = false; throw error;}
    });
    $('#retry-import').onclick = run(async e => {
      const b = e.currentTarget; b.disabled = true;
      try {await post(`${apiPath}/tasks/${taskId}/retry`); await poll(taskId);}
      finally {b.disabled = false;}
    });
    $('#recheck-import').onclick = run(() => poll(taskId));
    $('#transfer-all').ontoggle = run(() => $('#transfer-all').open && resultPage(taskId));
  }
  function updateProgress(task) {
    const finished = ['completed','cancelled'].includes(task.status);
    $('#transfer-title').textContent = taskLabels[task.status];
    $('#transfer-meter').max = task.total; $('#transfer-meter').value = task.processed;
    $('#transfer-counts').textContent = `已处理 ${task.processed} / ${task.total} · 已导入 ${task.imported} · 跳过 ${task.skipped} · 失败 ${task.failed} · 新增消息 ${task.added_messages}`;
    $('#transfer-current').textContent = finished ? (task.attempt > 1 ? `已尝试 ${task.attempt} 次` : '')
      : [task.current_file, task.current_title].filter(Boolean).join(' · ');
    $('#cancel-import').hidden = finished; $('#retry-import').hidden = !task.retryable;
    $('#transfer-files ul').innerHTML = task.files.map(f => `<li>${escapeHtml(f.file_name)}<small>${f.processed}/${f.total} 个会话 · 已导入 ${f.imported} · 跳过 ${f.skipped} · 失败 ${f.failed}</small></li>`).join('');
    $('#transfer-recent').innerHTML = task.results.map(r => `<li>${escapeHtml(r.title || r.file_name)} · ${escapeHtml(outcome(r))}${receiptLink(r)}</li>`).join('');
    return finished;
  }
  async function poll(taskId) {
    const request = ++pollRequest;
    ++detailRequest;
    activeTask = taskId; sessionStorage.setItem(statusKey, taskId); mountProgress(taskId);
    recent().catch(showError);
    let misses = 0, stamp;
    while (request === pollRequest) {
      let task;
      try {
        task = await api(`${apiPath}/tasks/${taskId}?compact=true`);
      } catch (error) {
        if (request !== pollRequest) return;
        if (error.status === 404) {
          sessionStorage.removeItem(statusKey); $('#transfer-title').textContent = '导入任务已结束或已过期';
          $('#transfer-current').textContent = '已导入的会话可以在“导入批次”中查看'; return;
        }
        $('#transfer-current').textContent = '连接中断，正在重试…';
        if (++misses >= 3) {$('#recheck-import').hidden = false; return;}
        await wait(500 * misses); continue;
      }
      if (request !== pollRequest) return;
      misses = 0; $('#recheck-import').hidden = true;
      const nextStamp = [task.status,task.processed,task.current_file_index,task.current_title,task.attempt].join('|');
      if (stamp !== nextStamp) {
        stamp = nextStamp;
        if (updateProgress(task)) {
          if (!task.retryable) sessionStorage.removeItem(statusKey);
          await Promise.all([loadSummary(),window.importHistory?.load(),recent()]);
          window.studyPortal?.refreshWorkbench();
          window.studyPortal?.renderImportLab();
          if (task.retryable && $('#transfer-all').open) await resultPage(taskId,0,'FAILED');
          return;
        }
      }
      await wait(400);
    }
  }
  function reset() {
    ++previewRequest; ++pollRequest; ++detailRequest; ++discovery; previewState=null; activeTask='';
    sessionStorage.removeItem(statusKey); $('#import-preview').replaceChildren(); $('#import-progress').replaceChildren();
  }
  async function enter() {
    window.studyBackup?.refresh().catch(showError);
    const request = ++discovery;
    if (activeTask) {await recent(); return;}
    const data = await api(apiPath + '/tasks');
    if (request !== discovery || activeTask) return;
    const id = sessionStorage.getItem(statusKey);
    const next = data.items.find(t => t.task_id === id) ||
      data.items.find(t => ['queued','running','cancelled'].includes(t.status) || t.failed);
    if (next) poll(next.task_id).catch(showError);
  }
  window.importTransfer = {preview, poll, reset, enter};
})();
