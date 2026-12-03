"""Export only the messages selected in a personal topic folder to linked Markdown."""
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import zipfile
from collections import defaultdict
from contextlib import ExitStack,closing,contextmanager,nullcontext
from pathlib import Path

from anyio import create_task_group, to_thread
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import anki_packet


class PacketOptions(BaseModel):
    notes: bool = False
    cards: bool = False
    sources: bool = False
    anki: bool = False


class PacketDownload(PacketOptions):
    expected: str = Field(pattern=r"^[a-f0-9]{64}$")


@contextmanager
def packet_snapshot(backend, stopped, anki_folder=None):
    with ExitStack() as stack:
        # Personal DB replacement is serialized by DATA_LOCK. Pin one read
        # transaction to its current WAL version before letting other requests
        # in. Markdown formatting and compression only read this snapshot.
        with backend.DATA_LOCK:
            if anki_folder is not None:
                with backend.connect() as writer:
                    anki_packet.assign_keys(writer,backend.DEMO_USER_ID,anki_folder)
            uri=backend.DB_PATH.resolve().as_uri()+"?mode=ro"
            db=stack.enter_context(closing(sqlite3.connect(uri,uri=True)))
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        db.set_progress_handler(stopped.is_set,2000)
        try:
            yield db
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT and stopped.is_set():
                raise HTTPException(499,"导出已取消") from error
            raise


async def while_connected(request, worker, *args):
    """Release the database reader and unfinished file if this HTTP client leaves."""
    stopped = threading.Event()
    async def watch():
        try:
            while (await request.receive())["type"] != "http.disconnect":
                pass
        finally:
            stopped.set()

    result = failure = None
    try:
        async with create_task_group() as group:
            group.start_soon(watch)
            try:
                result = await to_thread.run_sync(worker,*args,stopped)
            except Exception as exc:
                failure = exc
            finally:
                group.cancel_scope.cancel()
    except BaseException:
        if isinstance(result,TemporaryPacketResponse):
            Path(result.path).unlink(missing_ok=True)
        raise
    if failure is not None:
        raise failure
    return result


class TemporaryPacketResponse(FileResponse):
    async def __call__(self,scope,receive,send):
        try:
            return await super().__call__(scope,receive,send)
        finally:
            # An invalid range, a cancelled download or a failed transport can
            # finish FileResponse without reaching its normal background task.
            Path(self.path).unlink(missing_ok=True)


SELECTED = """ FROM topic_folder_message fm JOIN message m USING(message_id)
    JOIN conversation c USING(conversation_id) JOIN course co USING(course_id)
    JOIN conversation_source cs ON cs.source_id=c.source_id """
WHERE = " WHERE fm.folder_id=:folder AND c.owner_id=:owner "


def markdown_label(text):
    value = " ".join(str(text).splitlines())
    return re.sub(r"([\\\[\]_*#`<>|])",r"\\\1",value)


def quote_body(text):
    return "\n".join("> "+line for line in str(text).replace("\r\n","\n").replace("\r","\n").split("\n"))


