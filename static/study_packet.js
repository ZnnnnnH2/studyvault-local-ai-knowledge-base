(() => {
  const dialog=document.createElement('dialog');
  dialog.className='packet-dialog'; dialog.setAttribute('aria-labelledby','packet-title');
  dialog.innerHTML=`<div class="panel-head"><h2 id="packet-title">导出学习包</h2>
    <button type="button" class="text-button" data-close>关闭</button></div>
    <p id="packet-folder"></p><p class="muted">解压后打开 index.md，可以离线阅读专题夹中的消息</p>
    <fieldset><legend>附加内容</legend><label><input type="checkbox" name="notes"> 消息批注</label>
    <label><input type="checkbox" name="cards"> 复习卡与自测题单</label>
    <label><input type="checkbox" name="anki"> Anki 牌组与制表符文本</label>
    <label><input type="checkbox" name="sources"> 来源文件名与批次号</label></fieldset>
    <p id="packet-counts" aria-live="polite"></p><p id="packet-status" role="status"></p>
    <button type="button" class="button" data-download disabled>导出学习包</button>`;
  document.body.append(dialog);
  let folder=null, opener=null, fingerprint=null, seq=0, transfer=null, inspection=null;
  const button=dialog.querySelector('[data-download]'), status=dialog.querySelector('#packet-status');
  function options() {
    return Object.fromEntries([...dialog.querySelectorAll('input')].map(i=>[i.name,i.checked]));
  }
  async function preview() {
    const req=++seq;
    inspection?.abort();
    const controller=new AbortController();
    inspection=controller;
    button.disabled=true; fingerprint=null; status.textContent='';
    $('#packet-counts').textContent='统计中…';
    try {
      const result=await api('/api/study-packets/'+folder+'/preview',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify(options()),signal:controller.signal});
      if(req!==seq || !dialog.open) return;
      $('#packet-folder').textContent=result.name;
      const c=result.counts;
      $('#packet-counts').textContent=`课程 ${result.courses} · 消息 ${c.messages} · 批注 ${c.notes} · 复习卡 ${c.cards} · 来源 ${c.sources}`;
      if(c.anki_cards!==undefined) {
        const cards=c.anki_cards
          ? (c.cards?`复习卡 ${c.anki_cards}（自测题单和 Anki 牌组）`:`Anki 复习卡 ${c.anki_cards}`)
          : '没有可导出的 Anki 复习卡';
        $('#packet-counts').textContent=`课程 ${result.courses} · 消息 ${c.messages} · 批注 ${c.notes} · 来源 ${c.sources} · ${cards}`;
      }
      button.textContent=c.anki_cards?'导出学习包（含 Anki 牌组）':'导出学习包';
      if(c.messages) { fingerprint=result.fingerprint; button.disabled=false; }
      else status.textContent='专题夹中没有消息，请先在会话中收藏消息';
    } catch(error) {
      if(req===seq && error.name!=='AbortError') status.textContent=error.message;
    } finally { if(inspection===controller) inspection=null; }
  }
  async function download() {
    if(!fingerprint) return;
    const req=++seq, expected=fingerprint;
    const controller=new AbortController();
    transfer=controller;
    const flags=dialog.querySelectorAll('input');
    button.disabled=true; for(const f of flags) f.disabled=true;
    status.textContent='正在生成学习包…';
    try {
      const response=await fetch('/api/study-packets/'+folder+'/download',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({...options(),expected}),signal:controller.signal});
      if(req!==seq) return;
      if(!response.ok) {
        const message=(await response.json()).detail || '无法导出，请重试';
        if(response.status===409) await preview();
        if(transfer===controller && dialog.open) status.textContent=message;
        return;
      }
      const blob=await response.blob();
      if(req!==seq) return;
      const url=URL.createObjectURL(blob), a=document.createElement('a');
      a.href=url; a.download='StudyVault-topic-'+folder+'.zip'; a.click(); setTimeout(()=>URL.revokeObjectURL(url),10000);
      status.textContent='已导出学习包';
    } catch(error) { if(error.name!=='AbortError' && req===seq) status.textContent=error.message; }
    finally {
      if(transfer===controller) {
        transfer=null; for(const f of flags) f.disabled=false;
        button.disabled=!fingerprint;
      }
    }
  }
  for (const input of dialog.querySelectorAll('input')) input.onchange=preview;
  button.onclick=download;
  dialog.querySelector('[data-close]').onclick=()=>dialog.close();
  dialog.onclose=()=>{
    seq++; inspection?.abort(); transfer?.abort(); inspection=null; transfer=null; fingerprint=null;
    if(opener?.isConnected) opener.focus();
  };
  async function open(id,trigger) {
    folder=id; opener=trigger;
    for(const f of dialog.querySelectorAll('input')) { f.checked=false; f.disabled=false; }
    $('#packet-folder').textContent=''; $('#packet-counts').textContent=''; status.textContent='';
    dialog.showModal(); await preview();
  }
  window.studyPacket={open};
})();
