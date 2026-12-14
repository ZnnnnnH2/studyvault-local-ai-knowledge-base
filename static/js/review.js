// 复习: one due card at a time. Write an answer, flip, grade.
import {h, clear, icon, tag, nameTag, outcomeTag, button, busy, callout, toastError, emptyState, loadingState, errorState, fmtTime, selectMenu} from './ui.js';
import {get, post} from './api.js';
import {setTop, page} from './layout.js';
import {renderMarkdown} from './render.js';
import {refreshMe, courses} from './state.js';

export async function render(root, {params}) {
  setTop([{label: '复习', icon: 'review'}]);
  const el = page(root);
  let courseId = params.course_id || '';
  let courseName = '';
  const head = h('div', {class: 'page-head'}, h('h1', {class: 'page-title'}, '复习'));
  const meta = h('div', {class: 'review-meta'});
  const stage = h('div');
  el.append(head, h('div', {class: 'review'}, meta, stage));
  let done = 0;

  const courseChip = h('button', {class: 'chip'});
  const drawChip = () => {
    clear(courseChip);
    courseChip.className = 'chip' + (courseId ? ' on' : '');
    courseChip.append(icon('book'), h('span', null, courseId ? `课程：${courseName}` : '课程'), icon('chevron-down'));
  };
  courseChip.onclick = async () => {
    let list;
    try { list = await courses(); } catch (e) { toastError(e); return; }
    selectMenu(courseChip, {
      options: list.map(c => ({value: c.course_id, label: c.course_name})),
      value: courseId,
      onPick: (v, o) => { courseId = v; courseName = o.label; drawChip(); next(); },
      onClear: () => { courseId = ''; drawChip(); next(); },
    });
  };
  drawChip();

  async function next() {
    clear(stage);
    stage.append(loadingState());
    let res;
    try { res = await get('/api/review/next', {course_id: courseId}); }
    catch (e) { clear(stage); stage.append(errorState(e)); return; }
    clear(meta);
    meta.append(courseChip, h('span', {class: 'spacer'}), h('span', null, `剩余 ${res.remaining ?? 0}`));
    if (done) meta.append(h('span', {class: 'faint'}, `本次 ${done}`));
    clear(stage);
    if (!res.card) { stage.append(emptyState('暂无到期的卡片')); return; }
    show(res.card);
  }

  function show(card) {
    const front = h('div', {class: 'review-face'});
    const props = h('div', {class: 'review-meta', style: {margin: '0 0 14px'}},
      card.course_name ? nameTag(card.course_name) : null, card.point_name ? nameTag(card.point_name) : null,
      outcomeTag(card.outcome), card.origin === 'teacher' ? tag('老师补充', 'purple') : null,
      card.lapses ? h('span', {class: 'faint'}, `遗忘 ${card.lapses} 次`) : null);
    front.append(props, h('div', {class: 'face-label'}, '问题'), renderMarkdown(card.front));
    const answer = h('textarea', {class: 'field', placeholder: '你的答案', rows: 4});
    const answerBox = h('div', {class: 'review-answer'}, h('div', {class: 'face-label'}, '你的答案'), answer);
    const flip = button('翻面', {kind: 'blue', icon: 'flip', size: 'lg'});
    const buttons = h('div', {class: 'review-buttons'}, flip);
    front.append(answerBox, buttons);
    stage.append(front);
    answer.focus();

    const doFlip = () => {
      const mine = answer.value.trim();
      answerBox.replaceWith(h('div', {class: 'review-answer'}, h('div', {class: 'face-label'}, '你的答案'),
        mine ? h('div', {class: 'review-mine'}, mine) : h('div', {class: 'review-mine faint'}, '未填写')));
      const back = h('div', {class: 'review-back'});
      if (card.change) {
        const c = callout('alert', h('span', {class: 'callout-title'}, '老师勘误'), h('span', {class: 'callout-meta'}, '  ' + fmtTime(card.change.applied_at)));
        c.classList.add('red');
        back.append(c, h('div', {class: 'face-label mt12'}, '更正后的回答'));
      } else if (card.origin === 'teacher') {
        const c = callout('sparkle', h('span', {class: 'callout-title'}, '老师补充'));
        c.classList.add('purple');
        back.append(c, h('div', {class: 'face-label mt12'}, '讲解'));
      } else {
        back.append(h('div', {class: 'face-label'}, 'AI 回答'));
      }
      back.append(renderMarkdown(card.back));
      if (card.stuck) back.append(h('div', {class: 'stuck-line'}, h('span', {class: 'lbl'}, '卡在哪'), h('span', null, card.stuck)));
      const right = button('答对了', {kind: 'green', icon: 'check', size: 'lg'});
      const wrong = button('没答对', {kind: 'orange', icon: 'x', size: 'lg'});
      const grade = (g, btn) => busy(btn, async () => {
        try {
          await post(`/api/cards/${card.card_id}/review`, {grade: g, my_answer: mine || null});
          done++;
          refreshMe();
          next();
        } catch (e) { toastError(e); }
      });
      right.onclick = () => grade('correct', right);
      wrong.onclick = () => grade('wrong', wrong);
      clear(buttons);
      buttons.append(right, wrong);
      buttons.before(back);
      keyHandler = e => {
        if (e.target.closest('textarea,input')) return;
        if (e.key === '1') right.click();
        if (e.key === '2') wrong.click();
      };
    };
    flip.onclick = doFlip;
    keyHandler = e => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') doFlip(); };
  }

  let keyHandler = null;
  const onKey = e => keyHandler?.(e);
  document.addEventListener('keydown', onKey);
  if (courseId) {
    try { courseName = (await courses()).find(c => String(c.course_id) === String(courseId))?.course_name || ''; drawChip(); } catch {}
  }
  next();
  return () => document.removeEventListener('keydown', onKey);
}
