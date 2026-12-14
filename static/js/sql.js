// SQL 查询: Text2SQL with baseline / C3.
import {h, clear, icon, button, busy, pageTitle, toggleBlock, errorState, toastError, tag} from './ui.js';
import {get, post} from './api.js';
import {setTop, page} from './layout.js';
import {plainCode} from './render.js';

export async function render(root) {
  setTop([{label: 'SQL 查询', icon: 'database'}]);
  const el = page(root, {wide: true});
  el.append(pageTitle('SQL 查询'));
  let method = 'c3';
  const seg = h('div', {class: 'seg'});
  const drawSeg = () => { clear(seg); for (const [k, l] of [['baseline', '基线'], ['c3', 'C3']]) seg.append(h('button', {type: 'button', class: k === method ? 'on' : '', onclick: () => { method = k; drawSeg(); }}, l)); };
  drawSeg();
  const q = h('textarea', {class: 'field', rows: 1, placeholder: '问题'});
  q.addEventListener('input', () => { q.style.height = 'auto'; q.style.height = Math.min(200, q.scrollHeight) + 'px'; });
  const run = button('运行', {kind: 'blue', icon: 'play'});
  run.style.height = '36px';
  q.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); run.click(); } });
  el.append(h('div', {class: 'sql-input'}, q, seg, run));
  seg.style.marginTop = '4px';

  const schemaBox = toggleBlock('表结构', async body => {
    try { const s = await get('/api/text2sql/schema'); body.append(plainCode(s.schema || '', 'schema')); }
    catch (e) { body.append(errorState(e)); }
  });
  schemaBox.classList.add('mt8');
  el.append(schemaBox);
  const out = h('div', {class: 'mt16'});
  el.append(out);

  run.onclick = () => {
    const question = q.value.trim();
    if (!question) { q.focus(); return; }
    busy(run, async () => {
      try {
        const r = await post('/api/text2sql', {question, method});
        clear(out);
        out.append(plainCode(r.sql || '', 'SQL'));
        out.append(h('div', {class: 'sql-meta'},
          tag(r.method === 'c3' ? 'C3' : '基线', r.method === 'c3' ? 'purple' : 'gray'),
          r.model ? h('span', null, r.model) : null,
          r.elapsed_ms != null ? h('span', null, `${r.elapsed_ms} ms`) : null,
          h('span', null, `${(r.rows || []).length} 行${r.truncated ? '（已截断）' : ''}`)));
        out.append(resultTable(r.columns || [], r.rows || []));
        if (r.c3) out.append(toggleBlock('C3 详情', body => body.append(plainCode(JSON.stringify(r.c3, null, 2), 'json'))));
      } catch (e) { clear(out); out.append(errorState(e)); }
    });
  };
  q.focus();
}

function resultTable(cols, rows) {
  const wrap = h('div', {class: 'dbtable-wrap result-table'});
  if (!cols.length) { wrap.append(h('div', {class: 'db-empty'}, '无结果')); return wrap; }
  const textWidth = s => [...String(s ?? '')].reduce((n, ch) => n + (ch.charCodeAt(0) > 0x2e80 ? 14 : 7.8), 0);
  const widths = cols.map((c, i) => {
    const sample = rows.slice(0, 50).map(r => textWidth(Array.isArray(r) ? r[i] : r[c]));
    return Math.round(Math.min(360, Math.max(80, textWidth(c) + 40, ...sample.map(w => w + 20))));
  });
  const t = h('table', {class: 'dbtable'});
  t.style.width = widths.reduce((a, b) => a + b, 0) + 'px';
  t.append(h('colgroup', null, widths.map(w => h('col', {style: {width: w + 'px'}}))));
  t.append(h('thead', null, h('tr', null, cols.map(c => h('th', null, h('div', {class: 'th'}, icon('text'), h('span', null, c)))))));
  const tb = h('tbody');
  for (const r of rows) {
    tb.append(h('tr', null, cols.map((c, i) => {
      const v = Array.isArray(r) ? r[i] : r[c];
      return h('td', {class: typeof v === 'number' ? 'num' : ''}, h('div', {class: 'cell', title: v == null ? '' : String(v)}, v == null ? h('span', {class: 'faint'}, 'NULL') : String(v)));
    })));
  }
  t.append(tb);
  wrap.append(t);
  if (!rows.length) wrap.append(h('div', {class: 'db-empty'}, '无结果'));
  return wrap;
}
