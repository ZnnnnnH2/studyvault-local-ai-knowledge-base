// 统计: totals, per-point table, platforms, last 12 weeks.
import {h, clear, icon, tag, nameTag, pct, pageTitle, loadingState, errorState, parseTime} from './ui.js';
import {get} from './api.js';
import {setTop, page, topLink} from './layout.js';

export async function render(root) {
  setTop([{label: '统计', icon: 'chart'}], [
    topLink('导出卡片 CSV', '/api/export/cards.csv', 'download'),
    topLink('导出统计 Markdown', '/api/export/stats.md', 'download'),
  ]);
  const el = page(root, {wide: true});
  el.append(pageTitle('统计'), loadingState());
  let s;
  try { s = await get('/api/stats'); }
  catch (e) { el.lastChild.replaceWith(errorState(e)); return; }
  el.lastChild.remove();
  const t = s.totals || {};
  const stat = (label, value, ic) => h('div', {class: 'stat'}, h('div', {class: 'stat-label'}, icon(ic), label), h('div', {class: 'stat-value'}, value));
  el.append(h('div', {class: 'stat-row'},
    stat('会话', t.conversations ?? 0, 'chat'),
    stat('消息', t.messages ?? 0, 'comment'),
    stat('卡片', t.cards ?? 0, 'cards'),
    stat('复习中', t.active ?? 0, 'review'),
    stat('到期', t.due ?? 0, 'calendar'),
    stat('复习次数', t.reviews ?? 0, 'number'),
    stat('答对率', pct(t.correct_rate), 'check')));

  // by point
  el.append(h('div', {class: 'db-title'}, '知识点'));
  const rows = (s.by_point || []).filter(r => (r.conversations || 0) + (r.cards || 0) + (r.reviews || 0) > 0);
  const num = (r, ...keys) => { for (const k of keys) if (r[k] !== undefined && r[k] !== null) return r[k]; return 0; };
  const parts = r => {
    const st = num(r, 'stuck_cards', 'stuck'), w = num(r, 'ai_wrong_cards', 'ai_wrong');
    const u = r.understood_cards ?? Math.max(0, num(r, 'cards') - st - w);
    return [u, st, w];
  };
  const maxCards = Math.max(1, ...rows.map(r => parts(r).reduce((a, b) => a + b, 0)));
  el.append(simpleTable([
    {title: '知识点', icon: 'target', width: 160, render: r => h('span', {style: {fontWeight: 500}}, r.point_name || '未分类')},
    {title: '课程', icon: 'book', width: 140, render: r => nameTag(r.course_name)},
    {title: '会话', icon: 'number', width: 76, align: 'right', render: r => num(r, 'conversations')},
    {title: '卡片', icon: 'number', width: 76, align: 'right', render: r => num(r, 'cards')},
    {title: '没懂', icon: 'number', width: 76, align: 'right', render: r => num(r, 'stuck_cards', 'stuck')},
    {title: 'AI 答错', icon: 'number', width: 96, align: 'right', render: r => num(r, 'ai_wrong_cards', 'ai_wrong')},
    {title: '分布', icon: 'chart', width: 130, render: r => {
      const [u, st, w] = parts(r);
      const W = 112 / maxCards;
      return h('div', {class: 'barcell', style: {gap: '1px'}},
        u ? h('div', {class: 'bar', title: `弄懂了 ${u}`, style: {width: u * W + 'px', background: 'rgb(68,131,97)', opacity: .6}}) : null,
        st ? h('div', {class: 'bar', title: `没懂 ${st}`, style: {width: st * W + 'px', background: 'rgb(217,115,13)', opacity: .65}}) : null,
        w ? h('div', {class: 'bar', title: `AI 答错 ${w}`, style: {width: w * W + 'px', background: 'rgb(212,76,71)', opacity: .7}}) : null);
    }},
    {title: '到期', icon: 'calendar', width: 76, align: 'right', render: r => num(r, 'due_cards', 'due')},
    {title: '复习', icon: 'number', width: 76, align: 'right', render: r => num(r, 'reviews')},
    {title: '答对率', icon: 'number', width: 90, align: 'right', render: r => pct(r.correct_rate)},
  ], rows, '暂无数据'));

  // platforms + weeks side by side
  const plats = s.by_platform || [];
  const maxP = Math.max(1, ...plats.map(p => p.conversations || 0));
  el.append(h('div', {class: 'db-title'}, '平台'));
  el.append(simpleTable([
    {title: '平台', icon: 'select', width: 160, render: r => tag(r.platform, 'gray')},
    {title: '会话', icon: 'number', width: 280, render: r => h('div', {class: 'barcell'},
      h('div', {class: 'bar gray', style: {width: Math.round((r.conversations || 0) / maxP * 200) + 'px'}}), h('span', null, String(r.conversations ?? 0)))},
  ], plats, '暂无数据'));

  const weeks = s.by_week || [];
  el.append(h('div', {class: 'db-title'}, h('span', null, '最近 12 周'), h('span', {class: 'spacer'}),
    h('div', {class: 'legend', style: {fontWeight: 400}}, h('span', null, h('i', {style: {background: 'rgba(155,154,151,.55)'}}), '新卡'), h('span', null, h('i', {style: {background: 'rgba(35,131,226,.75)'}}), '复习'))));
  const maxW = Math.max(1, ...weeks.map(w => Math.max(w.new_cards || 0, w.reviews || 0)));
  const chart = h('div', {class: 'weeks'});
  const labels = h('div', {class: 'week-labels'});
  for (const w of weeks) {
    chart.append(h('div', {class: 'week', title: `${w.week_start}  新卡 ${w.new_cards ?? 0} · 复习 ${w.reviews ?? 0} · 答对 ${w.correct ?? 0}`},
      h('div', {class: 'vbar new', style: {height: ((w.new_cards || 0) / maxW * 100) + '%'}}),
      h('div', {class: 'vbar rev', style: {height: ((w.reviews || 0) / maxW * 100) + '%'}})));
    const d = parseTime(w.week_start + (String(w.week_start).length <= 10 ? ' 00:00:00' : ''));
    labels.append(h('div', null, d ? `${String(w.week_start).slice(5, 7).replace(/^0/, '')}/${String(w.week_start).slice(8, 10).replace(/^0/, '')}` : w.week_start));
  }
  el.append(chart, labels);
  el.append(simpleTable([
    {title: '周', icon: 'calendar', width: 120, render: r => h('span', {class: 'muted'}, r.week_start)},
    {title: '新卡', icon: 'number', width: 80, align: 'right', render: r => r.new_cards ?? 0},
    {title: '复习', icon: 'number', width: 80, align: 'right', render: r => r.reviews ?? 0},
    {title: '答对', icon: 'number', width: 80, align: 'right', render: r => r.correct ?? 0},
  ], [...weeks].reverse().filter(w => w.new_cards || w.reviews), null, 'mt16'));
}

export function simpleTable(cols, rows, emptyText, cls = '') {
  const wrap = h('div', {class: 'dbtable-wrap ' + cls});
  const t = h('table', {class: 'dbtable'});
  t.style.width = cols.reduce((n, c) => n + (c.width || 140), 0) + 'px';
  t.append(h('colgroup', null, cols.map(c => h('col', {style: {width: (c.width || 140) + 'px'}}))));
  t.append(h('thead', null, h('tr', null, cols.map(c => h('th', null, h('div', {class: 'th'}, icon(c.icon || 'text'), h('span', null, c.title)))))));
  const tb = h('tbody');
  for (const r of rows) {
    const tr = h('tr', {style: {cursor: 'default'}});
    for (const c of cols) {
      const v = c.render ? c.render(r) : r[c.key];
      tr.append(h('td', {class: c.align === 'right' ? 'num' : ''}, h('div', {class: 'cell'}, v instanceof Node ? v : String(v ?? ''))));
    }
    tb.append(tr);
  }
  t.append(tb);
  wrap.append(t);
  if (!rows.length && emptyText) wrap.append(h('div', {class: 'db-empty'}, emptyText));
  return wrap;
}
