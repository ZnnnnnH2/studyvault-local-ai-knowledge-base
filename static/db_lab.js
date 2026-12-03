(() => {
  const apiRoot='/api/db-lab', host=$('#db-lab-pane'), h=escapeHtml;
  let tables=[], tableRequest=0, experiment=null, indexRequest=0, transaction=null, step=0, transactionRequest=0;
  host.innerHTML=`<div class="db-lab-tools"><label>查看 <select id="db-experiment-mode"><option value="schema">项目关系模式</option>
    <option value="index">索引与查询计划</option><option value="transaction">事务与快照</option></select></label></div>
    <article class="panel" id="lab-schema"><div class="panel-head"><h2>项目关系模式</h2>
    <label>数据表 <select id="lab-table"></select></label></div><div id="lab-table-info" aria-live="polite"></div></article>
    <article class="panel hidden" id="lab-index"><h2>索引与查询计划</h2><form id="lab-index-form" class="lab-form">
    <div class="lab-fields"><label>查询<select name="scenario"><option value="due">按账户查到期卡片</option><option value="history">按卡片查复习历史</option></select></label>
    <label>合成数据行数<select name="rows"><option>2000</option><option selected>20000</option><option>60000</option></select></label>
    <label>日期范围<select name="breadth"><option value="narrow">较窄范围</option><option value="wide">较宽范围</option></select></label></div>
    <button class="button" type="submit">运行索引对照</button></form><div id="lab-index-result" aria-live="polite"></div></article>
    <article class="panel hidden" id="lab-transaction"><h2>复习评分能否只保存一半？</h2>
    <p>写连接 A 同时修改卡片并追加日志。读连接 B 从事务开始时的快照读取。选择一次结果，逐步检查两边实际读到的值。</p>
    <form id="lab-transaction-form" class="lab-inline"><label>写入结果 <select name="outcome"><option value="commit">正常提交</option><option value="rollback">日志引用错误，回滚</option></select></label>
    <button class="button" type="submit">运行事务</button></form><div id="lab-transaction-result" aria-live="polite"></div></article>`;
  function showPane(name) {
    for(const [key,pane] of [['learning','#stats-learning-pane'],['db','#db-lab-pane'],['calendar','#study-calendar-pane']]) {
      $(pane).classList.toggle('hidden',name!==key);
      $('#stats-'+key+'-tab').setAttribute('aria-pressed',String(name===key));
    }
  }
  const learning=()=>showPane('learning');
  function remember() {
    if(window.studyReady && state.view==='stats' && location.hash==='#stats')
      history.replaceState({...history.state,viewContext:window.learningLab.captureViewState('stats')},'');
  }
  async function selectMode(value) {
    $('#db-experiment-mode').value=value;
    for(const mode of ['schema','index','transaction']) $('#lab-'+mode).classList.toggle('hidden',value!==mode);
    if(value==='schema') await readTable(); remember();
  }
  async function open(saved) {
    showPane('db');
    if(!tables.length) {
      tables=await api(apiRoot+'/tables');
      const select=$('#lab-table');
      select.replaceChildren();
      for(const group of new Set(tables.map(t=>t.group))) {
        const list=document.createElement('optgroup'); list.label=group; select.append(list);
        for(const t of tables.filter(t=>t.group===group)) list.append(new Option(t.title+' · '+t.name,t.name));
      }
    }
    if(saved?.table && tables.some(t=>t.name===saved.table)) $('#lab-table').value=saved.table;
    await selectMode(saved?.mode || $('#db-experiment-mode').value);
  }
  async function readTable() {
    const req=++tableRequest, name=$('#lab-table').value;
    if(!name) return;
    const t=await api(apiRoot+'/tables/'+encodeURIComponent(name));
    if(req!==tableRequest) return;
    const block=$('#lab-table-info'), keys=t.columns.filter(c=>c.pk).sort((a,b)=>a.pk-b.pk);
    block.innerHTML=`<div class="db-relation-title"><h3>${h(t.title)} <code>${h(t.name)}</code></h3>
      <span class="pill">${t.shared_vocabulary?'课程词表':'当前个人库'} · ${t.row_count} 条记录</span></div>
      <p>主键　<code>${h(keys.map(c=>c.name).join(', '))}</code></p>
      <div class="table-scroll"><table><thead><tr><th>列</th><th>类型</th><th>约束与关联</th></tr></thead><tbody>
      ${t.columns.map(c=>{const fk=t.foreign_keys.filter(k=>k.field===c.name);return `<tr><td><code>${h(c.name)}</code></td><td>${h(c.type)}</td>
       <td>${[c.pk?'主键 '+c.pk:'',c.required?'非空':'',...fk.map(k=>tables.some(v=>v.name===k.target) ?
         `<button class="text-button" data-table="${h(k.target)}">→ ${h(k.target)}.${h(k.target_field)}</button>` :
         '→ '+h(k.target)+'.'+h(k.target_field))].filter(Boolean).join(' · ') || '—'}</td></tr>`;}).join('')}</tbody></table></div>
      ${t.indexes.length ? '<h3>索引与唯一性</h3>'+t.indexes.map(i=>`<p><code>${h(i.columns.join(', '))}</code> · ${i.unique?'唯一':'普通'}索引 <small>${h(i.name)}</small></p>`).join('') : ''}
      <details><summary>查看实际建表 SQL</summary><pre>${h(t.ddl)}</pre></details>`;
    for(const b of block.querySelectorAll('[data-table]')) b.onclick=run(async () => {
      $('#lab-table').value=b.dataset.table; await readTable(); $('#lab-table').focus(); remember();
    });
  }
  function planDetails(label,result) {
    return `<section><h3>${label}</h3><strong>${result.steps.toLocaleString()} 条虚拟机指令</strong>
      <p>七次查询中位 ${result.median_ms} ms · 返回 ${result.rows} 行</p>
      <ol class="db-plan">${result.plan.map(n=>`<li><code>${h(n.detail)}</code></li>`).join('')}</ol></section>`;
  }
  function showIndex(r) {
    const result=$('#lab-index-result');
    result.innerHTML=`<p class="lab-range">SQLite ${h(r.version)} · ${r.seed_rows.toLocaleString()} 行合成数据 · ${r.same_results?'两组有序结果摘要一致':'结果不一致'}</p>
      <div class="db-plan-pair">${planDetails('建索引前',r.baseline)}${planDetails('建索引后',r.indexed)}</div>
      <h3>执行的查询与索引</h3><pre>${h(r.sql)}\n\n${h(r.ddl)}</pre>
      <p>绑定值　<code>${h(JSON.stringify(r.params))}</code></p>
      <details><summary>检查结果样本与实测口径</summary><p>最多显示前五行。连接内先预热，计时不含建表、建索引或网络开销。指令数来自另一次执行。</p>
      <div class="table-scroll"><table><thead><tr>${r.columns.map(c=>'<th>'+h(c)+'</th>').join('')}</tr></thead><tbody>${r.indexed.example.map(row=>'<tr>'+row.map(v=>'<td>'+h(v)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>
      <p>有序结果 SHA-256 <code>${h(r.indexed.sha256)}</code></p></details>`;
  }
  function showTransaction(focus=false) {
    const r=transaction, e=r.events[step], box=$('#lab-transaction-result');
    box.innerHTML=`<p class="lab-range">SQLite ${h(r.version)} · ${h(r.journal_mode)} · 第 ${step+1} / ${r.events.length} 步</p>
      <h3 tabindex="-1">${h(e.label)}</h3><pre>${h(e.sql)}</pre>
      <div class="db-plan-pair">${[['写连接 A',e.writer],['读连接 B',e.reader]].map(([label,values])=>
        `<section><strong>${label}</strong><p>下次复习日 · 第 ${values.due_day} 天<br>复习日志 · ${values.logs} 条</p></section>`).join('')}</div>
      <div class="pagination"><button type="button" class="small-button" data-previous ${step===0?'disabled':''}>上一步</button>
      <button type="button" class="small-button" data-next ${step+1>=r.events.length?'disabled':''}>下一步</button></div>`;
    box.querySelector('[data-previous]').onclick=()=>{ step--; showTransaction(true); };
    box.querySelector('[data-next]').onclick=()=>{ step++; showTransaction(true); };
    if(focus) box.querySelector('h3').focus({preventScroll:true});
  }
  const indexForm=$('#lab-index-form'), transactionForm=$('#lab-transaction-form');
  indexForm.onsubmit=run(async e=>{
    e.preventDefault(); const req=++indexRequest, button=indexForm.querySelector('button'), f=indexForm.elements;
    button.disabled=true; $('#lab-index-result').textContent='正在生成同一份数据并执行两组查询…';
    try {
      const r=await post(apiRoot+'/index',{scenario:f.scenario.value,rows:Number(f.rows.value),breadth:f.breadth.value});
      if(req===indexRequest) { experiment=r; showIndex(experiment); }
    } finally {if(req===indexRequest) button.disabled=false;}
  });
  indexForm.onchange=()=>{ indexRequest++; experiment=null; indexForm.querySelector('button').disabled=false; $('#lab-index-result').replaceChildren(); };
  transactionForm.onsubmit=run(async e=>{
    e.preventDefault(); const req=++transactionRequest, button=transactionForm.querySelector('button'); button.disabled=true;
    try {
      const r=await post(apiRoot+'/transaction',{outcome:transactionForm.elements.outcome.value});
      if(req===transactionRequest) { transaction=r; step=0; showTransaction(); }
    } finally {if(req===transactionRequest) button.disabled=false;}
  });
  transactionForm.onchange=()=>{ transactionRequest++; transaction=null; transactionForm.querySelector('button').disabled=false; $('#lab-transaction-result').replaceChildren(); };
  $('#db-experiment-mode').onchange=run(e=>selectMode(e.target.value));
  $('#lab-table').onchange=run(async ()=>{await readTable();remember();});
  $('#stats-db-tab').onclick=run(()=>open()); $('#stats-learning-tab').onclick=()=>{learning();remember();};
  window.databaseLab={open,learning,showPane,snapshot:()=>host.classList.contains('hidden') ? null :
    {mode:$('#db-experiment-mode').value,table:$('#lab-table').value}};
})();
