// Display the saved evidence separately from a position verified in today's source.
import {currentTextSearch} from './citation_search.js';

export function createCitationReader(dialog, api, navigate) {
  const title = dialog.querySelector('h3'), status = dialog.querySelector('[data-status]');
  const snapshot = dialog.querySelector('.ss-quote'), context = dialog.querySelector('.ss-full');
  const choices = dialog.querySelector('[data-candidates]'), expand = dialog.querySelector('[data-full]');
  const message = dialog.querySelector('[data-message]');
  const manual=currentTextSearch(dialog.querySelector('[data-manual]'));
  dialog.addEventListener('close',()=>manual.reset(null));
  let active = 0;

  function textButton(label, action) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'text-button'; button.textContent = label; button.onclick = action;
    return button;
  }
  function quotation(host, before, quote, after) {
    const mark = document.createElement('mark'); mark.textContent = quote;
    host.replaceChildren(document.createTextNode(before),mark,document.createTextNode(after));
    return mark;
  }
  function saveSnapshot(citation) {
    const selector = citation.selectors?.find(s=>s.type==='TextQuoteSelector' && s.exact===citation.quote);
    const heading = document.createElement('b'), exact = document.createElement('strong');
    heading.textContent='回答保存时的引文'; exact.textContent=citation.quote;
    snapshot.replaceChildren(heading,document.createTextNode(selector?.prefix || ''),exact,document.createTextNode(selector?.suffix || ''));
  }
  async function open(citation, pointer=null) {
    const version=++active, valid=()=>version===active && dialog.open;
    let result, selection, expanded=false, pageRequest=0;
    title.textContent=citation.title; status.textContent='正在定位引用…';
    choices.replaceChildren(); choices.hidden=true; context.replaceChildren(); context.hidden=true;
    manual.reset(null);
    expand.hidden=true; message.hidden=true; snapshot.hidden=false; saveSnapshot(citation);
    if (!dialog.open) dialog.showModal();

    function readMatch(match,manual=false) {
      selection=match; expanded=false;
      context.hidden=false; snapshot.hidden=!manual;
      quotation(context,(match.clipped_before?'…':'')+match.prefix,match.exact,match.suffix+(match.clipped_after?'…':''));
      context.scrollTop=0;
      expand.hidden=!match.clipped_before && !match.clipped_after;
      expand.textContent='展开全文'; expand.setAttribute('aria-expanded','false');
      message.hidden=!(result.source.conversation_id && result.source.message_id);
      if (manual) {
        status.textContent=`正在核对第 ${match.line} 行的${match.kind==='edited'?'相似文字':'同文位置'}，上方保留了当时的引文。`;
        for (const b of choices.querySelectorAll('[data-candidate]')) b.setAttribute('aria-pressed',String(Number(b.dataset.candidate)===match.start));
      }
    }
    function display(offset) {
      choices.replaceChildren(); choices.hidden=true; context.replaceChildren(); context.hidden=true;
      manual.reset(!result.match && !result.legacy ? async()=>{
        try {
          const src=result.source;
          const fresh=await api(`/api/study/source/${src.kind}/${src.id}?source_key=${src.source_key}`);
          if (fresh.source_fingerprint!==src.fingerprint) throw Error('资料已更新，请重新核对。');
          return fresh.content;
        } catch (error) {if (valid()) await loadPage(0);throw error;}
      } : null);
      expand.hidden=true; message.hidden=true; snapshot.hidden=false; selection=null;
      if (result.match) {
        readMatch(result.match);
        status.textContent=result.state==='relocated' ? `资料已编辑，已按引文和上下文定位到第 ${selection.line} 行。` : `已定位到原文第 ${selection.line} 行。`;
        return;
      }
      if (result.state==='missing') {status.textContent=result.partial ? '相似上下文过多，已比较的位置没有可靠候选。下方保留了当时的引文。' : '现有资料中未找到能核对的位置。下方保留了当时的引文。';return;}
      choices.hidden=false;
      const identity=result.legacy ? '旧回答只记录了资料编号。' : '';
      status.textContent=`${identity}${result.partial?'已找到':'有'} ${result.total} 处当前文字可供核对。${result.partial?'相似上下文较多，已优先比较原行附近的文字。':''}请对照当时的引文选择位置。`;
      const list=document.createElement('ol'); list.className='ss-candidate-quotes'; list.start=offset+1;
      for (const match of result.candidates) {
        const item=document.createElement('li'), button=textButton(`第 ${match.line} 行 · ${match.kind==='edited'?'相似文字':'引文相同'}`,()=>readMatch(match,true));
        button.dataset.candidate=String(match.start); button.setAttribute('aria-pressed','false');
        const sample=document.createElement('small');
        const before=Array.from(match.prefix), after=Array.from(match.suffix), chars=Array.from(match.exact);
        sample.textContent=(before.length>16?'…':'')+before.slice(-16).join('')+
          (chars.length>46?chars.slice(0,46).join('')+'…':match.exact)+after.slice(0,16).join('')+(after.length>16?'…':'');
        item.append(button,sample);list.append(item);
      }
      choices.append(list);
      if (pointer && result.total>6) {
        const prev=textButton('上一页位置',()=>loadPage(Math.max(0,offset-6)));
        const next=textButton('下一页位置',()=>loadPage(offset+6));
        prev.disabled=offset===0; next.disabled=offset+result.candidates.length>=result.total;
        const count=document.createElement('small');count.textContent=`${offset+1}–${offset+result.candidates.length} / ${result.total}`;
        const nav=document.createElement('div');nav.className='ss-tools';nav.append(prev,count,next);choices.append(nav);
      }
    }
    async function loadPage(offset,restore=null) {
      const current=++pageRequest;
      try {
        const next=pointer?.turnKey ? await api(`/api/study/turns/${pointer.turnId}/citations/${pointer.index}?offset=${offset}&turn_key=${encodeURIComponent(pointer.turnKey)}`) : await legacyPreview(api,citation);
        if (!valid() || current!==pageRequest) return;
        result=next;
        if (offset && offset>=result.total) {await loadPage(0);return;}
        display(offset);
        if (restore && result.state==='review' && restore.version===result.source.fingerprint) {
          const match=result.candidates.find(c=>c.start===restore.start && c.end===restore.end);
          if (match) readMatch(match,true);
        }
      } catch (e) {
        if (!valid() || current!==pageRequest) return;
        status.textContent=e.status===404 ? '原资料已移除。下方保留了当时的引用。' :
          e.status===409 ? '个人库中的问答记录已更换。下方保留了当时的引文。' : '暂时无法读取资料。下方保留了当时的引用。';
        choices.replaceChildren();choices.hidden=true;context.hidden=true;snapshot.hidden=false;expand.hidden=true;message.hidden=true;
        manual.reset(null);
      }
    }
    expand.onclick=async()=>{
      if (!selection) return;
      const selected=selection, manual=result.state==='review';
      if (expanded) {readMatch(selected,manual);return;}
      try {
        const source=await api(`/api/study/source/${result.source.kind}/${result.source.id}`);
        if (!valid() || selected!==selection) return;
        if (source.source_fingerprint!==result.source.fingerprint || source.source_key!==result.source.source_key) {await loadPage(0);return;}
        const chars=Array.from(source.content);
        if (chars.slice(selected.start,selected.end).join('')!==selected.exact) {await loadPage(0);return;}
        const mark=quotation(context,chars.slice(0,selected.start).join(''),selected.exact,chars.slice(selected.end).join(''));
        expanded=true;expand.textContent='只看引用上下文';expand.setAttribute('aria-expanded','true');
        context.scrollTop+=mark.getBoundingClientRect().top-context.getBoundingClientRect().top-context.clientHeight/3;
      } catch {if(valid()) await loadPage(0);}
    };
    message.onclick=async()=>{
      if (!selection) return;
      const source=result.source, match=selection;
      try {
        const fresh=await api(`/api/study/source/message/${source.id}?source_key=${source.source_key}&metadata=true`);
        if (!valid() || match!==selection) return;
        if (fresh.source_fingerprint!==source.fingerprint) {await loadPage(result.offset || 0);return;}
      } catch {if (valid() && match===selection) await loadPage(result.offset || 0);return;}
      const p=pointer?.turnKey ? {turnId:pointer.turnId,turnKey:pointer.turnKey,index:pointer.index} : null;
      if (p && result.state==='review') p.anchor={start:selection.start,end:selection.end,version:result.source.fingerprint,offset:result.offset};
      dialog.close();
      await navigate(source,match,p);
    };
    await loadPage(pointer?.anchor?.offset || 0,pointer?.anchor);
  }
  return {open};
}

