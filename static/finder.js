(() => {
  const groups = [
    ['日常学习', [
      ['mistakes', '错题本', '疑问 AI 答错 纠错 常错卡 掌握 攻克 待确认 检测'],
      ['library', '搜索会话', '会话库 检索 查找 消息 中文 关键词 语义', '#query'],
      ['review', '到期复习', '复习卡 卡片 答题 记忆', '#due-course','#scheduled-tab'],
      ['review', '考前自测', '提前复习 错题重练 限量 预演', '#round-limit','#rehearsal-tab'],
      ['selfcheck', '闭卷验证', '依赖 AI 不看答案 自己答 回炉 直接要答案 验证'],
      ['prep', '复习计划', '考试计划 备考 日期 章节 日程 复习', '#plan-create input[name="title"]', '#plan-tab'],
      ['prep', '薄弱考题', '备考 往年真题 预测 网上资料 优先练习', '#source-form [name=kind]', '#practice-tab']]],
    ['知识与协作', [
      ['knowledge', '知识整理', '章节导图 专题夹 大纲 函数依赖 同名 冲突 收藏'],
      ['vocab', '词库', '标签 知识点 词条 合并 重命名 别名 笔记', '#vocab-query'],
      ['ask', '资料问答', '提问 问答 引用 勾选 材料 分支 本机模型', '#ask-material-tab', '#ask-material-tab'],
      ['compare', '答案对比', '双答案 匿名 盲评 揭晓 证据 同题 AI 回答', '#answer-query'],
      ['group', '小组库', '小组 成员 分享 共享 同步 协作 隐私预览 片段 脱敏'],
      ['group', 'AI 勘误', '勘误 AI 说错 回扫 修订 复习卡 学情简报 老师 助教']]],
    ['数据与统计', [
      ['overview', '总览', '学习总览 最近阅读 数量 继续阅读'],
      ['stats', '学习周报', '周报 导出 下载 答对率', '#analytics-week','#stats-learning-tab'],
      ['stats', '学习日历', '每日活动 月历 正式复习 自测 笔记', '#calendar-month','#stats-calendar-tab'],
      ['stats', '回答分布', '课程 模型 分布 月份 图表 统计', '#analytics-course','#stats-learning-tab'],
      ['stats', '数据库实验', '查询计划 索引 事务 回滚 关系模式 外键 范式', '#db-experiment-mode','#stats-db-tab'],
      ['ask', '数据查询', '自然语言 SQL Text2SQL 问答 统计 数据库', '#t2s-question', '#ask-sql-tab'],
      ['data', '导入会话', '上传 文件 ChatGPT 增量 续聊 预览', '#import-files'],
      ['data', '导入批次', '批次 来源追踪 溯源 追溯 归档 整批删除 复习卡 卡片 来源文件', '#import-history'],
      ['data', '备份与恢复', '完整备份 备份 SQLite 下载 还原 恢复', '#download-backup']]]
  ];
  const commands = groups.flatMap(([group, items]) => items.map(([view, title, terms, focus, activate]) =>
    ({group,view,title,terms,focus,activate})));
  const dialog = $('#feature-finder'), query = $('#finder-query'), results = $('#finder-results');
  const labels = {recent:'最近阅读',conversation:'会话标题与摘要',message:'消息正文',annotation:'批注',
    card:'复习卡',material:'资料',point_note:'知识点笔记'};
  const kind = $('#finder-kind'), archive = $('#finder-archived');
  let shown = [], cursor = 0, opener, mode = 'commands', offset = 0;
  let pending, timer, generation = 0, previewOpen = false;
  function cancelPending() {
    ++generation;
    clearTimeout(timer);
    pending?.abort();
    pending = null;
  }
  function highlight(next, scroll = true) {
    cursor = Math.max(0, Math.min(next, shown.length - 1));
    const rows = [...results.querySelectorAll('[role=option]')];
    rows.forEach((row,i) => row.setAttribute('aria-selected', String(i === cursor)));
    const active = rows[cursor];
    if (active) {
      query.setAttribute('aria-activedescendant', active.id);
      if (scroll) active.scrollIntoView({block:'nearest'});
    } else query.removeAttribute('aria-activedescendant');
  }
  function render(items, status) {
    shown = items;
    results.replaceChildren();
    let lastGroup;
    for (const [i, c] of shown.entries()) {
      if (lastGroup !== c.group) {
        const head = document.createElement('div'); head.className = 'finder-section';
        head.setAttribute('role','presentation'); head.textContent = c.group; results.append(head); lastGroup = c.group;
      }
      const row = document.createElement('button');
      row.type='button'; row.id='finder-option-'+i; row.setAttribute('role','option'); row.tabIndex=-1;
      const name = document.createElement('span');
      name.textContent=c.title; row.append(name);
      if (c.snippet) {
        const excerpt=document.createElement('span');
        excerpt.className='finder-snippet'; excerpt.textContent=c.snippet; row.append(excerpt);
      }
      row.onclick=run(() => choose(c)); results.append(row);
    }
    $('#finder-count').textContent = status;
    results.scrollTop=0; highlight(0,false);
  }
  async function loadRecords(serial) {
    const filter = kind.value, term = query.value.trim();
    const params = new URLSearchParams({q:term,kind:filter,include_archived:archive.checked,offset});
    pending = new AbortController();
    try {
      const data = await api('/api/library/find?'+params,{signal:pending.signal});
      if (serial !== generation) return;
      const rows = data.items.map(r => ({...r,group:labels[r.kind]}));
      if (filter === 'all' && term) {
        for (const category of data.more) {
          const last = rows.findLastIndex(r => r.kind === category);
          rows.splice(last + 1,0,{group:labels[category],title:'查看全部'+labels[category],filter:category});
        }
      }
      let status = term ? '没有匹配的记录' : '输入关键词搜索学习记录';
      if (term && data.items.length) {
        status = filter==='all' ? '每类最多显示 3 条'
          : '第 '+(offset+1)+'–'+(offset+data.items.length)+' 条 · ↑ ↓ 选择，Enter 打开';
      }
      render(rows,status);
      const hasNext = filter!=='all' && data.more.includes(filter);
      $('#finder-prev').disabled = offset===0;
      $('#finder-next').disabled = !hasNext;
      $('#finder-pages').classList.toggle('hidden',!hasNext && !offset);
    } catch (error) {
      if (serial===generation) render([],error.message || '无法加载学习记录，请重试');
    }
  }
  function search(delay = false) {
    cancelPending();
    $('#finder-pages').classList.add('hidden');
    if (mode === 'commands') {
      const words = query.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
      const rows = commands.filter(c => words.every(w => (c.title+' '+c.group+' '+c.terms).toLocaleLowerCase().includes(w)));
      render(rows,rows.length ? rows.length+' 个功能 · ↑ ↓ 选择，Enter 打开' : '没有匹配的功能');
    } else {
      const serial = generation;
      render([],'搜索中…');
      if (delay) timer=setTimeout(() => loadRecords(serial),160);
      else loadRecords(serial);
    }
  }
  function selectMode(value) {
    mode=value; offset=0;
    const records=mode==='records';
    $('#finder-commands').setAttribute('aria-pressed',String(!records));
    $('#finder-records').setAttribute('aria-pressed',String(records));
    $('#finder-filters').classList.toggle('hidden',!records);
    query.setAttribute('aria-label',records?'搜索学习记录':'搜索功能');
    results.setAttribute('aria-label',records?'学习记录':'搜索结果');
    query.placeholder=records?'输入标题、原文或笔记中的词':'输入功能或操作，例如「周报」「追溯」';
    query.maxLength=160; search(); query.focus();
  }
  function togglePreview(on) {
    previewOpen=on;
    $('#finder-search').classList.toggle('hidden',on);
    $('#finder-preview').classList.toggle('hidden',!on);
    if (on) $('#finder-back').focus();
    else query.focus();
  }
  async function openRecord(row) {
    if (['conversation','message','recent'].includes(row.kind)) {
      dialog.close(); await openLibraryMessage(row.conversation_id,row.message_id); return;
    }
    cancelPending();
    const serial=generation;
    pending=new AbortController();
    try {
      const detail=await api('/api/study/source/'+row.kind+'/'+row.id,{signal:pending.signal});
      if (serial!==generation || !dialog.open) return;
      $('#finder-preview-title').textContent=labels[row.kind]+' · '+detail.title;
      StudyRender.render($('#finder-body'),detail.content,query.value.trim());
      const source=$('#finder-source');
      source.classList.toggle('hidden',!detail.message_id);
      source.onclick=run(async () => { dialog.close(); await openLibraryMessage(detail.conversation_id,detail.message_id); });
      togglePreview(true);
    } catch (error) {
      if (serial===generation) $('#finder-count').textContent=error.message || '无法打开这条记录';
    }
  }
  async function choose(c) {
    if (!c) return;
    if (c.filter) { kind.value=c.filter; offset=0; search(); query.focus(); return; }
    if (c.kind) { await openRecord(c); return; }
    dialog.close();
    await switchView(c.view);
    if (state.view !== c.view) return;
    if (c.activate) $(c.activate)?.click();
    const target = (c.focus ? $(c.focus) : null) || $('#page-title');
    if (target.tabIndex < 0) target.tabIndex = -1;
    target.focus({preventScroll:true}); target.scrollIntoView({block:'center'});
  }
  function open() {
    if (dialog.open) { (previewOpen ? $('#finder-back') : query).focus(); return; }
    opener = document.activeElement;
    query.value=''; kind.value='all'; archive.checked=false;
    dialog.showModal(); togglePreview(false); selectMode('commands');
  }
  function dismiss() {
    dialog.close();
    (opener?.isConnected && opener !== document.body ? opener : $('#nav-finder')).focus({preventScroll:true});
  }
  $('#finder-records').onclick=()=>selectMode('records');
  $('#finder-commands').onclick=()=>selectMode('commands');
  $('#finder-back').onclick=()=>togglePreview(false);
  $('#finder-prev').onclick=()=>{ offset=Math.max(0,offset-12); search(); query.focus(); };
  $('#finder-next').onclick=()=>{ offset+=12; search(); query.focus(); };
  kind.onchange=archive.onchange=()=>{ offset=0; search(); };
  query.addEventListener('input',()=>{ offset=0; search(true); });
  query.addEventListener('keydown',run(async event => {
    if (event.isComposing) return;
    if (event.key === 'Escape') {
      event.preventDefault(); dismiss();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault(); highlight(cursor + (event.key === 'ArrowDown' ? 1 : -1));
    } else if (event.key === 'Enter') {
      event.preventDefault(); await choose(shown[cursor]);
    }
  }));
  $('#nav-finder').onclick=open;
  $('#finder-close').onclick=dismiss;
  dialog.addEventListener('close',cancelPending);
  dialog.addEventListener('cancel',event => { event.preventDefault(); if(previewOpen) togglePreview(false); else dismiss(); });
  document.addEventListener('keydown',event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='k' && !event.isComposing) {
      if (document.querySelector('dialog[open]') && !dialog.open) return;
      event.preventDefault(); open();
    }
  });
  $('.skip-content').onclick=event => {
    event.preventDefault(); $('#main-content').focus({preventScroll:true}); window.scrollTo(0,0);
  };
})();
