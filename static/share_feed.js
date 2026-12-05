// A group feed refreshes by revision. Reading, selections and private drafts survive background checks.
(() => {
  function create(panel, onReplace) {
    const box = panel.querySelector('#ss-feed'), status = panel.querySelector('[data-sync]');
    const updates = panel.querySelector('[data-updates]'), query = panel.querySelector('#ss-feed-query');
    let group = null, revision = null, scope = '', offset = 0, request = 0, timer, failures = 0;
    const path = () => '/api/study/groups/'+group.membership_id;
    const groupQuery = () => new URLSearchParams({membership_key:group.membership_key});
    const visible = () => group && state.view === 'group' && !document.hidden;
    const dateLabel = value => {
      const t = new Date(value.replace(' ','T')+'Z');
      return Number.isNaN(t.valueOf()) ? value : t.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
    };
    function delayCheck() {
      clearTimeout(timer);
      if (visible()) timer=setTimeout(check, Math.min(45000, 5000 * 2**Math.min(4,failures)));
    }
    function unreachable(error) {
      failures++;
      if ([403,404].includes(error.status) || error.detail?.code==='GROUP_CHANGED') {
        revision=null; scope=''; box.textContent='无法访问这个小组';
        status.textContent='请刷新小组列表'; updates.hidden=true;
      } else {
        status.textContent=revision == null ? '无法连接小组服务' : '连接已中断，显示的是上次加载的内容';
        updates.hidden=false; updates.textContent='重新连接';
      }
    }
    async function check() {
      if (!visible()) return;
      const current=request;
      try {
        const data=await api(path()+'/activity?'+groupQuery());
        if (current!==request || !visible()) return;
        failures=0;
        if ((data.revision_key ?? data.revision) !== revision) {
          if (revision == null) {await load(); return;}
          status.textContent='小组有更新'; updates.textContent='查看最新'; updates.hidden=false;
        } else {status.textContent='已是最新'; updates.hidden=true;}
      } catch (e) {if(current===request && visible()) unreachable(e);}
      if (current===request) delayCheck();
    }
    function render(data) {
      const cards=data.items.map(item => `<article class="ss-feed-card" data-entry="${item.entry_id}">
        <div class="ss-feed-meta"><b>${escapeHtml(item.alias)}</b><small class="muted">${item.updated_at ? '更新于 ' : ''}${escapeHtml(dateLabel(item.updated_at || item.created_at))}${item.version>1 ? ` · 第 ${item.version} 版` : ''}</small>
        ${item.mine ? '<div class="ss-feed-actions"><button type="button" class="text-button" data-edit>替换</button><button type="button" class="text-button" data-withdraw>撤回</button></div>' : ''}</div>
        <p>${escapeHtml(item.content)}</p></article>`).join('');
      box.innerHTML=`<small class="muted">成员 ${data.members} · 共 ${data.total} 条</small>${cards || '<p class="muted">没有找到分享的内容</p>'}
        <div class="ss-pages"><span>${data.total ? `${offset+1}–${offset+data.items.length} / ${data.total}` : ''}</span><button type="button" class="text-button" data-prev ${offset ? '' : 'disabled'}>上一页</button><button type="button" class="text-button" data-next ${offset+20 < data.total ? '' : 'disabled'}>下一页</button></div>`;
      box.querySelector('[data-prev]').onclick=run(async()=>{offset=Math.max(0,offset-20);await load();});
      box.querySelector('[data-next]').onclick=run(async()=>{offset+=20;await load();});
      box.querySelectorAll('[data-entry]').forEach((element,i)=>{
        const item=data.items[i], edit=element.querySelector('[data-edit]'), remove=element.querySelector('[data-withdraw]');
        if (!edit) return;
        edit.onclick=()=>onReplace(item);
        remove.onclick=run(async()=>{
          if(!confirm('从小组撤回这条分享？个人库中的原文会保留。')) return;
          remove.disabled=true;
          try {
            const result=await post(`${path()}/entries/${item.entry_id}/withdraw?${groupQuery()}`,{version:item.version,entry_key:item.entry_key});
            await load(); toast(result.removed ? '已撤回' : '这条分享已撤回');
          } catch (e) {
            if(e.status===409) await load();
            throw e;
          } finally {remove.disabled=false;}
        });
      });
    }
    async function load() {
      const current=++request;
      clearTimeout(timer);
      panel.hidden=!group;
      if(!group) {box.replaceChildren(); status.textContent=''; updates.hidden=true; return;}
      const selection=JSON.stringify([group.membership_key,query.value.trim(),offset]);
      if (scope!==selection) {box.textContent='加载中…'; revision=null;}
      status.textContent='正在刷新…'; updates.disabled=true;
      try {
        const params=groupQuery();params.set('q',query.value.trim());params.set('offset',offset);
        const data=await api(path()+'/entries?'+params);
        if (current!==request) return;
        if (data.total<=offset && offset>0) {offset=Math.floor(Math.max(0,data.total-1)/20)*20;await load();return;}
        const nextRevision=data.revision_key ?? data.revision;
        if (scope!==selection || revision!==nextRevision) render(data);
        revision=nextRevision; scope=selection;failures=0;
        status.textContent='已是最新';updates.hidden=true;
      } catch (e) {if(current===request) unreachable(e);}
      finally {if(current===request) {updates.disabled=false;delayCheck();}}
    }
    async function setGroup(member) {
      if(group?.membership_key!==member?.membership_key) {offset=0;revision=null;scope='';query.value='';}
      group=member;
      await load();
    }
    const search=async()=>{offset=0;await load();};
    panel.querySelector('#ss-feed-search').onclick=run(search);
    query.onkeydown=run(async e=>{if(e.key==='Enter'&&!e.isComposing) await search();});
    updates.onclick=run(load);
    document.addEventListener('visibilitychange',()=>{
      clearTimeout(timer);
      if(visible()) delayCheck();
    });
    return {load,setGroup};
  }
  window.shareFeed={create};
})();
