(() => {
  const host=$('#study-calendar-pane'), today=new Date();
  const localToday=[today.getFullYear(),String(today.getMonth()+1).padStart(2,'0'),String(today.getDate()).padStart(2,'0')].join('-');
  const labels={review:'正式复习',rehearsal:'考前自测',annotation:'消息批注',point_note:'独立笔记'};
  const outcomes={correct:'答对',wrong:'答错',QUESTION:'疑问',CORRECTION:'AI 答错',NOTE:'笔记',IMPORTANT:'重点'};
  let monthData, selected, offset=0, monthSerial=0, daySerial=0;
  host.innerHTML=`<article class="panel calendar-panel"><div class="panel-head"><h2>学习日历</h2>
    <div class="lab-inline"><label>课程 <select id="calendar-course"><option value="">全部课程</option></select></label>
    <label>记录 <select id="calendar-kind"><option value="all">全部记录</option></select></label></div></div>
    <div class="calendar-columns"><section><div class="calendar-month-controls">
    <button type="button" id="calendar-prev-month" class="small-button" aria-label="上个月">‹</button>
    <input type="month" aria-label="日历月份" id="calendar-month" min="0001-01" max="9999-12">
    <button type="button" id="calendar-next-month" class="small-button" aria-label="下个月">›</button>
    <button type="button" id="calendar-today" class="text-button">今天</button></div>
    <p id="calendar-summary" class="muted" role="status"></p><div id="calendar-grid"></div>
    <p class="field-hint">格内数字为当天记录数。可用方向键移动，Enter 查看。</p></section>
    <section><h3 id="calendar-day-title"></h3><div id="calendar-events" aria-live="polite"></div>
    <div class="pagination hidden" id="calendar-pages"><button type="button" class="small-button" id="calendar-prev">上一页</button>
    <span id="calendar-range"></span><button type="button" class="small-button" id="calendar-next">下一页</button></div></section></div>
    <details><summary>记录如何计数</summary><p>按本机日期汇总。一次正式评分或自测答题计一次，消息批注和知识点独立笔记按创建日各计一次。仅翻面、跳过题目或修改旧笔记不会新增记录。</p></details></article>`;
  const course=$('#calendar-course'), kind=$('#calendar-kind'), month=$('#calendar-month');
  month.value=localToday.slice(0,7);
  for(const [key,label] of Object.entries(labels)) kind.add(new Option(label,key));
  function params() {
    const p=new URLSearchParams({kind:kind.value});
    if(course.value) p.set('course_id',course.value);
    return p;
  }
  function snapshot() {
    return host.classList.contains('hidden') ? null : {month:month.value,day:selected,kind:kind.value,course:course.value,offset,
      focus:document.activeElement?.closest('#calendar-events [data-event]')?.dataset.event};
  }
  function remember() {
    if(window.studyReady && state.view==='stats' && location.hash==='#stats' && !host.classList.contains('hidden'))
      history.replaceState({...history.state,viewContext:window.learningLab.captureViewState('stats')},'');
  }
  function total(day) { return Object.values(monthData.days[day] || {}).reduce((a,b)=>a+b,0); }
  function renderMonth() {
    const days=Object.keys(monthData.days), count=days.reduce((sum,day)=>sum+total(day),0);
    $('#calendar-summary').textContent=monthData.month+' · 有记录 '+days.length+' 天 · 共 '+count+' 条';
    const cells=Array(monthData.first_weekday).fill('<td></td>');
    for(let n=1;n<=monthData.length;n++) {
      const day=monthData.month+'-'+String(n).padStart(2,'0'), value=total(day);
      const level=value===0 ? 0 : value<3 ? 1 : value<6 ? 2 : 3;
      cells.push(`<td aria-selected="${day===selected}"><button type="button" data-day="${day}" data-level="${level}"
        tabindex="${day===selected ? 0 : -1}" aria-label="${day}，${value} 条学习记录"${day===localToday?' aria-current="date"':''}>
        <span>${n}</span><small>${value ? value+' 条' : '　'}</small></button></td>`);
    }
    while(cells.length%7) cells.push('<td></td>');
    const weeks=[];
    for(let start=0;start<cells.length;start+=7) weeks.push('<tr>'+cells.slice(start,start+7).join('')+'</tr>');
    $('#calendar-grid').innerHTML='<table role="grid" aria-label="'+monthData.month+' 学习日历"><thead><tr>'+
      [...'一二三四五六日'].map(v=>'<th scope="col" abbr="星期'+v+'">'+v+'</th>').join('')+
      '</tr></thead><tbody>'+weeks.join('')+'</tbody></table>';
    $('#calendar-prev-month').disabled=month.value==='0001-01';
    $('#calendar-next-month').disabled=month.value==='9999-12';
  }
  async function loadMonth(day, pageOffset=0, focus=null) {
    if(!month.value) { month.value=monthData?.month || localToday.slice(0,7); }
    const serial=++monthSerial, p=params();
    ++daySerial; p.set('month',month.value);
    $('#calendar-events').textContent='正在读取…'; $('#calendar-grid').replaceChildren();
    $('#calendar-pages').classList.add('hidden'); $('#calendar-day-title').textContent='';
    const result=await api('/api/study-calendar/month?'+p);
    if(serial!==monthSerial) return;
    monthData=result;
    const available=Object.keys(result.days);
    selected = day?.slice(0,7)===result.month && Number(day.slice(8))<=result.length ? day :
      available.at(-1) || (localToday.startsWith(result.month) ? localToday : result.month+'-01');
    offset=pageOffset; renderMonth(); await loadDay(focus);
  }
  async function loadDay(focus=null) {
    const serial=++daySerial, p=params();
    p.set('day',selected); p.set('offset',offset);
    $('#calendar-day-title').textContent=selected+' · 当日记录';
    const box=$('#calendar-events'); box.textContent='正在读取…'; $('#calendar-pages').classList.add('hidden');
    const result=await api('/api/study-calendar/day?'+p);
    if(serial!==daySerial) return;
    if(!result.items.length && offset) { offset=0; await loadDay(); return; }
    box.replaceChildren();
    if(!result.items.length) box.textContent='这一天还没有符合条件的记录。';
    for(const item of result.items) {
      const row=document.createElement('div'); row.className='calendar-event';
      const meta=document.createElement('small');
      meta.textContent=[item.time,labels[item.kind],outcomes[item.outcome]].filter(Boolean).join(' · ');
      row.append(meta);
      if(item.message_id || item.kind==='point_note') {
        const b=document.createElement('button'); b.type='button'; b.className='text-button';
        b.dataset.event=item.kind+'-'+item.id; b.textContent=item.title;
        b.onclick=run(async () => {
          if(item.message_id) { await openLibraryMessage(item.conversation_id,item.message_id); return; }
          const detail=await api('/api/study/source/point_note/'+item.id);
          if(serial!==daySerial || !row.isConnected) return;
          const body=document.createElement('div'); StudyRender.render(body,detail.content); row.append(body); b.hidden=true;
        });
        row.append(b);
      } else row.append(document.createTextNode(item.title));
      box.append(row);
    }
    $('#calendar-prev').disabled=!offset; $('#calendar-next').disabled=!result.more;
    $('#calendar-range').textContent=(offset+1)+'–'+(offset+result.items.length);
    $('#calendar-pages').classList.toggle('hidden',!offset && !result.more);
    if(focus) [...box.querySelectorAll('[data-event]')].find(b=>b.dataset.event===focus)?.focus({preventScroll:true});
    remember();
  }
  async function open(saved) {
    window.databaseLab.showPane('calendar');
    const activeCourse=saved?.course ?? course.value;
    course.replaceChildren(new Option('全部课程',''),...(state.courses || []).map(c=>new Option(c.course_name,c.course_id)));
    course.value=activeCourse;
    if(saved) { month.value=saved.month; kind.value=saved.kind; }
    await loadMonth(saved?.day || selected,saved?.offset || 0,saved?.focus);
  }
  $('#calendar-grid').onclick=run(async e=>{
    const b=e.target.closest('[data-day]'); if(!b) return;
    selected=b.dataset.day; offset=0; renderMonth();
    $('#calendar-grid [data-day="'+selected+'"]').focus({preventScroll:true}); await loadDay();
  });
  $('#calendar-grid').onkeydown=e=>{
    const b=e.target.closest('[data-day]'); if(!b) return;
    const buttons=[...$('#calendar-grid').querySelectorAll('[data-day]')], i=buttons.indexOf(b);
    const col=(i+monthData.first_weekday)%7;
    const move={ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7,Home:-col,End:6-col}[e.key];
    if(move===undefined) return;
    e.preventDefault(); const target=buttons[Math.max(0,Math.min(buttons.length-1,i+move))];
    buttons.forEach(el=>el.tabIndex=el===target ? 0 : -1); target.focus();
  };
  function shift(by) {
    const date=new Date(month.value+'-01T12:00:00Z'); date.setUTCMonth(date.getUTCMonth()+by);
    month.value=date.toISOString().slice(0,7); return loadMonth();
  }
  $('#calendar-prev-month').onclick=run(()=>shift(-1)); $('#calendar-next-month').onclick=run(()=>shift(1));
  $('#calendar-today').onclick=run(()=>{ month.value=localToday.slice(0,7); return loadMonth(localToday); });
  month.onchange=run(()=>loadMonth()); course.onchange=kind.onchange=run(()=>loadMonth(selected));
  $('#calendar-prev').onclick=run(()=>{ offset=Math.max(0,offset-12); return loadDay(); });
  $('#calendar-next').onclick=run(()=>{ offset+=12; return loadDay(); });
  $('#stats-calendar-tab').onclick=run(()=>open());
  window.studyCalendar={open,snapshot};
})();