def packet_entries(db, owner, folder_id, options):
    # Sort metadata only. Long message bodies and optional attachments are
    # fetched for a bounded set of IDs in the same read transaction.
    ordered=db.execute("""SELECT m.message_id,m.seq_no,m.speaker,m.created_at,c.conversation_id,c.title,
        c.course_id,co.course_name,cs.platform_name"""+SELECTED+WHERE+
        " ORDER BY co.course_name,c.course_id,c.title,c.conversation_id,m.seq_no,m.message_id",
        {"folder":folder_id,"owner":owner})
    while page:=ordered.fetchmany(64):
        params={"ids":json.dumps([m["message_id"] for m in page]),"owner":owner}
        bodies=dict(db.execute("""SELECT m.message_id,m.content FROM json_each(:ids) AS ids
                                  CROSS JOIN message m ON m.message_id=ids.value""",params))
        notes,cards,sources=defaultdict(list),{},defaultdict(list)
        if options.notes:
            for row in db.execute("""SELECT a.message_id,a.annotation_id,a.annotation_type,a.content,a.is_resolved
                    FROM json_each(:ids) AS ids CROSS JOIN annotation a ON a.message_id=ids.value
                    WHERE a.author_id=:owner ORDER BY a.annotation_id""",params):
                notes[row["message_id"]].append(row)
        if options.cards:
            rows=db.execute("""SELECT r.message_id,r.question,r.answer FROM json_each(:ids) AS ids
                 CROSS JOIN review_card r ON r.message_id=ids.value WHERE r.owner_id=:owner""",params)
            cards={r["message_id"]:r for r in rows}
        if options.sources:
            for row in db.execute("""SELECT m.message_id,i.file_name,b.batch_id FROM json_each(:ids) AS ids
                 CROSS JOIN message m ON m.message_id=ids.value CROSS JOIN message_origin o ON o.message_id=m.message_id
                 CROSS JOIN import_item i ON i.item_id=o.item_id AND i.conversation_id=m.conversation_id
                 CROSS JOIN import_batch b ON b.batch_id=i.batch_id AND b.owner_id=:owner ORDER BY b.batch_id,i.item_id""",params):
                sources[row["message_id"]].append(row)
        for message in page:
            mid=message["message_id"]
            yield message,bodies[mid],notes[mid],cards.get(mid),sources[mid]


def collect(db, owner, folder_id, options, archive=None, stopped=None):
    folder=db.execute("SELECT name FROM topic_folder WHERE owner_id=? AND folder_id=?",(owner,folder_id)).fetchone()
    if not folder:
        raise HTTPException(404,"找不到该专题夹")
    title=markdown_label(folder["name"])
    index=["# "+title,"","按课程列出此专题夹中收藏的消息。打开条目可查看所选原文。",""]
    exercises=["# 自测题单","","[返回专题目录](index.md)",""]
    counts=dict(messages=0,notes=0,cards=0,sources=0,files=0,bytes=0)
    digest=hashlib.sha256()
    def emit(name,lines):
        if stopped is not None and stopped.is_set():
            raise HTTPException(499,"导出已取消")
        content=("\n".join(lines)+"\n").encode("utf-8")
        digest.update(name.encode()+b"\0"+len(content).to_bytes(8,"big"))
        digest.update(content)
        counts["bytes"]+=len(content)
        counts["files"]+=1
        if archive is not None:
            archive.writestr(name,content)
    last_course=None
    courses=set()
    for message,body,notes,card,sources in packet_entries(db,owner,folder_id,options):
        mid=message["message_id"]
        counts["messages"]+=1
        filename=f"messages/m-{mid}.md"
        if last_course != message["course_id"]:
            index.extend(["","## "+markdown_label(message["course_name"]),""])
            courses.add(message["course_id"])
            last_course=message["course_id"]
        speaker="学生" if message["speaker"]=="user" else "AI"
        label=f'{markdown_label(message["title"])} · #{message["seq_no"]} · {speaker}'
        index.append(f"- [{label}]({filename})")
        fields={"studyvault_message_id":mid,"studyvault_conversation_id":message["conversation_id"],
                "course":message["course_name"],"source":message["platform_name"],"sequence":message["seq_no"],
                "speaker":message["speaker"]}
        if message["created_at"]:
            fields["created"]=message["created_at"]
        lines=["---",*(f"{k}: "+json.dumps(v,ensure_ascii=False) for k,v in fields.items()),"---","","# "+label,
               "","[返回专题目录](../index.md)","","## 所选原文","",quote_body(body)]
        if notes:
            lines.extend(["","## 我的批注"])
            for note in notes:
                kind={"NOTE":"笔记","QUESTION":"疑问","CORRECTION":"纠错","IMPORTANT":"重点"}.get(note["annotation_type"],"批注")
                suffix=" · 已解决" if note["is_resolved"] else ""
                lines.extend(["",f'### {kind} #{note["annotation_id"]}{suffix}',"",quote_body(note["content"])])
            counts["notes"]+=len(notes)
        if card:
            lines.extend(["","## 复习卡","",quote_body(card["question"]),"","### 参考答案","",quote_body(card["answer"])])
            exercises.extend([f'{counts["cards"]+1}. {markdown_label(card["question"])}',f'   [查看原文和参考答案]({filename})',""])
            counts["cards"]+=1
        if sources:
            lines.extend(["","## 文件来源",""])
            for s in sources:
                base=re.split(r"[/\\]",s["file_name"])[-1]
                lines.append(f'- 批次 #{s["batch_id"]} · '+markdown_label(base))
            counts["sources"]+=len(sources)
        emit(filename,lines)
    if counts["cards"]:
        emit("review.md",exercises)
        index[3:3]=["[打开自测题单](review.md)",""]
    if options.anki:
        with tempfile.TemporaryDirectory(prefix="studyvault-anki-") as temporary:
            count,files=anki_packet.write_files(db,owner,folder_id,Path(temporary),stopped)
            counts["anki_cards"]=count
            for path in files:
                name="anki/"+path.name
                size=path.stat().st_size
                digest.update(name.encode()+b"\0"+size.to_bytes(8,"big"))
                counts["bytes"]+=size
                counts["files"]+=1
                with path.open("rb") as reader, (archive.open(name,"w") if archive else nullcontext()) as output:
                    for block in anki_packet.chunks(reader,stopped):
                        digest.update(block)
                        if output is not None:
                            output.write(block)
            if count:
                index[3:3]=["## 在 Anki 复习","",
                    f"在 Anki 中导入 [StudyVault 牌组](anki/StudyVault.apkg)，即可学习这 {count} 张卡。",
                    "也可以导入 [UTF-8 制表符文本](anki/cards.txt)。首次使用请先导入牌组以安装「StudyVault 问答」笔记类型。"
                    "仅使用文本时，可自行创建同名笔记类型，依次设置 StudyVaultID、问题、答案三个字段，以问题为正面、答案为背面。"
                    "保留文本中的 StudyVaultID 和 GUID，已有笔记选择「更新」。",""]
    emit("index.md",index)
    return {"name":folder["name"],"courses":len(courses),"counts":counts,"fingerprint":digest.hexdigest()}


