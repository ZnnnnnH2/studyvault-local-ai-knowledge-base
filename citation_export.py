"""Export explicit citation indices from one immutable, owned answer."""
import base64
from datetime import datetime
import hashlib
import json
import re
from typing import Annotated, Literal

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel,Field

import citation_anchors


class Options(BaseModel):
    turn_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    indices: list[Annotated[int,Field(ge=0,strict=True)]] = Field(min_length=1,max_length=50)
    format: Literal["markdown","jsonld"] = "markdown"
    titles: bool = True
    question: bool = False
    context: bool = False


def location_label(citation, locate):
    if not citation.get("source_key"):
        return "旧引文保留了原句，原来源身份需人工核对。"
    try:
        found=locate(citation)
    except HTTPException as error:
        if error.status_code==404:
            return "原资料已移除，已保留回答时的原句。"
        raise
    line=found.get("match",{}).get("line")
    if line:
        return f"按原句和上下文重新定位至当前资料第 {line} 行。" if found["state"]=="relocated" else f"已核对当前资料第 {line} 行。"
    if found["total"]:
        quantity="至少 " if found.get("partial") else ""
        return f"当前资料中有{quantity}{found['total']} 处候选，需人工核对。"
    return "当前资料尚未定位这条引文，已保留回答时的原句。"


def literal(text):
    runs=re.findall(r"`+",text)
    fence="`"*max(3,1+max(map(len,runs),default=0))
    return f"{fence}text\n{text}\n{fence}"


def markdown(items, question, generated):
    lines=["# 资料引文摘记","个人库核对时间 "+generated]
    if question is not None:
        lines.extend(["提问",literal(question)])
    for item in items:
        lines.append(f"## 引文 {item['number']}")
        if "title" in item:
            lines.extend(["资料标题",literal(item["title"])])
        lines.extend([item["status"],literal(item["quote"])])
        for name,label in (("prefix","保存时的前文"),("suffix","保存时的后文")):
            if item.get(name):
                lines.extend([label,literal(item[name])])
    return "\n\n".join(lines)+"\n"


def jsonld(items, question, key, generated):
    # A named-information URI represents the original UTF-8 text version, not a local file path.
    page="urn:studyvault:citation-export:"+key
    annotations=[]
    for item in items:
        number,exact=item["number"],item["quote"]
        entry=page+f":quote:{number}"
        source=entry+":snapshot"
        if re.fullmatch("[0-9a-f]{64}",item["fingerprint"]):
            digest=base64.urlsafe_b64encode(bytes.fromhex(item["fingerprint"])).rstrip(b"=").decode("ascii")
            source="ni:///sha-256;"+digest
        quote={"type":"TextQuoteSelector","exact":exact}
        quote.update({k:item[k] for k in ("prefix","suffix") if k in item})
        selectors=[quote]
        if "position" in item:
            selectors.append(item["position"])
        description=[f"引文 {number}",item["status"]]
        if "title" in item:
            description.insert(1,item["title"])
        annotations.append({"id":entry,"type":"Annotation","motivation":"bookmarking","generated":generated,
                            "body":{"type":"TextualBody","value":"\n".join(description),"format":"text/plain","purpose":"describing"},
                            "target":{"type":"SpecificResource","source":source,"selector":selectors}})
    collection={"id":page,"type":"AnnotationCollection","label":question or "资料引文摘记","total":len(items)}
    collection["first"]={"id":page+":page","type":"AnnotationPage","partOf":page,"startIndex":0,"items":annotations}
    return json.dumps({"@context":"http://www.w3.org/ns/anno.jsonld",**collection},ensure_ascii=False,indent=2)+"\n"


def render(row, options, locate):
    citations=json.loads(row["response_json"]).get("citations",[])
    indices=sorted(set(options.indices))
    if indices[-1]>=len(citations):
        raise HTTPException(422,"所选引文编号不在这条回答中")
    items=[]
    for index in indices:
        c=citations[index];quote,position=citation_anchors.selectors(c)
        item={"number":index+1,"quote":c["quote"],"status":location_label(c,locate),
              "fingerprint":c.get("source_fingerprint") or ""}
        if options.titles:
            item["title"]=c.get("title","学习资料")
        if options.context and quote:
            item.update({k:quote[k] for k in ("prefix","suffix") if isinstance(quote.get(k),str) and quote[k]})
        start,end=position.get("start"),position.get("end")
        if type(start) is int and type(end) is int and start>=0 and end-start==len(c["quote"]):
            item["position"]={"type":"TextPositionSelector","start":start,"end":end}
        items.append(item)
    question=row["question"] if options.question else None
    generated=datetime.now().astimezone().isoformat(timespec="seconds")
    if options.format=="markdown":
        body=markdown(items,question,generated);ext="md";mime="text/markdown"
    else:
        key=hashlib.sha256(json.dumps([options.turn_key,indices,options.titles,options.question,options.context,generated,
                                      [item["status"] for item in items]]).encode()).hexdigest()
        body=jsonld(items,question,key,generated);ext="jsonld";mime="application/ld+json"
    return JSONResponse({"filename":f"studyvault-citations-{row['turn_id']}.{ext}","mime":mime,"content":body},
                        headers={"Cache-Control":"no-store"})
