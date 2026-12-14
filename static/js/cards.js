// 卡片: all cards as a database table.
import {h, icon, outcomeTag, statusTag, originTag, nameTag, tag, fmtTime, fmtDue, truncate, pageTitle} from './ui.js';
import {get} from './api.js';
import {setTop, page} from './layout.js';
import {DbView} from './db.js';
import {openCardPeek, cardTitle} from './cardpeek.js';
import {courses, pointsOf} from './state.js';
import {OUTCOME} from './ui.js';

export async function render(root, {params}) {
  setTop([{label: '卡片', icon: 'cards'}]);
  const el = page(root, {wide: true});
  el.append(pageTitle('卡片'));
  const initial = {};
  for (const k of ['outcome', 'course_id', 'point_id', 'uploaded', 'origin']) if (params[k]) initial[k] = params[k];

  const view = new DbView({
    tabs: [
      {key: 'active', label: '复习中', icon: 'table', countKey: 'active'},
      {key: 'due', label: '到期', icon: 'calendar', countKey: 'due'},
      {key: 'pending', label: '待确认', icon: 'inbox', countKey: 'pending'},
      {key: 'dismissed', label: '已删除', icon: 'trash', countKey: 'dismissed'},
      {key: 'all', label: '全部', icon: 'list'},
    ],
    tab: params.status || 'active',
    initialFilters: initial,
    filters: [
      {key: 'outcome', label: '结果', icon: 'select', options: async () => Object.entries(OUTCOME).map(([k, [l, c]]) => ({value: k, label: l, color: c})),
        valueLabel: v => OUTCOME[v]?.[0] || v},
      {key: 'course_id', label: '课程', icon: 'book', options: async () => (await courses()).map(c => ({value: c.course_id, label: c.course_name}))},
      {key: 'point_id', label: '知识点', icon: 'target', dependsOn: 'course_id',
        options: async f => pointsOf(await courses(), f.course_id).map(p => ({value: p.point_id, label: p.point_name}))},
      {key: 'uploaded', label: '上传', icon: 'upload', options: async () => [{value: '1', label: '已上传', color: 'blue'}, {value: '0', label: '未上传', color: 'gray'}],
        valueLabel: v => v === '1' ? '已上传' : '未上传'},
      {key: 'origin', label: '来源', icon: 'select', options: async () => [{value: 'analysis', label: '分析', color: 'default'}, {value: 'manual', label: '手动', color: 'default'}, {value: 'teacher', label: '老师', color: 'purple'}],
        valueLabel: v => ({analysis: '分析', manual: '手动', teacher: '老师'})[v] || v},
    ],
    columns: [
      {key: 'front', title: '提问', icon: 'text', width: 310, primary: true, sort: r => r.front, render: r => cardTitle(r)},
      {key: 'outcome', title: '结果', icon: 'select', width: 100, sort: r => r.outcome, render: r => outcomeTag(r.outcome)},
      {key: 'status', title: '状态', icon: 'select', width: 90, sort: r => r.status, render: r => statusTag(r.status)},
      {key: 'point', title: '知识点', icon: 'target', width: 140, sort: r => r.point_name, render: r => nameTag(r.point_name)},
      {key: 'due', title: '下次复习', icon: 'calendar', width: 100, sort: r => r.due_at, render: r => r.status === 'active' && r.due_at ? h('span', {class: fmtDue(r.due_at) === '已到期' ? '' : 'muted'}, fmtDue(r.due_at)) : ''},
      {key: 'interval', title: '间隔', icon: 'number', width: 70, align: 'right', sort: r => r.interval_days, render: r => r.status === 'active' ? `${r.interval_days ?? 0} 天` : ''},
      {key: 'origin', title: '来源', icon: 'select', width: 84, render: r => r.change ? tag('已勘误', 'red') : originTag(r.origin)},
      {key: 'uploaded', title: '已上传', icon: 'checkbox', width: 84, render: r => h('span', {class: 'cb' + (r.uploaded_at ? ' on' : ''), style: {cursor: 'default'}}, icon('check'))},
    ],
    rowKey: r => r.card_id,
    emptyText: '暂无卡片',
    fetch: ({tab, filters, q, page, size}) => get('/api/cards', {
      status: tab === 'all' || tab === 'due' ? '' : tab, due: tab === 'due' ? 1 : '', q, page, size, ...filters}),
    onLoaded: res => res.counts && view.setTabCounts(res.counts),
    onOpen: r => openCardPeek(r, {onChange: c => view.updateRow(c), onRemove: () => view.reload()}),
  });
  el.append(view.el);
  view.load();
}
