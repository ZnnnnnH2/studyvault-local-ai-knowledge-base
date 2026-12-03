"""Personal library materials, evidence-grounded Q&A and reviewed group publishing."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import regex
from bisect import bisect_left
from functools import lru_cache
from urllib import error, parse, request
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints

import citation_anchors
import citation_export
import backup_store


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
ItemKind = Literal["message", "annotation", "point_note", "card", "material"]
SourceKind = Literal["conversation", "material", "point_note", "annotation"]


class Material(BaseModel):
    title: Title
    content: str = Field(min_length=1, max_length=150000)


class MaterialEdit(Material):
    source_key: str = Field(pattern=r"^[0-9a-f]{32}$")
    version: str = Field(pattern=r"^[0-9a-f]{64}$")


class MaterialCreate(Material):
    request_id: str | None = Field(None,pattern=r"^[0-9a-f]{32}$")


class Source(BaseModel):
    kind: SourceKind
    id: int = Field(gt=0)
    source_key: str | None = Field(None,pattern=r"^[0-9a-f]{32}$")


class SourceList(BaseModel):
    sources: list[Source] = Field(max_length=32)


class Question(BaseModel):
    sources: list[Source] = Field(min_length=1, max_length=32)
    question: str = Field(min_length=1, max_length=1500)
    model: str = Field("", max_length=160)
    parent_turn_id: int | None = Field(None, gt=0)
    parent_turn_key: str | None = Field(None,pattern=r"^[0-9a-f]{64}$")
    request_id: str = Field(default_factory=lambda: secrets.token_hex(16), min_length=12, max_length=100)


class NewGroup(BaseModel):
    name: Name
    alias: Name
    request_id: str = Field(default_factory=lambda: secrets.token_hex(16), min_length=16, max_length=100)


class JoinGroup(BaseModel):
    invite: str = Field(min_length=8, max_length=100)
    alias: Name


class Fragment(BaseModel):
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class Excerpt(BaseModel):
    kind: ItemKind
    id: int = Field(gt=0)
    scope: Literal["whole", "fragments"] = "fragments"
    fragments: list[Fragment] = Field(default_factory=list, max_length=20)
    decisions: dict[str, Literal["redact", "keep"]] = Field(default_factory=dict)
    source_key: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    source_version: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class SharedVersion(BaseModel):
    version: int = Field(ge=1)
    entry_key: str | None = Field(None,pattern=r"^[0-9a-f]{32}$")


class ReplaceTarget(SharedVersion):
    membership_id: int = Field(gt=0)
    entry_id: int = Field(gt=0)


class Draft(BaseModel):
    entries: list[Excerpt] = Field(min_length=1, max_length=12)
    target: ReplaceTarget | None = None
    destination: int | None = Field(None, gt=0)
    destination_key: str | None = Field(None,pattern=r"^[0-9a-f]{64}$")


class Preview(Draft):
    known: dict[str, str] | None = Field(None, max_length=12)


class Publication(Draft):
    receipt: str = Field(min_length=64, max_length=64)
    request_id: str | None = Field(None,pattern=r"^[0-9a-f]{32}$")


# Every branch exposes the same columns. IDs are only meaningful together with kind.
SOURCES = {
    "conversation": """SELECT c.conversation_id id,c.title title,COALESCE(c.summary,'') content,
        c.conversation_id conversation_id,NULL message_id FROM conversation c WHERE c.owner_id=?""",
    "message": """SELECT m.message_id id,c.title || ' · #' || m.seq_no title,m.content,
        c.conversation_id,m.message_id FROM message m JOIN conversation c USING(conversation_id) WHERE c.owner_id=?""",
    "material": """SELECT material_id id,title,content,NULL conversation_id,NULL message_id
        FROM study_material WHERE owner_id=?""",
    "point_note": """SELECT n.point_note_id id,k.point_name title,n.content,NULL conversation_id,NULL message_id
        FROM point_note n JOIN knowledge_point k USING(point_id) WHERE n.author_id=?""",
    "annotation": """SELECT a.annotation_id id,c.title || ' · ' || CASE a.annotation_type WHEN 'QUESTION' THEN '疑问'
        WHEN 'CORRECTION' THEN '纠错' WHEN 'IMPORTANT' THEN '重点' ELSE '笔记' END title,
        a.content,c.conversation_id,m.message_id FROM annotation a JOIN message m USING(message_id)
        JOIN conversation c USING(conversation_id) WHERE a.author_id=? AND c.owner_id=a.author_id""",
    "card": """SELECT r.review_card_id id,c.title || ' · 复习卡' title,r.question || char(10) || r.answer content,
        c.conversation_id,m.message_id FROM review_card r JOIN message m USING(message_id)
        JOIN conversation c USING(conversation_id) WHERE r.owner_id=? AND c.owner_id=r.owner_id""",
}

IDENTITY_COLUMNS = {"material":"material_id","message":"message_id","conversation":"conversation_id",
                    "annotation":"annotation_id","point_note":"point_note_id","card":"review_card_id"}


def source_identity(db, kind, item_id, create=False):
    column = IDENTITY_COLUMNS[kind]
    lookup = f"SELECT source_key FROM study_source_identity WHERE {column}=?"
    row = db.execute(lookup,(item_id,)).fetchone()
    if row or not create:
        return row[0] if row else None
    db.execute(f"""INSERT INTO study_source_identity(source_key,{column}) VALUES(lower(hex(randomblob(16))),?)
                   ON CONFLICT({column}) DO NOTHING""",(item_id,))
    return db.execute(lookup,(item_id,)).fetchone()[0]


def record(db, owner_id, kind, item_id):
    row = db.execute("SELECT * FROM (" + SOURCES[kind] + ") WHERE id=?", (owner_id, item_id)).fetchone()
    if not row:
        raise HTTPException(404, "这条资料已移除，请重新选择")
    return dict(row)


def material_details(db, owner, item_id, source=None, identity=None):
    if source is None:
        source = record(db,owner,"material",item_id)
        identity = source_identity(db,"material",item_id,create=True)
    data = json.dumps([identity,source["title"],source["content"]],ensure_ascii=False).encode()
    return dict(source,kind="material",source_key=identity,edit_version=hashlib.sha256(data).hexdigest(),
                source_fingerprint=hashlib.sha256(source["content"].encode()).hexdigest())


def locate_citation(db, owner, citation, offset=0, limit=6):
    kind = "message" if citation["kind"] == "conversation" else citation["kind"]
    item_id = citation["message_id"] if citation["kind"] == "conversation" else citation["id"]
    source = record(db,owner,kind,item_id)
    if citation.get("conversation_id") and citation["conversation_id"] != source["conversation_id"]:
        raise HTTPException(404,"原资料已移除")
    if citation.get("source_key") and source_identity(db,kind,item_id) != citation["source_key"]:
        raise HTTPException(404,"原资料已移除")
    fingerprint = hashlib.sha256(source["content"].encode()).hexdigest()
    location = citation_anchors.resolve(citation,source["content"],fingerprint,offset,limit,
                                       can_verify=bool(citation.get("source_key")))
    location["source"] = {"kind":kind,"id":item_id,"fingerprint":fingerprint,
                          "source_key":source_identity(db,kind,item_id,create=True),
                          "conversation_id":source["conversation_id"],"message_id":source["message_id"]}
    location["legacy"] = not citation.get("source_key")
    return location


def catalog(db, owner_id, kind, q, limit, offset):
    source = " FROM (" + SOURCES[kind].replace("?", "?1") + ") s"
    args = (owner_id,)
    snippet = "substr(s.content,1,110)"
    if q:
        args += (q,)
        position = "instr(lower(s.content),lower(?2))"
        condition = f"instr(lower(s.title),lower(?2)) OR {position}"
        snippet = f"substr(s.content,max(1,{position}-12),110)"
        if kind == "conversation":
            message_position = "instr(lower(m.content),lower(?2))"
            matching = f"FROM message m WHERE m.conversation_id=s.id AND m.speaker!='system' AND {message_position}"
            condition += f" OR EXISTS(SELECT 1 {matching})"
            snippet = (f"CASE WHEN {position} THEN {snippet} ELSE COALESCE((SELECT "
                       f"substr(m.content,max(1,{message_position}-12),110) {matching} ORDER BY m.seq_no LIMIT 1), "
                       "substr(s.content,1,110)) END")
        source += " WHERE " + condition
    total = db.execute("SELECT COUNT(*)" + source, args).fetchone()[0]
    rows = db.execute(f"SELECT id,title,{snippet} snippet" + source +
                      " ORDER BY id DESC LIMIT ? OFFSET ?", (*args, limit, offset))
    return {"total":total,"items":[dict(row,kind=kind,source_key=source_identity(db,kind,row["id"],create=True))
                                   for row in rows.fetchall()]}


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def json_http(url, payload=None, token=None, timeout=5):
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    with opener.open(request.Request(url, data=data, headers=headers), timeout=timeout) as response:
        return json.loads(response.read(4_000_000))


def group_url():
    return os.getenv("STUDYVAULT_GROUP_URL", "http://127.0.0.1:8766").rstrip("/")


def group_request(path, payload=None, token=None):
    try:
        return json_http(group_url() + path, payload, token)
    except error.HTTPError as exc:
        try:
            reason = json.loads(exc.read(2048)).get("detail")
        except ValueError:
            reason = None
        if isinstance(reason,dict) and reason.get("code")=="ENTRY_REPLACED":
            raise HTTPException(exc.code,{"code":"ENTRY_REPLACED","message":"原共享条目已更换，请刷新后重新选择。"}) from exc
        raise HTTPException(exc.code, reason if isinstance(reason, str) else "小组服务未接受请求") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "未能连接小组服务。请检查共享服务地址，或在本机启动 8766 端口的小组服务。") from exc


def local_model_url():
    base = os.getenv("STUDYVAULT_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    parsed = parse.urlsplit(base)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.username:
        raise ValueError("本机模型地址必须是回环地址")
    return base


def model_names():
    data = json_http(local_model_url() + "/api/tags", timeout=1.5)
    return [m["name"] for m in data.get("models", []) if m.get("name") and not m.get("remote_model")
            and not re.search(r"cloud|embed|^bge[-:]|^nomic-", m["name"], re.I)]


QUERY_FILLERS = ("请问", "请解释", "请简述", "什么是", "是什么", "为什么", "有哪些", "如何", "怎么", "什么",
                 "如何理解", "这份材料", "选中资料", "这些资料", "的作用", "的含义", "告诉我")


def terms(value):
    tokens = set()
    for word in re.findall(r"[a-z0-9]+(?:[+#]+)?|[\u3400-\u9fff]+", value.casefold()):
        if not ("\u3400" <= word[0] <= "\u9fff"):
            tokens.add(word)
        elif len(word) == 1:
            if word not in "的吗呢了与和在是对有及请中到为":
                tokens.add(word)
        else:
            tokens.update(word[i:i + 2] for i in range(len(word) - 1))
    return tokens


def retrieve(db, owner_id, question, sources):
    clean = question.strip().rstrip("？！!?。")
    for filler in QUERY_FILLERS:
        clean = clean.replace(filler, " ")
    words = terms(clean)
    summary = bool(re.fullmatch(r"(请|帮我|给我)?(总结|概括|归纳|整理|提炼)(一下)?(所选|这份|这些|上面)?(的)?(材料|资料|会话|内容|知识点|要点|重点)*", question.strip().strip("。！？?!")))
    selected = [(kind, item, record(db, owner_id, kind, item)) for kind, item in
                dict.fromkeys((s.kind, s.id) for s in sources)]

    def rows_for(kind, item_id, source):
        if kind == "conversation":
            return db.execute("""SELECT message_id,content,speaker,seq_no FROM message
                                 WHERE conversation_id=? AND speaker!='system' ORDER BY seq_no""", (item_id,))
        return [{"content":source["content"], "speaker":"material", "seq_no":None, "message_id":source["message_id"]}]

    # Count the selected sources containing an excerpt, so verbatim templates
    # and shared tables of contents do not crowd out each file's own statements.
    source_masks = {}
    if summary and len(selected) > 1:
        for index, selection in enumerate(selected):
            bit = 1 << index
            for row in rows_for(*selection):
                for a,b in citation_anchors.passage_ranges(row["content"]):
                    excerpt = row["content"][a:b]
                    digest = hash(excerpt)
                    if digest in source_masks or len(source_masks) < 65536:
                        source_masks[digest] = source_masks.get(digest, 0) | bit

    # Cache only for this single question: repeated boilerplate often occurs
    # thousands of times across a set of course handouts.
    @lru_cache(maxsize=256)
    def relevance(excerpt):
        if summary:
            frequency = source_masks.get(hash(excerpt), 1).bit_count()
            return 1 / frequency + min(len(excerpt), 160) / 1000
        matched = words & terms(excerpt)
        if not matched:
            return None
        score = len(matched) / max(1, len(words))
        if clean.strip() and clean.strip().casefold() in excerpt.casefold():
            score += 0.5
        return score

    candidates = []
    order = 0
    for kind, item_id, source in selected:
        best = {}
        for row in rows_for(kind, item_id, source):
            fingerprint = hashlib.sha256(row["content"].encode()).hexdigest()
            for a,b in citation_anchors.passage_ranges(row["content"]):
                excerpt = row["content"][a:b]
                score = relevance(excerpt)
                if score is None:
                    continue
                score += 0.35 if row["speaker"] != "user" else 0
                citation = {"kind": kind, "id": item_id, "title": source["title"], "conversation_id": source["conversation_id"],
                            "message_id": row["message_id"], "seq_no": row["seq_no"], "role": row["speaker"],
                            "quote": excerpt, "source_fingerprint": fingerprint, "_origin":(row["content"],a,b)}
                entry = (score, -order, citation)
                order += 1
                if excerpt in best:
                    if entry[:2] > best[excerpt][:2]:
                        best[excerpt] = entry
                elif len(best) < 6:
                    best[excerpt] = entry
                else:
                    lowest = min(best, key=lambda k: best[k][:2])
                    if entry[:2] > best[lowest][:2]:
                        del best[lowest]
                        best[excerpt] = entry
        candidates.extend(best.values())
    ranked = sorted(candidates, key=lambda entry: entry[:2], reverse=True)
    seen = set()
    represented = set()
    evidence = []
    for prefer_new_source in (True, False):
        for score, _, citation in ranked:
            source_key = (citation["kind"], citation["id"])
            if citation["quote"] in seen or (prefer_new_source and source_key in represented):
                continue
            if prefer_new_source and not summary and score < ranked[0][0] * .65:
                continue
            seen.add(citation["quote"])
            represented.add(source_key)
            citation.update(citation_anchors.save(*citation.pop("_origin")))
            actual_kind = "message" if citation["kind"] == "conversation" else citation["kind"]
            actual_id = citation["message_id"] if actual_kind == "message" else citation["id"]
            citation["source_key"] = source_identity(db,actual_kind,actual_id,create=True)
            evidence.append(citation)
            if len(evidence) == 5:
                return evidence
    return evidence


QA_INSTRUCTIONS = """你是课程资料阅读助教。用户提供 question 和编号 evidence。用材料中直接回答提问的事实作答。
每个要点先选 source 编号，逐字摘出该条证据中支持答案的短句 proof，再写简洁的中文陈述 sentence。
数值、单位、名称和先后条件应与原句一致。遇到两个子问题可以分开作答。材料只有提问或只是同一主题时，返回 {"claims":[]}。
例：提问“讨论在哪天举行？”，证据1为“讨论课安排在周三。”，输出
{"claims":[{"source":1,"proof":"讨论课安排在周三。","sentence":"讨论课在周三举行。"}]}。
同一证据不能回答“讨论课在哪里举行？”，此时输出 {"claims":[]}。"""


def checked_claim_text(claim, excerpt, question):
    sentence, proof = claim.get("sentence"),claim.get("proof")
    if not isinstance(sentence,str) or not isinstance(proof,str) or not sentence.strip() or not proof.strip():
        raise ValueError("陈述或支持原句不完整")
    sentence,proof=sentence.strip(),proof.strip()
    if proof not in excerpt:
        raise ValueError("支持原句无法在引用中定位")
    if re.search(r"[？?][”’」』\s]*$",proof):
        # A quoted question from a student is not an explanation of its answer.
        return None
    numbers=lambda v:set(re.findall(r"[0-9]+(?:\.[0-9]+)?",v))
    folded=lambda v:re.sub(r"[\W_]+","",v.casefold())
    echo=folded(sentence)==folded(question) or re.search(r"[？?][”’」』\s]*$",sentence)
    if echo or numbers(sentence)-numbers(proof):
        return proof
    return sentence


def answer_question(question, evidence, model):
    if not evidence:
        return {"mode": "insufficient", "answer": "所选资料中没有找到能回答这个问题的原文。可以换用课程术语，或再勾选相关资料。", "citations": []}
    reason = ""
    if model:
        try:
            if model not in model_names():
                raise ValueError("模型未安装")
            data = {"question": question, "evidence": [{"number": i, "text": s["quote"]} for i, s in enumerate(evidence, 1)]}
            claim_schema = {"type": "object", "properties": {
                "source": {"type": "integer", "enum": list(range(1, len(evidence) + 1))},
                "proof":{"type":"string"},"sentence": {"type": "string"}},
                "required": ["source","proof","sentence"]}
            result = json_http(local_model_url() + "/api/chat", {
                "model": model, "stream": False, "format": {"type": "object", "properties": {
                    "claims": {"type": "array", "items": claim_schema}}, "required": ["claims"]},
                "options": {"temperature": 0, "num_predict": 600},
                "messages": [{"role": "system", "content": QA_INSTRUCTIONS},
                             {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]}, timeout=120)
            claims = json.loads(result["message"]["content"])["claims"]
            if not isinstance(claims, list) or len(claims)>12:
                raise ValueError("缺少可核对的引用")
            lines, used = [], []
            for claim in claims:
                number = claim["source"]
                if type(number) is not int or not 1 <= number <= len(evidence):
                    raise ValueError("无效的引用编号")
                sentence=checked_claim_text(claim,evidence[number-1]["quote"],question)
                if sentence:
                    if number not in used:
                        used.append(number)
                    lines.append(f"{sentence} [{used.index(number)+1}]")
            if not lines:
                return {"mode":"insufficient","model":model,"citations":[],
                        "answer":"本机模型未能从所选资料中找到直接回答问题的依据。可补充相关材料，或切换到原文摘录自行核对。"}
            answer = "\n\n".join(lines)
            return {"mode": "model", "model": model, "answer": answer, "citations": [evidence[n-1] for n in used]}
        except (OSError, ValueError, KeyError, TypeError):
            reason = "本机模型未返回可核对的回答，已切换到原文摘录。"
    excerpt_answer = "\n\n".join(f"[{i}] {s['quote']}" for i, s in enumerate(evidence, 1))
    return {"mode": "evidence", "answer": excerpt_answer, "notice": reason, "citations": evidence}


# Preserve one code point per input character, so a match in the comparison
# string is always an exact slice in the student's unmodified original text.
PRIVACY_FOLD = {cp:cp-0xFEE0 for cp in range(0xFF01,0xFF5F)}
PRIVACY_FOLD.update({ord(c):ord(" ") for c in "\u00a0\u202f\u3000"})
PRIVACY_FOLD.update({ord(c):ord("-") for c in "‐‑–—"})
FIELD_GAP = r"[ \t]*(?:为|是)?[ \t:#=]*"
NAME_CHAR = r"(?:(?!同学|老师|学生编号|学号|手机号|电话|邮箱)\p{Script=Han})"
NAME_INTRO = (r"(?:(?:学生姓名|姓名)(?:[ \t]*(?:为|是)[ \t:#=]*|[ \t:#=]+|"
              r"(?!(?:为|是|与|和|及|或|等|列|字段|需要|可以|不能为空)))|(?:我的名字(?:是|为)|我叫)[ \t:#=]*)")
EMAIL_LOCAL = r"a-z0-9.!#$%&'*+/=?^_`{|}~-"
PRIVACY_PATTERNS = [
    ("邮箱", re.compile(rf"(?<![{EMAIL_LOCAL}])([{EMAIL_LOCAL}]+@[a-z0-9.-]+\.[a-z]{{2,}})(?![a-z0-9-])",re.ASCII|re.I)),
    ("身份证号", re.compile(r"(?<![0-9])([1-9][0-9]{16}[0-9Xx])(?![0-9Xx])")),
    ("学号", re.compile(r"(?:学生编号|学号|student[ \t]*id)"+FIELD_GAP+r"([a-z0-9][a-z0-9_-]{3,63})(?![a-z0-9_-])",re.ASCII|re.I)),
    ("手机号", re.compile(r"(?<!\d)((?:(?:\(\+86\)|\+86|0086|86(?=[ \t-]))[ \t-]?)?"
                       r"1[3-9][0-9][ \t-]?(?:[0-9]{4}|\*{4})[ \t-]?[0-9]{4})(?!\d)")),
    ("姓名", regex.compile(NAME_INTRO+r"(?!字段|列名|数据库|不能为空)"+
                          rf"((?:{NAME_CHAR}{{1,12}}[·•・]){{1,3}}{NAME_CHAR}{{1,12}}|{NAME_CHAR}{{2,4}})")),
]


def inspect_excerpt(db, owner_id, choice):
    try:
        source = record(db, owner_id, choice.kind, choice.id)
    except HTTPException as error:
        if error.status_code == 404 and choice.source_key:
            raise HTTPException(410, {"code":"SOURCE_REMOVED","kind":choice.kind,"id":choice.id,
                                      "message":"原来的个人条目已经移除，请重新选择资料。"}) from error
        raise
    identity = source_identity(db,choice.kind,choice.id,create=True)
    version = hashlib.sha256(source["content"].encode()).hexdigest()
    if choice.source_key and choice.source_key != identity:
        raise HTTPException(410, {"code":"SOURCE_REMOVED","kind":choice.kind,"id":choice.id,
                                  "message":"原来的个人条目已经移除，请重新选择资料。"})
    if choice.source_version and choice.source_version != version:
        raise HTTPException(409, {"code":"SOURCE_CHANGED","kind":choice.kind,"id":choice.id,
                                 "message":"个人原文已更新，请在最新版中重新选取要分享的文字。"})
    # Textarea selection offsets use newlines normalized by the browser.
    original = source["content"].replace("\r\n", "\n").replace("\r", "\n")
    if choice.scope == "fragments" and not choice.fragments:
        raise HTTPException(400, "片段为空，请选择文字或明确选择全文")
    if choice.scope == "whole" and choice.fragments:
        raise HTTPException(400, "全文选择与片段选择不一致，请重新核对")
    ranges = [(f.start, f.end) for f in choice.fragments] if choice.scope == "fragments" else [(0, len(original))]
    if any(start >= end or end > len(original) or (index and start < ranges[index-1][1])
           for index, (start, end) in enumerate(ranges)):
        raise HTTPException(400, "选区超出原文或有交叠，请重新选择片段")
    if choice.scope == "fragments" and not citation_anchors.whole_graphemes(original,(p for r in ranges for p in r)):
        raise HTTPException(400, "选区截断了一个可见字符，请完整选取表情或组合文字")
    hits = []
    scan = original if original.isascii() else original.translate(PRIVACY_FOLD)
    for label, pattern in PRIVACY_PATTERNS:
        # Earlier rules take priority when, for example, a labelled student ID
        # is also an identity number. Matches within one pattern never overlap.
        earlier_starts = [hit["start"] for hit in hits]
        additions = []
        for m in pattern.finditer(scan):
            start, end = m.span(1)
            if not any(a < end and b > start for a, b in ranges):
                continue
            pos = bisect_left(earlier_starts, start)
            if (pos and hits[pos-1]["end"] > start) or (pos < len(hits) and hits[pos]["start"] < end):
                continue
            raw=original[start:end]
            key = f"{start}-{end}-" + hashlib.sha256(raw.encode()).hexdigest()[:10]
            additions.append({"key": key, "kind": label, "value":raw, "start": start, "end": end,
                              "decision": choice.decisions.get(key)})
        if additions:
            hits = sorted(hits + additions, key=lambda h: h["start"])
    pieces = []
    for a, b in ranges:
        part, pos = [], a
        for h in hits:
            left, right = max(a, h["start"]), min(b, h["end"])
            if left >= right:
                continue
            part.extend([original[pos:left], original[left:right] if h["decision"] == "keep" else f"〔{h['kind']}已隐去〕"])
            pos = right
        pieces.append("".join(part) + original[pos:b])
    outgoing = "\n…\n".join(pieces).strip()
    return {"id": choice.id, "kind": choice.kind, "title": source["title"], "original": original,
            "source_key":identity,"source_version":version,"hits": hits, "outgoing": outgoing}


def review(db, owner_id, choices, target=None, destination=None, membership_key=None):
    if len({(x.kind, x.id) for x in choices}) != len(choices):
        raise HTTPException(400, "草稿中有重复条目")
    rows = [inspect_excerpt(db, owner_id, x) for x in choices]
    pending = sum(h["decision"] is None for row in rows for h in row["hits"])
    size_ok = all(0 < len(row["outgoing"]) <= 12000 for row in rows)
    # Include the original and decisions. An edited local source invalidates an old review.
    signature = [rows,target.model_dump()] if target else rows
    if membership_key is not None:
        signature = [signature, {"membership_id":destination,"membership_key":membership_key}]
    receipt = hashlib.sha256(json.dumps(signature, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {"items": rows, "pending": pending, "ready": not pending and size_ok, "size_ok": size_ok, "receipt": receipt}


def compact_preview(result, known):
    """Omit unchanged source text and hit locations already held by this browser."""
    for row in result["items"]:
        digest = hashlib.sha256(row["original"].encode())
        digest.update(json.dumps([(h["key"], h["kind"]) for h in row["hits"]], ensure_ascii=False).encode())
        row["basis"] = digest.hexdigest()
        if known.get(f"{row['kind']}:{row['id']}") == row["basis"]:
            del row["original"], row["hits"]
            row["reused"] = True
        row["outgoing_length"] = len(row["outgoing"])
        if row["outgoing_length"] > 12000:
            row["outgoing"] = row["outgoing"][:550]
    return result


def create_router(sv):
    router = APIRouter(prefix="/api/study")
    import qa_branch
    router.include_router(qa_branch.create_router(sv))
    owner = sv.DEMO_USER_ID

    @router.get("/sources")
    def source_list(kind: Literal["conversation", "message", "material", "card", "annotation", "point_note"],
                    q: str = Query("", max_length=160), limit: int = Query(15, ge=1, le=50), offset: int = Query(0, ge=0)):
        with sv.connect() as db:
            return catalog(db, owner, kind, q.strip(), limit, offset)

    @router.get("/source/{kind}/{item_id}")
    def source_detail(kind: Literal["conversation", "message", "material", "card", "annotation", "point_note"], item_id: int,
                      source_key: str | None = Query(None,pattern=r"^[0-9a-f]{32}$"), metadata: bool = False):
        with sv.connect() as db:
            source = record(db, owner, kind, item_id)
            identity = source_identity(db,kind,item_id,create=True)
            if source_key and identity != source_key:
                raise HTTPException(410,"原资料已移除，请从当前个人库重新选择。")
            if kind == "material" and not metadata:
                return material_details(db,owner,item_id,source,identity)
            fingerprint = hashlib.sha256(source["content"].encode()).hexdigest()
            if metadata:
                return {"id":source["id"],"kind":kind,"source_key":identity,"source_fingerprint":fingerprint}
            return dict(source,source_key=identity,source_fingerprint=fingerprint)

    @router.get("/turns/{turn_id}/citations/{index}")
    def citation_location(turn_id: int, index: int, offset: int = Query(0, ge=0), limit: int = Query(6, ge=1, le=12),
                          turn_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$")):
        with sv.connect() as db:
            turn = qa_branch.get_turn(db, owner, turn_id, turn_key)
            citations = json.loads(turn["response_json"]).get("citations", [])
            if index < 0 or index >= len(citations):
                raise HTTPException(404, "该回答的引用不存在")
            return locate_citation(db,owner,citations[index],offset,limit)

    @router.post("/turns/{turn_id}/citation-export")
    def export_citations(turn_id: int, payload: citation_export.Options):
        with sv.connect() as db:
            row=qa_branch.get_turn(db,owner,turn_id,payload.turn_key)
            return citation_export.render(row,payload,lambda c:locate_citation(db,owner,c,limit=1))

    @router.post("/sources/labels")
    def source_labels(selection: SourceList):
        with sv.connect() as db:
            items = []
            for kind, item_id, expected in dict.fromkeys((s.kind,s.id,s.source_key) for s in selection.sources):
                row = db.execute("SELECT id,title FROM ("+SOURCES[kind]+") WHERE id=?", (owner,item_id)).fetchone()
                if row:
                    identity = source_identity(db,kind,item_id,create=True)
                    if not expected or expected == identity:
                        items.append(dict(row,kind=kind,source_key=identity))
            return {"items":items}

    @router.post("/materials")
    def add_material(payload: MaterialCreate):
        if not payload.content.strip():
            raise HTTPException(400, "资料正文不能为空")
        with sv.connect() as db:
            digest = None
            if payload.request_id:
                db.execute("BEGIN IMMEDIATE")
                digest = hashlib.sha256(json.dumps([payload.title,payload.content],ensure_ascii=False).encode()).hexdigest()
                prior = db.execute("SELECT material_id,payload_hash FROM study_material_request WHERE owner_id=? AND request_key=?",
                                   (owner,payload.request_id)).fetchone()
                if prior:
                    if prior["payload_hash"] != digest:
                        raise HTTPException(409,"此保存请求已用于另一份材料")
                    if prior["material_id"] is None:
                        raise HTTPException(410,"此前保存的材料已被删除，如需新建可再次保存")
                    source = record(db,owner,"material",prior["material_id"])
                    return {"id":source["id"],"kind":"material","title":source["title"],
                            "source_key":source_identity(db,"material",source["id"],create=True)}
            new_id = db.execute("INSERT INTO study_material(owner_id,title,content) VALUES(?,?,?)",
                                (owner, payload.title, payload.content)).lastrowid
            if payload.request_id:
                db.execute("INSERT INTO study_material_request(owner_id,request_key,payload_hash,material_id) VALUES(?,?,?,?)",
                           (owner,payload.request_id,digest,new_id))
            return {"id":new_id,"kind":"material","title":payload.title,"source_key":source_identity(db,"material",new_id,create=True)}

    @router.patch("/materials/{material_id}")
    def edit_material(material_id: int, payload: MaterialEdit):
        if not payload.content.strip():
            raise HTTPException(400,"资料正文不能为空")
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = material_details(db,owner,material_id)
            if current["source_key"] != payload.source_key:
                raise HTTPException(410,"原材料已移除，请将修改另存或重新打开资料")
            if (current["title"],current["content"]) == (payload.title,payload.content):
                return current
            if current["edit_version"] != payload.version:
                raise HTTPException(409,"另一窗口已更新材料，请先核对最新内容")
            db.execute("UPDATE study_material SET title=?,content=? WHERE material_id=? AND owner_id=?",
                       (payload.title,payload.content,material_id,owner))
            return material_details(db,owner,material_id)

    @router.delete("/materials/{material_id}")
    def remove_material(material_id: int, source_key: str | None = Query(None,pattern=r"^[0-9a-f]{32}$"),
                        version: str | None = Query(None,pattern=r"^[0-9a-f]{64}$")):
        with sv.connect() as db:
            if source_key is not None or version is not None:
                if source_key is None or version is None:
                    raise HTTPException(422,"请提供完整的材料版本")
                db.execute("BEGIN IMMEDIATE")
                current = material_details(db,owner,material_id)
                if current["source_key"] != source_key:
                    raise HTTPException(410,"原材料已移除，请重新打开资料")
                if current["edit_version"] != version:
                    raise HTTPException(409,"材料有新修改，请先阅读最新内容再确认删除")
            count = db.execute("DELETE FROM study_material WHERE material_id=? AND owner_id=?", (material_id, owner)).rowcount
            if not count:
                raise HTTPException(404, "材料已移除或无权访问")
        return {"removed": True}

    @router.get("/models")
    def models():
        try:
            return {"models": model_names()}
        except (OSError, ValueError, KeyError, TypeError):
            return {"models": []}

    @router.post("/ask")
    def ask(payload: Question):
        if not payload.question.strip():
            raise HTTPException(400, "请输入问题")
        digest = qa_branch.request_hash(payload)
        with sv.connect() as db:
            cached = qa_branch.previous_request(db, owner, payload, digest)
            if cached:
                return cached
            scopes = {}
            for selected in payload.sources:
                ref = selected.kind, selected.id
                if ref not in scopes:
                    source = record(db,owner,*ref)
                    scopes[ref] = dict(qa_branch.snapshot_source(db,selected.kind,source),
                                       source_key=source_identity(db,*ref,create=True))
                if selected.source_key and selected.source_key != scopes[ref]["source_key"]:
                    raise HTTPException(409,{"code":"SOURCE_SELECTION_CHANGED","message":"所选资料已更换，请取消原选择并重新勾选。"})
            sources = list(scopes.values())
            root, context = qa_branch.lineage(db, owner, payload, sources)
            evidence = retrieve(db, owner, payload.question, payload.sources)
            if not evidence and context and re.search("它|这个|这些|上述|刚才|上面|前者|后者|第二|举.{0,2}例|继续|展开", payload.question):
                evidence = retrieve(db, owner, " ".join([*context, payload.question]), payload.sources)
        prompt = payload.question.strip()
        if context:
            prompt = "同分支之前的问题：" + " / ".join(context) + "\n当前问题：" + prompt
        answer = answer_question(prompt, evidence, payload.model)
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for source in sources:
                kind, item_id = source["kind"], source["id"]
                if source_identity(db,kind,item_id) != source["source_key"] or not db.execute(
                        "SELECT 1 FROM ("+SOURCES[kind]+") WHERE id=?", (owner,item_id)).fetchone():
                    raise HTTPException(409,{"code":"SOURCE_SELECTION_CHANGED","message":"回答期间所选资料已更换，请重新核对资料。"})
            return qa_branch.save(db, owner, payload, digest, root, sources, answer)

    @router.get("/groups")
    def groups():
        with sv.connect() as db:
            rows = db.execute("""SELECT * FROM local_group_membership
                                 WHERE owner_id=? AND server=? ORDER BY membership_id DESC""", (owner, group_url()))
            fields = ("membership_id","name","alias","invite")
            return {"items":[dict({f:r[f] for f in fields},membership_key=membership_identity(r)) for r in rows]}

    def membership_request(db):
        db.execute("INSERT OR IGNORE INTO group_client_identity(owner_id,secret) VALUES(?,?)",
                   (owner, secrets.token_hex(32)))
        secret = db.execute("SELECT secret FROM group_client_identity WHERE owner_id=?", (owner,)).fetchone()[0]
        return backup_store.database_key(sv.DB_PATH), group_url(), secret

    def save_member(result, generation, server, secret):
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            identity = db.execute("SELECT secret FROM group_client_identity WHERE owner_id=?", (owner,)).fetchone()
            # Restoring a snapshot of this same library also restores its original secret.
            if (backup_store.database_key(sv.DB_PATH) != generation or server != group_url()
                    or not identity or not hmac.compare_digest(identity[0], secret)):
                raise HTTPException(409, {
                    "code": "GROUP_LIBRARY_CHANGED",
                    "message": "等待小组响应时个人库已更换。请核对当前个人库和小组后重新操作。",
                })
            db.execute("""INSERT INTO local_group_membership(owner_id,server,group_id,name,alias,invite,member_token)
                          VALUES(?,?,?,?,?,?,?) ON CONFLICT(owner_id,server,group_id) DO NOTHING""",
                       (owner,server,result["group_id"],result["name"],result["alias"],result["invite"],result["token"]))
            return {"membership_id": db.execute("""SELECT membership_id FROM local_group_membership
                WHERE owner_id=? AND server=? AND group_id=?""", (owner,server,result["group_id"])).fetchone()[0]}

    def personal_token(secret, server, purpose, *parts):
        # Stable per private library and group, including if a lost network response is retried.
        value = json.dumps([server,purpose,*parts], ensure_ascii=False).encode()
        return hmac.new(bytes.fromhex(secret), value, hashlib.sha256).hexdigest()

    @router.post("/groups")
    def create(payload: NewGroup):
        with sv.connect() as db:
            generation, server, secret = membership_request(db)
        invite = personal_token(secret, server, "invite", payload.request_id, payload.name, payload.alias)
        result = group_request("/groups", {
            "name": payload.name, "alias": payload.alias, "invite": invite,
            "member_token": personal_token(secret, server, "member", invite),
        })
        return save_member(result, generation, server, secret)

    @router.post("/groups/join")
    def join(payload: JoinGroup):
        with sv.connect() as db:
            generation, server, secret = membership_request(db)
            existing = db.execute("SELECT member_token FROM local_group_membership WHERE owner_id=? AND server=? AND invite=?",
                                  (owner, server, payload.invite)).fetchone()
        token = existing[0] if existing else personal_token(secret, server, "member", payload.invite)
        result = group_request("/groups/join", {**payload.model_dump(), "member_token": token})
        return save_member(result, generation, server, secret)

    def membership_identity(row):
        data=json.dumps(["membership",row["server"],row["group_id"],row["member_token"]]).encode()
        return hashlib.sha256(data).hexdigest()

    def membership(db, mid, expected=None):
        row = db.execute("SELECT * FROM local_group_membership WHERE membership_id=? AND owner_id=? AND server=?",
                         (mid, owner, group_url())).fetchone()
        if not row:
            raise HTTPException(404, "当前个人库未加入该小组")
        if expected and membership_identity(row) != expected:
            raise HTTPException(409,{"code":"GROUP_CHANGED","message":"当前个人库的小组成员关系已改变，请刷新并核对目标小组。"})
        return dict(row)

    def review_destination(db, payload):
        mid = payload.destination or (payload.target.membership_id if payload.target else None)
        if mid is not None:
            return mid, membership_identity(membership(db,mid,payload.destination_key))
        # Legacy clients chose the target at publish time. Their receipt is valid
        # only for memberships already present in this exact personal library.
        rows = db.execute("SELECT * FROM local_group_membership WHERE owner_id=? AND server=?",(owner,group_url()))
        return None, sorted(membership_identity(row) for row in rows)

    @router.get("/groups/{mid}/entries")
    def feed(mid: int, q: str = Query("", max_length=160), offset: int = Query(0, ge=0),
             membership_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$")):
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        return group_request(f"/groups/{group['group_id']}/entries?" + parse.urlencode({"q": q, "offset": offset}),
                             token=group["member_token"])

    @router.get("/groups/{mid}/activity")
    def activity(mid: int, membership_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$")):
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        return group_request(f"/groups/{group['group_id']}/activity", token=group["member_token"])

    @router.get("/groups/{mid}/entries/{entry_id}")
    def entry(mid: int, entry_id: int, membership_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$"),
              entry_key: str | None = Query(None,pattern=r"^[0-9a-f]{32}$")):
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        query = "?"+parse.urlencode({"entry_key":entry_key}) if entry_key else ""
        return group_request(f"/groups/{group['group_id']}/entries/{entry_id}"+query, token=group["member_token"])

    @router.post("/preview")
    def preview(payload: Preview):
        with sv.connect() as db:
            if payload.target:
                if payload.destination is not None and payload.target.membership_id != payload.destination:
                    raise HTTPException(409, "目标小组发生变化，请重新核对")
                if len(payload.entries) != 1:
                    raise HTTPException(422, "替换共享条目时请选择一个个人条目")
            mid,identity = review_destination(db,payload)
            result = review(db, owner, payload.entries,payload.target,mid,identity)
            return result if payload.known is None else compact_preview(result, payload.known)

    def approved_text(db, payload, group):
        mid = group["membership_id"]
        if payload.destination is not None and payload.destination != mid:
            raise HTTPException(409, "当前小组与预览时的目标不同，请重新核对")
        destination,identity = review_destination(db,payload)
        result = review(db, owner, payload.entries,payload.target,destination,identity)
        if result["receipt"] != payload.receipt:
            raise HTTPException(409, "资料或选择已改变，请重新预览")
        if not result["ready"]:
            raise HTTPException(400, "请完成每项隐私核对，并将单个条目控制在 1 到 12000 字")
        return [r["outgoing"] for r in result["items"]]

    @router.post("/groups/{mid}/publish")
    def publish(mid: int, payload: Publication):
        if payload.target:
            raise HTTPException(422, "替换预览只能应用于所选共享条目")
        with sv.connect() as db:
            group = membership(db, mid, payload.destination_key)
            outgoing = approved_text(db,payload,group)
        public = {"entries":outgoing}
        if payload.request_id:
            public["request_id"]=payload.request_id
        return group_request(f"/groups/{group['group_id']}/entries",public,group["member_token"])

    @router.post("/groups/{mid}/entries/{entry_id}/replace")
    def replace(mid: int, entry_id: int, payload: Publication):
        target = payload.target
        if not target or (target.membership_id,target.entry_id) != (mid,entry_id) or len(payload.entries) != 1:
            raise HTTPException(422, "请针对当前条目重新核对一个替换片段")
        with sv.connect() as db:
            group = membership(db,mid,payload.destination_key)
            outgoing = approved_text(db,payload,group)
        comparison=target.model_dump(include={"version","entry_key"},exclude_none=True)
        return group_request(f"/groups/{group['group_id']}/entries/{entry_id}/replace",
                             {"content":outgoing[0],**comparison}, group["member_token"])

    @router.post("/groups/{mid}/leave")
    def leave(mid: int, membership_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$")):
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        group_request(f"/groups/{group['group_id']}/leave", {}, group["member_token"])
        with sv.connect() as db:
            db.execute("DELETE FROM local_group_membership WHERE membership_id=? AND owner_id=? AND server=? AND member_token=?",
                       (mid, owner, group_url(), group["member_token"]))
        return {"left": True}

    @router.post("/groups/{mid}/entries/{entry_id}/withdraw")
    def withdraw(mid: int, entry_id: int, payload: SharedVersion | None = None,
                 membership_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$")):
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        # Earlier clients could withdraw original v1 entries without an explicit version.
        return group_request(f"/groups/{group['group_id']}/entries/{entry_id}/withdraw",
                             payload.model_dump(exclude_none=True) if payload else {"version":1},group["member_token"])

    return router
