/* Help students audit the active course and file a conversation its vocabulary missed. */
(() => {
  const h = escapeHtml, size = 8;
  let course = null, expanded = false, offset = 0, restoreScroll = 0, lastAssignment = null;
  function endpoint(courseId, no, cid) {
    return `/api/knowledge/outline/${courseId}/${no}/assignments/${cid}`;
  }
  async function remove(courseId, no, cid) {
    return api(endpoint(courseId, no, cid), {method:'DELETE'});
  }
  async function mount(host, {courseId, chapters, coverage, reload, openSource, locate}) {
    if (!host || !coverage) return;
    if (course !== courseId) {course = courseId; expanded = false; offset = 0; restoreScroll = 0; lastAssignment = null;}
    host.className = 'chapter-review';
    host.innerHTML = `<div class="chapter-review-line"><span>课程会话 · 已归章 <b>${coverage.assigned} / ${coverage.total}</b> 个</span>
      ${coverage.pending || expanded ? `<button type="button" class="text-button" data-pending-toggle aria-expanded="${expanded}" aria-controls="chapter-pending-list">待归章（${coverage.pending}）</button>` : ''}
      </div><div data-placement-notice role="status"></div><div id="chapter-pending-list" data-pending-list ${expanded ? '' : 'hidden'}></div>`;
    const toggle = host.querySelector('[data-pending-toggle]'), list = host.querySelector('[data-pending-list]');
    const notice = host.querySelector('[data-placement-notice]');
    if (lastAssignment) {
      const memo = lastAssignment;
      notice.innerHTML = `<span>「${h(memo.title)}」已归入第 ${memo.no} 章。</span>
        <button type="button" class="text-button" data-go-assigned>定位本章会话</button><button type="button" class="text-button" data-undo>撤销归入</button>`;
      notice.querySelector('[data-go-assigned]').onclick = run(() => locate(memo.no,memo.cid));
      notice.querySelector('[data-undo]').onclick = run(async event => {
        const undo = event.currentTarget;
        undo.disabled = true;
        try { await remove(courseId, memo.no, memo.cid); }
        catch (error) {undo.disabled = false; throw error;}
        lastAssignment = null; expanded = true;
        await reload();
        (document.querySelector(`[data-place-cid="${memo.cid}"]`) || document.querySelector('[data-pending-toggle]'))?.focus();
        toast('已撤销手工归入');
      });
    }
    let read = 0;
    function beginAssignment(button, item) {
      const earlier = list.querySelector('[data-placement-editor]');
      if (earlier) earlier.remove();
      const form = document.createElement('form');
      form.dataset.placementEditor = '';
      form.innerHTML = `<label>将「${h(item.title)}」归入<select name="chapter" required>
        <option value="">选择目标章节</option>${chapters.map(ch=>`<option value="${ch.chapter_no}">第 ${ch.chapter_no} 章　${h(ch.title)}</option>`).join('')}</select></label>
        <span class="muted" data-selected-source></span><div><button type="submit" class="small-button">确认归入</button>
        <button type="button" class="text-button" data-cancel>取消</button></div>
        <p role="alert"></p><button type="button" class="text-button" data-refresh hidden>更新目录</button>`;
      button.closest('article').after(form);
      const selector = form.elements.chapter, submit = form.querySelector('[type="submit"]');
      selector.onchange = () => {
        const ch = chapters.find(c=>String(c.chapter_no) === selector.value);
        form.querySelector('[data-selected-source]').textContent = ch ? '目录来源 · ' + ch.source : '';
      };
      form.querySelector('[data-cancel]').onclick = () => {form.remove(); button.focus();};
      form.querySelector('[data-refresh]').onclick = run(reload);
      form.onkeydown = event => {
        if (event.key === 'Escape') {event.preventDefault(); form.remove(); button.focus();}
      };
      form.onsubmit = async event => {
        event.preventDefault();
        const ch = chapters.find(c=>String(c.chapter_no) === selector.value);
        if (!ch || submit.disabled) return;
        submit.disabled = true;
        try {
          await api(endpoint(courseId, ch.chapter_no, item.conversation_id), {method:'PUT',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({expected_title:ch.title})});
          lastAssignment = {no:ch.chapter_no,cid:item.conversation_id,title:item.title};
          await reload();
          document.querySelector('[data-go-assigned]')?.focus({preventScroll:true});
        } catch (error) {
          form.querySelector('[role="alert"]').textContent = error.message || '暂时无法归入本章';
          form.querySelector('[data-refresh]').hidden = ![404,409].includes(error.status);
          submit.disabled = false;
        }
      };
      selector.focus();
    }
    async function show(focusPage) {
      const token = ++read;
      list.hidden = !expanded;
      toggle?.setAttribute('aria-expanded', String(expanded));
      if (!expanded) {list.replaceChildren(); return;}
      list.innerHTML = '<p class="muted" role="status">正在读取待归章会话…</p>';
      try {
        let data;
        do {
          data = await api(`/api/knowledge/outline/${courseId}/unassigned?limit=${size}&offset=${offset}`);
          if (token !== read || !host.isConnected) return;
          if (!offset || offset < data.total) break;
          offset = Math.max(0,Math.floor((data.total - 1)/size)*size);
        } while (true);
        list.innerHTML = `${data.total ? `<p class="muted">以下会话尚未匹配本课程章节，可打开原文核对${chapters.length ? '，也可指定要归入的章。' : '。导入目录后可指定章节。'}</p>`
          : '<p class="muted">本课程当前所有可见会话均已归章。</p>'}
          ${data.items.map(item=>`<article><button type="button" class="text-button" data-open-cid="${item.conversation_id}">${h(item.title)}</button>
            <small>${h(item.platform_name)}</small>${chapters.length ? `<button type="button" class="small-button" data-place-cid="${item.conversation_id}" aria-label="归入章节 · ${h(item.title)}">归入章节</button>` : ''}</article>`).join('')}
          ${data.total > size ? `<nav class="pagination" aria-label="待归章分页"><button type="button" class="small-button" data-prev ${offset ? '' : 'disabled'}>上一页</button>
          <span tabindex="-1" data-page-count>${Math.floor(offset/size)+1} / ${Math.ceil(data.total/size)}</span>
          <button type="button" class="small-button" data-next ${offset+size < data.total ? '' : 'disabled'}>下一页</button></nav>` : ''}`;
        list.querySelectorAll('[data-open-cid]').forEach(button => button.onclick = run(() => openSource(Number(button.dataset.openCid))));
        list.querySelectorAll('[data-place-cid]').forEach(button => button.onclick = () => {
          beginAssignment(button, data.items.find(item=>item.conversation_id === Number(button.dataset.placeCid)));
        });
        const prev = list.querySelector('[data-prev]'), next = list.querySelector('[data-next]');
        if (prev) prev.onclick = () => {offset = Math.max(0,offset-size); show(true);};
        if (next) next.onclick = () => {offset += size; show(true);};
        list.scrollTop = focusPage ? 0 : restoreScroll;
        restoreScroll = 0;
        if (focusPage) (list.querySelector('[data-page-count]') || toggle)?.focus();
      } catch (error) {
        if (!host.isConnected || read !== token) return;
        list.innerHTML = `<p role="alert">${h(error.message)}</p><button type="button" class="small-button">重试</button>`;
        list.querySelector('button').onclick = () => show(true);
      }
    }
    if (toggle) toggle.onclick = () => {expanded = !expanded; show(false);};
    await show(false);
  }
  window.chapterReview = {mount, remove,
    capture:()=>({course, expanded, offset, scroll:document.querySelector('[data-pending-list]')?.scrollTop || 0}),
    restore(saved) {
      if (!saved || !Number.isSafeInteger(saved.course)) {expanded = false; offset = 0; restoreScroll = 0; return;}
      if (course !== saved.course) lastAssignment = null;
      course = saved.course; expanded = saved.expanded === true;
      offset = Number.isSafeInteger(saved.offset) ? Math.max(0,saved.offset) : 0;
      restoreScroll = Number.isFinite(saved.scroll) ? Math.max(0,saved.scroll) : 0;
    },
    close() {expanded = false;},
    forgetAssignment(cid, no) {
      if (lastAssignment?.cid === cid && lastAssignment.no === no) lastAssignment = null;
    }};
})();
