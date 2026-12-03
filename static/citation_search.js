// Search the current source independently of any historical citation position.
export function currentTextSearch(host) {
  const find=q=>host.querySelector(q), form=find('form'), input=find('input'), report=find('[role=status]');
  const body=find('[data-current-text]'), prev=find('[data-prev]'), next=find('[data-next]');
  let fetchText=null,revision=0,source='',folded='',needle='',position=-1,index=0,count=0;
  const asciiLower=value=>value.replace(/[A-Z]/g,c=>c.toLowerCase());
  function reset(load) {
    ++revision;fetchText=load;host.open=false;host.hidden=!load;
    source=folded=needle=input.value='';position=-1;index=count=0;
    body.replaceChildren();report.textContent='';prev.disabled=next.disabled=true;
  }
  host.ontoggle=async()=>{
    if (!host.open || !fetchText) return;
    const id=++revision;
    input.disabled=true;form.querySelector('button').disabled=true;
    report.textContent='正在读取资料全文…';
    try {
      const value=await fetchText();
      if (id!==revision || !host.open) return;
      source=value;folded=asciiLower(source);body.textContent=source;
      needle=input.value='';position=-1;index=count=0;prev.disabled=next.disabled=true;
      report.textContent='已载入本次打开时的全文。搜索结果仅供人工核对。';
      input.disabled=false;form.querySelector('button').disabled=false;input.focus();
    } catch (error) {
      if (id===revision && host.open) {report.textContent=error.message;body.replaceChildren();}
    }
  };
  function draw() {
    prev.disabled=index<=1;next.disabled=index>=count;
    if (position<0) {
      body.textContent=source;report.textContent=needle?'全文中没有这个字词。':'请输入要查找的字词。';return;
    }
    const mark=document.createElement('mark');
    mark.textContent=source.slice(position,position+needle.length);
    body.replaceChildren(document.createTextNode(source.slice(0,position)),mark,document.createTextNode(source.slice(position+needle.length)));
    let line=1;
    const breaks=/\r\n|[\n\r\v\f\u001c-\u001e\u0085\u2028\u2029]/gu;
    for (let match=breaks.exec(source);match && match.index<position;match=breaks.exec(source)) ++line;
    report.textContent=`手动查找第 ${index} / ${count} 处 · 当前全文第 ${line} 行`;
    body.scrollTop+=mark.getBoundingClientRect().top-body.getBoundingClientRect().top-body.clientHeight/3;
  }
  form.onsubmit=e=>{
    e.preventDefault();
    needle=asciiLower(input.value.trim());position=needle?folded.indexOf(needle):-1;
    count=0;index=position>=0?1:0;
    // Count overlapping occurrences so previous and next agree at repeated words.
    for (let cursor=position;cursor>=0;cursor=folded.indexOf(needle,cursor+1)) ++count;
    draw();
  };
  input.oninput=()=>{
    if (asciiLower(input.value.trim())===needle) return;
    if (position>=0) body.textContent=source;
    needle='';position=-1;index=count=0;prev.disabled=next.disabled=true;
    report.textContent='按回车或点「查找」核对这个词。';
  };
  prev.onclick=()=>{if (index>1) {position=folded.lastIndexOf(needle,position-1);--index;draw();}};
  next.onclick=()=>{if (index<count) {position=folded.indexOf(needle,position+1);++index;draw();}};
  reset(null);
  return {reset};
}