def create_router(backend):
    router=APIRouter(prefix="/api/study-packets")
    def build_preview(folder_id, options, stopped):
        with packet_snapshot(backend,stopped,folder_id if options.anki else None) as db:
            return collect(db,backend.DEMO_USER_ID,folder_id,options,stopped=stopped)

    def build_zip(folder_id, options, stopped):
        fd,filename=tempfile.mkstemp(prefix="studyvault-packet-",suffix=".zip")
        os.close(fd)
        output=Path(filename)
        try:
            with packet_snapshot(backend,stopped,folder_id if options.anki else None) as db, zipfile.ZipFile(output,"w",compression=zipfile.ZIP_DEFLATED) as archive:
                result=collect(db,backend.DEMO_USER_ID,folder_id,options,archive,stopped)
            if result["fingerprint"]!=options.expected:
                raise HTTPException(409,"专题内容或附加记录已有变化，请核对更新后的范围")
            return TemporaryPacketResponse(output,media_type="application/zip",filename=f"StudyVault-topic-{folder_id}.zip",
                                           headers={"Cache-Control":"no-store"})
        except BaseException:
            output.unlink(missing_ok=True)
            raise

    @router.post("/{folder_id}/preview")
    async def preview(folder_id: int, options: PacketOptions, request: Request):
        return await while_connected(request,build_preview,folder_id,options)

    @router.post("/{folder_id}/download")
    async def download(folder_id: int, options: PacketDownload, request: Request):
        return await while_connected(request,build_zip,folder_id,options)

    return router
