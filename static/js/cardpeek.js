// Side peek for one card: properties, teacher change, question/answer, review history.
import {h, clear, icon, props, tag, button, busy, callout, heading, editableText, toast, toastError, confirmDialog,
  outcomeTag, statusTag, originTag, fmtTime, fmtDue, truncate, empty, loadingState, iconButton} from './ui.js';
import {get, post, patch} from './api.js';
import {openPeek, closePeek} from './peek.js';
import {renderMarkdown} from './render.js';
import {courseValue, pointValue, pickCourse, pickPoint, pickOutcome, pickStatus} from './fields.js';
import {refreshMe} from './state.js';

export function cardTitle(card) {
  const first = String(card.front || '').split('\n').find(l => l.trim()) || '无标题';
  return truncate(first.replace(/^#+\s*/, ''), 80);
}

export function openCardPeek(card, {onChange, onRemove} = {}) {
  openPeek({
    key: card.card_id,
    expand: card.conversation_id ? `#/conversation/${card.conversation_id}?m=${card.question_message_id || ''}` : null,
    menuItems: () => [
      card.conversation_id ? {label: '打开会话', icon: 'chat', onClick: () => { location.hash = `#/conversation/${card.conversation_id}?m=${card.question_message_id || ''}`; }} : null,
      card.status !== 'dismissed' ? {label: '删除卡片', icon: 'trash', danger: true, onClick: () => setStatus('dismissed')} : {label: '恢复到复习', icon: 'undo', onClick: () => setStatus('active')},
    ].filter(Boolean),
    build: page => draw(page),
  });

  async function save(patchBody) {
    try {
      const updated = await patch(`/api/cards/${card.card_id}`, patchBody);
      card = updated && updated.card_id ? updated : {...card, ...patchBody};
      onChange?.(card);
      draw(document.querySelector('#peek .peek-page'));
      if ('status' in patchBody) refreshMe();
    } catch (e) { toastError(e); }
  }

  async function setStatus(status) {
    if (status === 'dismissed' && card.status === 'active') {
      const ok = await confirmDialog({text: '删除这张卡片？它的复习排期会停止。', ok: '删除'});
      if (!ok) return;
    }
    await save({status});
    if (status === 'dismissed') toast('已删除', {action: {label: '撤销', onClick: () => save({status: 'active'})}});
  }

  function draw(page) {
    if (!page) return;
    clear(page);
    page.append(h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, cardTitle(card))));

    if (card.status === 'pending') {
      const ok = button('确认', {kind: 'blue', icon: 'check'});
      ok.onclick = () => busy(ok, async () => {
        try {
          await post('/api/cards/confirm', {card_ids: [card.card_id]});
          toast('已加入复习');
          onRemove?.(card.card_id, 'confirmed');
          refreshMe();
          closePeek();
        } catch (e) { toastError(e); }
      });
      const no = button('删除', {icon: 'trash'});
      no.onclick = () => busy(no, async () => {
        try {
          await post('/api/cards/dismiss', {card_ids: [card.card_id]});
          toast('已删除');
          onRemove?.(card.card_id, 'dismissed');
          refreshMe();
          closePeek();
        } catch (e) { toastError(e); }
      });
      page.append(h('div', {class: 'peek-actions'}, ok, no));
    }

    const conv = card.conversation_id ? h('a', {class: 'rel', href: `#/conversation/${card.conversation_id}?m=${card.question_message_id || ''}`},
      icon('relation'), h('span', null, card.conversation_title || `会话 ${card.conversation_id}`)) : null;
    page.append(props([
      {icon: 'select', name: '状态', value: statusTag(card.status), onClick: a => pickStatus(a, card.status, p => setStatus(p.status))},
      {icon: 'select', name: '结果', value: outcomeTag(card.outcome), onClick: a => pickOutcome(a, card.outcome, save)},
      {icon: 'text', name: '卡在哪', value: editableText(card.stuck, v => save({stuck: v}), {multiline: true})},
      {icon: 'book', name: '课程', value: courseValue(card), onClick: a => pickCourse(a, card, save)},
      {icon: 'target', name: '知识点', value: pointValue(card), onClick: a => pickPoint(a, card, save)},
      {icon: 'relation', name: '会话', value: conv},
      {icon: 'select', name: '来源', value: originTag(card.origin)},
      card.status === 'active' ? {icon: 'calendar', name: '下次复习', value: card.due_at ? `${fmtTime(card.due_at)}（${fmtDue(card.due_at)}）` : null} : null,
      card.status === 'active' ? {icon: 'number', name: '间隔', value: card.interval_days != null ? `${card.interval_days} 天` : null} : null,
      card.status === 'active' ? {icon: 'number', name: '连续答对', value: String(card.streak ?? 0)} : null,
      card.status === 'active' ? {icon: 'number', name: '遗忘次数', value: String(card.lapses ?? 0)} : null,
      {icon: 'upload', name: '上传', value: card.uploaded_at ? fmtTime(card.uploaded_at) : null},
      {icon: 'clock', name: '创建时间', value: fmtTime(card.created_at)},
    ]));

    if (card.change) {
      const undo = button('撤销勘误', {icon: 'undo', size: 'sm'});
      undo.onclick = () => busy(undo, async () => {
        const ok = await confirmDialog({text: '撤销后卡片恢复成勘误前的内容，老师的纠错批注也会删掉。', ok: '撤销勘误'});
        if (!ok) return;
        try {
          const res = await post(`/api/group/changes/${card.change.change_id}/undo`);
          card = res.card || card;
          onChange?.(card);
          toast('已撤销勘误');
          draw(page);
        } catch (e) { toastError(e); }
      });
      const c = callout('alert', h('div', {class: 'row'}, h('span', {class: 'callout-title'}, '老师勘误'),
        h('span', {class: 'callout-meta'}, fmtTime(card.change.applied_at)), h('span', {class: 'spacer'}), undo));
      c.classList.add('red');
      page.append(c);
    } else if (card.origin === 'teacher') {
      const c = callout('sparkle', h('span', {class: 'callout-title'}, '老师补充'));
      c.classList.add('purple');
      page.append(c);
    }

    page.append(editableSection('提问', card.front, v => save({front: v})));
    page.append(editableSection(card.origin === 'teacher' ? '讲解' : card.change ? '更正后的回答' : 'AI 回答', card.back, v => save({back: v})));

    if (card.status !== 'pending') {
      const hist = h('div', null, loadingState());
      page.append(heading('复习记录', 3), hist);
      get(`/api/cards/${card.card_id}/reviews`).then(rows => {
        clear(hist);
        if (!rows?.length) { hist.append(h('div', {class: 'text-block faint', style: {fontSize: '14px'}}, '暂无复习记录')); return; }
        hist.append(reviewTable(rows));
      }).catch(e => { clear(hist); hist.append(h('div', {class: 'form-error'}, e.message)); });
    }
  }
}

