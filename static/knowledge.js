(function knowledgeWorkspace() {
  const container = () => document.getElementById('knowledge');
  const apiRoot = '/api/knowledge';
  const tabs = [['outline','章节导图'], ['folders','专题夹'], ['dependency','依赖检验'], ['index','语义索引']];
  let current = 'outline', courseId = null, chapterNo = null, folderId = null, page = 0;
  let outlineQuery = '', folderQuery = '', coveredOnly = false, lastSource = null;
  let generation = 0, listGeneration = 0, indexTimer, refreshIndexView = null;
  let weakOrigin = null;
  const size = 12;
  const h = escapeHtml;
  const compactText = text => String(text).normalize('NFKC').toLocaleLowerCase().replace(/\s+/g,'');

  function courseOptions(courses, selected) {
    return courses.map(c => `<option value="${c.course_id}" ${c.course_id === selected ? 'selected' : ''}>${h(c.course_name)}</option>`).join('');
  }
  function busyRegion() {
    return '<p class="muted" role="status">正在读取…</p>';
  }
  function retryRegion(region, error, retry) {
    region.innerHTML = `<p role="alert">${h(error.message || '暂时无法读取数据')}</p><button class="small-button" type="button" data-retry>重新读取</button>`;
    region.querySelector('[data-retry]').onclick = run(retry);
  }
  function pagination(total) {
    if (total <= size && !page) return '';
    return `<div class="pagination"><button type="button" class="small-button" data-page="-1" ${page ? '' : 'disabled'}>上一页</button><span>${page+1} / ${Math.max(1, Math.ceil(total/size))}</span><button type="button" class="small-button" data-page="1" ${(page+1)*size>=total ? 'disabled' : ''}>下一页</button></div>`;
  }
  function wirePages(el, render) {
    el.querySelectorAll('[data-page]').forEach(button => button.onclick = run(async () => {
      page = Math.max(0, page+Number(button.dataset.page));
      await render();
    }));
  }
  function wireJump(el, afterOpen) {
    el.querySelectorAll('[data-open-cid]').forEach(button => button.onclick = run(async () => {
      lastSource = {cid:Number(button.dataset.openCid), mid:Number(button.dataset.openMid) || null};
      await openLibraryMessage(lastSource.cid, lastSource.mid);
      if (afterOpen) await afterOpen(button);
    }));
  }
  function openDialog(title, content, trigger) {
    const dialog = document.createElement('dialog');
    dialog.className = 'knowledge-dialog';
    dialog.setAttribute('aria-label', title);
    dialog.innerHTML = `<div class="panel-head"><h2>${h(title)}</h2><button type="button" class="small-button" data-close>关闭</button></div>${content}`;
    document.body.append(dialog);
    dialog.querySelector('[data-close]').onclick = () => dialog.close();
    dialog.addEventListener('close', () => {
      const focused=document.activeElement;
      const needsFocus=!focused || focused===document.body || dialog.contains(focused);
      dialog.remove();
      if (needsFocus && trigger?.isConnected && !document.querySelector('dialog[open]')) trigger.focus({preventScroll:true});
    }, {once:true});
    dialog.showModal();
    return dialog;
  }
  function dialogAction(dialog, action) {
    return async event => {
      event.preventDefault();
      const feedback = dialog.querySelector('[role="alert"]');
      feedback.textContent = '';
      const submit = event.submitter;
      if (submit) submit.disabled = true;
      try { await action(event); }
      catch (error) { feedback.textContent = error.message || '操作失败'; }
      finally { if (submit) submit.disabled = false; }
    };
  }

  function chapterEvidence(item) {
    const parts = item.manual ? ['手工归入'] : [];
    for (const s of item.match_sources || []) {
      let name = {title:'标题', summary:'摘要', message:'正文 #' + item.match_seq_no}[s.type];
      if (s.type === 'point' || s.type === 'point_alias') {
        const status = s.status === 'PROPOSED' ? '候选知识点' : '知识点';
        name = s.type === 'point_alias' ? status + '「'+s.canonical+'」的别名「'+s.spelling+'」' : status + '「'+s.canonical+'」';
      }
      if (name) parts.push(name + ' · ' + s.terms.slice(0,3).join('、') + (s.terms.length > 3 ? ' 等' + s.terms.length + '词' : ''));
    }
    return parts.join(' ｜ ') || item.matched_terms.join('、');
  }

  async function outlinePanel(panel, token) {
    const params = new URLSearchParams({include_preview:'true',limit:size,offset:page*size});
    if (courseId) params.set('course_id',courseId);
    if (chapterNo !== null) params.set('chapter_no',chapterNo);
    let outline;
    try { outline = await api(`${apiRoot}/outline?${params}`); }
    catch (error) {
      if (generation !== token) return;
      if (error.status !== 404 || !courseId) throw error;
      courseId=null; chapterNo=null; page=0; outlineQuery=''; coveredOnly=false; lastSource=null;
      await outlinePanel(panel,token);
      if (generation===token) toast('原课程已移除，已返回数据库课程目录');
      return;
    }
    if (generation !== token) return;
    courseId = outline.course_id;
    const chapters = outline.chapters;
    panel.innerHTML = `<div class="knowledge-heading"><div><h2>课程章节</h2>${chapters.length ? '' : '<p class="muted">导入章节标题和匹配词后，可按章查看相关会话。</p>'}</div>
      <div class="knowledge-controls"><select aria-label="导图课程" data-course>${courseOptions(state.courses,courseId)}</select><button type="button" class="small-button" data-import>导入目录</button></div></div><section data-chapter-review aria-label="课程会话归章"></section>
      ${chapters.length ? `<div class="knowledge-split"><div class="knowledge-map-box"><div class="knowledge-map-filter"><input type="search" data-outline-search aria-label="筛选章节标题或匹配词" placeholder="筛章节标题或匹配词" maxlength="100"><label><input type="checkbox" data-has-conversations> 只看有会话的章</label></div><p class="muted knowledge-filter-count" role="status" data-chapter-count></p><nav class="knowledge-map" aria-label="课程章节"></nav></div><article class="panel" data-chapter-detail></article></div>` : '<div class="panel empty-state">这门课还没有章节目录。</div>'}`;
    panel.querySelector('[data-course]').onchange = run(async event => {
      courseId = Number(event.target.value);
      chapterNo = null; page = 0; outlineQuery = ''; coveredOnly = false;
      await load();
    });
    panel.querySelector('[data-import]').onclick = event => outlineImport(event.currentTarget);
    const reviewReady = window.chapterReview?.mount(panel.querySelector('[data-chapter-review]'), {
      courseId, chapters, coverage:outline.coverage, reload:load,
      openSource(cid) {lastSource = {cid,mid:null}; return openLibraryMessage(cid);},
      async locate(number,cid) {
        const located = await api(`${apiRoot}/outline/${courseId}/${number}/conversations?limit=${size}&anchor=${cid}`);
        chapterNo = number; page = Math.floor(located.offset/size); outlineQuery = ''; coveredOnly = false;
        window.chapterReview.close(); await load();
        const source = container().querySelector(`[data-chapter-detail] [data-open-cid="${Number(cid)}"]`);
        if (source) source.focus(); else toast('当前章节中的会话已更新');
      }});
    if (!chapters.length) { await reviewReady; return; }
    const detail = panel.querySelector('[data-chapter-detail]');
    const map = panel.querySelector('.knowledge-map');
    const search = panel.querySelector('[data-outline-search]');
    const covered = panel.querySelector('[data-has-conversations]');
    search.value = outlineQuery;
    covered.checked = coveredOnly;
    let renderedKey = null;

    async function chapterDetail() {
      const readToken = ++listGeneration;
      const chapter = chapters.find(ch => ch.chapter_no === chapterNo);
      const key = `${chapterNo}/${page}`;
      detail.innerHTML = busyRegion();
      const preview = outline.preview;
      let data;
      try {
        data = preview?.chapter_no === chapterNo && preview.offset === page*size ? preview
          : await api(`${apiRoot}/outline/${courseId}/${chapterNo}/conversations?limit=${size}&offset=${size*page}`);
      } catch (error) {
        if (generation === token && listGeneration === readToken) retryRegion(detail,error,chapterDetail);
        return;
      }
      outline.preview = null;
      if (generation !== token || listGeneration !== readToken) return;
      if (page > 0 && !data.items.length) {
        page = Math.max(0, Math.ceil(data.total / size) - 1);
        await chapterDetail();
        return;
      }
      renderedKey = key;
      detail.innerHTML = `<div class="knowledge-heading"><div><p class="eyebrow">第 ${chapter.chapter_no} 章</p><h2>${h(chapter.title)}</h2><p class="muted">目录来源 · ${h(chapter.source)}</p></div><span class="pill">${data.total} 个会话</span></div>
        <div class="knowledge-keywords">${chapter.keywords.map(k => `<span class="pill">${h(k)}</span>`).join('')}<button type="button" class="text-button" data-edit-terms>调整匹配词</button></div>
        ${data.items.length ? data.items.map(item => `<button type="button" class="knowledge-entry" data-open-cid="${item.conversation_id}" data-open-mid="${item.matched_message_id || ''}"><strong>${h(item.title)}</strong><small>${h(item.platform_name)} · ${h(chapterEvidence(item))}</small></button>${item.manual ? `<button type="button" class="text-button chapter-remove" data-unassign="${item.conversation_id}" aria-label="取消手工归入 · ${h(item.title)}">取消手工归入</button>` : ''}`).join('') : '<p class="empty-state">本章暂时没有关联会话。</p>'}${pagination(data.total)}`;
      wirePages(detail, chapterDetail);
      wireJump(detail);
      detail.querySelectorAll('[data-unassign]').forEach(btn => btn.onclick = run(async () => {
        const cid = Number(btn.dataset.unassign);
        btn.disabled = true;
        try { await window.chapterReview.remove(courseId,chapter.chapter_no,cid); }
        catch (error) {btn.disabled = false; throw error;}
        window.chapterReview.forgetAssignment(cid,chapter.chapter_no);
        await load();
        (container().querySelector(`[data-chapter-detail] [data-open-cid="${cid}"]`) || container().querySelector('[data-edit-terms]'))?.focus();
        toast('已取消手工归入');
      }));
      detail.querySelector('[data-edit-terms]').onclick = event => editTerms(event.currentTarget,chapter,courseId);
    }

    async function filterChapters() {
      outlineQuery = search.value;
      coveredOnly = covered.checked;
      const term = compactText(outlineQuery);
      const filtered = chapters.filter(ch =>
        (!coveredOnly || ch.conversation_count > 0) &&
        (!term || [ch.title, `第${ch.chapter_no}章`, ...ch.keywords].some(word => compactText(word).includes(term))));
      panel.querySelector('[data-chapter-count]').textContent = `${filtered.length} / ${chapters.length} 章`;
      if (!filtered.length) {
        ++listGeneration;
        renderedKey = null;
        map.replaceChildren();
        detail.innerHTML = '<p class="empty-state">没有符合筛选条件的章节。</p><button type="button" class="small-button" data-reset-chapters>清除筛选</button>';
        detail.querySelector('[data-reset-chapters]').onclick = run(async () => {
          search.value = ''; covered.checked = false; search.focus(); await filterChapters();
        });
        return;
      }
      if (!filtered.some(ch => ch.chapter_no === chapterNo)) {
        chapterNo = (filtered.find(ch => ch.conversation_count) || filtered[0]).chapter_no;
        page = 0;
      }
      map.innerHTML = filtered.map(ch => `<button type="button" data-chapter="${ch.chapter_no}" aria-pressed="${ch.chapter_no===chapterNo}"><span class="knowledge-number">${String(ch.chapter_no).padStart(2,'0')}</span><span>${h(ch.title)}</span><small aria-label="${ch.conversation_count} 个会话">${ch.conversation_count}</small></button>`).join('');
      map.querySelectorAll('[data-chapter]').forEach(button => button.onclick = run(async () => {
        const selected = Number(button.dataset.chapter);
        if (chapterNo === selected && page === 0) return;
        chapterNo = selected; page = 0;
        map.querySelectorAll('[data-chapter]').forEach(b => b.setAttribute('aria-pressed', String(b === button)));
        await chapterDetail();
      }));
      if (renderedKey !== `${chapterNo}/${page}`) await chapterDetail();
    }
    search.oninput = run(filterChapters);
    covered.onchange = run(filterChapters);
    search.onkeydown = event => {
      if (event.key === 'ArrowDown' && !event.isComposing) {
        event.preventDefault(); map.querySelector('[data-chapter]')?.focus();
      }
    };
    await Promise.all([reviewReady, filterChapters()]);
  }
  function editTerms(trigger, chapter, targetCourse) {
    const dialog = openDialog('调整本章匹配词', `<form><p>第 ${chapter.chapter_no} 章 · <span data-title>${h(chapter.title)}</span></p>
      <label>每行一个匹配词<textarea name="terms" rows="6" autofocus>${h(chapter.keywords.join('\n'))}</textarea></label>
      <p class="field-hint">章名始终参与匹配。最多可添加 40 个词，每个词限 80 字。</p>
      <p role="alert"></p><button class="small-button" type="button" data-newest hidden>载入最新匹配词</button><button class="button" type="submit">保存匹配词</button></form>`, trigger);
    const form = dialog.querySelector('form');
    let previous = chapter.keywords, title = chapter.title;
    form.onsubmit = dialogAction(dialog,async () => {
      const keywords = [...new Set(form.elements.terms.value.split(/\r?\n/).map(term=>term.trim()).filter(Boolean))];
      if (keywords.length>40 || keywords.some(term=>[...term].length>80)) throw new Error('最多可添加 40 个词，每个词限 80 字。');
      try {
        await api(`${apiRoot}/outline/${targetCourse}/${chapter.chapter_no}/terms`,{method:'PATCH',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({title,previous,keywords})});
      } catch (error) {
        if (error.status===409 && Array.isArray(error.detail?.keywords)) {
          const newest = form.querySelector('[data-newest]');
          newest.hidden=false;
          newest.onclick=()=>{
            previous=error.detail.keywords; title=error.detail.title;
            form.querySelector('[data-title]').textContent=title;
            form.elements.terms.value=previous.join('\n');
            form.querySelector('[role="alert"]').textContent='';
            newest.hidden=true; form.elements.terms.focus();
          };
        }
        throw error;
      }
      dialog.close(); page=0; chapterNo=chapter.chapter_no; await load();
      container().querySelector('[data-edit-terms]')?.focus(); toast('已保存本章匹配词');
    });
  }
  function outlineImport(trigger) {
    const dialog = openDialog('导入课程目录', `<form><p class="muted">每行填写章节号和标题，可在竖线后追加匹配词。相同章节号将更新该章。</p>
      <label>目录文件（可选）<input name="file" type="file" accept=".txt,.md,text/plain"></label>
      <label>章节与匹配词<textarea name="chapters" rows="7" required placeholder="第1章 关系模型 | 关系代数、笛卡尔积&#10;第2章 SQL查询 | SELECT、JOIN"></textarea></label>
      <label>目录来源<input name="source" maxlength="120" required value="手工导入目录"></label><p role="alert"></p><button class="button">导入到当前课程</button></form>`, trigger);
    const form=dialog.querySelector('form'), targetCourse = courseId;
    form.elements.file.onchange = dialogAction(dialog, async () => {
      const file=form.elements.file.files[0]; if (!file) return;
      if (file.size>128*1024) throw new Error('请使用 128 KB 以内的 UTF-8 文本目录');
      form.elements.chapters.value=await file.text(); form.elements.source.value=file.name.slice(0,120);
    });
    form.onsubmit = dialogAction(dialog, async () => {
      const chapters=form.elements.chapters.value.split(/\r?\n/).filter(s=>s.trim()).map((line,i)=>{
        const lineText=line.normalize('NFKC').trim().replace(/^#{1,6}\s+/,'');
        const match=lineText.match(/^(?:第\s*)?(\d{1,2}|[一二三四五六七八九]?十[一二三四五六七八九]?|[零〇一二三四五六七八九])(?:\s*章\s*|\s*[.、:：]\s*|\s+)([^|｜]+?)(?:\s*[|｜]\s*(.*))?$/);
        if (!match || !match[2].trim()) throw new Error(`第 ${i+1} 行缺少章节号或标题`);
        const digits='零一二三四五六七八九';
        const raw=match[1].replace('〇','零'), parts=raw.split('十');
        const number=/^\d+$/.test(raw) ? Number(raw) : parts.length===1 ? digits.indexOf(raw)
          : (parts[0] ? digits.indexOf(parts[0]) : 1)*10 + (parts[1] ? digits.indexOf(parts[1]) : 0);
        return {chapter_no:number, title:match[2].trim(), keywords:(match[3]||'').split(/[、,，；;]/).map(s=>s.trim()).filter(Boolean)};
      });
      const out = await post(`${apiRoot}/outline`,{course_id:targetCourse, chapters,source:form.elements.source.value.trim()});
      dialog.close(); toast(`已导入 ${out.imported} 章`); await load();
    });
  }

  async function foldersPanel(panel, token) {
    const folders=await api(`${apiRoot}/folders`);
    if (generation!==token) return;
    if (!folders.some(f=>f.folder_id===folderId)) { folderId=folders[0]?.folder_id || null; page=0; }
    panel.innerHTML=`<div class="knowledge-heading"><div><h2>跨课程专题夹</h2><p class="muted">阅读消息时可同时收入多个专题夹，回顾时点原文继续阅读。</p></div><button type="button" class="button" data-new-folder>新建专题夹</button></div>
      ${folders.length ? `<div class="knowledge-split"><div class="knowledge-map-box"><div class="knowledge-map-filter"><input type="search" data-filter-folders aria-label="筛选专题夹名称" maxlength="80" placeholder="查找专题夹"></div><p class="muted knowledge-filter-count" data-visible-folders role="status"></p><nav class="knowledge-folders" aria-label="专题夹列表">${folders.map(f=>`<button type="button" data-folder="${f.folder_id}" aria-pressed="${f.folder_id===folderId}"><strong>${h(f.name)}</strong><small>${f.message_count} 条消息 · ${f.course_count} 门课</small></button>`).join('')}</nav></div><article class="panel" data-folder-detail></article></div>` : '<div class="panel empty-state">还没有专题夹。可先建一个，如“数据库期末”。</div>'}`;
    panel.querySelector('[data-new-folder]').onclick=e=>editFolder(e.currentTarget,null);
    const detail=panel.querySelector('[data-folder-detail]');
    if (!detail) return;
    async function folderDetail() {
      const readToken=++listGeneration, folder=folders.find(f=>f.folder_id===folderId);
      if (!folder) return;
      await window.folderLookup.mount(detail,{folder,page,size,setPage:p=>{page=p;},wireJump,edit:editFolder,refresh:load,
        isCurrent:()=>generation===token && listGeneration===readToken,
        delete(trigger,data) {
          const dialog=openDialog('删除专题夹', `<form><p>删除「${h(data.name)}」及其中的 ${data.all_count} 条收藏关系？原始消息将继续保存在会话库。</p><p role="alert"></p><button class="button">确认删除专题夹</button></form>`,trigger);
          dialog.querySelector('form').onsubmit=dialogAction(dialog,async()=>{
            await api(`${apiRoot}/folders/${data.folder_id}`,{method:'DELETE'}); folderId=null;page=0;
            dialog.close(); toast('已删除专题夹'); await load();
          });
        },
        async remove(mid) {
          await api(`${apiRoot}/folders/${folder.folder_id}/messages/${mid}`,{method:'DELETE'}); toast('已从专题夹移除'); await load();
        }});
    }
    const choices = [...panel.querySelectorAll('[data-folder]')];
    async function selectFolder(btn) {
      folderId=Number(btn.dataset.folder); page=0;
      choices.forEach(b=>b.setAttribute('aria-pressed',String(b===btn)));
      await folderDetail();
    }
    choices.forEach(btn=>btn.onclick=run(() => selectFolder(btn)));
    const search = panel.querySelector('[data-filter-folders]');
    search.value = folderQuery;
    async function applyFilter(force=false) {
      folderQuery = search.value;
      const term = compactText(folderQuery);
      for (const button of choices) button.hidden = !compactText(button.querySelector('strong').textContent).includes(term);
      const visible = choices.filter(b=>!b.hidden);
      panel.querySelector('[data-visible-folders]').textContent = `${visible.length} / ${choices.length} 个专题夹`;
      if (!visible.length) {
        ++listGeneration;
        detail.innerHTML = '<p class="empty-state">没有匹配的专题夹。</p><button class="small-button" data-reset-folders>清除筛选</button>';
        detail.querySelector('[data-reset-folders]').onclick = run(async () => {
          search.value=''; search.focus(); await applyFilter(true);
        });
      } else if (!visible.some(b=>Number(b.dataset.folder)===folderId)) {
        await selectFolder(visible[0]);
      } else if (force || detail.querySelector('[data-reset-folders]')) {
        await folderDetail();
      }
    }
    search.oninput = run(() => applyFilter());
    const nav = panel.querySelector('.knowledge-folders');
    const moveFocus = event => {
      if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
      const visible = choices.filter(b => !b.hidden);
      const index = visible.indexOf(event.target);
      const targets = {ArrowDown:Math.min(index+1,visible.length-1),ArrowUp:Math.max(index-1,0),Home:0,End:visible.length-1};
      if (!Object.hasOwn(targets,event.key) || (event.target===search && event.key!=='ArrowDown')) return;
      event.preventDefault(); visible[targets[event.key]]?.focus();
    };
    search.onkeydown = moveFocus; nav.onkeydown = moveFocus;
    await applyFilter(true);
  }
  function editFolder(trigger, existing) {
    const dialog=openDialog(existing?'重命名专题夹':'新建专题夹',`<form><label>专题夹名称<input name="name" required maxlength="80" autofocus placeholder="例如，数据库期末" value="${h(existing?.name||folderQuery)}"></label><p role="alert"></p><button class="button">保存专题夹</button></form>`,trigger);
    const form=dialog.querySelector('form');
    form.onsubmit=dialogAction(dialog,async()=>{
      const payload={name:form.elements.name.value.trim()};
      const result=existing ? await api(`${apiRoot}/folders/${existing.folder_id}`,{method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)}) : await post(`${apiRoot}/folders`,payload);
      folderId=result.folder_id;folderQuery='';page=0;dialog.close();toast('已保存专题夹');await load();
    });
  }
  async function membershipDialog(mid, trigger) {
    const dialog = openDialog('收入专题夹', `<label>查找专题夹<input type="search" data-find-folder maxlength="80" placeholder="输入专题夹名称" autofocus aria-controls="folder-choices-${mid}"></label>
      <p class="field-hint" data-folder-count role="status"></p><div id="folder-choices-${mid}" data-checklist role="group" aria-label="选择存放此消息的专题夹">${busyRegion()}</div>
      <p class="field-hint">按 ↓ 进入结果，空格勾选，Ctrl / ⌘ + Enter 保存。</p>
      <form data-create><label>新建专题夹<input type="text" name="name" maxlength="80" required placeholder="专题夹名称"></label><button class="small-button">新建并选中</button></form>
      <p role="alert"></p><button class="button" data-save disabled>保存选择</button>`,trigger);
    const checklist = dialog.querySelector('[data-checklist]');
    const search = dialog.querySelector('[data-find-folder]');
    const count = dialog.querySelector('[data-folder-count]');
    const save = dialog.querySelector('[data-save]');
    const create = dialog.querySelector('[data-create]');
    let deferredFocus = false, loaded = false;
    create.elements.name.disabled = true;
    create.querySelector('button').disabled = true;
    search.addEventListener('keydown', event => {
      if (!loaded && event.key === 'ArrowDown' && !event.isComposing) {
        event.preventDefault(); deferredFocus = true;
      }
    });
    const rows = await api(`${apiRoot}/folders?message_id=${mid}`).catch(error => {
      if (!dialog.isConnected) return null;
      retryRegion(checklist,error,async () => {
        dialog.close(); await membershipDialog(mid,trigger);
      });
      return null;
    });
    if (!rows || !dialog.isConnected) return;
    const before = new Set(rows.filter(folder => folder.contains_message).map(folder => folder.folder_id));
    const choices = [];
    const empty = document.createElement('p');
    empty.className = 'muted';
    checklist.replaceChildren(empty);

    function filter() {
      const term = compactText(search.value);
      for (const choice of choices) choice.label.hidden = !choice.key.includes(term);
      const shown = choices.filter(choice => !choice.label.hidden).length;
      const selected = choices.filter(choice => choice.input.checked).length;
      count.textContent = `显示 ${shown} / ${choices.length} 个专题夹，已选 ${selected} 个`;
      empty.hidden = shown > 0;
      empty.textContent = !choices.length ? '还没有专题夹，可以在下方新建。' : '没有匹配的专题夹。';
    }
    function appendChoice(folder, checked) {
      const label = document.createElement('label');
      label.className = 'knowledge-check';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.value = folder.folder_id;
      input.checked = checked;
      input.onchange = filter;
      label.append(input, document.createTextNode(folder.name));
      checklist.append(label);
      choices.push({key:compactText(folder.name), input, label});
    }
    rows.forEach(folder => appendChoice(folder, before.has(folder.folder_id)));
    filter();
    loaded = true;
    create.elements.name.disabled = false;
    create.querySelector('button').disabled = false;
    save.disabled = false;
    if (document.activeElement === search) {
      if (!rows.length) create.elements.name.focus();
      else if (deferredFocus) choices.find(choice=>!choice.label.hidden)?.input.focus();
    }

    search.oninput = filter;
    dialog.addEventListener('keydown', event => {
      if (event.isComposing) return;
      if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
        event.preventDefault();
        if (!save.disabled) save.click();
        return;
      }
      const visible = choices.filter(choice => !choice.label.hidden);
      if (!visible.length) return;
      if (event.target === search && event.key === 'ArrowDown') {
        event.preventDefault(); visible[0].input.focus(); return;
      }
      const active = visible.findIndex(choice => choice.input === event.target);
      if (active < 0) return;
      const targets = {ArrowDown:Math.min(active+1,visible.length-1),ArrowUp:Math.max(active-1,0),
        Home:0,End:visible.length-1};
      if (Object.hasOwn(targets,event.key)) {
        event.preventDefault(); visible[targets[event.key]].input.focus();
      }
    });
    create.onsubmit = dialogAction(dialog,async () => {
      save.disabled = true;
      try {
        const row = await post(`${apiRoot}/folders`, {name:create.elements.name.value.trim()});
        appendChoice(row,true); create.reset();
        search.value = ''; filter();
        choices[choices.length-1].input.focus();
      } finally { save.disabled = false; }
    });
    save.onclick = dialogAction(dialog,async () => {
      save.disabled = true;
      try {
        const after = new Set(choices.filter(c => c.input.checked).map(c => Number(c.input.value)));
        await post(`${apiRoot}/messages/${mid}/folders`, {
          add:[...after].filter(id => !before.has(id)), remove:[...before].filter(id => !after.has(id))
        });
        dialog.close(); toast('已保存专题夹选择');
      } finally { save.disabled = false; }
    });
  }
  function mountMessageTools(detail) {
    const hit = state.items.find(item => String(item.conversation_id) === String(state.selected));
    if (hit?.ranking_evidence && state.searchQuery && $('#search-mode').value === 'hybrid') {
      const e = hit.ranking_evidence;
      const source = e.source === 'title' ? '会话标题' : e.source === 'summary' ? '会话摘要' : `消息 #${e.seq_no}`;
      const labels = {phrase:'整句匹配', terms:'词项覆盖', concepts:'相关概念', vector:'单条消息向量', title:'标题加权', conversation:'会话消息综合'};
      const items = Object.entries(e.contributions).filter(([,value]) => value > 0);
      const terms = e.matched_terms.length ? `<p><b>命中词项</b> ${e.matched_terms.map(h).join('、')}</p>` : '';
      const concepts = e.concepts.length ? `<p><b>概念关联</b> ${e.concepts.map(c => `${h(c.query)} → ${h(c.hit)}`).join('、')}</p>` : '';
      const locate = hit.matched_message_id ? `<button type="button" class="small-button" data-locate-result>定位匹配消息 #${hit.match_seq_no}</button>` : '';
      const box = document.createElement('details');
      box.className = 'knowledge-ranking';
      box.innerHTML = `<summary>检索排名依据 · 第 ${hit.rank} 名</summary>
        <p>“${h(state.searchQuery)}”的最佳匹配片段来自${source}。本次会话综合得分 ${hit.score.toFixed(2)}。</p>
        <blockquote>${h(e.excerpt)}</blockquote>${terms}${concepts}
        ${e.cosine === null ? '' : `<p><b>消息与问题的向量余弦相似度</b> ${e.cosine.toFixed(3)}</p>`}
        ${e.supporting_messages?.length ? `<p><b>综合得分参考的消息</b> ${e.supporting_messages.map(m=>`#${Number(m.seq_no)}（${m.cosine.toFixed(3)}）`).join('、')}。取这些消息的平均余弦相似度参与排序。</p>` : ''}
        <dl class="knowledge-score">${items.map(([name,value]) => `<div><dt>${h(labels[name])}</dt><dd>+${value.toFixed(2)}</dd></div>`).join('')}</dl>${locate}`;
      detail.querySelector('.detail-summary')?.after(box);
      const button = box.querySelector('[data-locate-result]');
      if (button) button.onclick = () => {
        const message = detail.querySelector(`.message[data-message-id="${hit.matched_message_id}"]`);
        if (!message) return;
        message.scrollIntoView({block:'center'});
        message.tabIndex = -1; message.focus({preventScroll:true});
      };
    }
    detail.querySelectorAll('.message[data-message-id]').forEach(message=>{
      if (message.querySelector('[data-topic-message]')) return;
      const btn=document.createElement('button');
      btn.type='button';btn.className='small-button';btn.dataset.topicMessage=message.dataset.messageId;btn.textContent='收入专题夹';
      btn.onclick=run(()=>membershipDialog(Number(message.dataset.messageId),btn));
      (message.querySelector('.review-entry')||message).append(btn);
    });
  }

  async function dependencyPanel(panel) {
    await window.dependencyReview.mount(panel,courseOptions(state.courses,courseId),async pointId=>{
      await switchView('vocab');
      await window.vocabulary.openPointNotes(pointId);
    });
  }
  async function indexPanel(panel,token) {
    panel.innerHTML = `<div class="knowledge-heading"><div><h2>本机语义索引</h2><p class="muted">bge-m3 在本机按批处理消息。切换页面后会继续建立索引，已完成的消息可用于语义检索。</p></div></div>
      <article class="panel knowledge-index"><h3>消息覆盖率</h3><progress value="0" max="1" aria-label="已索引消息"></progress>
      <p aria-live="polite" data-index-status>正在读取进度…</p><p class="muted" data-job-status></p><p role="alert" data-index-error></p>
      <div class="knowledge-controls"><button class="button" data-build disabled>建立索引</button><button class="small-button" data-stop hidden>暂停索引</button>
      <button class="small-button" data-refresh>刷新进度</button><button class="small-button" data-go-import hidden>导入会话</button><button class="text-button" data-library>前往会话库 →</button></div></article>`;
    const progressEl = panel.querySelector('progress'), label = panel.querySelector('[data-index-status]');
    const jobLabel = panel.querySelector('[data-job-status]'), error = panel.querySelector('[data-index-error]');
    const build = panel.querySelector('[data-build]'), pause = panel.querySelector('[data-stop]');
    let latest = null, syncSequence = 0;
    const visible = () => token === generation && state.view === 'knowledge' && panel.isConnected;

    function render(s) {
      latest = s;
      const job = s.job || {status:'idle'};
      const running = ['running','pausing'].includes(job.status);
      const complete = s.indexed === s.total;
      const text = `${s.indexed} / ${s.total} 条消息已建立索引`;
      progressEl.max = s.total || 1; progressEl.value = s.indexed;
      progressEl.setAttribute('aria-valuetext',text); label.textContent = text;
      const states = {running:'后台建立中',pausing:'正在处理最后一批，随后暂停',paused:'已暂停',failed:'本批处理失败'};
      if (running || job.status === 'paused' || job.status === 'failed') {
        jobLabel.textContent = `${states[job.status]} · 本轮新增 ${job.processed} 条 · 还剩 ${Math.max(0,s.total-s.indexed)} 条`;
      } else if (!s.total) {
        jobLabel.textContent = '导入会话后即可建立索引。';
      } else {
        jobLabel.textContent = complete ? '当前消息均可参与向量检索。' : `还剩 ${s.total-s.indexed} 条消息可加入语义索引。`;
      }
      error.textContent = job.error || '';
      panel.querySelector('[data-go-import]').hidden = s.total > 0;
      build.disabled = running || complete;
      build.textContent = running ? '任务进行中' : !s.total ? '暂无可索引消息' : complete ? '索引已就绪'
        : job.status === 'failed' ? '重试剩余消息' : s.indexed || job.status === 'paused' ? '继续建立索引' : '建立索引';
      pause.hidden = !running;
      pause.disabled = job.status === 'pausing';
      pause.textContent = job.status === 'pausing' ? '正在暂停…' : '处理完本批后暂停';
      if (running && !document.hidden) indexTimer = setTimeout(() => refresh(),850);
    }
    async function refresh(action) {
      if (!visible()) return;
      const sequence = ++syncSequence;
      clearTimeout(indexTimer);
      if (action) {build.disabled = true; pause.disabled = true;}
      try {
        const s = action ? await post(`${apiRoot}/index/${action}`,{}) : await api(`${apiRoot}/index`);
        if (visible() && sequence === syncSequence) render(s);
      } catch (e) {
        if (!visible() || sequence !== syncSequence) return;
        if (latest) render(latest);
        error.textContent = e.message || '无法读取索引进度';
        if (!latest) jobLabel.textContent = '可使用“刷新进度”重新连接。';
      }
    }
    refreshIndexView = () => refresh();
    build.onclick = () => refresh('start');
    pause.onclick = () => refresh(`pause${latest?.job?.id ? '?job_id='+encodeURIComponent(latest.job.id) : ''}`);
    panel.querySelector('[data-refresh]').onclick = () => refresh();
    panel.querySelector('[data-go-import]').onclick = run(() => switchView('data'));
    panel.querySelector('[data-library]').onclick = run(async () => {
      const mode = document.querySelector('#search-mode');
      if (mode) mode.value = 'hybrid';
      state.offset = 0; await switchView('library'); document.getElementById('query').focus();
    });
    await refresh();
  }

  async function load() {
    clearTimeout(indexTimer); refreshIndexView = null;
    window.dependencyReview.dispose();
    const token=++generation;
    const root=container(); if(!root) return;
    root.innerHTML=`<div class="segmented knowledge-tabs" aria-label="知识整理工具">${tabs.map(([key,name])=>`<button type="button" class="segmented-button ${key===current?'active':''}" data-knowledge-tab="${key}" aria-pressed="${key===current}">${name}</button>`).join('')}</div><div data-knowledge-panel>${busyRegion()}</div>`;
    root.querySelectorAll('[data-knowledge-tab]').forEach(btn=>btn.onclick=run(async()=>{
      current=btn.dataset.knowledgeTab; page=0; await load();
    }));
    const panel=root.querySelector('[data-knowledge-panel]');
    const panels={outline:outlinePanel,folders:foldersPanel,dependency:dependencyPanel,index:indexPanel};
    try { await panels[current](panel,token); }
    catch (error) { if (token===generation) retryRegion(panel,error,load); }
  }
  function captureViewState() {
    const active = document.activeElement;
    const source = active?.closest('[data-open-cid]');
    return {tab:current, courseId, chapterNo, folderId, folderQuery, page, query:outlineQuery, coveredOnly,
      review:current === 'outline' ? window.chapterReview?.capture() : null,
      folderMessages:current === 'folders' ? window.folderLookup.capture() : null,
      dependency:current === 'dependency' ? window.dependencyReview.capture() : null,
      pendingSource:Boolean(source?.closest('[data-pending-list]')),
      source:source ? {cid:Number(source.dataset.openCid),mid:Number(source.dataset.openMid)||null} : lastSource,
      focusSearch:active?.matches('[data-outline-search], [data-filter-folders]') || false,
      mapScroll:container().querySelector('.knowledge-map')?.scrollTop || 0,
      folderScroll:container().querySelector('.knowledge-folders')?.scrollTop || 0};
  }
  async function restoreViewState(saved) {
    if (!saved || typeof saved !== 'object') return;
    current = tabs.some(([key]) => key === saved.tab) ? saved.tab : 'outline';
    const numberOrNull = value => Number.isSafeInteger(value) && value >= 0 ? value : null;
    courseId = numberOrNull(saved.courseId); chapterNo = numberOrNull(saved.chapterNo);
    if (current === 'outline') window.chapterReview?.restore(saved.review);
    if (current === 'folders') window.folderLookup.restore(saved.folderMessages);
    if (current === 'dependency') window.dependencyReview.restore(saved.dependency);
    folderId = numberOrNull(saved.folderId); page = numberOrNull(saved.page) || 0;
    coveredOnly = saved.coveredOnly === true;
    outlineQuery = typeof saved.query === 'string' ? saved.query.slice(0,100) : '';
    folderQuery = typeof saved.folderQuery === 'string' ? saved.folderQuery.slice(0,80) : '';
    lastSource = saved.source || null;
    await load();
    if (state.view !== 'knowledge') return;
    const root = container();
    const map = root.querySelector('.knowledge-map'), folders = root.querySelector('.knowledge-folders');
    if (map) map.scrollTop = Number(saved.mapScroll) || 0;
    if (folders) folders.scrollTop = Number(saved.folderScroll) || 0;
    const sourceArea = saved.pendingSource ? root.querySelector('[data-pending-list]') : root;
    const source = lastSource && [...(sourceArea?.querySelectorAll('[data-open-cid]') || [])].find(b =>
      Number(b.dataset.openCid) === Number(lastSource.cid) && Number(b.dataset.openMid || 0) === Number(lastSource.mid || 0));
    const filter = root.querySelector('[data-outline-search], [data-filter-folders]');
    const fallback = saved.pendingSource ? sourceArea?.querySelector('[data-open-cid]') || root.querySelector('[data-pending-toggle]') || filter
      : current === 'folders' ? root.querySelector('[data-folder-results] [data-open-cid]') || root.querySelector('[data-folder-query]') || filter : filter;
    const focus = saved.focusSearch ? filter : source || (lastSource ? fallback : null);
    focus?.focus({preventScroll:true});
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(indexTimer);
    else if (state.view === 'knowledge' && current === 'index') refreshIndexView?.();
  });
  async function weakSearchDialog(trigger, snapshot = {}) {
    const {offset: savedOffset, search_mode: mode, ...criteria} = window.studyNavigation.filters();
    if (mode !== 'hybrid' || !criteria.q.trim()) return;
    const limit = 8;
    let offset = Number.isSafeInteger(snapshot.offset) ? Math.max(0, snapshot.offset) : 0;
    const params = new URLSearchParams({limit, evidence:'weak'});
    Object.entries(criteria).forEach(([key, value]) => { if (value) params.set(key, value); });
    const dialog = openDialog('较弱的匹配线索', `<p>“${h(criteria.q)}”</p><p class="muted">这些会话只匹配了部分词项、相近概念或较低的向量分数。可打开原文核对。</p>
      <p data-weak-count role="status" tabindex="-1"></p><div data-result-rows></div>
      <nav class="pagination" aria-label="线索分页"><button type="button" class="small-button" data-prev>上一页</button>
      <button type="button" class="small-button" data-next>下一页</button></nav><p role="alert"></p>`, trigger);
    dialog.classList.add('knowledge-results-dialog');
    const body = dialog.querySelector('[data-result-rows]'), count = dialog.querySelector('[data-weak-count]');
    const prev = dialog.querySelector('[data-prev]'), next = dialog.querySelector('[data-next]');
    const routeAtOpen = location.hash;
    let openingSource = false;
    function forgetClosedDialog() {
      if (openingSource || location.hash !== routeAtOpen || !history.state?.viewContext?.weak) return;
      const {weak, ...rest} = history.state.viewContext;
      history.replaceState({...history.state,viewContext:rest}, '');
    }
    const onRoute = () => { if (dialog.open) dialog.close(); };
    window.addEventListener('hashchange', onRoute);
    dialog.addEventListener('cancel', forgetClosedDialog);
    dialog.addEventListener('close', () => {forgetClosedDialog(); window.removeEventListener('hashchange', onRoute);}, {once:true});
    async function show(focusId) {
      body.inert = true;
      prev.disabled = next.disabled = true;
      count.textContent = '正在读取线索…';
      let result;
      try {
        do {
          params.set('offset', offset);
          result = await api(`${apiRoot}/search?${params}`);
          if (!dialog.open) return;
          if (offset === 0 || offset < result.total) break;
          offset = Math.max(0, Math.floor((result.total - 1) / limit) * limit);
        } while (true);
        body.innerHTML = result.items.map(row => {
          const e = row.ranking_evidence;
          const evidence = e.matched_terms.length ? '命中 '+e.matched_terms.join('、')
            : e.concepts.length ? '关联 '+e.concepts.map(c=>c.hit).join('、') : '仅有关联的消息向量';
          return `<article><button type="button" class="text-button" data-weak-cid="${row.conversation_id}" data-mid="${row.matched_message_id || ''}">${h(row.title)}</button>
            <small>${h(row.course_name)} · ${h(evidence)}</small><p>${h(e.excerpt)}</p></article>`;
        }).join('');
        body.scrollTop = 0;
        count.textContent = result.total ? `共 ${result.total} 条 · 第 ${offset / limit + 1} / ${Math.ceil(result.total / limit)} 页` : '当前筛选范围内已没有较弱线索。';
        body.querySelectorAll('[data-weak-cid]').forEach(button => {
          button.onclick = run(async () => {
            openingSource = true;
            weakOrigin = {offset, cid:Number(button.dataset.weakCid),criteria:JSON.stringify(window.savedSearches.currentCriteria())};
            try {
              const reading = openLibraryMessage(weakOrigin.cid, Number(button.dataset.mid) || null);
              dialog.close();
              await reading;
            } finally { weakOrigin = null; }
          });
        });
        prev.disabled = offset === 0;
        next.disabled = offset + limit >= result.total;
        dialog.querySelector('nav').hidden = result.total <= limit;
        body.inert = false;
        if (focusId) (body.querySelector(`[data-weak-cid="${Number(focusId)}"]`) || body.querySelector('button') || count).focus();
        else if (focusId === 0) count.focus();
      } catch (error) {
        if (!dialog.open) return;
        body.inert = false;
        count.textContent = '';
        retryRegion(body, error, () => show(focusId));
      }
    }
    prev.onclick = () => { offset = Math.max(0, offset - limit); show(0); };
    next.onclick = () => { offset += limit; show(0); };
    await show(snapshot.cid);
  }

  function renderSearchStatus(result, query) {
    window.vocabularyAssociations?.render(query);
    const previous = document.querySelector('#knowledge-search-status');
    const partial = result.retrieval==='vector+lexical' && result.vector_messages < result.scope_messages;
    const indexHint = partial || result.retrieval === 'concept+lexical';
    if (!query || !result.scope_messages || (!indexHint && !result.weak_total && !result.unseen_identifiers?.length)) {previous?.remove(); return;}
    const status = previous || document.createElement('div');
    status.id = 'knowledge-search-status';
    status.className = 'knowledge-search-status';
    status.setAttribute('role','status');
    const reason = partial ? `当前范围有 ${result.vector_messages} / ${result.scope_messages} 条消息参与向量匹配，其余消息可按词项与概念检索。`
      : result.model_unavailable ? '本机向量模型暂未连接，已使用词项与概念检索。'
      : '当前范围使用词项与概念检索。建立本机消息索引后可加入向量匹配。';
    const missing = result.unseen_identifiers?.length ? `当前范围没有出现 ${result.unseen_identifiers.map(h).join('、')}。` : '';
    status.innerHTML = `${indexHint ? `<span>${h(reason)}</span><button type="button" class="text-button" data-index>管理语义索引</button>` : ''}
      ${missing ? `<span>${missing}</span>` : ''}
      ${result.weak_total ? `<button type="button" class="text-button" data-weak-list aria-haspopup="dialog">查看较弱线索（${result.weak_total}）</button>` : ''}`;
    const index = status.querySelector('[data-index]'), weak = status.querySelector('[data-weak-list]');
    if (weak) weak.onclick = run(() => weakSearchDialog(weak));
    if (index) index.onclick = run(async () => {
      current = 'index'; page = 0; await switchView('knowledge');
    });
    if (!previous) document.querySelector('#library .library-sub')?.after(status);
  }
  window.knowledge={load,mountMessageTools,captureViewState,restoreViewState,renderSearchStatus,
    captureWeakSearch:()=>weakOrigin,
    async restoreWeakSearch(snapshot) {
      const trigger = document.querySelector('#knowledge-search-status [data-weak-list]');
      if (trigger && snapshot?.criteria === JSON.stringify(window.savedSearches.currentCriteria())) await weakSearchDialog(trigger, snapshot);
    }};
})();
