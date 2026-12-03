// Large threads expose one generation at a time, plus a search across all questions.
export async function browseTree(host, root, readTurn, current, initial={}) {
  host.innerHTML=`<h3 tabindex="-1">问答分支</h3>
    <form class="ss-search qa-outline-search"><label>在本次问答中查找问题
      <input type="search" maxlength="160" placeholder="输入问题里的词"></label>
      <button class="small-button" type="submit">查找</button></form>
    <div class="ss-tools" data-tree-trail></div><p class="field-hint" role="status"></p>
    <ul class="history-items qa-outline-list" aria-label="分支中的问题"></ul>
    <div class="ss-pages"><button type="button" class="text-button" data-prev>上一页</button>
      <span data-page></span><button type="button" class="text-button" data-next>下一页</button></div>`;
  const find=q=>host.querySelector(q), input=find('input'), status=find('[role=status]');
  const trail=find('[data-tree-trail]'), list=find('ul'), prev=find('[data-prev]'), next=find('[data-next]');
  let focus=initial.focusId && initial.focusKey ? {turn_id:initial.focusId,turn_key:initial.focusKey} : null;
  let query='',offset=Number.isSafeInteger(initial.offset) && initial.offset>=0 ? initial.offset : 0,seq=0,returnSearch=null;
  function button(label, action) {
    const b=document.createElement('button');
    b.type='button';b.className='text-button';b.textContent=label;b.onclick=run(action);
    return b;
  }
  function reader(node) {
    const b=button(node.question,()=>readTurn(node.turn_id,node.turn_key));
    b.dataset.turn=node.turn_id;b.setAttribute('aria-controls','qa-history-answer');
    return b;
  }
  async function drill(node) {
    if (query) returnSearch={query,offset};
    focus=node;query='';input.value='';offset=0;
    await load(true);
  }
  async function load(moveFocus=false) {
    const version=++seq;
    const params=new URLSearchParams({turn_key:root.key,q:query,offset,limit:20});
    if (focus) {params.set('focus',focus.turn_id);params.set('focus_key',focus.turn_key);}
    list.inert=true;trail.inert=true;prev.disabled=next.disabled=true;
    status.textContent='正在读取问答分支…';
    let data;
    try {data=await api(`/api/study/threads/${root.id}/browse?${params}`);}
    catch (error) {
      if (!current() || seq!==version) return;
      status.textContent=error.message;list.replaceChildren();trail.replaceChildren();find('[data-page]').textContent='';
      return;
    }
    if (!current() || seq!==version) return;
    if (data.total && offset>=data.total) {offset=Math.floor((data.total-1)/20)*20;return load(moveFocus);}
    trail.inert=list.inert=false;trail.replaceChildren();list.replaceChildren();
    if (returnSearch && !query) trail.append(button('返回查找结果',async()=>{
      ({query,offset}=returnSearch);returnSearch=null;focus=null;input.value=query;await load(true);
    }));
    if (query) {
      trail.append(button('返回首问',async()=>{returnSearch=null;await drill(null);}));
      status.textContent=`本次问答中有 ${data.total} 个匹配问题。`;
    } else {
      if (data.parent) {
        trail.append(button('上一级问题',()=>drill(data.parent)));
        if (data.parent.turn_id!==root.id) trail.append(button('返回首问',()=>drill(null)));
      }
      const name=document.createElement('span');name.textContent=data.parent?'当前问题':'首问';
      trail.append(name,reader(data.focus));
      status.textContent=`共 ${root.total} 轮问答，当前问题有 ${data.total} 个直接追问。`;
    }
    for (const node of data.items) {
      const li=document.createElement('li');
      li.append(reader(node));
      if (query && node.parent_question) {
        const context=document.createElement('small');context.textContent='上一级 · '+node.parent_question;li.append(context);
      }
      if (node.children || query) {
        const sub=button(node.children?`查看 ${node.children} 个直接追问`:'查看分支位置',()=>drill(node));
        sub.dataset.drill=node.turn_id;
        sub.setAttribute('aria-label',`${sub.textContent} · ${node.question}`);li.append(sub);
      }
      list.append(li);
    }
    if (!data.items.length) {
      const empty=document.createElement('li');empty.className='muted';
      empty.textContent=query?'可换一个词重新查找。':'可以打开当前回答，从这里继续追问。';list.append(empty);
    }
    prev.disabled=offset===0;next.disabled=offset+data.items.length>=data.total;
    find('[data-page]').textContent=data.total?`${offset+1}–${offset+data.items.length} / ${data.total}`:'';
    if (moveFocus) find('h3').focus();
  }
  find('form').onsubmit=run(async e=>{
    e.preventDefault();query=input.value.trim();focus=null;offset=0;returnSearch=null;await load();
  });
  input.onkeydown=run(async e=>{
    if (e.key==='Escape' && (query || input.value)) {
      e.preventDefault();query=input.value='';offset=0;returnSearch=null;await load();
    }
  });
  prev.onclick=run(async()=>{offset=Math.max(0,offset-20);await load(true);});
  next.onclick=run(async()=>{offset+=20;await load(true);});
  list.onkeydown=e=>{
    if (!e.target.matches('[data-turn]')) return;
    const buttons=[...list.querySelectorAll('[data-turn]')],index=buttons.indexOf(e.target);
    const to={ArrowUp:Math.max(0,index-1),ArrowDown:Math.min(buttons.length-1,index+1),Home:0,End:buttons.length-1}[e.key];
    if (to===undefined) return;
    e.preventDefault();buttons[to].focus();
  };
  await load();
  return {capture:()=>({focusId:focus?.turn_id,focusKey:focus?.turn_key,offset,searching:Boolean(query)})};
}
