// Edit a local share draft while the personal service checks its final outgoing text.
(() => {
  const esc = escapeHtml;
  const key = row => row.kind + ':' + row.id;
  const pointOffset = (value, index) => Array.from(value.slice(0, index)).length;
  const hitsPerPage = 8;
  const segmenter=typeof Intl.Segmenter==='function' ? new Intl.Segmenter('zh',{granularity:'grapheme'}) : null;
  function completeBoundary(value,position,segments) {
    if (position===0 || position===value.length) return true;
    return segments ? segments.containing(position)?.index===position : !/[\uDC00-\uDFFF]/.test(value[position]);
  }

  function mergeRanges(ranges) {
    const result = [];
    for (const range of ranges.slice().sort((a,b) => a.start - b.start)) {
      const previous = result.at(-1);
      if (previous && range.start <= previous.end) previous.end = Math.max(previous.end, range.end);
      else result.push({...range});
    }
    return result;
  }

  function sentenceAt(raw, left, length) {
    let start = left, end = left+length;
    const stop = /[。！？；\n.!?;]/;
    while (start && !stop.test(raw[start-1])) start--;
    while (end < raw.length && !stop.test(raw[end])) end++;
    if (end < raw.length && raw[end] !== '\n') end++;
    while (start < left && /\s/.test(raw[start])) start++;
    const complete = end-start <= 1200;
    if (!complete) {
      start = Math.max(start,left-160); end = Math.min(end,left+length+160);
      const segments=segmenter?.segment(raw);
      if (!completeBoundary(raw,start,segments)) {
        const cluster=segments?.containing(start);start=cluster ? cluster.index+cluster.segment.length : start+1;
      }
      if (!completeBoundary(raw,end,segments)) end=segments?.containing(end)?.index ?? end-1;
    }
    return {start,end,complete};
  }

  function create(host, selected, changed) {
    const nodes = new Map();
    function clear() {nodes.clear(); host.replaceChildren();}
    function known() {
      return Object.fromEntries([...nodes].filter(([,node]) => node.hitRow?.basis).map(([id,node]) => [id,node.hitRow.basis]));
    }
    function makeNode(id) {
      const el = document.createElement('article');
      el.dataset.key = id; el.className = 'ss-review-row';
      el.innerHTML = `<h3></h3><div class="ss-compare"><div>
        <label>个人原文<textarea class="ss-original" rows="5" readonly></textarea></label>
        <div class="ss-tools"><button type="button" class="small-button" data-slice>加入选中文字</button>
        <button type="button" class="text-button" data-whole>恢复全文</button></div><div class="ss-ranges"></div>
        <details class="ss-locate"><summary>按词查找片段</summary><input type="search" maxlength="160" aria-label="在这条原文中查找" placeholder="输入原文字词" data-find>
        <p class="field-hint" data-match-count aria-live="polite"></p><p class="ss-match" data-match></p><div class="ss-tools">
        <button type="button" class="text-button" data-find-prev>上一处</button><button type="button" class="text-button" data-find-next>下一处</button>
        <button type="button" class="small-button" data-find-add>加入这句话</button></div></details></div>
        <div><b>我将分享什么</b><div class="ss-outgoing" tabindex="0"></div>
        <small class="muted" data-count></small></div></div><div data-privacy></div>`;
      const node = {el,source:el.querySelector('textarea'),hitKeys:null,rangesKey:null,matches:[],matchIndex:0};
      const query = el.querySelector('[data-find]');
      query.oninput = () => updateSearch(node,true);
      query.onkeydown = e => {
        if (e.key !== 'Enter' || e.isComposing) return;
        e.preventDefault();
        if (node.matches.length > 1) {
          node.matchIndex=(node.matchIndex+(e.shiftKey ? node.matches.length-1 : 1)) % node.matches.length;
          updateSearch(node,false);
        }
      };
      updateSearch(node,true);
      nodes.set(id,node); host.append(el);
      return node;
    }
    function updateSearch(node, reset) {
      const raw = node.source.value, query = node.el.querySelector('[data-find]').value;
      if (reset) {
        node.matches = []; node.matchIndex=0;
        if (query) {
          let cursor = 0, i;
          while ((i=raw.indexOf(query,cursor)) !== -1) {node.matches.push(i); cursor=i+query.length;}
        }
      }
      const found = node.matches.length, pos = node.matches[node.matchIndex];
      const result = node.el.querySelector('[data-match]'), add = node.el.querySelector('[data-find-add]');
      result.replaceChildren();
      add.disabled = !found;
      for (const b of node.el.querySelectorAll('[data-find-prev],[data-find-next]')) b.disabled = found < 2;
      node.el.querySelector('[data-match-count]').textContent = !query ? '' : found ? `${node.matchIndex+1} / ${found} 处匹配` : '未找到匹配文字';
      if (!found) {node.matchRange = null; return;}
      const range = sentenceAt(raw,pos,query.length);
      const mark = document.createElement('mark'); mark.textContent = query;
      result.replaceChildren(document.createTextNode(raw.slice(range.start,pos)),mark,document.createTextNode(raw.slice(pos+query.length,range.end)));
      add.textContent = range.complete ? '加入这句话' : '加入匹配上下文';
      node.matchRange = range;
    }
    function showRanges(node, item) {
      const parts = item.fragments || [];
      const signature = JSON.stringify([item.scope,parts]);
      if (node.rangesKey===signature) return;
      node.rangesKey=signature;
      const list = node.el.querySelector('.ss-ranges');
      list.replaceChildren();
      if (parts.length) {
        const chars = Array.from(node.source.value);
        parts.forEach((r,i) => {
          const chip = document.createElement('button');
          const text = chars.slice(r.start,Math.min(r.end,r.start+20)).join('') + (r.end-r.start>20 ? '…' : '');
          chip.type = 'button'; chip.className = 'ss-chip'; chip.dataset.removeRange = String(i);
          chip.textContent = `片段 ${i+1} · ${text} ×`;
          chip.setAttribute('aria-label',`移除片段 ${i+1}：${text}`); list.append(chip);
        });
      }
      node.el.querySelector('[data-whole]').disabled = item.scope !== 'fragments';
    }
    function renderHits(node, row) {
      const hits = node.el.querySelector('[data-privacy]'), size = hitsPerPage;
      node.hitRow = row;
      if (!row.hits.length) {
        hits.innerHTML = '<small class="muted">所选文字未命中隐私规则，请阅读分享预览。</small>';
        node.hitKeys = null; node.hitPage = 0; return;
      }
      if (!hits.querySelector('[data-hit-list]')) {
        hits.innerHTML = '<div class="ss-hits"><h4>逐项核对隐私</h4><small class="muted" data-hit-status role="status"></small><div data-hit-list></div><div class="ss-tools" data-hit-pages><button type="button" class="text-button" data-hit-prev>上一页命中</button><button type="button" class="text-button" data-hit-next>下一页命中</button><button type="button" class="text-button" data-hit-pending>定位未核对项</button></div></div>';
        node.hitPage = 0;
      }
      const pages = Math.ceil(row.hits.length/size);
      node.hitPage = Math.min(node.hitPage,pages-1);
      const start = node.hitPage*size, visible = row.hits.slice(start,start+size);
      const keys = visible.map(h=>h.key).join('/');
      if (node.hitKeys !== keys) {
        node.hitKeys = keys;
        hits.querySelector('[data-hit-list]').innerHTML = visible.map((h,i) => {
          const name = `privacy-${row.kind}-${row.id}-${start+i}`;
          return `<fieldset class="ss-hit" data-hit-row="${esc(h.key)}"><legend>${esc(h.kind)} · <mark>${esc(h.value)}</mark></legend>
            <label><input type="radio" name="${name}" data-hit="${esc(h.key)}" value="redact"><span>隐去</span></label>
            <label><input type="radio" name="${name}" data-hit="${esc(h.key)}" value="keep"><span>保留原文</span></label>
            <button type="button" class="text-button" data-hit-locate="${start+i}" aria-label="在原文定位第 ${start+i+1} 项命中">定位原文</button></fieldset>`;
        }).join('');
      }
      const choices = selected.get(key(row)).decisions || {};
      const pending = row.hits.filter(h => !choices[h.key]).length;
      hits.querySelector('[data-hit-status]').textContent = `待核对 ${pending} 项 · 显示 ${start+1}–${start+visible.length} / ${row.hits.length}`;
      hits.querySelector('[data-hit-pages]').hidden = pages === 1;
      hits.querySelector('[data-hit-prev]').disabled = !node.hitPage;
      hits.querySelector('[data-hit-next]').disabled = node.hitPage+1 >= pages;
      hits.querySelector('[data-hit-pending]').disabled = !pending;
      for (const radio of hits.querySelectorAll('[data-hit]')) radio.checked = choices[radio.dataset.hit] === radio.value;
    }
    function render(rows) {
      for (const incoming of rows) {
        const id = key(incoming), item = selected.get(id), node = nodes.get(id) || makeNode(id);
        if (incoming.reused && incoming.basis !== node.hitRow?.basis) {
          clear(); throw Error('个人预览已更新，请重新核对');
        }
        const row = incoming.reused ? {...node.hitRow,...incoming} : incoming;
        item.source_key=row.source_key; item.source_version=row.source_version;
        node.el.querySelector('h3').textContent = row.title;
        if (node.source.value !== row.original) {
          node.source.value = row.original;
          node.rangesKey = null;
          updateSearch(node,true);
        }
        const length = row.outgoing_length ?? Array.from(row.outgoing).length;
        node.el.querySelector('.ss-outgoing').textContent = length > 12000 ? Array.from(row.outgoing).slice(0,550).join('')+'\n…（全文超出单项分享上限，请截取片段）' : row.outgoing;
        const segments = item.fragments?.length || 0;
        node.el.querySelector('[data-count]').textContent = (segments ? `已选 ${segments} 段` : '全文')+` · ${length} 字`;
        showRanges(node,item);
        renderHits(node,row);
      }
    }
    function restart(row) {
      const id=key(row),item=selected.get(id);
      if (!item) return;
      Object.assign(item,{scope:'fragments',fragments:[],decisions:{}});
      render([{...row,hits:[],outgoing:'',outgoing_length:0,basis:null}]);
      const node=nodes.get(id);
      node.el.querySelector('.ss-outgoing').textContent='尚未选择片段';
      node.el.querySelector('[data-count]').textContent='0 字';
      node.source.focus();
    }
    host.addEventListener('change', e => {
      if (!e.target.matches('[data-hit]')) return;
      const item = selected.get(e.target.closest('[data-key]').dataset.key);
      if (!item) return;
      item.decisions ||= {};
      item.decisions[e.target.dataset.hit] = e.target.value;
      changed();
    });
    host.addEventListener('click', e => {
      const button = e.target.closest('button'), article = button?.closest('[data-key]');
      if (!article) return;
      const item = selected.get(article.dataset.key), node = nodes.get(article.dataset.key);
      if (!item || !node) return;
      if (button.hasAttribute('data-hit-locate')) {
        const hit = node.hitRow.hits[Number(button.dataset.hitLocate)];
        const start = Array.from(node.source.value).slice(0,hit.start).join('').length;
        node.source.focus(); node.source.setSelectionRange(start,start+hit.value.length);
        return;
      }
      if (button.closest('[data-hit-pages]')) {
        const pending = button.hasAttribute('data-hit-pending');
        const target = pending ? node.hitRow.hits.findIndex(h=>!item.decisions?.[h.key]) : -1;
        if (pending && target === -1) return;
        node.hitPage = pending ? Math.floor(target/hitsPerPage) : node.hitPage+(button.hasAttribute('data-hit-prev') ? -1 : 1);
        renderHits(node,node.hitRow);
        const effective = pending ? target % hitsPerPage : 0;
        node.el.querySelectorAll('[data-hit-row]')[effective]?.querySelector('input')?.focus();
        return;
      }
      if (button.hasAttribute('data-whole')) {
        item.scope = 'whole'; item.fragments = [];
      } else if (button.hasAttribute('data-find-prev') || button.hasAttribute('data-find-next')) {
        if (node.matches.length > 1) {
          node.matchIndex=(node.matchIndex+(button.hasAttribute('data-find-prev') ? node.matches.length-1 : 1)) % node.matches.length;
          updateSearch(node,false);
        }
        return;
      } else if (button.hasAttribute('data-slice') || button.hasAttribute('data-find-add')) {
        const input = node.source;
        const match = button.hasAttribute('data-find-add') && node.matchRange;
        const left=match ? match.start : input.selectionStart, right=match ? match.end : input.selectionEnd;
        const segments=segmenter?.segment(input.value);
        if (!completeBoundary(input.value,left,segments) || !completeBoundary(input.value,right,segments)) {
          toast('请完整选取表情或组合文字');input.focus();return;
        }
        const start = pointOffset(input.value,left);
        const end = pointOffset(input.value,right);
        if (end <= start) {toast('请先在左侧原文中选中文字'); input.focus(); return;}
        const ranges = mergeRanges([...(item.fragments || []), {start,end}]);
        if (ranges.length > 20) {toast('每项最多可以选择 20 个片段'); return;}
        item.scope = 'fragments'; item.fragments = ranges;
      } else if (button.hasAttribute('data-remove-range')) {
        item.fragments.splice(Number(button.dataset.removeRange),1);
      } else return;
      showRanges(node,item);
      if (item.scope === 'fragments' && !item.fragments.length) {
        node.el.querySelector('.ss-outgoing').textContent = '尚未选择片段';
        node.el.querySelector('[data-count]').textContent = '0 字';
        node.el.querySelector('[data-privacy]').replaceChildren(); node.hitKeys = null;
        node.source.focus();
      }
      changed();
    });
    return {clear,render,known,restart};
  }
  window.shareReview = {create};
})();
