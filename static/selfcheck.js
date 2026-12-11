/* 闭卷验证：按知识点看在 AI 上花了多少、离开 AI 答对过几次；对没验证过的知识点做闭卷作答。
   数据来自 /api/selfcheck/*。 */
(() => {
  const esc = escapeHtml;
  const STATE = {
    owed: {label: '待验证', shape: 'circle'},
    relapsed: {label: '需重验', shape: 'triangle'},
    checking: {label: '验证中', shape: 'ring'},
    cleared: {label: '已验证', shape: 'square'},
  };
  let data = null, course = '', current = null, sequence = 0, chartBins = [];

  const host = () => $('#selfcheck');
  const proved = p => p.passes + p.review_correct;

  function mark(shape, x, y, r = 6) {
    if (shape === 'triangle') return `<path d="M${x} ${y - r - 1}L${x + r + 1} ${y + r}H${x - r - 1}Z"/>`;
    if (shape === 'square') return `<rect x="${x - r + 1}" y="${y - r + 1}" width="${2 * r - 2}" height="${2 * r - 2}" rx="2"/>`;
    return `<circle cx="${x}" cy="${y}" r="${r}"/>`;
  }

  /* x：问 AI 的天数；y：最后一次问 AI 之后闭卷答对的次数。落在同一格、同一状态的知识点合成一个点，点越大个数越多。 */
  function chart(items) {
    if (!items.length) return '';
    const W = 680, H = 300, L = 48, R = 24, T = 18, B = 44;
    const maxX = Math.max(4, ...items.map(p => p.ai_days)), maxY = Math.max(3, ...items.map(p => p.passes));
    const sx = v => L + (v - .4) / (maxX + .2) * (W - L - R), sy = v => H - B - (v + .4) / (maxY + .9) * (H - T - B);
    const bins = new Map();
    for (const p of items) {
      const key = `${p.ai_days}:${p.passes}:${p.state}`;
      bins.set(key, [...(bins.get(key) || []), p]);
    }
    const cells = new Map(), dots = chartBins = [];
    for (const group of bins.values()) {
      const p = group[0], cell = `${p.ai_days}:${p.passes}`, n = cells.get(cell) || 0;
      cells.set(cell, n + 1);
      dots.push({group, state: p.state, x: sx(p.ai_days) + n * 22, y: sy(p.passes), r: 5 + 3.2 * Math.sqrt(group.length - 1)});
    }
    const zoneX = sx(2.5), zoneY = sy(.5);
    const ticksX = Array.from({length: maxX}, (_, i) => i + 1), ticksY = Array.from({length: maxY + 1}, (_, i) => i);
    const label = d => d.group.length > 1 ? `${d.group.length} 个知识点` : d.group[0].point_name;
    const named = new Set(dots.filter(d => d.state !== 'owed' || d.group.length > 1 || d.group[0].ai_days >= maxX - 1));
    // Neighbouring labels alternate above and below their marks so they do not run into each other.
    [...named].sort((m, n) => m.x - n.x).forEach((d, i) => { d.below = i % 2 === 1; });
    return `<figure class="sc-chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-labelledby="sc-chart-title">
      <title id="sc-chart-title">各知识点问 AI 的天数和之后闭卷答对的次数</title>
      <rect class="sc-zone" x="${zoneX}" y="${zoneY}" width="${W - R - zoneX}" height="${H - B - zoneY}"/>
      <text class="sc-zone-label" x="${W - R - 8}" y="${H - B - 8}" text-anchor="end">问了好几天 AI，还没闭卷答对过</text>
      ${ticksY.map(v => `<line class="sc-grid" x1="${L}" x2="${W - R}" y1="${sy(v)}" y2="${sy(v)}"/><text class="sc-tick" x="${L - 10}" y="${sy(v) + 4}" text-anchor="end">${v}</text>`).join('')}
      ${ticksX.map(v => `<text class="sc-tick" x="${sx(v)}" y="${H - B + 20}" text-anchor="middle">${v}</text>`).join('')}
      <text class="sc-axis" x="${(L + W - R) / 2}" y="${H - 6}" text-anchor="middle">问 AI 的天数</text>
      <text class="sc-axis" x="14" y="${(T + H - B) / 2}" text-anchor="middle" transform="rotate(-90 14 ${(T + H - B) / 2})">闭卷答对次数</text>
      ${dots.map((d, i) => `<g class="sc-dot ${d.state}" data-bin="${i}" tabindex="0" role="button"
          aria-label="${esc(label(d))}：问 AI ${d.group[0].ai_days} 天，闭卷答对 ${d.group[0].passes} 次，${STATE[d.state].label}">
          <circle class="sc-hit" cx="${d.x}" cy="${d.y}" r="${d.r + 8}"/>${mark(STATE[d.state].shape, d.x, d.y, d.r)}
          ${named.has(d) ? `<text class="sc-label" x="${d.x}" y="${d.below ? d.y + d.r + 15 : d.y - d.r - 6}" text-anchor="middle">${esc(label(d))}</text>` : ''}</g>`).join('')}
    </svg><div class="sc-tip" role="tooltip" hidden></div>
    <figcaption class="sc-legend">${Object.entries(STATE).map(([k, s]) => `<span class="${k}"><svg viewBox="-8 -8 16 16" aria-hidden="true">${mark(s.shape, 0, 0, 5)}</svg>${s.label}</span>`).join('')}
      <span class="muted">点越大，知识点越多</span></figcaption></figure>`;
  }

  function row(p) {
    const signals = [`${p.ai_days} 天`, p.returns ? `回头问 ${p.returns} 次` : '', p.outsourced ? `直接要答案 ${p.outsourced} 次` : ''].filter(Boolean).join(' · ');
    return `<tr class="${p.point_id === current?.point_id ? 'is-open' : ''}">
      <th scope="row">${esc(p.point_name)}<small>${esc(p.course_name)}</small></th>
      <td>${signals}</td><td class="num">${p.review_correct}</td><td class="num">${p.passes}</td>
      <td><span class="sc-state ${p.state}"><svg viewBox="-8 -8 16 16" aria-hidden="true">${mark(STATE[p.state].shape, 0, 0, 5)}</svg>${STATE[p.state].label}</span></td>
      <td><button type="button" class="small-button" data-start="${p.point_id}">${p.state === 'cleared' ? '再测一次' : '闭卷作答'}</button></td></tr>`;
  }

  function render() {
    const c = data.counts;
    const courses = data.courses.length > 1
      ? `<label class="gc-filter">课程 <select id="sc-course"><option value="">全部</option>${data.courses.map(x => `<option ${x === course ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select></label>` : '';
    host().innerHTML = `<div class="view-head"><p class="muted">问过 AI 不等于自己会。题目是你当时问 AI 的原话，作答时不显示 AI 的回答</p>${courses}</div>
      <div class="gc-stats"><div class="stuck"><strong>${c.owed}</strong><span>待验证</span></div><div class="wrong"><strong>${c.relapsed}</strong><span>需重验</span></div>
        <div><strong>${c.checking}</strong><span>验证中</span></div><div><strong>${c.cleared}</strong><span>已验证</span></div></div>
      ${data.items.length ? chart(data.items) : ''}
      <div id="sc-work" aria-live="polite"></div>
      ${data.items.length ? `<div class="table-scroll"><table class="sc-table"><caption class="sr-only">各知识点的 AI 使用和验证情况</caption>
        <thead><tr><th scope="col">知识点</th><th scope="col">问 AI</th><th scope="col">复习卡答对</th><th scope="col">闭卷答对</th><th scope="col">状态</th><th scope="col"><span class="sr-only">操作</span></th></tr></thead>
        <tbody>${data.items.map(row).join('')}</tbody></table></div>
        <p class="field-hint">已验证：最后一次问 AI 之后，在两个不同的日子闭卷答对。之后又去问 AI，会变成需重验</p>`
        : '<p class="gc-empty">还没有归到知识点的会话。导入会话后，在会话库里确认知识点</p>'}`;
    $('#sc-course')?.addEventListener('change', run(async e => { course = e.target.value; await load(); }));
    host().querySelectorAll('[data-start]').forEach(b => b.onclick = run(() => start(Number(b.dataset.start))));
    const tip = host().querySelector('.sc-tip');
    host().querySelectorAll('.sc-dot').forEach(g => {
      const group = chartBins[Number(g.dataset.bin)].group, p = group[0];
      const show = () => {
        const names = group.slice(0, 6).map(x => esc(x.point_name)).join('、') + (group.length > 6 ? ` 等 ${group.length} 个` : '');
        tip.innerHTML = `<b>${names}</b><span>问 AI ${p.ai_days} 天 · 闭卷答对 ${p.passes} 次</span><span>${STATE[p.state].label}${group.length === 1 ? '，点击开始闭卷作答' : ''}</span>`;
        const box = g.getBoundingClientRect(), frame = g.closest('figure').getBoundingClientRect();
        tip.style.left = `${box.left - frame.left + box.width / 2}px`; tip.style.top = `${box.top - frame.top}px`; tip.hidden = false;
      };
      const open = () => group.length === 1 ? start(p.point_id) : host().querySelector(`[data-start="${p.point_id}"]`)?.closest('tr')?.scrollIntoView({block: 'center'});
      g.addEventListener('mouseenter', show); g.addEventListener('focus', show);
      g.addEventListener('mouseleave', () => { tip.hidden = true; }); g.addEventListener('blur', () => { tip.hidden = true; });
      g.addEventListener('click', run(open));
      g.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); run(open)(); } });
    });
  }

  async function start(pointId) {
    const point = data.items.find(p => p.point_id === pointId);
    const prompt = await api(`/api/selfcheck/points/${pointId}/prompt`);
    current = {...point, prompt};
    const work = $('#sc-work');
    work.innerHTML = `<section class="panel sc-card" aria-labelledby="sc-q"><p class="eyebrow">${esc(point.point_name)} · 闭卷作答</p>
      <h3 id="sc-q">${esc(prompt.content.length > 400 ? prompt.content.slice(0, 400) + '…' : prompt.content)}</h3>
      <p class="muted">你在《${esc(prompt.title)}》里问过 AI 这个问题。先不看回答，写下你自己的答案</p>
      <form id="sc-form"><label class="sr-only" for="sc-answer">你的答案</label>
        <textarea id="sc-answer" rows="5" maxlength="4000" required placeholder="写要点即可，可以举例或写出反例"></textarea>
        <div class="sc-actions"><button class="button">交卷并查看 AI 当时的回答</button><button type="button" class="text-button" id="sc-cancel">取消</button></div></form></section>`;
    $('#sc-cancel').onclick = () => { current = null; work.innerHTML = ''; };
    $('#sc-form').onsubmit = run(submit);
    work.scrollIntoView({block: 'nearest'});
    $('#sc-answer').focus();
  }

  async function submit(event) {
    event.preventDefault();
    const answer = $('#sc-answer').value.trim();
    if (!answer) return;
    const made = await post('/api/selfcheck/attempts', {point_id: current.point_id, prompt_message_id: current.prompt.message_id, answer});
    const refs = made.reference.map((r, i) => `<div class="sc-ref${r.corrections.length ? ' wrong' : ''}">
        ${r.corrections.length ? `<p class="sc-warn">这条回答后来被标成 AI 答错，以更正为准</p>${r.corrections.map(c => `<p class="sc-fix">${esc(c)}</p>`).join('')}` : ''}
        <div class="sc-ai" data-ref="${i}">${esc(r.content)}</div></div>`).join('');
    $('#sc-form').outerHTML = `<div class="sc-compare"><div><h4>你的答案</h4><p class="sc-mine">${esc(answer)}</p></div>
      <div><h4>AI 当时的回答</h4>${refs || '<p class="muted">这条提问没有对应的 AI 回答</p>'}</div></div>
      <div class="sc-actions"><span>答出要点了吗</span><button type="button" class="button" data-grade="pass">答对了</button>
        <button type="button" class="small-button" data-grade="fail">没答对</button></div>`;
    $('#sc-work').querySelectorAll('[data-ref]').forEach(node => window.StudyRender?.render(node, made.reference[Number(node.dataset.ref)].content));
    $('#sc-work').querySelectorAll('[data-grade]').forEach(b => b.onclick = run(async () => {
      const point = await post(`/api/selfcheck/attempts/${made.attempt_id}/grade`, {outcome: b.dataset.grade});
      toast(b.dataset.grade === 'pass' ? `已记录，${STATE[point.state].label}` : '已记录，下次再测');
      current = null;
      await load();
    }));
  }

  async function load() {
    const mine = ++sequence;
    const result = await api('/api/selfcheck/points' + (course ? `?course=${encodeURIComponent(course)}` : ''));
    if (mine !== sequence) return;
    data = result;
    render();
  }
  window.selfCheck = {load};
})();