function editableSection(title, text, onSave) {
  const body = h('div', null, renderMarkdown(text));
  const edit = iconButton('pencil', '编辑', () => {
    const ta = h('textarea', {class: 'field', value: text || ''});
    ta.rows = Math.min(16, Math.max(4, String(text || '').split('\n').length + 1));
    const save = button('保存', {kind: 'blue', size: 'sm'});
    const cancel = button('取消', {size: 'sm'});
    clear(body);
    body.append(ta, h('div', {class: 'row mt8'}, save, cancel));
    ta.focus();
    cancel.onclick = () => { clear(body); body.append(renderMarkdown(text)); };
    save.onclick = () => busy(save, async () => { await onSave(ta.value); });
  });
  return h('div', null, heading(title, 3, edit), body);
}

export function reviewTable(rows) {
  const t = h('table', {class: 'dbtable', style: {width: '100%'}});
  t.append(h('colgroup', null, h('col', {style: {width: '150px'}}), h('col'), h('col', {style: {width: '90px'}}), h('col', {style: {width: '100px'}})));
  t.append(h('thead', null, h('tr', null,
    ['时间:clock', '我的答案:text', '结果:select', '间隔:number'].map(s => { const [n, i] = s.split(':'); return h('th', null, h('div', {class: 'th'}, icon(i), h('span', null, n))); }))));
  const tb = h('tbody');
  for (const r of rows) {
    tb.append(h('tr', {style: {cursor: 'default'}},
      h('td', null, h('div', {class: 'cell muted'}, fmtTime(r.reviewed_at))),
      h('td', {class: 'wrap'}, h('div', {class: 'cell'}, r.my_answer || empty())),
      h('td', null, h('div', {class: 'cell'}, r.grade === 'correct' ? tag('答对了', 'green') : tag('没答对', 'orange'))),
      h('td', null, h('div', {class: 'cell muted'}, `${r.interval_before ?? 0} → ${r.interval_after ?? 0} 天`))));
  }
  t.append(tb);
  return t;
}
