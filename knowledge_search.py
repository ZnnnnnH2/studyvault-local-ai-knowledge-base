"""Local Chinese hybrid retrieval with optional Ollama embeddings and keyword evidence."""
from __future__ import annotations

import json
import hashlib
import heapq
import logging
import math
import re
import sqlite3
import struct
import sys
import time
import unicodedata
import uuid
from http.client import HTTPConnection, HTTPException as HTTPProtocolError
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from contextlib import closing
from functools import lru_cache
from itertools import chain, groupby
from operator import mul
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query

MODEL = "bge-m3:latest"
WEAK_COSINE = .47
DIRECT_COSINE = .55
INDEX_BATCH = 8
INDEX_LOCK = Lock()
JOBS_LOCK = Lock()


@dataclass
class IndexJob:
    database: Path
    generation: int
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "running"
    stop: Event = field(default_factory=Event)
    started: float = field(default_factory=time.monotonic)
    finished: float | None = None
    processed: int = 0
    error: str | None = None


_jobs: dict[Path, IndexJob] = {}
_generations: Counter = Counter()
_QUERY_TTL = 180
_SCORES_PER_QUERY = 20_000


@dataclass
class QueryMemo:
    vector: tuple[float, ...]
    expires: float
    scores: dict = field(default_factory=dict)


# Values contain vector fingerprints and numeric scores. Titles, source text,
# matching snippets, permissions and search order are always read again.
_query_memos: OrderedDict = OrderedDict()


def invalidate_index_jobs(database):
    """Called under the application's database lock before a full restore."""
    path = Path(database).resolve()
    with JOBS_LOCK:
        _generations[path] += 1
        job = _jobs.pop(path, None)
        if job:
            job.stop.set()
        for key in [k for k in _query_memos if k[0] == path]:
            del _query_memos[key]


def query_memo(query, scope):
    key = (*scope, MODEL, hashlib.sha256(query.encode()).digest()) if scope else None
    now = time.monotonic()
    if key:
        with JOBS_LOCK:
            for old in [k for k,m in _query_memos.items() if m.expires <= now]:
                del _query_memos[old]
            previous = _query_memos.get(key)
            if previous:
                _query_memos.move_to_end(key)
                return previous, True
    memo = QueryMemo(embed([query])[0], now+_QUERY_TTL)
    if key:
        with JOBS_LOCK:
            if _generations[scope[0]] == scope[1]:
                _query_memos[key] = memo
                while len(_query_memos) > 4:
                    _query_memos.popitem(last=False)
    return memo, False


def job_status(path):
    with JOBS_LOCK:
        job = _jobs.get(path)
        if not job:
            return {"status":"idle"}
        elapsed = max(0, (job.finished or time.monotonic())-job.started)
        return {"id":job.job_id, "status":job.status, "processed":job.processed, "error":job.error,
                "elapsed_seconds":round(elapsed,1)}

# Concepts work offline and cover common bilingual names and student paraphrases.
# They also explain matches when a new message has not yet been vectorized.
CONCEPTS = (
    ("外键", "参照完整性", "引用完整性", "foreign key", "父子表", "孤儿记录", "引用约束"),
    ("主键", "primary key", "唯一标识", "主码"),
    ("范式", "规范化", "normalization", "3nf", "bcnf", "消除冗余", "更新异常"),
    ("函数依赖", "functional dependency", "决定因素", "属性闭包", "决定另一个属性"),
    ("关系代数", "relational algebra", "选择运算", "投影运算", "关系运算"),
    ("查询优化", "执行计划", "explain", "慢查询", "查询太慢", "查询很慢", "查询加速"),
    ("索引", "index", "索引结构", "b+树", "b+ tree", "b plus tree"),
    ("授权", "权限控制", "数据库安全", "grant", "revoke", "访问控制", "存取控制"),
    ("事务", "transaction", "acid", "原子性", "隔离级别", "可串行化"),
    ("恢复", "故障恢复", "崩溃恢复", "宕机", "undo", "redo", "预写日志"),
    ("锁", "互斥", "同步", "mutex", "信号量", "临界区"),
    ("死锁", "deadlock", "循环等待", "银行家算法"),
    ("分页", "页表", "地址转换", "虚拟内存", "缺页", "tlb"),
    ("调度", "时间片", "轮转", "抢占", "scheduler"),
    ("过拟合", "overfitting", "泛化能力", "训练好测试差", "正则化"),
    ("梯度下降", "gradient descent", "学习率", "优化器", "adam"),
    ("交叉验证", "cross validation", "验证集", "模型评估"),
    ("版本控制", "git", "合并分支", "版本管理"),
)
STOP = {"如何", "为什么", "怎么", "怎样", "请问", "一下", "什么", "解释", "是否", "怎么做",
        "一个", "哪些", "什么是", "的", "了", "是", "吗", "呢", "请", "请帮我", "区别", "能否"}


def normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().strip()


@lru_cache(maxsize=256)
def ascii_pattern(term: str) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])")


def contains_term(text: str, term: str) -> bool:
    if term.isascii() and term and term[0].isalnum():
        return bool(ascii_pattern(term).search(text))
    return bool(term and term in text)


def evidence_excerpt(raw, phrase, exact, related, hits, folded=None):
    if len(raw) <= 140:
        return raw
    folded = folded if folded is not None else unicodedata.normalize("NFKC",raw).casefold()
    terms = (phrase,) if exact else related or hits
    matches = []
    for term in terms:
        if term.isascii() and term[0].isalnum():
            match = ascii_pattern(term).search(folded)
            pos = match.start() if match else -1
        else:
            pos = folded.find(term)
        if pos >= 0:
            matches.append((pos,term))
    anchor, term = min(matches,default=(0,""))
    if anchor and normalized(raw[anchor:anchor+len(term)]) != term:
        # A compatibility expansion or combining character before the hit changed
        # the offset. Locate its source prefix without constructing a full offset map.
        low, high = 0, len(raw)
        while low < high:
            middle = (low+high)//2
            length = len(unicodedata.normalize("NFKC",raw[:middle]).casefold())
            if length <= anchor:
                low = middle+1
            else:
                high = middle
        anchor = max(0,low-1)
    start = max(0,anchor-34)
    return ("…" if start else "")+raw[start:start+140]+("…" if len(raw)>start+140 else "")


def query_terms(query: str) -> set[str]:
    words: set[str] = set()
    text = query
    for stop in sorted(STOP, key=len, reverse=True):
        text = text.replace(stop, " ")
    for word in re.findall(r"[a-z0-9_]+(?:\+[a-z0-9_+]*)?|[\u3400-\u9fff]+", text):
        if word.isascii() or len(word) <= 2:
            words.add(word)
        else:
            words.update(word[i:i + 2] for i in range(len(word)-1))
    return words


