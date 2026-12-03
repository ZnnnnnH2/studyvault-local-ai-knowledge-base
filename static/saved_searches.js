/* Personal named queries reuse the same filter controls and query endpoints as the library. */
(() => {
  const url='/api/knowledge/saved-searches';
  const entry=document.getElementById('saved-searches-open');
  if (!entry) return;
  const h=escapeHtml;
  const annotations={open:'有未解决批注',resolved:'有已解决批注'};
  const reviews={due:'有到期复习',active:'已有复习卡',none:'尚无复习卡'};
  const refs={course:'课程',source:'来源',point:'知识点',tag:'标签'};
  const pageSize=10;
  let active=null, manager=null;
  let listQuery='', sort='updated', offset=0;

  function currentCriteria() {
    const {offset:unused,...criteria}=window.studyNavigation.filters();
    return criteria;
  }
  function equal(a,b) { return a && b && Object.keys(a).every(key=>a[key]===b[key]); }
  function controlLabels() {
    return Object.fromEntries(Object.keys(refs).map(key=>{
      const select=document.getElementById(key+'-filter');
      return [key,select.value ? (key==='tag'?select.dataset.label:select.selectedOptions[0]?.textContent) : null];
    }));
  }
  function summary(c,labels,missing=[]) {
    const parts=[];
    if (c.q) parts.push(`${c.search_mode==='hybrid'?'混合检索':'关键词'}「${c.q}」`);
    for (const [key,label] of Object.entries(refs)) {
      if (labels[key]) parts.push(`${label}「${labels[key]}」${missing.includes(key)?'（已移除）':''}`);
    }
    if (c.annotation_status) parts.push(annotations[c.annotation_status]);
    if (c.review_status) parts.push(reviews[c.review_status]);
    if (c.favorites_only) parts.push('只看收藏');
    return parts.join(' · ') || '全部会话';
  }
  function sync() {
    const name=active && equal(active.criteria,currentCriteria()) ? active.name : '';
    entry.textContent=name ? '保存的检索 · '+name : '保存的检索';
    entry.title=name ? '管理保存的检索：'+name : '保存当前条件或打开已有检索';
    entry.setAttribute('aria-haspopup','dialog');
  }
  function focusResult() {
    (document.querySelector('#conversation-list .conversation-item') || document.getElementById('query')).focus({preventScroll:true});
  }
  function originalName(c,labels) {
    return [labels.course,c.q || annotations[c.annotation_status] || reviews[c.review_status] ||
      (c.favorites_only?'收藏':'') || labels.point || labels.source].filter(Boolean).join(' · ').slice(0,80);
  }
  function openManager() {
    if (manager?.isConnected) return;
    const dialog=document.createElement('dialog');
    manager=dialog;
    dialog.className='knowledge-dialog saved-search-dialog';
    dialog.setAttribute('aria-labelledby','saved-search-title');
    dialog.innerHTML='<div class="panel-head"><h2 id="saved-search-title">保存的检索</h2><button class="small-button" type="button" data-close>关闭</button></div><div data-body></div>';
    const body=dialog.querySelector('[data-body]');
    let sequence=0,timer,focusOnClose=()=>entry.focus({preventScroll:true});
    dialog.querySelector('[data-close]').onclick=()=>dialog.close();
    dialog.addEventListener('close',()=>{
      clearTimeout(timer); sequence++; dialog.remove(); manager=null; focusOnClose();
    },{once:true});
    document.body.append(dialog);
    dialog.showModal();

    function feedback(error) {
      const box=body.querySelector('[role="alert"]');
      if (box) box.textContent=error.message || '读取失败，请重试';
    }
    function action(button,work) {
      return async event=>{
        event.preventDefault();
        if (button.disabled) return;
        button.disabled=true;
        const alert=body.querySelector('[role="alert"]');
        if (alert) alert.textContent='';
        try { await work(); } catch (error) { feedback(error); }
        finally { button.disabled=false; }
      };
    }
    async function apply(row) {
      const fresh=await api(`${url}/${row.search_id}`);
      if (!dialog.open) return;
      if (fresh.missing.length) { editor(fresh); return; }
      const previous=window.studyNavigation.filters();
      const needsOptions=['course','source'].some(key=>fresh.criteria[key+'_id'] &&
        ![...document.getElementById(key+'-filter').options].some(o=>Number(o.value)===fresh.criteria[key+'_id']));
      if (needsOptions) await loadFilters();
      try {
        await window.studyNavigation.setFilters(fresh.criteria);
        if (!equal(fresh.criteria,currentCriteria())) throw new Error('筛选项已更新，请重新载入保存的检索');
      } catch (error) {
        await window.studyNavigation.setFilters(previous);
        throw error;
      }
      active=fresh; sync();
      await showResultsPage(0);
      history.replaceState({...history.state,savedLibraryKey:fresh.search_id},'');
      focusOnClose=focusResult; dialog.close();
    }
    function showList(focusId=null,locate=false) {
      clearTimeout(timer); sequence++;
      body.innerHTML=`<div class="saved-search-toolbar data-form">
        <label>查找名称<input type="search" data-find maxlength="80" placeholder="输入检索名称"></label>
        <label>排序<select data-sort><option value="updated">最近修改</option><option value="name">名称</option></select></label>
        <button class="button" type="button" data-new>保存当前条件</button></div>
        <p class="field-hint" role="status" data-count></p><p role="alert"></p>
        <div data-list></div><div class="pagination" data-pages></div>`;
      const field=body.querySelector('[data-find]'), order=body.querySelector('[data-sort]');
      field.value=listQuery; order.value=sort;
      body.querySelector('[data-new]').onclick=()=>editor(null);
      let awaitingResults=false, focusOnResults=false;
      function loading() {
        awaitingResults=true;
        body.querySelector('[data-list]').setAttribute('aria-busy','true');
        for (const button of body.querySelectorAll('[data-list] button, [data-pages] button')) button.disabled=true;
      }
      async function fetchPage(target=null,seek=false){
        const token=++sequence;
        const list=body.querySelector('[data-list]'), pages=body.querySelector('[data-pages]');
        loading();
        body.querySelector('[role="alert"]').textContent='';
        const params=new URLSearchParams({q:listQuery,sort,offset,limit:pageSize});
        if (seek && target) params.set('anchor',target);
        try {
          const result=await api(url+'?'+params);
          if (token!==sequence || !list.isConnected) return;
          if (seek && !result.anchor_found && listQuery) {
            listQuery='';field.value='';offset=0; await fetchPage(target,true); return;
          }
          offset=result.offset;
          if (offset && !result.items.length) {offset=Math.max(0,(Math.ceil(result.total/pageSize)-1)*pageSize); await fetchPage(target); return;}
          const count=body.querySelector('[data-count]');
          count.textContent=result.total ? `第 ${offset+1}–${offset+result.items.length} 项，共 ${result.total} 个保存的检索` : '';
          list.innerHTML=result.items.length ? result.items.map(row=>`<div class="saved-search-row">
            <button type="button" data-open="${h(row.search_id)}" class="knowledge-entry"><strong>${h(row.name)}</strong>
              <small>${h(summary(row.criteria,row.labels,row.missing))}</small></button>
            <button type="button" data-edit="${h(row.search_id)}" class="text-button" aria-label="管理 ${h(row.name)}">管理</button></div>`).join('')
            : `<div class="empty-state">${listQuery?'没有匹配这个名称的检索。':'还没有保存的检索。先在会话库设置条件，再点“保存当前条件”。'}</div>`;
          for (const row of result.items) {
            const open=list.querySelector(`[data-open="${CSS.escape(row.search_id)}"]`);
            open.onclick=action(open,()=>apply(row));
            list.querySelector(`[data-edit="${CSS.escape(row.search_id)}"]`).onclick=()=>editor(row);
          }
          if (!result.items.length && listQuery) {
            const reset=document.createElement('button'); reset.className='small-button'; reset.textContent='清除名称筛选';
            reset.onclick=()=>{listQuery='';field.value='';offset=0;field.focus();fetchPage();}; list.append(reset);
          }
          pages.innerHTML=result.total>pageSize ? `<button type="button" class="small-button" data-prev ${offset?'':'disabled'}>上一页</button>
            <span>${Math.floor(offset/pageSize)+1} / ${Math.ceil(result.total/pageSize)}</span>
            <button type="button" class="small-button" data-next ${offset+pageSize<result.total?'':'disabled'}>下一页</button>` : '';
          pages.querySelectorAll('button').forEach(button=>button.onclick=()=>{
            offset+=button.hasAttribute('data-next')?pageSize:-pageSize; fetchPage('first');
          });
          if (focusOnResults) target='first';
          focusOnResults=false;
          if (target) (target==='first'?list.querySelector('[data-open]'):list.querySelector(`[data-edit="${CSS.escape(target)}"]`))?.focus();
        } catch (error) {
          if (token!==sequence || !list.isConnected) return;
          feedback(error); list.innerHTML='<button type="button" class="small-button" data-retry>重新读取</button>';
          list.querySelector('[data-retry]').onclick=()=>fetchPage();
        } finally {if (token===sequence) {awaitingResults=false;list.removeAttribute('aria-busy');}}
      }
      field.oninput=()=>{
        listQuery=field.value;offset=0;sequence++;loading();clearTimeout(timer);timer=setTimeout(()=>fetchPage(),120);
      };
      order.onchange=()=>{sort=order.value;offset=0;clearTimeout(timer);fetchPage();};
      field.onkeydown=event=>{
        if (event.key==='ArrowDown' && !event.isComposing) {
          event.preventDefault();
          if (awaitingResults) focusOnResults=true;
          else body.querySelector('[data-list] [data-open]')?.focus();
        }
      };
      body.querySelector('[data-list]').onkeydown=event=>{
        const buttons=[...body.querySelectorAll('[data-list] [data-open]')];
        const at=buttons.indexOf(event.target);
        if (at<0 || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
        const to={ArrowDown:Math.min(buttons.length-1,at+1),ArrowUp:Math.max(0,at-1),Home:0,End:buttons.length-1};
        if (Object.hasOwn(to,event.key)) {event.preventDefault(); buttons[to[event.key]].focus();}
      };
      field.focus(); fetchPage(focusId,locate);
    }
    function editor(row) {
      clearTimeout(timer); sequence++;
      const criteria=currentCriteria(), labels=controlLabels();
      const saved=row ? summary(row.criteria,row.labels,row.missing) : '';
      body.innerHTML=`<button class="text-button" data-back type="button">← 返回检索列表</button>
        <form class="data-form" data-form><label>检索名称<input name="name" required maxlength="80" autocomplete="off"></label>
        <p class="saved-search-description"><strong>${row?'已保存条件':'当前条件'}</strong> ${h(row?saved:summary(criteria,labels))}</p>
        ${row?.missing.length?'<p class="field-hint">原筛选项已移除。可在会话库选定替代条件，再回来更新。</p>':''}
        <p role="alert"></p><div class="knowledge-controls"><button class="button" type="submit">${row?'保存名称':'保存检索'}</button>
        ${row?'<button type="button" class="small-button" data-replace>使用当前条件更新</button><button type="button" class="text-button" data-delete>删除检索</button>':''}</div>
        <div data-confirm></div></form>`;
      body.querySelector('[data-back]').onclick=()=>showList(row?.search_id);
      const form=body.querySelector('form'), submit=form.querySelector('[type=submit]');
      const name=form.elements.name;
      name.value=row?.name || originalName(criteria,labels);
      name.focus();name.select();
      async function finish(savedRow) {
        if (active?.search_id===savedRow.search_id) active=savedRow;
        sync();showList(savedRow.search_id,true);
        toast(row?'已更新保存的检索':'已保存当前检索');
      }
      form.onsubmit=action(submit,async()=>{
        const fresh=row ? await api(url+'/'+row.search_id,{method:'PATCH',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({name:name.value,version:row.version})}) : await post(url,{name:name.value,criteria});
        await finish(fresh);
      });
      if (!row) return;
      const confirm=form.querySelector('[data-confirm]');
      function confirmAction(text,label,fn) {
        confirm.innerHTML=`<p>${h(text)}</p><div class="knowledge-controls"><button class="button" type="button" data-yes>${h(label)}</button>
          <button class="small-button" type="button" data-no>取消</button></div>`;
        const yes=confirm.querySelector('[data-yes]');
        yes.onclick=action(yes,fn);
        confirm.querySelector('[data-no]').onclick=()=>{confirm.replaceChildren();name.focus();};
        yes.focus();
      }
      form.querySelector('[data-replace]').onclick=()=>confirmAction('更新后的条件：'+summary(criteria,labels),'确认更新条件',async()=>{
        const fresh=await api(url+'/'+row.search_id,{method:'PATCH',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({name:name.value,criteria,version:row.version})});
        await finish(fresh);
      });
      form.querySelector('[data-delete]').onclick=()=>confirmAction('删除「'+row.name+'」的检索定义？已收录的会话仍可在会话库中阅读。','确认删除检索',async()=>{
        await api(`${url}/${row.search_id}?version=${row.version}`,{method:'DELETE'});
        if (active?.search_id===row.search_id) {active=null;sync();}
        if (history.state?.savedLibraryKey===row.search_id) history.replaceState({...history.state,savedLibraryKey:null},'');
        showList();toast('已删除检索定义');
      });
    }
    showList();
  }

  function captureViewState() {
    const item=document.activeElement?.closest('#conversation-list .conversation-item');
    return {search:active && equal(active.criteria,currentCriteria()) ? active.search_id : null,
      result:item?.dataset.id || null, resultIndex:item ? [...document.querySelectorAll('#conversation-list .conversation-item')].indexOf(item) : null,
      entry:document.activeElement===entry, weak:window.knowledge?.captureWeakSearch?.() || null,
      association:window.vocabularyAssociations?.capture() || null};
  }
  async function restoreViewState(snapshot) {
    active=null;
    if (snapshot?.search) {
      try { const row=await api(url+'/'+encodeURIComponent(snapshot.search)); if (equal(row.criteria,currentCriteria())) active=row; }
      catch (error) {if (error.status!==404) throw error;}
    }
    sync();
    if (snapshot?.association) {
      await window.vocabularyAssociations?.restore(snapshot.association);
    } else if (snapshot?.weak) {
      await window.knowledge?.restoreWeakSearch?.(snapshot.weak);
    } else if (snapshot?.result && /^\d+$/.test(snapshot.result)) {
      const rows=document.querySelectorAll('#conversation-list .conversation-item');
      const nearest=Number.isSafeInteger(snapshot.resultIndex) ? rows[Math.max(0,Math.min(snapshot.resultIndex,rows.length-1))] : null;
      (document.querySelector(`#conversation-list [data-id="${snapshot.result}"]`) || nearest || document.getElementById('query')).focus({preventScroll:true});
    } else if (snapshot?.entry) entry.focus({preventScroll:true});
  }
  entry.onclick=openManager;
  document.getElementById('library').addEventListener('input',sync);
  document.getElementById('library').addEventListener('change',sync);
  document.addEventListener('studyvault:route-restored',async event=>{
    if (event.detail.view!=='library') return;
    const key=history.state?.savedLibraryKey;
    if (key && !history.state?.viewContext?.search && active?.search_id!==key) {
      try {
        const row=await api(url+'/'+encodeURIComponent(key));
        if (state.view==='library' && history.state?.savedLibraryKey===key && equal(row.criteria,currentCriteria())) active=row;
      } catch (error) {if (error.status!==404) showError(error);}
    }
    sync();
  });
  window.savedSearches={open:openManager,sync,currentCriteria,captureViewState,restoreViewState};
  sync();
})();
