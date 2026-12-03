(() => {
  const base='/api/rehearsals', pane=$('#rehearsal-pane');
  const scopes={all:'全部正常卡片',due:'已经到期',lapsed:'曾经答错',repeat:'上轮错题'};
  let current=null, shown=false, latestPreview=0, latestRead=0, latestHistory=0, courseRequest=0, creation=null;
  pane.innerHTML=`<article class="panel" id="round-builder"><div class="panel-head"><h2>考前自测</h2></div>
    <p class="muted">按课程和知识点抽取一轮卡片。自测结果单独保存，原卡的下次复习日期保持不变。</p>
    <form id="round-form" class="lab-form"><div class="lab-fields">
    <label>课程<select name="course"><option value="">全部课程</option></select></label>
    <label>知识点<select name="point" disabled><option value="">全部知识点</option></select></label>
    <label>卡片范围<select name="scope"><option value="all">全部正常卡片</option><option value="due">已经到期</option><option value="lapsed">曾经答错</option></select></label>
    <label>选题顺序<select name="ordering"><option value="lapses">答错较多优先</option><option value="due">到期较早优先</option><option value="oldest">较久未复习优先</option></select></label>
    <label>最多几张<input id="round-limit" name="limit" type="number" min="1" max="50" value="10" required></label></div>
    <div id="round-preview" class="muted" aria-live="polite"></div><button type="submit" class="button" disabled>开始这轮自测</button></form></article>
    <article id="round-current" class="panel hidden" aria-live="polite"></article>
    <article class="panel"><div class="panel-head"><h2>自测记录</h2></div><div id="round-history" class="recent"></div></article>`;
  const form=$('#round-form'), fields=form.elements, startButton=form.querySelector('[type=submit]');
  const h=escapeHtml;
  function criteria() {
    return {course_id:Number(fields.course.value)||null,point_id:Number(fields.point.value)||null,scope:fields.scope.value,
      ordering:fields.ordering.value,limit:Number(fields.limit.value)};
  }
  function remember() {
    if(window.studyReady && state.view==='review' && location.hash==='#review') {
      history.replaceState({...history.state,viewContext:window.reviewPage.captureViewState()},'');
    }
  }
  function scheduled() {
    pane.classList.add('hidden'); $('#scheduled-pane').classList.remove('hidden');
    $('#scheduled-tab').setAttribute('aria-pressed','true'); $('#rehearsal-tab').setAttribute('aria-pressed','false');
    remember();
  }
  async function enter() {
    $('#scheduled-pane').classList.add('hidden'); pane.classList.remove('hidden');
    $('#scheduled-tab').setAttribute('aria-pressed','false'); $('#rehearsal-tab').setAttribute('aria-pressed','true');
    if(fields.course.options.length===1) for(const c of state.courses || []) fields.course.add(new Option(c.course_name,c.course_id));
    await Promise.all([preview(),historyList(),current ? read(current.id) : null]);
  }
  async function points(id) {
    const req=++courseRequest;
    fields.point.replaceChildren(new Option('全部知识点','')); fields.point.disabled=true;
    if(!id) return;
    const rows=await api('/api/knowledge-points?course_id='+Number(id));
    if(req!==courseRequest) return;
    for(const row of rows) fields.point.add(new Option(row.point_name,row.point_id));
    fields.point.disabled=false;
  }
  async function preview() {
    const req=++latestPreview;
    creation=null; startButton.disabled=true;
    if(!form.checkValidity()) { $('#round-preview').textContent='请填写 1 至 50 张。'; return; }
    const result=await post(base+'/preview',criteria());
    if(req!==latestPreview) return;
    $('#round-preview').textContent=result.eligible ? `共匹配 ${result.eligible} 张，本轮取 ${result.selected} 张。`
      : '当前范围没有可用卡片。可以换一个范围，或从会话原文创建复习卡。';
    startButton.disabled=!result.selected; remember();
  }
  async function historyList() {
    const req=++latestHistory, rows=await api(base);
    if(req!==latestHistory) return;
    const host=$('#round-history');
    host.innerHTML=rows.map(r=>`<button type="button" class="recent-item" data-session="${h(r.id)}">
      <span><strong>${h(r.course_name || '全部课程')} · ${h(r.point_name || scopes[r.scope])}</strong>
      <small>${h(r.created_at)} UTC · 已处理 ${r.done}/${r.total} 张 · 答错 ${r.wrong} 张</small></span>
      <span class="pill">${r.finished_at ? '看结果' : '继续'} →</span></button>`).join('') || '<p class="muted">尚无自测记录。</p>';
    for(const b of host.querySelectorAll('button')) b.onclick=run(() => read(b.dataset.session,true));
  }
  async function read(id,focus=false) {
    const req=++latestRead;
    let saved;
    try { saved=await api(base+'/'+id); }
    catch(error) {
      if (error.status===404 && req===latestRead) { reset(); await enter(); }
      throw error;
    }
    if(req!==latestRead) return;
    render(saved,focus);
  }
  function render(round,focus=false) {
    if(current?.id!==round.id || current?.current?.position!==round.current?.position) shown=false;
    current=round; const card=round.current, host=$('#round-current');
    host.classList.remove('hidden'); $('#round-builder').classList.add('hidden');
    host.innerHTML=`<div class="panel-head"><div><p class="eyebrow">${h(round.course || '全部课程')} · ${h(round.point || scopes[round.scope])}</p>
      <h2 tabindex="-1">${card ? '第 '+card.position+' / '+round.total+' 张' : (round.stopped?'已提前结束':'本轮自测完成')}</h2></div>
      <button type="button" class="text-button" data-builder>${card?'稍后继续':'另选范围'}</button></div>
      ${card ? `<h3 class="round-question">${h(card.question)}</h3><p class="muted">${h(card.course_name)} · ${h(card.title)}
      <button type="button" class="text-button" data-source>查看原消息</button></p>
      <button type="button" class="button" data-flip>显示参考答案</button><div class="round-answer hidden"></div>
      <div class="lab-inline" data-answers hidden><button type="button" class="button" data-mark="correct">答对</button><button type="button" class="small-button" data-mark="wrong">答错</button></div>
      <div class="lab-inline round-secondary"><button type="button" class="text-button" data-mark="skip">跳过本题</button>
      <button type="button" class="text-button" data-end>提前结束</button></div>` :
      `<p>答对 ${round.counts.correct} 张，答错 ${round.counts.wrong} 张，跳过 ${round.counts.skip} 张。
      ${round.counts.unavailable?'另有 '+round.counts.unavailable+' 张卡片已不可用。':''}${round.counts.pending?'还有 '+round.counts.pending+' 张未作答。':''}</p>
      ${round.counts.wrong ? '<button type="button" class="button" data-repeat>只重练这轮错题</button>' : ''}`}`;
    host.querySelector('[data-builder]').onclick=run(async () => {
      latestRead++; current=null; shown=false; host.classList.add('hidden'); $('#round-builder').classList.remove('hidden');
      fields.course.focus(); await Promise.all([preview(),historyList()]);
    });
    if(card) {
      const flip=() => {
        shown=true; host.querySelector('[data-flip]').classList.add('hidden');
        const answer=host.querySelector('.round-answer'); answer.classList.remove('hidden'); StudyRender.render(answer,card.answer);
        host.querySelector('[data-answers]').hidden=false; remember();
      };
      host.querySelector('[data-flip]').onclick=() => {flip();host.querySelector('[data-mark=correct]').focus();};
      if(shown) flip();
      host.querySelector('[data-source]').onclick=run(() => openLibraryMessage(card.conversation_id,card.message_id));
      for(const b of host.querySelectorAll('[data-mark]')) b.onclick=run(async () => {
        for(const other of host.querySelectorAll('button')) other.disabled=true;
        try {
          const result=await post(base+'/'+round.id+'/mark',{position:card.position,outcome:b.dataset.mark});
          if(current?.id===round.id) render(result,true);
          await historyList();
        } catch(error) {
          if(error.status===409 && current?.id===round.id) await read(round.id,true);
          throw error;
        } finally {for(const other of host.querySelectorAll('button')) other.disabled=false;}
      });
      host.querySelector('[data-end]').onclick=run(async () => {
        if(!confirm('结束本轮并保留已有结果？选“取消”可继续作答。')) return;
        render(await post(base+'/'+round.id+'/finish'),true); await historyList();
      });
    } else if(round.counts.wrong) {
      host.querySelector('[data-repeat]').onclick=run(e => begin({scope:'repeat',repeat_round:round.id,limit:50},e.currentTarget));
    }
    remember(); if(focus) host.querySelector('h2').focus();
  }
  async function begin(spec,button) {
    if(!creation || creation.spec!==JSON.stringify(spec)) creation={spec:JSON.stringify(spec),key:crypto.randomUUID()};
    button.disabled=true;
    try {
      const saved=await post(base,{...spec,request_id:creation.key});
      creation=null; latestRead++; render(saved,true); await historyList();
    } finally {button.disabled=false;}
  }
  form.onsubmit=run(event=>{event.preventDefault();return begin(criteria(),startButton);});
  fields.course.onchange=run(async ()=>{await points(fields.course.value);await preview();});
  for(const field of [fields.point,fields.scope,fields.ordering,fields.limit]) field.onchange=run(preview);
  $('#rehearsal-tab').onclick=run(enter); $('#scheduled-tab').onclick=scheduled;
  function snapshot() {
    if(pane.classList.contains('hidden')) return null;
    return {criteria:criteria(),id:current?.id,position:current?.current?.position,shown};
  }
  async function restore(saved) {
    current=null; shown=false; $('#round-current').classList.add('hidden'); $('#round-builder').classList.remove('hidden');
    await enter();
    const s=saved.criteria;
    if(s) {
      fields.course.value=s.course_id || ''; await points(fields.course.value); fields.point.value=s.point_id || '';
      fields.scope.value=s.scope; fields.ordering.value=s.ordering; fields.limit.value=s.limit; await preview();
    }
    if(saved.id) {
      await read(saved.id);
      if(saved.shown && current?.current?.position===saved.position) {
        shown=true; render(current); pane.querySelector('[data-source]')?.focus({preventScroll:true});
      }
    }
  }
  function reset() {
    latestRead++; latestHistory++; latestPreview++; courseRequest++;
    current=null; shown=false; creation=null; form.reset();
    fields.course.replaceChildren(new Option('全部课程','')); fields.point.replaceChildren(new Option('全部知识点','')); fields.point.disabled=true;
    $('#round-current').replaceChildren(); $('#round-current').classList.add('hidden'); $('#round-builder').classList.remove('hidden');
    $('#round-history').replaceChildren(); scheduled();
  }
  window.rehearsal={scheduled,snapshot,restore,reset};
})();