def embed(texts: list[str]) -> list[tuple[float, ...]]:
    # A direct loopback socket bypasses system HTTP proxies and never follows redirects.
    connection = HTTPConnection("127.0.0.1", 11434, timeout=45)
    try:
        connection.request("POST", "/api/embed", json.dumps({"model": MODEL, "input": texts, "truncate": True}).encode(),
                           headers={"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError("Ollama 返回错误，请稍后重试")
            embeddings = json.load(response)["embeddings"]
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise ValueError("模型返回的结果数量不对，请重试")
        output = []
        for vector in embeddings:
            norm = math.sqrt(sum(x*x for x in vector))
            if not 1 <= len(vector) <= 8192 or not math.isfinite(norm) or norm <= 0:
                raise ValueError("模型返回的结果无效，请重试")
            output.append(tuple(x/norm for x in vector))
        return output
    except (OSError, ValueError, KeyError, TypeError, HTTPProtocolError) as error:
        raise HTTPException(503, "语义搜索不可用，请启动 Ollama 并安装 bge-m3") from error
    finally:
        connection.close()


def encode_excerpt(text: str) -> str:
    if len(text) <= 2400:
        return text
    middle = len(text) // 2
    return text[:1000] + "\n" + text[middle-350:middle+350] + "\n" + text[-700:]


ACTIVE = "c.conversation_id NOT IN (SELECT conversation_id FROM archived_conversation)"


def progress(db, owner) -> dict:
    row = db.execute(f"""SELECT COUNT(*) total,COUNT(e.message_id) AS 'indexed' FROM message m
        JOIN conversation c USING(conversation_id) LEFT JOIN message_embedding e ON e.message_id=m.message_id AND e.model=?
        WHERE c.owner_id=? AND {ACTIVE} AND length(trim(m.content))>0""", (MODEL, owner)).fetchone()
    return {**dict(row), "model": MODEL}


def read_scope(db, where, args, use_vectors):
    predicate = " AND ".join(where)
    items = {r["conversation_id"]: dict(r) for r in db.execute(f"""
        SELECT c.conversation_id,c.title,c.summary,c.started_at,c.updated_at,co.course_name,s.platform_name,
            COALESCE(cs.is_favorite,0) is_favorite,cs.last_opened_at,
            (SELECT seq_no FROM message WHERE message_id=cs.last_message_id) last_read_seq,
            (SELECT COUNT(*) FROM annotation a JOIN message am USING(message_id) WHERE am.conversation_id=c.conversation_id
                AND a.author_id=c.owner_id AND a.is_resolved=0) unresolved_count,0 AS message_count
        FROM conversation c JOIN course co USING(course_id) JOIN conversation_source s USING(source_id)
        LEFT JOIN conversation_state cs ON cs.owner_id=c.owner_id AND cs.conversation_id=c.conversation_id
        WHERE {predicate}""", args)}
    vector_column = "e.vector" if use_vectors else "NULL"
    vector_join = "LEFT JOIN message_embedding e ON e.message_id=m.message_id AND e.model=?" if use_vectors else ""
    rows = db.execute(f"""SELECT c.conversation_id,m.message_id,m.seq_no,m.content,{vector_column} AS vector
        FROM conversation c LEFT JOIN message m USING(conversation_id) {vector_join}
        WHERE {predicate} ORDER BY c.conversation_id,m.seq_no""", ([MODEL,*args] if use_vectors else args))
    return items, groupby(rows,key=lambda row:row["conversation_id"])


def named_identifiers(query):
    """Keep explicit acronyms, mixed-case names and code identifiers in technical questions."""
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9_]*(?:\+[A-Za-z0-9_+]*)?", unicodedata.normalize("NFKC", query))
    return {token.casefold() for token in tokens if len(token) >= 2 and (
        token.isupper() or "_" in token or any(c.isdigit() for c in token)
        or any(c.isupper() for c in token[1:]))}


def rank(items, documents, query, limit, offset, memo, query_reused, degraded, evidence_mode="direct"):
    phrase = normalized(query)
    terms = query_terms(phrase)
    families = [group for group in CONCEPTS if any(contains_term(phrase, t) for t in group)]
    query_concepts = {term: next(q for q in group if contains_term(phrase, q))
                      for group in families for term in group}
    scores_reused, scored, searchable_messages = 0, 0, 0
    # Rank each conversation by its best individual piece of evidence. Weight
    # lexical overlap by document frequency within the active filter scope.
    candidates = []
    frequency = Counter()
    strongest_messages = {}
    known_scores = memo.scores if memo else {}
    computed_scores = {}
    for cid, rows in documents:
        item = items[cid]
        local_semantics = []
        fields = chain(((None,None,None,item["title"]),(None,None,None,item["summary"] or "")),
                       ((m["message_id"],m["seq_no"],m["vector"],m["content"]) for m in rows if m["message_id"] is not None))
        seen_terms = set()
        for index, (mid, seq, blob, raw) in enumerate(fields):
            if mid is not None:
                item["message_count"] += 1
                if raw.strip(" "):  # same nonempty predicate as SQLite trim(content)
                    searchable_messages += 1
            body = unicodedata.normalize("NFKC",raw).casefold()
            hits = {term for term in terms if contains_term(body, term)}
            seen_terms.update(hits)
            exact = contains_term(body, phrase)
            related = [next((t for t in group if contains_term(body, t)), "") for group in families]
            related = [t for t in related if t]
            similarity = None
            if memo and isinstance(blob, bytes) and len(blob) == 4*len(memo.vector):
                fingerprint = hashlib.sha256(blob).digest()
                cached = known_scores.get(mid)
                if cached and cached[0] == fingerprint:
                    similarity = cached[1]
                    scores_reused += 1
                else:
                    vector = memoryview(blob).cast("f") if sys.byteorder == "little" else struct.unpack(f"<{len(memo.vector)}f",blob)
                    value = sum(map(mul, memo.vector, vector))
                    if math.isfinite(value) and -1.0001 <= value <= 1.0001:
                        similarity = max(-1.0,min(1.0,value))
                        if len(known_scores)+len(computed_scores) < _SCORES_PER_QUERY:
                            computed_scores[mid] = (fingerprint,similarity)
                scored += similarity is not None
                if similarity is not None:
                    entry = (similarity, -seq, mid)
                    if len(local_semantics) < 3:
                        heapq.heappush(local_semantics, entry)
                    elif entry > local_semantics[0]:
                        heapq.heapreplace(local_semantics, entry)
            if exact or hits or related or (similarity or 0) >= WEAK_COSINE:
                # A long message can contain an entire lecture. Keep only its
                # localized sample while waiting for corpus-wide term weights.
                snippet = evidence_excerpt(raw,phrase,exact,related,hits,body) if len(raw)>512 else None
                candidates.append((cid,index,mid,seq,snippet or raw,hits,exact,related,similarity,snippet is not None))
        frequency.update(seen_terms)
        if local_semantics:
            strongest_messages[cid] = local_semantics
    if memo and computed_scores:
        with JOBS_LOCK:
            # Readers never mutate the score dictionary they are iterating.
            if len(memo.scores) + len(computed_scores) <= _SCORES_PER_QUERY:
                memo.scores = {**memo.scores, **computed_scores}
    # Unseen grams in a student's paraphrase cannot distinguish any documents.
    # Counting them as rare evidence in the denominator suppresses real matches.
    weight = {term: 1 + math.log((1+len(items))/(1+df)) for term, df in frequency.items()}
    weight_sum = sum(weight.values()) or 1
    term_count = max(1, len(terms))
    enough_vocabulary = 3 * len(weight) >= term_count
    # A course-specific acronym may be written only in Chinese in the corpus.
    # Concept synonyms already known to the application can provide that bridge.
    mapped_tokens = {token for family in families for alias in family for token in query_terms(alias)}
    missing_names = sorted(named_identifiers(query) - set(frequency) - mapped_tokens)
    direct_ids, weak_ids = set(), set()
    best, best_message = {}, {}
    for cid, index, mid, seq, text, hits, exact, related, similarity, localized in candidates:
        coverage = sum(weight[t] for t in hits) / weight_sum
        distinctive = any(len(term) >= 2 and weight[term] >= 1.4 for term in hits)
        lexical = coverage >= .25 and distinctive
        cosine = similarity or 0.0
        if not (exact or related or lexical or cosine >= WEAK_COSINE):
            continue
        # A single known, unique label can be decisive in a small personal library.
        unique_anchor = len(weight) == len(hits) == 1 and frequency[next(iter(hits))] == 1
        multiple_terms = enough_vocabulary and len(hits) >= 2
        direct = exact or (not missing_names and (bool(related) or cosine >= DIRECT_COSINE
                                                   or lexical and (unique_anchor or multiple_terms)))
        (direct_ids if direct else weak_ids).add(cid)
        if direct != (evidence_mode == "direct"):
            continue
        contributions = {"phrase":6.0 if exact else 0.0, "terms":4*coverage,
                         "concepts":2*len(related)/max(1,len(families)), "vector":4*max(0,similarity or 0),
                         "title":.35 if index == 0 else 0}
        score = sum(contributions.values())
        improves_result = cid not in best or score > best[cid]["score"]
        improves_message = mid is not None and (cid not in best_message or score > best_message[cid]["score"])
        if not improves_result and not improves_message:
            continue
        reasons = []
        if exact or hits:
            reasons.append("关键词")
        if related:
            reasons.append("相关概念 · "+"、".join(related[:3]))
        if cosine >= WEAK_COSINE:
            reasons.append("本机语义向量")
        excerpt = text if localized else evidence_excerpt(text,phrase,exact,related,hits)
        match = {"score": score, "matched_message_id": mid, "match_seq_no": seq,
                 "match_snippet": excerpt if mid else None, "matched_by": reasons}
        if improves_result:
            explanation = {
                "source": "title" if index == 0 else "summary" if index == 1 else "message",
                "message_id": mid, "seq_no":seq, "excerpt":excerpt, "exact_phrase":exact,
                "matched_terms":sorted(hits,key=lambda t:(-weight[t],t)),
                "concepts":[{"query":query_concepts[t], "hit":t} for t in related],
                "cosine":round(similarity,4) if similarity is not None else None,
                "contributions":{k:round(v,4) for k,v in contributions.items()},
            }
            best[cid] = {**items[cid], **match, "ranking_evidence":explanation}
        if improves_message:
            best_message[cid] = match
    for cid, item in best.items():
        evidence = best_message.get(cid)
        if item["matched_message_id"] is None and evidence:
            for field in ("matched_message_id", "match_seq_no", "match_snippet"):
                item[field] = evidence[field]
            item["matched_by"] = list(dict.fromkeys([*item["matched_by"], *evidence["matched_by"]]))
        support = sorted(strongest_messages.get(cid, ()), reverse=True)
        if support:
            context = 8 * max(0.0, sum(s for s, _, _ in support) / len(support))
            item["score"] += context
            item["ranking_evidence"]["contributions"]["conversation"] = round(context, 4)
            item["ranking_evidence"]["supporting_messages"] = [
                {"message_id": msg, "seq_no": -seq, "cosine": round(s, 4)} for s, seq, msg in support]
    weak_ids.difference_update(direct_ids)
    selected_ids = direct_ids if evidence_mode == "direct" else weak_ids
    rows = sorted((best[cid] for cid in selected_ids), key=lambda r: (r["score"],r["updated_at"] or "",r["conversation_id"]), reverse=True)
    displayed = rows[offset:offset+limit]
    for position, row in enumerate(displayed,offset+1):
        row["rank"] = position
    return {"items": displayed, "total": len(rows), "limit": limit, "offset": offset,
            "evidence": evidence_mode, "direct_total": len(direct_ids), "weak_total": len(weak_ids),
            "unseen_identifiers": missing_names,
            "retrieval": "vector+lexical" if scored else "concept+lexical", "model_unavailable": degraded,
            "scope_messages":searchable_messages, "vector_messages":scored,
            "vector_query_reused":query_reused,"vector_scores_reused":scores_reused}


def create_search_router(backend: Any) -> APIRouter:
    router = APIRouter()
    owner = backend.DEMO_USER_ID

    def checkpoint(db, path, generation):
        connected = Path(db.execute("PRAGMA database_list").fetchone()[2]).resolve()
        with JOBS_LOCK:
            if path != connected or _generations[path] != generation:
                raise HTTPException(409,"数据库已切换，索引已停止")

    def build_slice(path, generation, cursor, *, wait, stop=None):
        if not INDEX_LOCK.acquire(blocking=wait):
            raise HTTPException(409,"索引正在其他窗口建立，请稍后再试")
        try:
            if stop is not None and stop.is_set():
                return cursor, 0, False
            with backend.connect() as db:
                checkpoint(db,path,generation)
                select = f"""SELECT m.message_id,m.content FROM message m JOIN conversation c USING(conversation_id)
                    WHERE c.owner_id=? AND {ACTIVE} AND length(trim(m.content))>0 AND m.message_id>?
                    AND NOT EXISTS (SELECT 1 FROM message_embedding e WHERE e.message_id=m.message_id AND e.model=?)
                    ORDER BY m.message_id LIMIT ?"""
                rows = db.execute(select,(owner,cursor,MODEL,INDEX_BATCH)).fetchall()
                if not rows and cursor:
                    # Catch edits that invalidated an earlier message while the job was running.
                    rows = db.execute(select,(owner,0,MODEL,INDEX_BATCH)).fetchall()
                if not rows:
                    return cursor, 0, False
            vectors = embed([encode_excerpt(r["content"]) for r in rows])
            with backend.connect() as db:
                # A backup restore can replace data in the same SQLite file while the model is busy.
                checkpoint(db,path,generation)
                added = 0
                for row, vector in zip(rows,vectors):
                    added += db.execute(f"""INSERT OR IGNORE INTO message_embedding(message_id,model,vector)
                        SELECT m.message_id,?,? FROM message m JOIN conversation c USING(conversation_id)
                        WHERE c.owner_id=? AND {ACTIVE} AND m.message_id=? AND m.content=?""",
                        (MODEL, struct.pack(f"<{len(vector)}f",*vector), owner,row["message_id"],row["content"])).rowcount
                return rows[-1]["message_id"], added, True
        finally:
            INDEX_LOCK.release()

    def worker(job):
        cursor = 0
        error = None
        try:
            while not job.stop.is_set():
                cursor, added, attempted = build_slice(job.database,job.generation,cursor,wait=True,stop=job.stop)
                with JOBS_LOCK:
                    job.processed += added
                if not attempted:
                    break
        except HTTPException as exc:
            error = str(exc.detail)
        except Exception:
            logging.exception("向量索引批次失败")
            error = "写入索引失败，已完成的批次可继续使用。"
        finally:
            with JOBS_LOCK:
                job.finished = time.monotonic()
                job.error = error
                job.status = "failed" if error else "paused" if job.stop.is_set() else "done"

    def index_snapshot():
        with backend.connect() as db:
            path = Path(db.execute("PRAGMA database_list").fetchone()[2]).resolve()
            return {**progress(db,owner), "job":job_status(path)}

    @router.get("/index")
    def index_status():
        return index_snapshot()

    @router.post("/index")
    def index_batch():
        # Retain the single-batch interface used by CLI evaluation and older clients.
        path = Path(backend.DB_PATH).resolve()
        with JOBS_LOCK:
            generation = _generations[path]
            job = _jobs.get(path)
            if job and job.status in {"running","pausing"}:
                raise HTTPException(409,"索引正在建立，请稍后再试")
        build_slice(path,generation,0,wait=False)
        return index_snapshot()

    @router.post("/index/start")
    def start_index():
        with backend.connect() as db:
            path = Path(db.execute("PRAGMA database_list").fetchone()[2]).resolve()
            status = progress(db,owner)
            with JOBS_LOCK:
                active = _jobs.get(path)
                launch = status["indexed"] < status["total"] and (not active or active.status not in {"running","pausing"})
                if launch:
                    active = IndexJob(path,_generations[path])
                    _jobs[path] = active
            if launch:
                try:
                    Thread(target=worker,args=(active,),name="studyvault-embeddings",daemon=True).start()
                except RuntimeError as exc:
                    with JOBS_LOCK:
                        active.status,active.finished,active.error = "failed",time.monotonic(),"无法启动本机索引任务"
                    raise HTTPException(503,active.error) from exc
            return {**status,"job":job_status(path)}

    @router.post("/index/pause")
    def pause_index(job_id: str | None = None):
        path = Path(backend.DB_PATH).resolve()
        with JOBS_LOCK:
            job = _jobs.get(path)
            if job_id and (not job or job.job_id != job_id):
                raise HTTPException(409,"索引进度已更新，请刷新")
            if job and job.status == "running":
                job.status = "pausing"
                job.stop.set()
        return index_snapshot()

    @router.get("/search")
    def search(q: str = Query(min_length=1, max_length=300), limit: int = Query(20, ge=1, le=100),
               offset: int = Query(0, ge=0), course_id: int | None = None, source_id: int | None = None,
               point_id: int | None = None, tag_id: int | None = None, favorites_only: bool = False,
               evidence: Literal["direct", "weak"] = "direct",
               annotation_status: str | None = Query(None, pattern="^(open|resolved)$"),
               review_status: str | None = Query(None, pattern="^(due|active|none)$")):
        q = q.strip()
        if not q:
            raise HTTPException(400, "请输入搜索词")
        where, args = ["c.owner_id=?", ACTIVE], [owner]
        for column, value in (("course_id",course_id), ("source_id",source_id)):
            if value is not None:
                where.append(f"c.{column}=?")
                args.append(value)
        if favorites_only:
            where.append("EXISTS (SELECT 1 FROM conversation_state f WHERE f.conversation_id=c.conversation_id AND f.owner_id=c.owner_id AND f.is_favorite=1)")
        backend.learning_filters(where, args, point_id, tag_id, annotation_status, review_status)
        with backend.connect() as db:
            path = Path(db.execute("PRAGMA database_list").fetchone()[2]).resolve()
            with JOBS_LOCK:
                scope = (path,_generations[path],owner)
            predicate = " AND ".join(where)
            has_vectors = db.execute(f"""SELECT 1 FROM message_embedding e JOIN message m USING(message_id)
                JOIN conversation c USING(conversation_id) WHERE e.model=? AND {predicate} LIMIT 1""",
                (MODEL,*args)).fetchone() is not None
        memo, reused, degraded = None, False, False
        if has_vectors:
            try:
                memo, reused = query_memo(q,scope)
            except HTTPException:
                degraded = True
        # Keep a single WAL read snapshot while streaming BLOBs. No inference or
        # CPU-intensive ranking holds the backend's global writer/restore lock.
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as reader:
            reader.row_factory = sqlite3.Row
            reader.execute("BEGIN")
            items, documents = read_scope(reader,where,args,memo is not None)
            result = rank(items,documents,q,limit,offset,memo,reused,degraded,evidence)
        with JOBS_LOCK:
            if _generations[path] != scope[1]:
                raise HTTPException(409,"数据库已恢复，请重新搜索")
        return result

    return router
