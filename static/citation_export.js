// Preview and download exactly the checked evidence from a single saved answer.
export function createCitationExport() {
  const dialog=document.createElement('dialog');
  dialog.id='qa-citation-export';dialog.className='ss-dialog';dialog.setAttribute('aria-labelledby','qa-export-title');
  dialog.innerHTML=`<div class="panel-head"><h2 id="qa-export-title">导出引文清单</h2>
    <button type="button" class="button ghost" data-close>关闭</button></div>
    <fieldset><legend>选择引文</legend><button class="text-button" type="button" data-all>全选</button>
    <div data-items></div></fieldset>
    <label>文件格式 <select data-format><option value="markdown">Markdown</option>
    <option value="jsonld">Web Annotation（JSON-LD）</option></select></label>
    <div class="ss-export-options"><label><input type="checkbox" data-titles checked> 包含资料标题</label>
    <label><input type="checkbox" data-question> 包含问题</label>
    <label><input type="checkbox" data-context> 包含上下文</label></div>
    <div class="ss-tools"><button type="button" class="small-button" data-preview>预览</button>
    <button type="button" class="button" data-save>导出</button></div>
    <p class="field-hint" role="status"></p><pre tabindex="0" aria-label="文件预览" hidden></pre>`;
  document.body.append(dialog);
  const find=q=>dialog.querySelector(q), items=find('[data-items]'), status=find('[role=status]'),file=find('pre');
  const preview=find('[data-preview]'),save=find('[data-save]'),all=find('[data-all]');
  let turn=null,rev=0,prepared=null;
  const indices=()=>[...items.querySelectorAll('input:checked')].map(el=>Number(el.value));
  function refresh() {
    rev++;prepared=null;file.hidden=true;file.textContent='';
    const count=indices().length,maximum=turn?.citations.length || 0;
    preview.disabled=save.disabled=!count;
    all.textContent=maximum && count===maximum?'取消全选':'全选';
    status.textContent=count?`已选 ${count} / ${maximum}`:'请选择引文';
  }
  dialog.onchange=refresh;
  all.onclick=()=>{
    const selectAll=indices().length!==turn.citations.length;
    for (const check of items.querySelectorAll('input')) check.checked=selectAll;
    refresh();
  };
  async function make(download) {
    const version=rev,selected=indices();
    if (!selected.length || !turn) return;
    preview.disabled=save.disabled=true;status.textContent='正在生成…';
    try {
      const output=(download && prepared) || await post(`/api/study/turns/${turn.turn_id}/citation-export`,{
        turn_key:turn.turn_key,indices:selected,format:find('[data-format]').value,titles:find('[data-titles]').checked,
        question:find('[data-question]').checked,context:find('[data-context]').checked});
      if (version!==rev || !dialog.open) return;
      prepared=output;
      if (download) {
        const url=URL.createObjectURL(new Blob([output.content],{type:output.mime+';charset=utf-8'}));
        const a=document.createElement('a');a.href=url;a.download=output.filename;document.body.append(a);a.click();a.remove();
        setTimeout(()=>URL.revokeObjectURL(url),3000);
        status.textContent=`已导出 ${output.filename}`;
      } else {
        file.textContent=output.content;file.hidden=false;file.focus();
        status.textContent='已生成预览';
      }
    } catch (e) {
      if (version===rev && dialog.open) status.textContent=e.status?e.message:'无法生成文件，请稍后重试';
    } finally {if (version===rev && dialog.open) preview.disabled=save.disabled=false;}
  }
  preview.onclick=()=>make(false);save.onclick=()=>make(true);
  find('[data-close]').onclick=()=>dialog.close();
  dialog.onclose=()=>{rev++;turn=prepared=null;items.replaceChildren();file.textContent='';};
  return {open(answer) {
    turn=answer;items.replaceChildren();
    find('[data-titles]').checked=true;find('[data-question]').checked=find('[data-context]').checked=false;
    find('[data-format]').value='markdown';
    answer.citations.forEach((citation,i)=>{
      const row=document.createElement('label'),check=document.createElement('input');
      check.type='checkbox';check.value=i;
      const caption=document.createElement('span'),name=document.createElement('b'),sample=document.createElement('small');
      name.textContent=`[${i+1}] ${citation.title}`;sample.textContent=citation.quote;
      caption.append(name,sample);row.append(check,caption);items.append(row);
    });
    refresh();dialog.showModal();
  }};
}
