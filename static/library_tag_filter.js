/* A library can hold thousands of private tags. Fetch just the visible choices. */
(() => {
  const field=document.getElementById('tag-filter'), opener=document.getElementById('choose-library-tag');
  let selectionSeq=0;
  function label(text) {
    field.dataset.label=text;
    opener.textContent=text || '全部标签';
    opener.setAttribute('aria-label','标签筛选：'+opener.textContent);
    opener.title=opener.textContent;
  }
  async function set(id,knownName) {
    const token=++selectionSeq;
    field.value=Number.isSafeInteger(Number(id)) && Number(id)>0 ? String(id) : '';
    if (!field.value || knownName) {label(knownName || '');return;}
    try {
      const row=await api('/api/tags/'+encodeURIComponent(field.value));
      if (token===selectionSeq) label(row.tag_name);
    } catch (error) {
      if (token!==selectionSeq) return;
      if (error.status!==404) throw error;
      label('原标签已移除');
    }
  }
  function choose() {
    const dialog=document.createElement('dialog');
    dialog.className='knowledge-dialog library-tag-dialog';
    dialog.setAttribute('aria-label','选择会话标签');
    dialog.innerHTML=`<div class="panel-head"><h2>选择会话标签</h2><button type="button" class="small-button" data-close>关闭</button></div>
      <div class="data-form"><label>按名称或别名查找<input type="search" maxlength="50" data-query autofocus></label></div>
      <button type="button" class="text-button" data-clear>查看全部标签的会话</button>
      <p class="field-hint" role="status"></p><p role="alert"></p><div data-choices></div><div class="pagination" data-pages></div>`;
    document.body.append(dialog);
    const query=dialog.querySelector('[data-query]'),list=dialog.querySelector('[data-choices]'),pages=dialog.querySelector('[data-pages]');
    let offset=0,seq=0,timer,pending=false,focusFirst=false;
    const limit=10;
    const change=async(id,name)=>{
      await set(id,name); dialog.close();
      await resetSearch(); opener.focus({preventScroll:true});
    };
    dialog.querySelector('[data-close]').onclick=()=>dialog.close();
    dialog.addEventListener('close',()=>{seq++;clearTimeout(timer);dialog.remove();opener.focus({preventScroll:true});},{once:true});
    dialog.querySelector('[data-clear]').onclick=run(()=>change(null,null));
    function loading() {
      pending=true;list.setAttribute('aria-busy','true');
      for (const b of dialog.querySelectorAll('[data-choices] button,[data-pages] button')) b.disabled=true;
    }
    async function load(){
      const token=++seq;
      loading();
      const alert=dialog.querySelector('[role=alert]');
      alert.textContent='';
      try {
        const result=await api('/api/tags?'+new URLSearchParams({q:query.value,offset,limit}));
        if (seq!==token || !dialog.open) return;
        if (offset && !result.items.length) {offset=Math.max(0,(Math.ceil(result.total/limit)-1)*limit);return load();}
        dialog.querySelector('[role=status]').textContent=`共 ${result.total} 个标签`;
        list.replaceChildren();
        for (const row of result.items) {
          const b=document.createElement('button');b.type='button';b.className='knowledge-entry';
          const name=document.createElement('strong'),count=document.createElement('small');
          name.textContent=row.tag_name;count.textContent=`${row.library_count} 个会话${row.matched_alias?' · 别名 '+row.matched_alias:''}`;
          b.setAttribute('aria-pressed',String(String(row.tag_id)===field.value));
          b.append(name,count);b.onclick=run(()=>change(row.tag_id,row.tag_name));list.append(b);
        }
        if (!result.items.length) list.textContent=query.value?'没有匹配的标签，可换一个名称或别名。':'词库还没有标签。';
        pages.innerHTML=result.total>limit ? `<button class="small-button" data-step="-1" ${offset?'':'disabled'}>上一页</button>
          <span>${Math.floor(offset/limit)+1} / ${Math.ceil(result.total/limit)}</span>
          <button class="small-button" data-step="1" ${offset+limit<result.total?'':'disabled'}>下一页</button>` : '';
        for (const b of pages.querySelectorAll('button')) b.onclick=()=>{offset+=Number(b.dataset.step)*limit;focusFirst=true;load();};
        if (focusFirst) list.querySelector('button')?.focus(); focusFirst=false;
      } catch (error) {
        if (seq!==token || !dialog.open) return;
        alert.textContent=error.message; list.innerHTML='<button class="small-button" type="button">重新读取</button>';
        list.querySelector('button').onclick=()=>load();
      } finally { if (seq===token) {pending=false;list.removeAttribute('aria-busy');} }
    }
    query.oninput=()=>{seq++;offset=0;loading();clearTimeout(timer);timer=setTimeout(load,120);};
    query.onkeydown=event=>{
      if(event.key==='ArrowDown' && !event.isComposing) {
        event.preventDefault();
        if(pending) focusFirst=true; else list.querySelector('button')?.focus();
      }
    };
    list.onkeydown=event=>{
      const rows=[...list.querySelectorAll('button')], i=rows.indexOf(event.target);
      const next={ArrowDown:Math.min(i+1,rows.length-1),ArrowUp:Math.max(0,i-1),Home:0,End:rows.length-1};
      if(i>=0 && Object.hasOwn(next,event.key)) {event.preventDefault();rows[next[event.key]].focus();}
    };
    dialog.showModal();query.focus();load();
  }
  async function openTerm(kind,item) {
    const criteria=kind==='tag' ? {tag_id:item.tag_id} : {point_id:item.point_id,course_id:item.course_id};
    const previous=window.studyNavigation.filters();
    try {
      if (criteria.course_id && ![...document.querySelector('#course-filter').options].some(o=>Number(o.value)===criteria.course_id)) await loadFilters();
      await window.studyNavigation.setFilters(criteria);
      if (Object.entries(criteria).some(([key,value])=>window.studyNavigation.filters()[key]!==value)) {
        throw new Error('词库已更新，请重新读取词条');
      }
    } catch (error) {await window.studyNavigation.setFilters(previous);throw error;}
    await switchView('library');
    (document.querySelector('#conversation-list .conversation-item') || opener).focus({preventScroll:true});
  }
  opener.onclick=choose;
  window.libraryTagFilter={set,openTerm};
})();
