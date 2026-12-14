// 导入: upload or scan, analyze new conversations, batch history with undo.
import {h, clear, icon, tag, nameTag, colorFor, outcomeTag, button, busy, toast, toastError, confirmDialog, fmtTime, truncate,
  pageTitle, callout, menu, spinner} from './ui.js';
import {api, get, post, del} from './api.js';
import {setTop, page} from './layout.js';
import {DbView} from './db.js';
import {state, refreshMe, invalidateCourses} from './state.js';
import {openCardPeek, cardTitle} from './cardpeek.js';

const PLATFORMS = ['auto', 'ChatGPT', 'Codex', 'Claude Code', 'Pi', 'DeepSeek', 'Gemini CLI'];
const ANALYZE_CHUNK = 8;

export async function render(root) {
  setTop([{label: '导入', icon: 'import'}]);
  const el = page(root, {wide: true});
  el.append(pageTitle('导入'));

  let platform = 'auto';
  const fileInput = h('input', {type: 'file', multiple: true, accept: '.json,.jsonl,.zip,.zst,.zstd', hidden: true});
  const uploadBtn = button('上传文件', {kind: 'blue', icon: 'upload'});
  const scanBtn = button('扫描本机', {icon: 'scan'});
  const platBtn = h('button', {class: 'chip'});
  const drawPlat = () => { clear(platBtn); platBtn.className = 'chip' + (platform !== 'auto' ? ' on' : ''); platBtn.append(icon('monitor'), h('span', null, `平台：${platform === 'auto' ? '自动识别' : platform}`), icon('chevron-down')); };
  drawPlat();
  platBtn.onclick = () => menu(platBtn, PLATFORMS.map(p => ({label: p === 'auto' ? '自动识别' : p, checked: p === platform, onClick: () => { platform = p; drawPlat(); }})), {width: 200});

  const drop = h('label', {class: 'dropzone'}, icon('file'), h('span', null, 'conversations.json / .zip / .jsonl'), h('span', {class: 'spacer'}), uploadBtn, scanBtn, platBtn);
  drop.prepend(fileInput);
  uploadBtn.onclick = e => { e.preventDefault(); fileInput.click(); };
  fileInput.onchange = () => { if (fileInput.files.length) doUpload([...fileInput.files]); fileInput.value = ''; };
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('over'); if (e.dataTransfer.files.length) doUpload([...e.dataTransfer.files]); });
  scanBtn.onclick = e => { e.preventDefault(); busy(scanBtn, async () => {
    try { showResult(await post('/api/import/scan')); } catch (err) { toastError(err); }
  }); };

  const resultBox = h('div', {class: 'import-result'});
  const analyzeBox = h('div');
  el.append(drop, resultBox, analyzeBox);

  async function doUpload(files) {
    if (files.length > 20) { toast('一次最多 20 个文件', {error: true}); return; }
    const form = new FormData();
    for (const f of files) form.append('files', f);
    form.append('platform', platform);
    await busy(uploadBtn, async () => {
      try { showResult(await api('/api/import', {method: 'POST', form})); }
      catch (e) { toastError(e); }
    });
  }

  function showResult(res) {
    clear(resultBox);
    const ids = res.conversation_ids || [];
    const stats = h('div', {class: 'import-stats'},
      h('span', null, res.file_name || ''),
      h('span', {class: 'muted'}, '新增', h('b', null, String(res.added ?? 0))),
      h('span', {class: 'muted'}, '续上', h('b', null, String(res.updated ?? 0))),
      h('span', {class: 'muted'}, '跳过', h('b', null, String(res.skipped ?? 0))));
    const body = [stats];
    if (res.errors?.length) body.push(h('ul', {class: 'err-list'}, res.errors.slice(0, 20).map(e => h('li', null, e)), res.errors.length > 20 ? h('li', null, `另有 ${res.errors.length - 20} 条`) : null));
    if (ids.length) {
      const go = button(`分析 ${ids.length} 段会话`, {kind: 'blue', icon: 'sparkle'});
      go.onclick = () => { go.parentElement.remove(); analyze(ids); };
      body.push(h('div', {class: 'row mt12'}, go));
    }
    const c = callout(ids.length ? 'check' : 'info', body);
    if (res.errors?.length && !ids.length) c.classList.add('red');
    resultBox.append(c);
    batches.reload();
    refreshMe();
  }

  async function analyze(ids) {
    clear(analyzeBox);
    const bar = h('div', {style: {width: '0%'}});
    const label = h('span', null, `分析中 0 / ${ids.length}`);
    const prog = h('div', null, h('div', {class: 'progress-line'}, spinner(), label), h('div', {class: 'progress'}, bar));
    const list = h('div');
    analyzeBox.append(h('div', {class: 'db-title'}, '分析结果'), prog, list);
    let doneN = 0, added = 0;
    const sources = new Set();
    for (let i = 0; i < ids.length; i += ANALYZE_CHUNK) {
      const chunk = ids.slice(i, i + ANALYZE_CHUNK);
      try {
        const res = await post('/api/analyze', {conversation_ids: chunk});
        added += res.cards_added || 0;
        for (const it of res.items || []) { sources.add(it.source); list.append(resultItem(it)); }
      } catch (e) {
        list.append(h('div', {class: 'result-item'}, h('div', {class: 'result-err'}, e.message)));
      }
      doneN += chunk.length;
      bar.style.width = `${Math.round(doneN / ids.length * 100)}%`;
      label.textContent = `分析中 ${doneN} / ${ids.length}`;
    }
    invalidateCourses();
    refreshMe();
    clear(prog);
    const goPending = button('去确认', {kind: 'blue', icon: 'inbox'});
    goPending.onclick = () => { location.hash = '#/pending'; };
    prog.append(h('div', {class: 'row', style: {margin: '4px 0 10px'}},
      h('span', {class: 'muted', style: {fontSize: '14px'}}, `${ids.length} 段会话 · ${added} 张待确认`),
      h('span', {class: 'spacer'}), added ? goPending : null));
  }

  function resultItem(it) {
    const cards = it.cards || [];
    return h('div', {class: 'result-item'},
      h('div', {class: 'result-title'}, h('a', {href: `#/conversation/${it.conversation_id}`}, it.title || '无标题'),
        it.source === 'rules' || it.source === 'rule' ? tag('本机规则', 'default') : null),
      h('div', {class: 'result-props'},
        h('span', {class: 'lbl'}, '课程'), it.course_name ? nameTag(it.course_name) : h('span', {class: 'faint'}, '空'),
        h('span', {class: 'lbl'}, '知识点'), it.point_name ? nameTag(it.point_name) : h('span', {class: 'faint'}, '空'),
        (it.tags || []).length ? [h('span', {class: 'lbl'}, '标签'), ...(it.tags || []).map(t => tag(typeof t === 'string' ? t : t.tag_name, colorFor(typeof t === 'string' ? t : t.tag_name)))] : null),
      it.error ? h('div', {class: 'result-err'}, `模型失败：${it.error}`) : null,
      cards.length ? h('div', {class: 'mini-cards'}, cards.map(c => h('div', {class: 'mini-card', style: {cursor: 'pointer'}, onclick: () => openCardPeek(c)},
        h('span', {class: 'front'}, cardTitle(c)), outcomeTag(c.outcome),
        c.stuck ? h('span', {class: 'stuck'}, c.stuck) : null))) : null);
  }

  // unanalyzed backlog
  const backlog = h('div');
  el.append(backlog);
  const drawBacklog = () => {
    clear(backlog);
    const n = state.me?.counts?.unanalyzed;
    if (!n || analyzeBox.childElementCount) return;
    const btn = button(`分析未分析的会话（${n}）`, {icon: 'sparkle'});
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        const res = await get('/api/conversations', {analyzed: 0, size: 100});
        const ids = (res.items || []).map(c => c.conversation_id);
        clear(backlog);
        if (ids.length) analyze(ids);
      } catch (e) { toastError(e); btn.disabled = false; }
    };
    backlog.append(h('div', {class: 'row mt8'}, btn));
  };
  drawBacklog();

  // batch history
  el.append(h('div', {class: 'db-title'}, '导入记录'));
  const batches = new DbView({
    search: false,
    sortable: false,
    columns: [
      {key: 'file_name', title: '文件', icon: 'file', width: 260, render: r => h('span', {style: {fontWeight: 500}}, r.file_name || '')},
      {key: 'imported_at', title: '时间', icon: 'clock', width: 150, render: r => h('span', {class: 'muted'}, fmtTime(r.imported_at))},
      {key: 'added', title: '新增', icon: 'number', width: 72, align: 'right'},
      {key: 'updated', title: '续上', icon: 'number', width: 72, align: 'right'},
      {key: 'skipped', title: '跳过', icon: 'number', width: 72, align: 'right'},
      {key: 'conversations', title: '会话', icon: 'number', width: 72, align: 'right'},
      {key: 'messages', title: '消息', icon: 'number', width: 80, align: 'right'},
      {key: 'undo', title: '', icon: '', width: 96, render: r => {
        const b = h('button', {class: 'btn btn-sm row-actions', type: 'button'}, icon('undo'), h('span', null, '撤销'));
        b.onclick = async e => {
          e.stopPropagation();
          const ok = await confirmDialog({text: `删除这次导入的 ${r.conversations ?? 0} 段会话和 ${r.messages ?? 0} 条消息`, ok: '撤销导入'});
          if (!ok) return;
          busy(b, async () => {
            try {
              const res = await del(`/api/batches/${r.batch_id}`);
              toast(`已删除 ${res?.conversations ?? r.conversations} 段会话和 ${res?.messages ?? r.messages} 条消息`);
              batches.reload();
              refreshMe();
            } catch (err) { toastError(err); }
          });
        };
        return b;
      }},
    ],
    rowKey: r => r.batch_id,
    emptyText: '暂无导入记录',
    fetch: ({page, size}) => get('/api/batches', {page, size}),
  });
  el.append(batches.el);
  batches.load();
}
