(() => {
  const button=$('#last-review-grade'), dialog=document.createElement('dialog');
  dialog.className='knowledge-dialog'; dialog.setAttribute('aria-label','核对复习评分'); document.body.append(dialog);
  const label=g=>g==='correct'?'答对':'答错';
  let rows=[], active, opener, request=0;
  function dismiss() {
    ++request; dialog.close();
    const fallback=active && $('#review-history [data-grade-log="'+active.review_log_id+'"]');
    const target=opener?.isConnected && opener.getClientRects().length ? opener : fallback || $('#due-course');
    target.focus({preventScroll:true});
  }
  function status(text) { const box=dialog.querySelector('[role=status]'); if(box) box.textContent=text; }
  async function open(row,trigger) {
    const serial=++request; active=row; opener=trigger;
    if(!dialog.open) dialog.showModal();
    dialog.innerHTML='<div class="panel-head"><h2>核对复习评分</h2><button type="button" class="text-button" data-close>关闭</button></div><div data-info></div><p role="status">正在读取评分记录…</p>';
    dialog.querySelector('[data-close]').onclick=dismiss;
    const path='/api/review-grades/'+row.review_log_id;
    let detail;
    try { detail=await api(path+'?ticket='+encodeURIComponent(row.grade_ticket)); }
    catch(e) { if(serial===request) status(e.message); await loadReviewHistory(); return; }
    if(serial!==request || !dialog.open) return;
    const p=detail.proposal, data=dialog.querySelector('[data-info]');
    data.innerHTML=`<h3>${escapeHtml(detail.question)}</h3><p>${escapeHtml(detail.date)} UTC · 已记录为<strong>${label(detail.grade)}</strong></p>`+
      (p ? `<p>改为「${label(p.grade)}」后，下次复习时间将从 ${escapeHtml(detail.due)} 改为 ${escapeHtml(p.due)}（UTC）。</p>
       <p>连续答对 ${p.streak} 次 · 累计答错 ${p.lapses} 次 · 间隔 ${p.interval} 天</p>
       <button type="button" class="button" data-confirm>更正为${label(p.grade)}</button>` : '<p>'+escapeHtml(detail.reason)+'</p>')+
      (detail.changes.length ? '<h3>更正记录</h3><ul>'+detail.changes.map(c=>'<li>'+escapeHtml(c.changed_at)+' UTC · '+label(c.before_grade)+' → '+label(c.after_grade)+'</li>').join('')+'</ul>':'');
    status('');
    const confirm=data.querySelector('[data-confirm]');
    if(!confirm) return;
    const id=crypto.randomUUID();
    confirm.onclick=async () => {
      confirm.disabled=true;
      try {
        await post(path,{grade:p.grade,ticket:detail.ticket,request_id:id});
      } catch(e) {
        if(serial===request) {
          status(e.message || '提交失败，可以重试。');
          confirm.disabled=e.status===409 || e.status===404;
        }
        if(e.status===409 || e.status===404) await loadReviewHistory();
        return;
      }
      if(serial===request) {
        status('更正已经保存，可在逐次复习记录中核对。');
        data.innerHTML='<h3>'+escapeHtml(detail.question)+'</h3><p>'+escapeHtml(detail.date)+' UTC · '+
          label(detail.grade)+' → <strong>'+label(p.grade)+'</strong></p><p>本次更正后的下次复习时间为 '+
          escapeHtml(p.due)+' UTC。</p>';
        dialog.querySelector('[data-close]').focus();
        button.classList.add('hidden');
      }
      await Promise.all([loadReviewHistory(),loadReviews(),loadSummary(),window.usability?.loadCards()]);
    };
  }
  function bind(items) {
    rows=items;
    for(const [i,tr] of [...$('#review-history').querySelectorAll('tbody tr')].entries()) {
      const row=items[i];
      if(!row.grade_ticket || (!row.latest && !row.corrections)) continue;
      const b=document.createElement('button'); b.type='button'; b.className='text-button grade-history-link';
      b.dataset.gradeLog=row.review_log_id; b.textContent=row.corrections ? '已更正 '+row.corrections+' 次' : '核对评分';
      b.onclick=run(()=>open(row,b)); tr.cells[1].append(b);
    }
  }
  function showLast(card) {
    const row=rows.find(r=>r.review_card_id===card && r.latest && r.grade_ticket); if(!row) return;
    button.classList.remove('hidden');
    button.onclick=run(()=>open(row,button));
  }
  dialog.addEventListener('cancel',e=>{ e.preventDefault(); dismiss(); });
  window.reviewGrades={bind,showLast};
})();
