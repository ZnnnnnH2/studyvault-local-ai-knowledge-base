/* A teacher and a projected window can inspect the same vocabulary counterexample. */
(() => {
  const url = '/api/knowledge/dependencies', size = 8, h = escapeHtml;
  let active = null, restore = null, channel = null;
  const channelName = 'studyvault-dependency-revision';
  function connectChannel() {
    if (!channel && 'BroadcastChannel' in window) {
      channel = new BroadcastChannel(channelName);
      channel.onmessage = () => active?.check();
    }
    return channel;
  }
  function changed() {
    if (channel) {channel.postMessage('changed'); return;}
    if ('BroadcastChannel' in window) {
      const sender = new BroadcastChannel(channelName);
      sender.postMessage('changed'); sender.close();
    }
  }
  function dispose() {
    active?.stop();
    active = null;
    channel?.close(); channel=null;
  }
  document.addEventListener('visibilitychange', () => active?.visibility());
  window.addEventListener('focus', () => active?.check());

  async function mount(panel, courses, openNotes) {
    dispose();
    const saved = restore || {};
    restore = null;
    panel.innerHTML = `<div class="knowledge-heading"><div><h2>知识点名称 → 课程</h2>
      <p class="muted">按词库的名称归一规则分组，检验同名知识点是否总属于同一门课。</p></div></div>
      <div class="knowledge-split"><article class="panel"><h3>添加样本</h3><form class="knowledge-form" data-sample>
      <label>课程<select name="course">${courses}</select></label><label>知识点名称<input required name="name" maxlength="50" placeholder="例如，B+ 树"></label>
      <button class="button">加入词库并检验</button><p class="muted">每条样本都是词库中的真实记录，可以在主题词库中调整。</p></form></article>
      <article class="panel" data-dependency-result><div role="status" class="muted" data-dependency-status>正在检验词库…</div>
      <div data-report></div><p data-error role="alert"></p><button class="text-button" data-retry hidden>重新检验</button></article></div>`;
    const el = selector => panel.querySelector(selector);
    const form = el('[data-sample]'), body = el('[data-report]'), status = el('[data-dependency-status]');
    const retry = el('[data-retry]');
    let offset = Number.isSafeInteger(saved.offset) ? Math.max(0, saved.offset) : 0;
    let mark = Number.isSafeInteger(saved.mark) ? saved.mark : null;
    let token = 0, timer, loading = false, checking = false, stopped = false, revision = null, failures = 0;
    if (saved.course && [...form.elements.course.options].some(o => o.value === saved.course)) form.elements.course.value = saved.course;
    form.elements.name.value = String(saved.name || '');
    const visible = () => !stopped && state.view === 'knowledge' && panel.isConnected && !document.hidden;
    function schedule() {
      clearTimeout(timer);
      if (visible()) timer = setTimeout(check, Math.min(30000, 2000 * 2**Math.min(failures, 4)));
    }
    function failure(error) {
      failures++;
      el('[data-error]').textContent = error.message || '暂时无法读取词库';
      retry.hidden = false;
      status.textContent = revision ? '显示上次检验的记录' : '';
    }
    function group(rows, recent) {
      return `<section class="knowledge-conflict-row knowledge-counterexample${recent ? ' dependency-recent' : ''}" aria-label="${h(rows[0].point_name)} 的冲突记录">
        <div class="dependency-group-heading"><strong>${rows[0].comparison_name ? '归一名 · '+h(rows[0].comparison_name) : h(rows[0].point_name)}</strong>${recent ? '<small class="knowledge-conflict-label">本次检验的反例</small>' : ''}</div>
        ${rows.map(p=>`<button type="button" class="knowledge-entry" data-point="${p.point_id}"><span>${h(p.course_name)}</span><small>${h(p.point_name)} · 查看笔记</small></button>`).join('')}</section>`;
    }
    function paint(data, focusId, pageFocus) {
      const marked = data.recent_conflict?.[0]?.point_id;
      const inPage = marked && data.conflicts.some(rows => rows[0].point_id === marked);
      const pageNumber = Math.floor(data.offset/size) + 1, pages = Math.ceil(data.conflict_count/size);
      body.innerHTML = `<div class="knowledge-heading"><h3>${data.holds_in_sample === null ? '等待样本' : data.holds_in_sample ? '当前样本满足依赖' : '当前样本存在反例'}</h3>
        <span class="pill">${data.sample_count} 条记录</span></div>
        <p tabindex="-1" data-witness-count>${data.distinct_names} 个名称，共 ${data.conflict_count} 组跨课程冲突。</p>
        ${marked && !inPage ? `<div data-recent-extra>${group(data.recent_conflict,true)}
          <button class="text-button" type="button" data-locate>定位到此组</button></div>` : ''}
        ${data.conflicts.map(rows=>group(rows,rows[0].point_id === marked)).join('')}
        ${pages > 1 ? `<nav class="pagination" aria-label="冲突组分页"><button class="small-button" type="button" data-prev ${offset ? '' : 'disabled'}>上一页</button>
          <span tabindex="-1" data-page-number>第 ${pageNumber} / ${pages} 页</span><button class="small-button" type="button" data-next ${pageNumber<pages ? '' : 'disabled'}>下一页</button></nav>` : ''}
        ${data.examples.length ? `<h4>无冲突样本</h4><dl class="knowledge-examples">${data.examples.map(p=>`<div><dt>${h(p.point_name)}</dt><dd>${h(p.course_name)}</dd></div>`).join('')}</dl>` : ''}`;
      body.querySelectorAll('[data-point]').forEach(button => button.onclick = run(() => openNotes(Number(button.dataset.point))));
      const prev = el('[data-prev]'), next = el('[data-next]'), locate = el('[data-locate]');
      if (prev) prev.onclick=()=>{offset=Math.max(0,offset-size); load({pageFocus:true});};
      if (next) next.onclick=()=>{offset+=size; load({pageFocus:true});};
      if (locate) locate.onclick=()=>load({anchor:mark, focusId:mark});
      if (focusId) (el(`[data-point="${Number(focusId)}"]`) || el('[data-witness-count]')).focus({preventScroll:true});
      else if (pageFocus) (el('[data-page-number]') || el('[data-witness-count]')).focus();
    }
    async function load({anchor=null, focusId=null, pageFocus=false, latest=false}={}) {
      const current = ++token;
      loading = true; clearTimeout(timer);
      const params = new URLSearchParams({limit:size, offset});
      if (anchor) params.set('anchor',anchor);
      if (mark) params.set('mark',mark);
      if (latest) params.set('latest','true');
      try {
        const data = await api(url+'?'+params);
        if (stopped || current !== token) return;
        const focused = body.contains(document.activeElement) && document.activeElement;
        const previousControl = focused && ['data-prev','data-next','data-locate','data-page-number']
          .find(key=>focused.hasAttribute(key));
        if (latest) mark=data.last_point_id;
        offset=data.offset; revision=data.revision; failures=0;
        el('[data-error]').textContent=''; retry.hidden=true;
        paint(data, focusId || Number(focused?.dataset?.point), pageFocus);
        if (previousControl && !pageFocus && !focusId) {
          (el('['+previousControl+']:not(:disabled)') || el('[data-page-number]') || el('[data-witness-count]')).focus({preventScroll:true});
        }
        status.textContent='已与当前词库同步';
      } catch (error) {
        if (!stopped && current===token) failure(error);
      } finally {
        if (!stopped && current===token) { loading=false; schedule(); }
      }
    }
    async function check() {
      if (!visible() || loading || checking) return;
      checking=true;
      const current=token;
      try {
        const info=await api(url+'/revision');
        if (!visible() || current !== token) return;
        if (info.revision!==revision) await load({latest:true});
        else if (failures) {failures=0;retry.hidden=true;el('[data-error]').textContent='';status.textContent='已与当前词库同步';}
      } catch(error) {
        if (visible() && current===token) failure(error);
      } finally {checking=false; schedule();}
    }
    retry.onclick=()=>load();
    form.onsubmit=run(async event=>{
      event.preventDefault();
      const button=form.querySelector('button');
      if (button.disabled) return;
      button.disabled=true;
      try {
        const item=await post('/api/knowledge-points',{course_id:Number(form.elements.course.value),point_name:form.elements.name.value.trim(),allow_similar:true});
        if (item.created) changed();
        if (stopped) return;
        mark=item.point_id;
        await load({anchor:mark});
        toast(item.created?'已新增样本并重新检验':'这个知识点已在该课程词库中');
      } finally {button.disabled=false;}
    });
    active={check, visibility:()=>{clearTimeout(timer);if(visible()) check();},
      stop:()=>{stopped=true;token++;clearTimeout(timer);},
      capture:()=>({offset, mark, name:form.elements.name.value, course:form.elements.course.value,
        focusPoint:Number(document.activeElement?.closest('[data-point]')?.dataset.point) || null})};
    connectChannel();
    await load({focusId:saved.focusPoint});
  }
  window.dependencyReview={mount,dispose,changed,capture:()=>active?.capture(),restore:value=>{restore=value;}};
})();
