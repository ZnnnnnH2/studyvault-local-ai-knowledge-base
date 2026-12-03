// A local edit draft stays separate from the newest saved source during a conflict.
export function createMaterialEditor(api, notify, changed, removed, requestId) {
  const dialog=document.createElement('dialog');
  dialog.id='ss-material-dialog';dialog.className='ss-dialog';dialog.setAttribute('aria-labelledby','ss-material-heading');
  dialog.innerHTML=`<div class="panel-head"><h2 id="ss-material-heading"></h2><button type="button" class="button ghost" data-close>关闭</button></div>
    <div data-reader><div class="ss-full" tabindex="0" aria-label="材料全文"></div><div class="ss-tools">
      <button type="button" class="small-button" data-edit>编辑材料</button><button type="button" class="text-button" data-delete>删除个人材料</button></div></div>
    <form class="ss-form" data-editor hidden><label>材料标题<input data-title maxlength="160" required></label>
      <label>材料正文<textarea data-body rows="8" required></textarea></label>
      <details data-comparison hidden><summary>查看另一窗口最新保存的内容</summary><strong></strong><div class="ss-full"></div></details>
      <div class="ss-tools" data-resolve hidden><button class="small-button" type="button" data-merge>已核对，继续编辑我的草稿</button>
        <button class="text-button" type="button" data-adopt>将最新内容填入编辑框</button></div>
      <div class="ss-tools"><button class="button" data-save>保存修改</button><button type="button" class="small-button" data-copy hidden>另存为新材料</button>
        <button type="button" class="text-button" data-cancel>取消编辑</button></div></form>
    <p class="field-hint" data-status role="status"></p>`;
  document.body.append(dialog);
  const find=q=>dialog.querySelector(q), head=find('h2'), reader=find('[data-reader]'), form=find('form');
  const title=find('[data-title]'),body=find('[data-body]'),status=find('[data-status]'),save=find('[data-save]');
  const comparison=find('[data-comparison]'),resolve=find('[data-resolve]'),copy=find('[data-copy]');
  let source=null,latest=null,busy=false,version=0,copyRequest=null;
  const request = (path,method,data) => api(path,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const detail = (id,key)=>api(`/api/study/source/material/${id}${key?'?source_key='+encodeURIComponent(key):''}`);
  const dirty = ()=>!form.hidden && (title.value!==source.title || body.value!==source.content.replace(/\r\n?/g,'\n'));

  function view(record) {
    source=record;latest=null;copyRequest=null;head.textContent=source.title;
    reader.querySelector('.ss-full').textContent=source.content;
    reader.hidden=false;form.hidden=true;comparison.hidden=true;resolve.hidden=true;copy.hidden=true;
    status.textContent='';save.disabled=false;
  }
  async function open(id,key) {
    const seq=++version;
    const record=await detail(id,key);
    if (seq!==version) return;
    view(record);if (!dialog.open) dialog.showModal();
  }
  function checkpoint() {
    return !busy && (!dirty() || confirm('放弃本次尚未保存的修改？'));
  }
  dialog.oncancel=e=>{if (!checkpoint()) e.preventDefault();};
  find('[data-close]').onclick=()=>{if(checkpoint()) dialog.close();};
  find('[data-cancel]').onclick=()=>{if(checkpoint()) {view(source);find('[data-edit]').focus();}};
  find('[data-edit]').onclick=()=>{
    title.value=source.title;body.value=source.content;head.textContent='编辑个人材料';
    status.textContent='';reader.hidden=true;form.hidden=false;title.focus();
  };
  async function conflict(error) {
    latest=null;
    if (error.status===409) {
      try {
        const current=await detail(source.id);
        if (current.source_key===source.source_key) latest=current;
      } catch (readError) {
        if (readError.status!==404) {
          status.textContent='暂时无法对照最新内容。你的草稿仍在，可再次保存。';save.disabled=false;return;
        }
      }
    }
    if (latest) {
      comparison.querySelector('strong').textContent=latest.title;
      comparison.querySelector('.ss-full').textContent=latest.content;
      comparison.hidden=false;comparison.open=true;resolve.hidden=false;save.disabled=true;
      status.textContent='另一窗口已更新材料。请对照最新内容，编辑框中的草稿已保留。';
      find('[data-merge]').focus();
    } else {
      comparison.hidden=true;resolve.hidden=true;save.disabled=true;copy.hidden=false;
      status.textContent='原材料已移除。你的草稿可以另存为一份个人材料。';
      copy.focus();
    }
  }
  function useLatest(keepDraft) {
    if (!latest) return;
    source=latest;latest=null;
    if (!keepDraft) {title.value=source.title;body.value=source.content;}
    comparison.open=false;resolve.hidden=true;save.disabled=false;
    status.textContent=keepDraft?'请将需要保留的修改合并到正文，完成后保存。':'已载入最新内容，可继续编辑。';
    body.focus();
  }
  find('[data-merge]').onclick=()=>useLatest(true);
  find('[data-adopt]').onclick=()=>useLatest(false);
  function contentForSave() {
    const previous=source.content, value=body.value;
    if (value===previous.replace(/\r\n?/g,'\n')) return previous;
    if (previous.includes('\r\n') && !/(^|[^\r])\n|\r(?!\n)/.test(previous)) return value.replace(/\n/g,'\r\n');
    if (previous.includes('\r') && !previous.includes('\n')) return value.replace(/\n/g,'\r');
    return value;
  }
  async function store(asCopy) {
    if (busy || !form.reportValidity()) return;
    if (!body.value.trim() || !title.value.trim()) {status.textContent='请填写材料标题和正文。';return;}
    const content=contentForSave();
    if (Array.from(content).length>150000) {status.textContent='材料正文最多为 15 万字。';return;}
    busy=true;save.disabled=true;copy.disabled=true;body.readOnly=title.readOnly=true;
    const original=source;
    try {
      const writing={title:title.value.trim(),content};
      let result;
      if (asCopy) {
        const signature=JSON.stringify(writing);
        if (copyRequest?.signature!==signature) copyRequest={id:requestId(),signature};
        const added=await request('/api/study/materials','POST',{...writing,request_id:copyRequest.id});
        result=await detail(added.id,added.source_key);
      } else {
        result=await request(`/api/study/materials/${source.id}`,'PATCH',{...writing,source_key:source.source_key,version:source.edit_version});
      }
      view(result);
      notify(asCopy?'草稿已另存为个人材料':'个人材料已保存');find('[data-edit]').focus();
      try {await changed(result,asCopy ? original.id : null);}
      catch {status.textContent='已保存材料，资料列表稍后可以重新搜索。';}
    } catch (error) {
      if (!asCopy && [404,409,410].includes(error.status)) await conflict(error);
      else {
        if (asCopy && error.status===410) copyRequest=null;
        status.textContent=error.status ? error.message : '暂时未收到保存结果。草稿已保留，可再次保存。';
        save.disabled=asCopy;
      }
    } finally {busy=false;copy.disabled=false;body.readOnly=title.readOnly=false;}
  }
  form.onsubmit=e=>{e.preventDefault();if(!save.disabled) store(false);};
  copy.onclick=()=>store(true);
  find('[data-delete]').onclick=async()=>{
    if (busy || !confirm(`从个人库删除「${source.title}」？已发布的小组副本可在小组库中另行撤回。`)) return;
    busy=true;
    try {
      const query=new URLSearchParams({source_key:source.source_key,version:source.edit_version});
      await api(`/api/study/materials/${source.id}?${query}`,{method:'DELETE'});
      dialog.close();await removed(source.id);notify('个人材料已删除');
    } catch (error) {
      if (error.status===409) {
        try {
          const current=await detail(source.id);
          if (current.source_key===source.source_key) {view(current);status.textContent='材料已有新修改，请阅读最新内容后再决定是否删除。';}
          else status.textContent='原材料已移除，请重新打开资料。';
        }
        catch {status.textContent='暂时无法载入最新内容，请重新打开这份材料。';}
      } else {status.textContent=error.message;}
    } finally {busy=false;}
  };
  return {open};
}
