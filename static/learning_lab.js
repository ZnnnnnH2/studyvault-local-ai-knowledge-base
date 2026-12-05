(() => {
  const root = '/api/learning';
  const esc = escapeHtml;
  const verdicts = {A: '回答 A 正确', B: '回答 B 正确', both: '两个都正确', neither: '两个都有误', unsure: '无法判断'};
  const selected = new Map();
  const publicExercises = [
    {point: '事务与并发', kind: 'paper', title: 'MIT 6.830 · 2008 秋 Quiz II 第 3 题考点改编',
     url: 'https://ocw.mit.edu/courses/6-830-database-systems-fall-2010/9d9aaba7f4cfcf0607dc8893b7a839c3_MIT6_830F10_quiz02.pdf#page=3',
     question: '在两阶段提交中，某参与者已投赞成票，协调者随即失联。参与者凭什么决定提交或回滚？请说明日志在恢复时起什么作用。'},
    {point: '索引与查询优化', kind: 'web', title: 'MIT 6.830 · Problem Set 2 第 4–5 题考点改编',
     url: 'https://ocw.mit.edu/courses/6-830-database-systems-fall-2010/6d3a4043e4829ea675774c98e743ea43_MIT6_830F10_ps2.pdf#page=4',
     question: '一张大表已有 B+ 树索引，但查询仍选择全表扫描。结合命中行数、数据页分布和聚簇方式，比较两种计划的 I/O 代价。'}
  ];
  let offset = 0, answerRequest = 0, prepRequest = 0, analyticsRequest = 0;
  let editingPlan = null, availability = {};
  let chartEvidence = null, evidenceRequest = 0, currentComparison = null;
  let groupOffset = 0, groupRequest = 0, activeGroup = null, comparisonRequest = 0;
  const isoDay = day => [day.getFullYear(), String(day.getMonth() + 1).padStart(2, '0'), String(day.getDate()).padStart(2, '0')].join('-');
  const courseOptions = courses => courses.map(c => `<option value="${c.course_id}">${esc(c.course_name)}</option>`).join('');
  const listen = (selector, type, action) => $(selector).addEventListener(type, run(action));

  function download(name, content) {
    const url = URL.createObjectURL(new Blob([content], {type: 'text/markdown;charset=utf-8'}));
    const a = document.createElement('a');
    a.href = url; a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }
  function jumpButtons(container) {
    for (const el of container.querySelectorAll('[data-jump]')) {
      el.onclick = run(() => openLibraryMessage(el.dataset.jump, el.dataset.mid));
    }
  }
  function original(cid, mid, label = '查看原文') {
    return `<button class="text-button" type="button" data-jump="${Number(cid)}" data-mid="${Number(mid)}">${esc(label)}</button>`;
  }
  async function analytics(saved) {
    const host = $('#learning-analytics');
    if (!host.children.length) {
      host.innerHTML = `<article class="panel lab-panel"><div class="panel-head"><h2>回答分布</h2>
        <div class="lab-inline"><label>课程 <select id="analytics-course"><option value="">全部课程</option></select></label>
        <label>模型 <select id="analytics-model"><option value="">全部模型</option></select></label>
        <label>月份 <input type="month" id="analytics-month"></label></div></div><div id="answer-bars" class="lab-charts"></div>
        <div id="chart-evidence" class="hidden"></div></article>
        <article class="panel lab-panel"><div class="panel-head"><h2>学习周报</h2><div class="lab-inline">
        <label>周报日期 <input id="analytics-week" type="date" value="${isoDay(new Date())}"></label>
        <button class="small-button" id="download-week">导出周报</button></div></div><div id="week-body" aria-live="polite"></div></article>`;
      $('#analytics-course').insertAdjacentHTML('beforeend', courseOptions(state.courses || []));
      for (const field of ['course','model','month','week']) listen('#analytics-' + field,'change',() => reloadAnalytics());
    }
    if (saved) {
      for (const name of ['course','month','week']) $('#analytics-'+name).value = saved[name] || '';
      const model = $('#analytics-model');
      if (saved.model && ![...model.options].some(o => o.value === saved.model)) model.add(new Option('',saved.model));
      model.value = saved.model || '';
    }
    const request = analyticsRequest + 1;
    if(saved?.calendar) await window.studyCalendar?.open(saved.calendar);
    else if(saved?.lab) await window.databaseLab?.open(saved.lab);
    else if(saved) window.databaseLab?.learning();
    await reloadAnalytics();
    if (saved?.evidence && request === analyticsRequest && state.view === 'stats') await showChartEvidence(saved.evidence);
  }
  function chartFilters() {
    const filters = new URLSearchParams();
    for (const [name, id] of [['course_id','course'], ['month','month']]) {
      const value = $('#analytics-' + id).value;
      if (value) filters.set(name, value);
    }
    const model=$('#analytics-model').value;
    if(model === 'missing') filters.set('missing_model','true');
    if(model.startsWith('named:')) filters.set('model_name',model.slice(6));
    return filters;
  }
  async function reloadAnalytics() {
    const seq = ++analyticsRequest, filters=chartFilters(), model=$('#analytics-model').value;
    if ($('#analytics-week').value) filters.set('week',$('#analytics-week').value);
    chartEvidence=null; evidenceRequest++;
    $('#chart-evidence').classList.add('hidden'); $('#download-week').disabled=true;
    const data = await api(root + '/analytics?' + filters);
    if (seq !== analyticsRequest) return;
    const names=data.models.map(m => [m === null ? 'missing' : 'named:'+m,m ?? '未记录模型']);
    if(model && !names.some(([v])=>v===model)) names.push([model,(model==='missing'?'未记录模型':model.slice(6))+'（无回答）']);
    $('#analytics-model').innerHTML='<option value="">全部模型</option>'+names.map(([v,n])=>`<option value="${esc(v)}">${esc(n)}</option>`).join('');
    $('#analytics-model').value=model;
    $('#answer-bars').innerHTML = [['course','按课程'],['model','按模型'],['month','按月']].map(([key, label]) => {
      const items = data.groups[key];
      const max = Math.max(1, ...items.map(i => i.count));
      return `<section><h3>${label}</h3>${items.length ? items.map((item,i) => `<button type="button" class="lab-bar" data-dimension="${key}" data-bucket="${i}" aria-label="查看${esc(item.label)}的 ${item.count} 条回答"><span>${esc(item.label)}</span><b>${item.count}</b><meter aria-hidden="true" min="0" max="${max}" value="${item.count}"></meter></button>`).join('') : '<p class="muted">暂无回答</p>'}</section>`;
    }).join('');
    for(const b of $$('#answer-bars button')) b.onclick=run(async () => {
      const dim=b.dataset.dimension, item=data.groups[dim][Number(b.dataset.bucket)], params=chartFilters();
      if(dim==='course') params.set('course_id',item.key);
      if(dim==='model') params.set(item.key === null ? 'missing_model' : 'model_name',item.key ?? 'true');
      if(dim==='month') params.set(item.key === null ? 'missing_date' : 'month',item.key ?? 'true');
      await showChartEvidence({query:params.toString(),label:item.label,offset:0});
      $('#chart-evidence h3').focus();
    });
    const w = data.week;
    const summary = `新增会话 ${w.conversations} 个，新增批注和笔记 ${w.notes} 条，复习 ${w.reviews} 次${w.reviews ? '，答对 ' + w.correct + ' 次（' + Math.round(100*w.correct/w.reviews) + '%）' : ''}`;
    const course = $('#analytics-course').selectedOptions[0].textContent;
    const last=data.previous_week;
    const change = value => value===0 ? '持平' : (value>0?'增加 ':'减少 ')+Math.abs(value);
    const comparison=last ? `与上周相比，复习次数${change(w.reviews-last.reviews)}，新增批注和笔记${change(w.notes-last.notes)}` : '';
    $('#week-body').innerHTML = `<p class="lab-range">${w.start} 至 ${w.end} · ${esc(course)}</p><p>${summary}</p><p class="muted">${comparison}</p>
      ${w.mistakes.length ? '<h3>本周答错的题</h3>'+w.mistakes.map(m=>`<p class="weekly-question">${original(m.conversation_id,m.message_id,m.question)}<span>答错 ${m.wrong} 次</span></p>`).join('') : ''}`;
    jumpButtons($('#week-body'));
    const daily=w.days.map(d=>`- ${d.day}　复习 ${d.reviews} 次，答对 ${d.correct} 次`).join('\n');
    const wrong=w.mistakes.map(m=>`- ${m.question}（答错 ${m.wrong} 次）`).join('\n');
    $('#download-week').disabled=false;
    $('#download-week').onclick = () => download(`StudyVault-周报-${w.start}.md`, `# 学习周报\n\n${course} · ${w.start} 至 ${w.end}\n\n${summary}\n\n${comparison}\n${daily?'\n## 每日记录\n\n'+daily+'\n':''}${wrong?'\n## 本周答错的题\n\n'+wrong+'\n':''}`);
  }
  async function showChartEvidence(selection) {
    const seq=++evidenceRequest, params=new URLSearchParams(selection.query);
    params.set('offset',selection.offset); params.set('limit',15);
    const data=await api(root+'/analytics/messages?'+params);
    if(seq!==evidenceRequest) return;
    chartEvidence=selection;
    const el=$('#chart-evidence');
    el.classList.remove('hidden');
    el.innerHTML=`<div class="panel-head"><h3 tabindex="-1">${esc(selection.label)} · ${data.total} 条回答</h3><button class="text-button" type="button" data-hide>收起明细</button></div>
      ${data.items.map(m=>`<div class="chart-evidence-row">${original(m.conversation_id,m.message_id,m.title)}
      <small>${esc(m.course_name)} · ${esc(m.model_name ?? '未记录模型')}</small><p>${esc(m.excerpt)}</p></div>`).join('') || '<p>没有回答</p>'}
      <div class="pagination"><button type="button" class="small-button" data-prev ${data.offset===0?'disabled':''}>上一页</button><span>${data.total ? data.offset+1 : 0}–${Math.min(data.offset+data.limit,data.total)} / ${data.total}</span><button type="button" class="small-button" data-next ${data.offset+data.limit>=data.total?'disabled':''}>下一页</button></div>`;
    jumpButtons(el);
    el.querySelector('[data-hide]').onclick=() => { chartEvidence=null; el.classList.add('hidden'); $('#answer-bars button')?.focus(); };
    el.querySelector('[data-prev]').onclick=run(()=>showChartEvidence({...selection,offset:Math.max(0,data.offset-data.limit)}));
    el.querySelector('[data-next]').onclick=run(()=>showChartEvidence({...selection,offset:data.offset+data.limit}));
  }

  async function compare() {
    const host = $('#compare');
    if (!host.children.length) {
      host.innerHTML = `<article class="panel lab-panel" id="compare-builder"><h2>选择同一道题的两个回答</h2>
        <form id="answer-search" class="lab-inline"><label>搜索问题 <input id="answer-query" maxlength="200" placeholder="例如：外键"></label><button class="small-button">搜索</button><button type="button" class="text-button" id="compare-example">载入课堂示例</button></form>
        <div id="question-groups"></div><div id="answer-group-selection"></div>
        <div id="answer-options" class="lab-options" aria-live="polite"></div><div class="pagination"><button id="answer-prev" class="small-button">上一页</button><button id="answer-next" class="small-button">下一页</button></div>
        <div id="answer-picked"></div><form id="compare-start" class="lab-form"><label>对比题目<input id="compare-question" maxlength="2000" required></label>
        <label class="lab-check"><input type="checkbox" id="compare-confirm">我确认两个回答对应同一道题</label>
        <button class="button" id="compare-begin" disabled>开始对比</button></form></article>
        <div id="compare-reading" aria-live="polite"></div><article class="panel lab-panel"><h2>对比记录</h2><div id="compare-history"></div></article>`;
      listen('#answer-search','submit',async event => {
        event.preventDefault(); activeGroup = null; groupOffset = 0; offset = 0;
        await Promise.all([searchAnswers(), questionGroups()]);
      });
      listen('#compare-example','click', openExample);
      listen('#answer-prev','click',async () => { offset = Math.max(0, offset - 30); await searchAnswers(); });
      listen('#answer-next','click',async () => { offset += 30; await searchAnswers(); });
      listen('#compare-start','submit',async e => {
        e.preventDefault();
        $('#compare-begin').disabled = true;
        try {
          const result = await post(root + '/comparisons', {answer_ids: [...selected.keys()], question: $('#compare-question').value,
            confirm_same_question: $('#compare-confirm').checked});
          await showComparison(result); await compareHistory();
        } finally { $('#compare-begin').disabled = selected.size !== 2; }
      });
    }
    await Promise.all([searchAnswers(), compareHistory(), questionGroups()]);
  }
  async function questionGroups() {
    const seq = ++groupRequest;
    const result = await api(root + '/answer-groups?' + new URLSearchParams({q:$('#answer-query').value,offset:groupOffset}));
    if (seq !== groupRequest) return;
    const host = $('#question-groups');
    if (!result.items.length && !groupOffset) { host.replaceChildren(); return; }
    host.innerHTML = '<h3>有多个回答的问题</h3><div class="lab-chips"></div>';
    for (const item of result.items) {
      const button = document.createElement('button');
      button.type='button'; button.className='small-button'; button.textContent=item.prompt+' · '+item.count+' 个回答';
      button.onclick=run(async () => { activeGroup=item; offset=0; await searchAnswers(); });
      host.lastElementChild.append(button);
    }
    for (const [label, step, enabled] of [['上一组问题',-6,groupOffset>0], ['下一组问题',6,result.more]]) {
      if (!enabled) continue;
      const button = document.createElement('button');
      button.type='button'; button.className='text-button'; button.textContent=label;
      button.onclick=run(async () => { groupOffset+=step; await questionGroups(); });
      host.append(button);
    }
  }
  function picked() {
    $('#answer-picked').innerHTML = [...selected].map(([id, a]) => `<button type="button" class="small-button" data-unpick="${id}" aria-label="移除选中的回答">× ${esc(a.excerpt.slice(0, 24))}</button>`).join(' ');
    for (const button of $$('#answer-picked button')) button.onclick = () => {
      selected.delete(Number(button.dataset.unpick));
      const input = $('#answer-options input[value="' + button.dataset.unpick + '"]');
      if (input) input.checked = false;
      picked();
    };
    $('#compare-begin').disabled = selected.size !== 2;
  }
  async function searchAnswers() {
    const seq = ++answerRequest;
    const params = new URLSearchParams({q: $('#answer-query').value, offset});
    if (activeGroup) params.set('group',activeGroup.group);
    const data = await api(root + '/answers?' + params);
    if (seq !== answerRequest) return;
    const selection = $('#answer-group-selection');
    selection.innerHTML = activeGroup ? `<p>已选问题 · ${esc(activeGroup.prompt)} <button type="button" class="text-button" data-clear-group>查看全部回答</button>
      ${offset===0 && !data.more && data.items.length===2 ? '<button type="button" class="small-button" data-pick-pair>选择这两个回答</button>' : ''}</p>` : '';
    const clear = selection.querySelector('[data-clear-group]'), pair = selection.querySelector('[data-pick-pair]');
    if(clear) clear.onclick=run(async () => { activeGroup=null; offset=0; await searchAnswers(); });
    if(pair) pair.onclick=() => {
      selected.clear(); for (const answer of data.items) selected.set(answer.id,answer);
      $('#compare-question').value=activeGroup.prompt; $('#compare-confirm').checked=false;
      for(const input of $$('#answer-options input')) input.checked=true;
      picked(); $('#compare-begin').focus();
    };
    $('#answer-options').innerHTML = data.items.map(a => `<label class="lab-option"><input type="checkbox" value="${a.id}" ${selected.has(a.id) ? 'checked' : ''}><span><strong>${esc(a.prompt)}</strong><small>${esc(a.excerpt)}</small></span></label>`).join('') || '<p class="muted">没有匹配的问题</p>';
    $$('#answer-options input').forEach((input, i) => input.onchange = () => {
      const a = data.items[i];
      if (input.checked && selected.size >= 2) { input.checked = false; toast('最多选择两个回答'); return; }
      if (input.checked) {
        if (!selected.size) $('#compare-question').value = a.prompt;
        selected.set(a.id, a);
      } else selected.delete(a.id);
      $('#compare-confirm').checked = false; picked();
    });
    $('#answer-prev').disabled = offset === 0; $('#answer-next').disabled = !data.more; picked();
  }
  async function compareHistory() {
    const history = await api(root + '/comparisons');
    $('#compare-history').innerHTML = history.map(h => `<button class="small-button" data-cmp="${h.comparison_id}"><strong>${esc(h.question)}</strong><small>${esc(h.created_at)} · ${h.verdict ? '已判断' : '未判断'}</small></button>`).join(' ') || '<p class="muted">还没有对比记录</p>';
    for (const b of $$('#compare-history button')) b.onclick = run(() => openComparison(b.dataset.cmp));
  }
  async function openComparison(id) {
    const seq = ++comparisonRequest, result = await api(root+'/comparisons/'+id);
    if (seq === comparisonRequest && state.view === 'compare') await showComparison(result);
  }
  async function showComparison(item) {
    comparisonRequest++;
    currentComparison=item.comparison_id;
    $('#compare-builder').classList.add('hidden');
    const host = $('#compare-reading');
    host.innerHTML = `<article class="panel lab-panel"><div class="panel-head"><h2>${esc(item.question)}</h2><button class="small-button" id="compare-another">另选回答</button></div>
      <div class="lab-pair">${['A','B'].map(side => `<section><h3>回答 ${side}</h3><div data-answer="${side}" tabindex="0"></div>
      ${item.verdict ? '' : `<button type="button" class="text-button" data-use-selection="${side}" disabled>引用选中文字</button>
      <details data-passages="${side}"><summary>从回答 ${side} 选择依据</summary><div></div></details>`}
      ${item.sources ? `<p class="lab-source">${esc(item.sources[side].platform_name)} · ${esc(item.sources[side].model_name || '未记录模型')} ${original(item.sources[side].conversation_id, item.sources[side].message_id)}</p>` : ''}</section>`).join('')}</div>
      ${item.verdict ? `<h3>判断结果 · ${esc(verdicts[item.verdict])}</h3><blockquote>回答 ${item.evidence_side} · ${esc(item.evidence_quote)}</blockquote>` :
      `<form id="verdict-form" class="lab-form"><label>判断<select name="verdict" required><option value="">请选择</option>${Object.entries(verdicts).map(([k,v]) => `<option value="${k}">${v}</option>`).join('')}</select></label>
      <label>依据来自<select name="side"><option>A</option><option>B</option></select></label><label>依据原文<textarea name="quote" required maxlength="2000" placeholder="摘录回答中的一句原文"></textarea></label>
      <button class="button">提交并显示来源</button></form>`}</article>`;
    for (const el of host.querySelectorAll('[data-answer]')) el.textContent = item.answers[el.dataset.answer];
    $('#compare-another').onclick = run(async () => {
      comparisonRequest++; currentComparison=null; host.replaceChildren(); $('#compare-builder').classList.remove('hidden');
      selected.clear(); $('#compare-question').value = ''; $('#compare-confirm').checked = false; await searchAnswers();
    });
    jumpButtons(host);
    if (!item.verdict) setupEvidence(host, item);
    if (!item.verdict) listen('#verdict-form', 'submit', async event => {
      event.preventDefault();
      const form = event.target;
      const button = form.querySelector('button'); button.disabled=true;
      try {
        const done = await post(root + '/comparisons/' + item.comparison_id + '/verdict',
          {verdict: form.elements.verdict.value, evidence_side: form.elements.side.value, evidence_quote: form.elements.quote.value});
        if (currentComparison===item.comparison_id) await showComparison(done);
        await compareHistory();
      } finally { button.disabled=false; }
    });
  }
  function setupEvidence(host, item) {
    const form=$('#verdict-form');
    function useQuote(side, quote) {
      if (!quote || quote.length>2000 || !item.answers[side].includes(quote)) return;
      form.elements.side.value=side; form.elements.quote.value=quote;
      form.elements.verdict.focus(); toast('已填入依据');
    }
    for (const details of host.querySelectorAll('[data-passages]')) {
      const side=details.dataset.passages, box=details.querySelector('div');
      details.ontoggle=() => {
        if(!details.open || box.children.length) return;
        const segments = new Intl.Segmenter('zh',{granularity:'sentence'}).segment(item.answers[side]);
        for (const {segment} of segments) {
          for (const part of segment.match(/.{1,1000}/gsu) || []) {
            const quote=part.trim(); if(!quote) continue;
            const b=document.createElement('button'); b.className='text-button'; b.type='button'; b.textContent=quote;
            b.onclick=() => useQuote(side,quote); box.append(b);
          }
        }
      };
    }
    const saveSelection=() => {
      const selection=window.getSelection();
      if(!selection?.rangeCount || selection.isCollapsed) return;
      const range=selection.getRangeAt(0), quote=range.toString().trim();
      for (const button of host.querySelectorAll('[data-use-selection]')) {
        const side=button.dataset.useSelection, body=host.querySelector('[data-answer="'+side+'"]');
        const valid=body.contains(range.startContainer) && body.contains(range.endContainer) && quote && quote.length<=2000;
        button.disabled=!valid;
        button.onclick=valid ? () => useQuote(side,quote) : null;
      }
    };
    host.onpointerup=saveSelection; host.onkeyup=saveSelection;
  }

  async function prep(saved) {
    const host = $('#prep');
    if (!host.children.length) {
      const courses = await api('/api/courses');
      const nextWeek = new Date(); nextWeek.setDate(nextWeek.getDate() + 7);
      host.innerHTML = `<div class="lab-inline lab-prep-nav"><label>课程 <select id="prep-course">${courseOptions(courses)}</select></label>
        <button class="small-button" id="plan-tab" aria-pressed="true">复习计划</button><button class="small-button" id="practice-tab" aria-pressed="false">薄弱考题</button></div>
        <div id="planning-pane"><article class="panel lab-panel"><div class="panel-head"><h2 id="plan-form-title">新建复习计划</h2>
        <label class="small-button lab-upload">导入计划 JSON<input type="file" id="plan-file" accept=".json,application/json"></label></div>
        <form id="plan-create" class="lab-form"><div class="lab-fields">
        <label>计划名称<input name="title" required maxlength="100" value="期末复习"></label>
        <label>开始日期<input type="date" name="start_date" required value="${isoDay(new Date())}"></label>
        <label>考试日期<input type="date" name="exam_date" required value="${isoDay(nextWeek)}"></label>
        <label>每天可用时间（分钟）<input type="number" min="5" max="720" name="daily_minutes" value="30" required></label></div>
        <details id="plan-exceptions"><summary>按日期调整可用时间</summary><div class="lab-inline"><label>日期<input type="date" id="override-day"></label>
        <label>可用时间（分钟）<input type="number" id="override-minutes" value="0" min="0" max="720"></label><button type="button" class="small-button" id="override-add">添加日期</button></div>
        <p class="muted">填 0 表示当天休息</p><div id="override-list" class="lab-chips"></div></details>
        <div><h3>从课程大纲添加章节</h3><div id="chapter-options" class="lab-chips"></div></div>
        <label>考试范围（每行一章）<textarea name="chapters" required maxlength="10000" rows="3" placeholder="例如：关系数据理论"></textarea></label>
        <div class="lab-inline"><button type="submit" class="button" id="plan-submit">生成复习计划</button><button type="button" id="plan-cancel" class="text-button hidden">取消编辑</button></div></form>
        <details><summary>导入文件格式</summary><pre>{"title":"期末复习","start_date":"2026-12-02","exam_date":"2026-12-16","daily_minutes":30,"chapters":["SQL","关系数据理论"]}</pre><p>导入的内容会填入上方表单，核对后再生成计划</p></details>
        </article><div id="exam-plans" aria-live="polite"></div></div>
        <div id="practice-pane" class="hidden"><article class="panel lab-panel"><h2>备考资料</h2><div id="public-exercises"></div>
        <form id="source-form" class="lab-form"><div class="lab-fields"><label>资料类型<select name="kind"><option value="paper">往年试题</option><option value="web">网络资料</option></select></label>
        <label>知识点<select name="point" required></select></label><label>出处<input name="source_title" maxlength="150" required placeholder="试卷年份或资料名称"></label></div>
        <label>来源链接<input type="url" name="url" maxlength="1500" placeholder="https://…"></label>
        <label>题干<textarea name="question" required maxlength="2500"></textarea></label><button class="button">添加资料</button></form></article>
        <article class="panel lab-panel"><h2>薄弱考题</h2><p class="muted">按往年试题、网络资料、未解决的疑问和常错卡排序</p><div id="practice-items"></div></article></div>`;
      const dbCourse = courses.find(c => c.course_name === '数据库系统概论');
      if (dbCourse) $('#prep-course').value = dbCourse.course_id;
      listen('#prep-course','change',async () => {
        resetPlanEditor();
        await refreshPrep();
      });
      listen('#override-add','click',() => {
        const day = $('#override-day').value, raw = $('#override-minutes').value, minutes = Number(raw);
        if (!day || !raw || !Number.isInteger(minutes) || minutes<0 || minutes>720) throw new Error('请选择日期，填写 0 至 720 之间的整数分钟');
        availability[day]=minutes; showAvailability();
      });
      listen('#plan-cancel','click',resetPlanEditor);
      for (const key of ['plan','practice']) listen('#' + key + '-tab', 'click', async () => {
        $('#planning-pane').classList.toggle('hidden', key !== 'plan');
        $('#practice-pane').classList.toggle('hidden', key !== 'practice');
        $('#plan-tab').setAttribute('aria-pressed', String(key === 'plan'));
        $('#practice-tab').setAttribute('aria-pressed', String(key === 'practice'));
        await refreshPrep();
      });
      listen('#plan-file', 'change', async event => {
        const file = event.target.files[0];
        if (!file) return;
        if (file.size > 100000) throw new Error('文件不能超过 100 KB');
        let data;
        try { data = JSON.parse((await file.text()).replace(/^\uFEFF/, '')); }
        catch { throw new Error('无法读取文件，请检查 JSON 格式'); }
        if (!data || !Array.isArray(data.chapters) || !data.chapters.every(v => typeof v === 'string') ||
            !data.exam_date || !Number.isInteger(data.daily_minutes)) throw new Error('文件缺少 exam_date、daily_minutes 或 chapters');
        if (data.availability !== undefined && (!data.availability || Array.isArray(data.availability) || typeof data.availability !== 'object' ||
          !Object.entries(data.availability).every(([day,n]) => /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isInteger(n) && n>=0 && n<=720))) throw new Error('availability 中每天的分钟数应为 0 至 720');
        const fields = $('#plan-create').elements;
        if (data.course_id && [...$('#prep-course').options].some(o => o.value === String(data.course_id))) {
          $('#prep-course').value = data.course_id; await refreshPrep();
        }
        resetPlanEditor();
        availability = {...data.availability}; showAvailability();
        for (const field of ['title','start_date','exam_date','daily_minutes']) if (data[field] !== undefined) fields[field].value = data[field];
        fields.chapters.value = data.chapters.join('\n'); toast('已导入计划，请核对日期和考试范围');
      });
      listen('#plan-create','submit',async event => {
        event.preventDefault();
        const f = event.target.elements, submit = event.target.querySelector('button[type=submit], .button');
        submit.disabled = true;
        try {
          const payload = {course_id: Number($('#prep-course').value), title:f.title.value, start_date:f.start_date.value,
            exam_date:f.exam_date.value, daily_minutes:Number(f.daily_minutes.value), availability,
            chapters:f.chapters.value.split(/\r?\n/).filter(c => c.trim())};
          const saved = editingPlan ? await api(root+'/plans/'+editingPlan.plan_id, {method:'PUT',
            headers:{'Content-Type':'application/json'},body:JSON.stringify({...payload,revision:editingPlan.revision})}) : await post(root+'/plans',payload);
          resetPlanEditor(); await refreshPrep(); toast('已保存');
          $('#exam-plan-'+saved.plan_id)?.scrollIntoView({block:'start'});
        } finally { submit.disabled = false; }
      });
      $('#source-form').elements.kind.onchange = () => {
        $('#source-form').elements.url.required = $('#source-form').elements.kind.value === 'web';
      };
      listen('#source-form','submit',async event => {
        event.preventDefault();
        const f = event.target.elements;
        await post(root + '/exam-sources', {course_id: Number($('#prep-course').value), point_id: Number(f.point.value),
          source_title: f.source_title.value, source_url: f.url.value, question: f.question.value, kind: f.kind.value});
        f.question.value = ''; await refreshPrep(); toast('已添加资料');
      });
    }
    if (saved) await restoreViewState(saved,'prep'); else await refreshPrep();
  }
  function showAvailability() {
    const list = $('#override-list');
    list.innerHTML=Object.entries(availability).sort(([a],[b]) => a.localeCompare(b)).map(([day,n]) =>
      `<button type="button" class="small-button" data-remove-day="${esc(day)}" aria-label="移除 ${esc(day)} 的设置">${esc(day)} · ${n ? n+' 分钟' : '休息'} ×</button>`).join('');
    for(const b of list.querySelectorAll('button')) b.onclick=() => { delete availability[b.dataset.removeDay]; showAvailability(); };
    if (Object.keys(availability).length) $('#plan-exceptions').open=true;
  }
  function resetPlanEditor() {
    editingPlan=null; availability={}; $('#plan-create').reset();
    $('#plan-exceptions').open=false; showAvailability();
    $('#plan-form-title').textContent='新建复习计划'; $('#plan-submit').textContent='生成复习计划'; $('#plan-cancel').classList.add('hidden');
  }
  function editPlan(p) {
    editingPlan=p; availability={...p.availability}; showAvailability();
    const fields=$('#plan-create').elements;
    for(const field of ['title','start_date','exam_date','daily_minutes']) fields[field].value=p[field];
    fields.chapters.value=p.chapters.join('\n'); $('#plan-form-title').textContent='编辑复习计划';
    $('#plan-submit').textContent='保存并重新排期'; $('#plan-cancel').classList.remove('hidden');
    $('#plan-form-title').scrollIntoView({block:'center'}); fields.exam_date.focus({preventScroll:true});
  }
  async function refreshPrep() {
    const seq = ++prepRequest, cid = $('#prep-course').value;
    const practice = !$('#practice-pane').classList.contains('hidden');
    if (practice) {
      const [points, items] = await Promise.all([api('/api/knowledge-points?course_id=' + cid), api(root + '/practice?course_id=' + cid)]);
      if (seq !== prepRequest) return;
      const select = $('#source-form').elements.point, previous = select.value;
      select.innerHTML = points.map(p => `<option value="${p.point_id}">${esc(p.point_name)}</option>`).join('');
      if ([...select.options].some(o => o.value === previous)) select.value = previous;
      $('#public-exercises').innerHTML = $('#prep-course').selectedOptions[0].textContent === '数据库系统概论' ?
        '<details><summary>从公开课程选择参考题</summary>' + publicExercises.map((s,i) =>
          `<p>${esc(s.title)} · <a href="${s.url}" target="_blank" rel="noopener noreferrer">查看出处</a> <button type="button" class="text-button" data-exercise="${i}">填入题干</button></p>`).join('') + '</details>' : '';
      for (const btn of $$('#public-exercises button')) btn.onclick = () => {
        const s = publicExercises[Number(btn.dataset.exercise)], f = $('#source-form').elements;
        f.kind.value = s.kind; f.kind.onchange(); f.source_title.value = s.title; f.url.value = s.url; f.question.value = s.question;
        const point = points.find(p => p.point_name === s.point);
        if (point) f.point.value = point.point_id;
        else { f.point.selectedIndex = -1; toast('请选择知识点'); }
        f.question.focus();
      };
      $('#practice-items').innerHTML = items.map(p => `<details class="lab-practice" data-practice-point="${p.point_id}"><summary><strong>${esc(p.point_name)}</strong> · ${p.has_both_signals ? '有考题依据，未掌握' : p.doubts || p.unstable ? '有未解决的疑问或常错卡' : p.sources.length ? '有考题依据，未自测' : '来自会话'}<span>${esc(p.question)}</span></summary>
        <p>往年试题 ${p.papers} · 网络资料 ${p.websites} · 未解决的批注 ${p.doubts} · 常错卡 ${p.unstable}</p>
        ${p.sources.map(s => `<p>${s.kind === 'paper' ? '往年试题' : '网络资料'} · ${esc(s.source_title)} ${s.source_url ? `<a href="${esc(s.source_url)}" target="_blank" rel="noopener noreferrer">查看出处</a>` : ''}<br>${esc(s.question)}</p>`).join('')}
        ${p.personal_evidence.map(e => `<p class="practice-evidence"><strong>${e.kind==='card' ? '常错卡 · 累计答错 '+Number(e.detail)+' 次' : e.detail==='QUESTION'?'未解决的疑问':'未解决的 AI 答错'}</strong> · ${original(e.conversation_id,e.message_id,e.title)}<br>${esc(e.excerpt)}</p>`).join('')}
        ${p.history.map(h => `<p>相关会话 · ${original(h.conversation_id,h.message_id,h.title)}<br>${esc(h.content)}</p>`).join('')}</details>`).join('') ||
        '<p class="muted">这门课还没有备考资料。可以在上方添加往年试题，或给会话关联知识点。</p>';
      jumpButtons($('#practice-items'));
      return;
    }
    const [outline, plans] = await Promise.all([api('/api/knowledge/outline?course_id=' + cid), api(root + '/plans?course_id='+cid)]);
    if (seq !== prepRequest) return;
    $('#chapter-options').innerHTML = outline.chapters.map(c => `<button type="button" class="small-button" data-chapter="${esc('第' + c.chapter_no + '章 ' + c.title)}">${esc('第' + c.chapter_no + '章 ' + c.title)}</button>`).join('') || '<span class="muted">没有课程大纲，请在下方填写章节</span>';
    for (const b of $$('#chapter-options button')) b.onclick = () => {
      const t = $('#plan-create').elements.chapters;
      t.value = [...new Set([...t.value.split('\n').map(x => x.trim()).filter(Boolean), b.dataset.chapter])].join('\n');
    };
    $('#exam-plans').innerHTML = plans.map(p => `<article class="panel lab-panel" id="exam-plan-${p.plan_id}"><div class="panel-head"><h2>${esc(p.title)}</h2>
      <div class="lab-inline"><span class="pill">已完成 ${p.tasks.filter(t => t.done).length} / ${p.tasks.length}</span><a class="small-button" href="${root}/plans/${p.plan_id}/calendar.ics" download>导出日历 .ics</a><button type="button" data-edit-plan="${p.plan_id}" class="small-button">编辑计划</button></div></div><p class="lab-range">考试日期 ${esc(p.exam_date)} · 每天 ${p.daily_minutes} 分钟${Object.keys(p.availability).length ? ' · 单独设置 '+Object.keys(p.availability).length+' 天' : ''}</p>
      <div class="lab-tasks">${p.tasks.map(t => `<label><input type="checkbox" data-task="${t.task_id}" data-revision="${p.revision}" ${t.done ? 'checked' : ''}>
      <time>${esc(t.study_date)}</time><span>${esc(t.chapter)} · ${esc(t.activity)}</span><b>${t.minutes} 分钟</b></label>`).join('')}</div></article>`).join('') || '<p class="muted">这门课还没有复习计划</p>';
    for (const button of $$('#exam-plans [data-edit-plan]')) button.onclick=() => editPlan(plans.find(p => String(p.plan_id) === button.dataset.editPlan));
    for (const input of $$('#exam-plans input')) input.onchange = run(async () => {
      input.disabled = true;
      try {
        await api(root + '/tasks/' + input.dataset.task, {method:'PUT', headers:{'Content-Type':'application/json'},body:JSON.stringify({done:input.checked,revision:Number(input.dataset.revision)})});
        await refreshPrep();
      } catch (e) { input.checked = !input.checked; throw e; } finally { input.disabled = false; }
    });
  }
  async function openExample(event) {
    const button = event.currentTarget || event.target;
    button.disabled = true;
    try {
      const example = await post(root + '/classroom-example');
      await switchView('compare'); $('#compare-builder').classList.remove('hidden');
      comparisonRequest++; currentComparison=null; $('#compare-reading').replaceChildren(); selected.clear(); activeGroup=null; groupOffset=0; offset = 0;
      $('#compare-confirm').checked = false; $('#answer-query').value = example.query;
      await Promise.all([searchAnswers(),questionGroups()]); toast('已载入示例');
    } finally { button.disabled = false; }
  }
  function captureViewState(view) {
    if (view==='stats' && $('#analytics-course')) return {course:$('#analytics-course').value,
      month:$('#analytics-month').value,model:$('#analytics-model').value,week:$('#analytics-week').value,
      evidence:chartEvidence ? {...chartEvidence} : null,lab:window.databaseLab?.snapshot(),calendar:window.studyCalendar?.snapshot()};
    if (view==='prep' && $('#prep-course')) return {course:$('#prep-course').value,
      practice:!$('#practice-pane').classList.contains('hidden'),expanded:$$('#practice-items details[open]').map(d=>d.dataset.practicePoint),
      focused:document.activeElement?.closest('#practice-items [data-mid]')?.dataset.mid};
    if (view==='compare') return {id:currentComparison};
    return null;
  }
  async function restoreViewState(snapshot,view) {
    if(view==='prep') {
      $('#prep-course').value=snapshot.course;
      $('#planning-pane').classList.toggle('hidden',snapshot.practice);
      $('#practice-pane').classList.toggle('hidden',!snapshot.practice);
      $('#plan-tab').setAttribute('aria-pressed',String(!snapshot.practice));
      $('#practice-tab').setAttribute('aria-pressed',String(snapshot.practice));
      await refreshPrep();
      if (snapshot.practice && state.view==='prep') {
        for (const id of snapshot.expanded || []) {
          const point=$('#practice-items [data-practice-point="'+Number(id)+'"]');
          if (point) point.open=true;
        }
        if (snapshot.focused) $('#practice-items details[open] [data-mid="'+Number(snapshot.focused)+'"]')?.focus({preventScroll:true});
      }
    } else if(view==='compare' && snapshot.id) {
      await openComparison(snapshot.id);
    }
  }
  listen('#load-classroom','click',openExample);
  async function openPlanTask(task) {
    await switchView('prep');
    if(state.view!=='prep') return;
    await restoreViewState({course:task.course_id, practice:false},'prep');
    const target=$('#exam-plan-'+task.plan_id+' [data-task="'+task.task_id+'"]');
    if(target) { target.focus({preventScroll:true}); target.scrollIntoView({block:'center'}); }
  }
  window.learningLab = {analytics, compare, prep, openPlanTask, captureViewState, restoreViewState};
})();