// Unbound legacy callers can compare current text with their snapshot. A
// matching string or an unchanged integer ID cannot establish source identity.
async function legacyPreview(api,citation) {
  const kind=citation.kind==='conversation'?'message':citation.kind;
  const id=citation.kind==='conversation'?citation.message_id:citation.id;
  const current=await api(`/api/study/source/${kind}/${id}`);
  if (citation.source_key && citation.source_key!==current.source_key) throw Object.assign(Error('原资料已移除'),{status:404});
  const source={kind,id,source_key:current.source_key,fingerprint:current.source_fingerprint,conversation_id:current.conversation_id,message_id:current.message_id};
  const locations=[];
  if (citation.quote) {
    let first=current.content.indexOf(citation.quote);
    while (first>=0 && locations.length<6) {
      const before=Array.from(current.content.slice(0,first)), after=Array.from(current.content.slice(first+citation.quote.length));
      locations.push({start:before.length,end:before.length+Array.from(citation.quote).length,kind:'exact',
        prefix:before.slice(-240).join(''),suffix:after.slice(0,240).join(''),exact:citation.quote,
        line:before.filter(c=>c==='\n').length+1,clipped_before:before.length>240,clipped_after:after.length>240});
      first=current.content.indexOf(citation.quote,first+1);
    }
  }
  return {state:locations.length?'review':'missing',source,candidates:locations,total:locations.length,offset:0,legacy:true};
}

