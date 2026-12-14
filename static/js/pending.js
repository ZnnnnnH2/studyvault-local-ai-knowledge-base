// 待确认: pending cards with per-card and bulk confirm/dismiss.
import {h, icon, outcomeTag, nameTag, fmtTime, truncate, toast, toastError, busy, pageTitle, button} from './ui.js';
import {get, post} from './api.js';
import {setTop, page} from './layout.js';
import {DbView} from './db.js';
import {openCardPeek, cardTitle} from './cardpeek.js';
import {refreshMe, courses, pointsOf} from './state.js';
import {closePeek} from './peek.js';

export async function render(root) {
  setTop([{label: '待确认', icon: 'inbox'}]);
  const el = page(root, {wide: true});
  el.append(pageTitle('待确认'));

  async function act(kind, ids, v) {
    try {
      const res = await post(`/api/cards/${kind}`, {card_ids: ids});
      v.removeRows(ids);
      closePeek();
      refreshMe();
      toast(kind === 'confirm' ? `已确认 ${res?.changed ?? ids.length} 张` : `已删除 ${res?.changed ?? ids.length} 张`);
    } catch (e) { toastError(e); }
  }

  const view = new DbView({
    tabs: [
      {key: '', label: '全部', icon: 'table'},
      {key: 'ai_wrong', label: 'AI 答错', icon: 'alert'},
      {key: 'stuck', label: '没懂', icon: 'info'},
      {key: 'understood', label: '弄懂了', icon: 'check'},
    ],
    selectable: true,
    filters: [
      {key: 'course_id', label: '课程', icon: 'book', options: async () => (await courses()).map(c => ({value: c.course_id, label: c.course_name}))},
      {key: 'point_id', label: '知识点', icon: 'target', dependsOn: 'course_id',
        options: async f => pointsOf(await courses(), f.course_id).map(p => ({value: p.point_id, label: p.point_name}))},
    ],
    columns: [
      {key: 'front', title: '提问', icon: 'text', width: 340, primary: true, sort: r => r.front, render: r => cardTitle(r)},
      {key: 'outcome', title: '结果', icon: 'select', width: 100, sort: r => r.outcome, render: r => outcomeTag(r.outcome)},
      {key: 'stuck', title: '卡在哪', icon: 'text', width: 280, render: r => r.stuck ? truncate(r.stuck, 80) : ''},
      {key: 'point', title: '知识点', icon: 'target', width: 150, sort: r => r.point_name, render: r => nameTag(r.point_name)},
      {key: 'act', title: '', icon: '', width: 128, render: r => h('div', {class: 'row-actions no-open'},
        actBtn('确认', 'check', () => act('confirm', [r.card_id], view)),
        actBtn('删除', 'trash', () => act('dismiss', [r.card_id], view)))},
    ],
    rowKey: r => r.card_id,
    bulkActions: [
      {label: '确认', icon: 'check', onClick: ids => act('confirm', ids, view)},
      {label: '删除', icon: 'trash', danger: true, onClick: ids => act('dismiss', ids, view)},
    ],
    newButton: {label: '全部确认', onClick: async (btn, v) => {
      const ids = v.items.map(r => r.card_id);
      if (!ids.length) return;
      if (v.items.length < v.total) {
        toast(`只确认已加载的 ${ids.length} 张`);
      }
      await busy(btn, () => act('confirm', ids, v));
      v.reload();
    }},
    emptyText: '暂无待确认的卡片',
    fetch: ({tab, filters, q, page, size}) => get('/api/cards', {status: 'pending', outcome: tab, q, page, size, ...filters}),
    onOpen: r => openCardPeek(r, {onChange: c => view.updateRow(c), onRemove: id => view.removeRows([id])}),
  });
  el.append(view.el);
  view.load();
}

function actBtn(label, ic, onClick) {
  const b = h('button', {class: 'btn btn-sm', type: 'button'}, icon(ic), h('span', null, label));
  b.onclick = e => { e.stopPropagation(); busy(b, onClick); };
  return b;
}
