/* Search the messages collected in one folder, including text beyond its preview. */
(() => {
  const h=escapeHtml;
  let active=null, pending=null, hasPending=false;

  function fragment(hit, plain) {
    if (!hit) return h(plain);
    return (hit.leading_cut?'…':'')+h(hit.before)+'<mark>'+h(hit.match)+'</mark>'+h(hit.after)+(hit.trailing_cut?'…':'');
  }
  async function locatePassage(item) {
    const hit=item?.content_hit;
    if(!hit || state.view!=='library' || String(state.selected)!==String(item.conversation_id))return;
    const content=document.querySelector(`#detail .message[data-message-id="${Number(item.message_id)}"] .message-content`);
    if(!content)return;
    function note(message) {
      if(!content.isConnected || state.view!=='library')return;
      const status=document.createElement('p');status.className='field-hint';status.setAttribute('role','status');
      status.textContent=message;content.before(status);
    }
    try {
      const [current,reader]=await Promise.all([api('/api/study/source/message/'+item.message_id),import('./citation_reader.js')]);
      if(!content.isConnected || state.view!=='library')return;
      if(current.source_fingerprint!==hit.fingerprint || Number(current.conversation_id)!==item.conversation_id){
        note('这条消息在查找后已有变化，请返回专题夹重新核对命中位置。'); return;
      }
      const mark=reader.highlightMessageText(content,current.content,{start:hit.start,end:hit.end,exact:hit.match});
      if(mark) {mark.tabIndex=-1;mark.focus({preventScroll:true});}
      else note('当前原文中的词句位置已更新，请返回专题夹重新核对。');
    } catch(error) {note(error.message || '暂时无法定位查找词。');}
  }
  async function mount(host, config) {
    const size=config.size;
    const previous=hasPending?pending:active?.capture();
    pending=null; hasPending=false; active?.stop();
    const remembered=previous?.fid===config.folder.folder_id ? previous : {};
    let offset=Number.isSafeInteger(remembered.offset) ? Math.max(0,remembered.offset) : config.page*size;
    let selected=Number(remembered.course)||0, serial=0, timer, request, stopped=false, composing=false, data=null, missing=false;
    const fid=config.folder.folder_id;
    host.innerHTML=`<div class="knowledge-heading"><h2>${h(config.folder.name)}</h2><div class="knowledge-controls">
      <button type="button" class="small-button" data-export-topic>导出学习包</button><button type="button" class="small-button" data-rename>重命名</button>
      <button type="button" class="text-button" data-delete disabled>删除专题夹</button></div></div>
      <form class="folder-content-filter" role="search" aria-label="查找本专题夹收藏消息"><label>查找收藏消息
      <input type="search" data-folder-query maxlength="160" placeholder="输入消息原文或会话标题" aria-controls="folder-collected-${fid}" autocomplete="off"></label>
      <label data-scope-label hidden>课程<select data-folder-course><option value="">本夹全部课程</option></select></label>
      <button type="submit" class="small-button">查找</button><button type="button" class="text-button" data-clear-folder hidden>清除筛选</button></form>
      <p data-folder-count class="muted" role="status" tabindex="-1"></p><div id="folder-collected-${fid}" data-folder-results aria-busy="true"></div>
      <p data-folder-error role="alert"></p><button type="button" class="text-button" data-retry-folder hidden>重新读取</button>`;
    const el=s=>host.querySelector(s), input=el('[data-folder-query]'), scope=el('[data-folder-course]');
    const results=el('[data-folder-results]'), count=el('[data-folder-count]'), form=el('form');
    const clear=el('[data-clear-folder]'), retry=el('[data-retry-folder]');
    input.value=String(remembered.q||'').slice(0,160);
    const alive=()=>!stopped && host.isConnected && state.view==='knowledge' && config.isCurrent();
    el('[data-rename]').onclick=event=>config.edit(event.currentTarget,config.folder);
    el('[data-export-topic]').onclick=run(event=>window.studyPacket.open(fid,event.currentTarget));
    el('[data-delete]').onclick=event=>{if(data) config.delete(event.currentTarget,data);};
    function facets(data) {
      const values=[...data.courses];
      if (selected && !values.some(c=>c.course_id===selected)) {
        const name=state.courses.find(c=>c.course_id===selected)?.course_name || '原课程';
        values.push({course_id:selected,course_name:name,message_count:0});
      }
      scope.innerHTML='<option value="">本夹全部课程</option>'+values.map(c=>
        `<option value="${c.course_id}">${h(c.course_name)}（${c.message_count}）</option>`).join('');
      scope.value=selected?String(selected):'';
      el('[data-scope-label]').hidden=values.length<2 && !selected;
    }
    async function show({pageFocus=false, restoreFocus=null}={}) {
      clearTimeout(timer);
      const token=++serial;
      request?.abort();request=new AbortController();
      const q=input.value.trim(), filtered=Boolean(q||selected);
      const params=new URLSearchParams({limit:size,offset});
      if(q) params.set('q',q);
      if(selected) params.set('course_id',selected);
      clear.hidden=!filtered; retry.hidden=true; missing=false; el('[data-folder-error]').textContent='';
      el('[data-export-topic]').textContent=filtered?'导出整个专题夹':'导出学习包';
      results.inert=true;results.setAttribute('aria-busy','true');count.textContent='正在读取收藏消息…';
      try {
        const reply=await api('/api/knowledge/folders/'+fid+'?'+params,{signal:request.signal});
        if (!alive()||serial!==token)return;
        data=reply;offset=data.offset;config.setPage(Math.floor(offset/size));
        facets(data);form.hidden=!data.all_count&&!filtered;
        el('[data-delete]').disabled=false;
        const pages=Math.ceil(data.total/size), currentPage=Math.floor(offset/size)+1;
        count.textContent=filtered?`本夹 ${data.all_count} 条收藏中，${data.total} 条符合筛选。`:`本夹共 ${data.all_count} 条收藏消息。`;
        results.innerHTML=data.items.map(m=>`<div class="knowledge-saved"><button type="button" class="knowledge-entry" data-open-cid="${m.conversation_id}" data-open-mid="${m.message_id}">
          <small>${h(m.course_name)} · ${fragment(m.title_hit,m.title)} · #${m.seq_no} · ${m.speaker==='assistant'?'AI 回答':m.speaker==='user'?'用户提问':'系统消息'}${m.archived?' · 已归档':''}</small>
          ${q?`<span class="folder-hit-location">${m.title_hit && m.content_hit?'标题与正文':m.content_hit?'正文':'会话标题'}命中</span>`:''}
          <strong>${fragment(m.content_hit,m.excerpt)}</strong></button><button class="text-button" type="button" data-remove="${m.message_id}"
          aria-label="从专题夹移除第 ${m.seq_no} 条消息">移除</button></div>`).join('')
          +(data.items.length?'':`<p class="empty-state">${filtered?'当前筛选没有收藏消息。可以调整查找词或课程。':'阅读会话时，点消息下方的“收入专题夹”即可收藏片段。'}</p>`)
          +(pages>1?`<nav class="pagination" aria-label="专题夹收藏分页"><button type="button" class="small-button" data-page="-1" ${offset?'':'disabled'}>上一页</button>
            <span data-folder-page tabindex="-1">${currentPage} / ${pages}</span><button type="button" class="small-button" data-page="1" ${currentPage<pages?'':'disabled'}>下一页</button></nav>`:'');
        const byMessage=new Map(data.items.map(item=>[item.message_id,item]));
        config.wireJump(results,button=>locatePassage(byMessage.get(Number(button.dataset.openMid))));
        results.querySelectorAll('[data-remove]').forEach(btn=>btn.onclick=run(async()=>{
          btn.disabled=true;
          try { await config.remove(Number(btn.dataset.remove)); } finally {btn.disabled=false;}
        }));
        results.querySelectorAll('[data-page]').forEach(btn=>btn.onclick=()=>{
          offset=Math.max(0,offset+Number(btn.dataset.page)*size);show({pageFocus:true});
        });
        results.inert=false;results.setAttribute('aria-busy','false');
        if(pageFocus) (el('[data-folder-page]')||count).focus();
        else if(restoreFocus==='input') input.focus({preventScroll:true});
        else if(restoreFocus==='course'&&!el('[data-scope-label]').hidden) scope.focus({preventScroll:true});
      } catch(error) {
        if(!alive()||serial!==token||error.name==='AbortError')return;
        results.replaceChildren();results.inert=false;results.setAttribute('aria-busy','false');
        missing=error.status===404;retry.textContent=missing?'更新专题夹列表':'重新读取';
        count.textContent='';el('[data-folder-error]').textContent=error.message || '暂时无法读取收藏消息';retry.hidden=false;
      }
    }
    function find() {offset=0;return show();}
    function queue() {
      clearTimeout(timer);
      offset=0;
      // Do not activate a source from the previous query while input is pending.
      serial++;request?.abort();results.inert=true;results.setAttribute('aria-busy','true');
      if(!composing)timer=setTimeout(find,200);
    }
    input.addEventListener('compositionstart',()=>{composing=true;clearTimeout(timer);});
    input.addEventListener('compositionend',()=>{composing=false;queue();});
    input.oninput=queue;
    scope.onchange=()=>{selected=Number(scope.value)||0;find();};
    form.onsubmit=event=>{event.preventDefault();if(!composing)find();};
    clear.onclick=()=>{input.value='';selected=0;input.focus();find();};
    retry.onclick=run(()=>missing?config.refresh():show());
    active={capture:()=>({fid,q:input.value,course:selected,offset,
        focus:document.activeElement===input?'input':document.activeElement===scope?'course':null}),
      stop:()=>{stopped=true;clearTimeout(timer);request?.abort();}};
    await show({restoreFocus:remembered.focus});
  }
  window.folderLookup={mount,capture:()=>active?.capture(),restore:value=>{pending=value;hasPending=true;}};
})();