export async function highlightMessage(source, match, api) {
  if (source.kind!=='message') return;
  const current=await api(`/api/study/source/message/${source.id}`);
  const content=document.querySelector(`#detail .message[data-message-id="${Number(source.id)}"] .message-content`);
  if (!content) return;
  if (current.source_fingerprint!==source.fingerprint || current.source_key!==source.source_key) {
    const aside=document.createElement('aside');aside.className='ss-source-context';
    aside.textContent='打开会话时，原资料已再次更新。请返回引文重新定位。';content.after(aside);return;
  }
  return highlightMessageText(content,current.content,match);
}

export function highlightMessageText(content,rawText,match) {
  const chars=Array.from(rawText);
  if (!Number.isSafeInteger(match.start) || !Number.isSafeInteger(match.end) || match.start<0 ||
      match.end>chars.length || match.end<=match.start || chars.slice(match.start,match.end).join('')!==match.exact) return null;
  const mark=document.createElement('mark');mark.className='ss-library-quote';mark.dataset.sourceStart=String(match.start);
  const ranges=renderedRanges(content,chars,match);
  if (ranges.length) {
    ranges.forEach((range,index)=>range.surroundContents(index?mark.cloneNode(false):mark));
    for (let detail=mark.closest('details');detail;detail=detail.parentElement?.closest('details')) detail.open=true;
  } else {
    const aside=document.createElement('aside');aside.className='ss-source-context';
    const before=chars.slice(0,match.start).join('');
    const line=match.line || 1+(before.match(/\r\n|[\n\r\v\f\u001c-\u001e\u0085\u2028\u2029]/gu) || []).length;
    const label=document.createElement('b');label.textContent=`原始文字 · 第 ${line} 行`;
    mark.textContent=match.exact;
    const prefix=match.prefix ?? chars.slice(Math.max(0,match.start-240),match.start).join('');
    const suffix=match.suffix ?? chars.slice(match.end,match.end+240).join('');
    aside.append(label,document.createTextNode((match.start>240?'…':'')+prefix),mark,
      document.createTextNode(suffix+(match.end+240<chars.length?'…':'')));
    content.after(aside);
  }
  mark.scrollIntoView({block:'center'});
  return mark;
}

function readableNodes(content) {
  const walker=document.createTreeWalker(content,NodeFilter.SHOW_TEXT), nodes=[];
  while (walker.nextNode()) {
    if (!walker.currentNode.parentElement.closest('.katex,button,.math-placeholder,script,style,textarea')) nodes.push(walker.currentNode);
  }
  return nodes;
}

export function renderedRanges(content, chars, match) {
  // The Markdown renderer may introduce BRs and remove line break characters.
  // Accept a rendered position only when every non-space character still
  // corresponds to the source and the selected DOM substring matches verbatim.
  const compact = text => text.replace(/\s/gu,'');
  const nodes=readableNodes(content), visible=nodes.map(n=>n.data).join('');
  if (!visible.includes(match.exact)) return [];
  if (compact(visible)!==compact(chars.join(''))) return probeMarkdown(nodes,visible,chars,match);
  const prefix=Array.from(compact(chars.slice(0,match.start).join(''))).length;
  let consumed=0;
  for (const text of nodes) {
    let position=0;
    for (const char of text.data) {
      if (!/\s/u.test(char)) {
        if (consumed===prefix && text.data.startsWith(match.exact,position)) {
          const range=document.createRange();
          range.setStart(text,position); range.setEnd(text,position+match.exact.length);
          return [range];
        }
        consumed++;
      }
      position+=char.length;
    }
  }
  return probeMarkdown(nodes,visible,chars,match);
}

function probeMarkdown(nodes,visible,chars,match) {
  // Render two unique position markers off-screen with the same local Markdown
  // parser. Align only if removing both markers reproduces all visible text.
  const source=chars.join('');
  const nonce=Array.from(crypto.getRandomValues(new Uint32Array(4)),n=>n.toString(16).padStart(8,'0')).join('');
  const left='\uE000'+nonce+'L\uE001',right='\uE000'+nonce+'R\uE001';
  if (source.includes(left) || visible.includes(left) || source.includes(right) || visible.includes(right)) return [];
  const probe=document.createElement('div');
  StudyRender.render(probe,chars.slice(0,match.start).join('')+left+match.exact+right+chars.slice(match.end).join(''));
  const projected=readableNodes(probe).map(n=>n.data).join('');
  const start=projected.indexOf(left),end=projected.indexOf(right);
  if (start<0 || end<start+left.length || projected.indexOf(left,start+left.length)>=0 ||
      projected.indexOf(right,end+right.length)>=0 || projected.slice(start+left.length,end)!==match.exact ||
      projected.slice(0,start)+match.exact+projected.slice(end+right.length)!==visible) return [];
  const ranges=[];
  let offset=0;
  for (const node of nodes) {
    const stop=offset+node.length;
    const from=Math.max(0,start-offset), to=Math.min(node.length,start+match.exact.length-offset);
    if (from<to) {
      const range=document.createRange();
      range.setStart(node,from);range.setEnd(node,to);ranges.push(range);
    }
    offset=stop;
    if (offset>=start+match.exact.length) break;
  }
  return ranges;
}
