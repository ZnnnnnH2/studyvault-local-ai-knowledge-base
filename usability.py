"""Local learning workflows, upload jobs, and complete SQLite backups."""
from __future__ import annotations

import hashlib
import itertools
import json
import sqlite3
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import closing,contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
import backup_store
import chatgpt_archive
import import_tasks
import import_delta


CardField = Literal['question','answer','status','due_at']


class CardEditGuard(BaseModel):
    key: str = Field(pattern=r'^[0-9a-f]{32}$')
    versions: dict[CardField,Annotated[str,Field(pattern=r'^[0-9a-f]{64}$')]] = Field(max_length=4)


class CardPatch(BaseModel):
    question: str | None = None
    answer: str | None = None
    status: Literal['ACTIVE', 'SUSPENDED', 'COMPLETED'] | None = None
    due_at: datetime | None = None
    guard: CardEditGuard | None = None


def field_version(value):
    return hashlib.sha256(str(value).encode('utf-8')).hexdigest()


def card_edit_key(source_key):
    return field_version('studyvault-card-editor:'+source_key)[:32] if source_key else None


class FavoriteInput(BaseModel):
    conversation_id: int
    is_favorite: bool


class ProgressInput(BaseModel):
    conversation_id: int
    message_id: int | None = None


class LibraryPreferences(BaseModel):
    view: Literal['mistakes', 'overview', 'library', 'review', 'stats', 'ask', 'todos', 'data', 'vocab', 'knowledge', 'group', 'prep', 'compare'] = 'mistakes'
    q: str = Field('', max_length=2000)
    course_id: int | None = None
    source_id: int | None = None
    offset: int = Field(0, ge=0, le=1000000)
    favorites_only: bool = False
    conversation_id: int | None = None
    search_mode: Literal['keyword','hybrid'] = 'keyword'
    point_id: int | None = None
    tag_id: int | None = None
    annotation_status: Literal['','open','resolved'] = ''
    review_status: Literal['','active','due','none'] = ''


class RestoreInput(BaseModel):
    token: str


class ImportInput(BaseModel):
    preview_token: str
    selected: list[int] = Field(default_factory=list, max_length=5000)
    use_defaults: bool = False
    excluded: list[int] = Field(default_factory=list, max_length=5000)
    request_id: str | None = Field(None, min_length=12, max_length=100)
    append_without_overlap: list[int] = Field(default_factory=list, max_length=5000)


def create_router(backend: Any) -> APIRouter:
    router = APIRouter()
    temporary = tempfile.TemporaryDirectory(prefix='studyvault-transfer-')
    temp_root = Path(temporary.name)
    previews: dict[str, dict[str, Any]] = {}
    tasks: dict[str, dict[str, Any]] = {}
    task_lock = threading.Lock()

    def database_key() -> str:
        return backup_store.database_key(backend.DB_PATH)

    def require_conversation(db, cid):
        row = db.execute('SELECT * FROM conversation WHERE conversation_id=? AND owner_id=?', (cid, backend.DEMO_USER_ID)).fetchone()
        if not row:
            raise HTTPException(404, '会话不存在或无权访问')
        return row

    def session(token: str, kind: str):
        item = previews.get(token)
        if not item or item['kind'] != kind or item['database'] != database_key() or time.monotonic() - item['created'] > 3600:
            raise HTTPException(404, '预览已过期或不属于当前数据库，请重新上传')
        return item

    def discard_session(token):
        item = previews.pop(token,None)
        if item is None:
            return
        directory = item['directory'].resolve()
        if directory.parent != temp_root.resolve() or directory.name != item['directory_key']:
            raise RuntimeError('临时目录不属于当前传输任务')
        shutil.rmtree(directory,ignore_errors=True)

    def new_session(kind: str):
        # The one-hour token lifetime bounds both memory and temporary upload storage.
        for key, item in list(previews.items()):
            if time.monotonic() - item['created'] > 3600 and not item.get('running'):
                discard_session(key)
        with task_lock:
            for key, task in list(tasks.items()):
                if task.get('_finished_at') and time.monotonic() - task['_finished_at'] > 3600:
                    tasks.pop(key)
        token = uuid.uuid4().hex
        directory = Path(temporary.name) / token
        directory.mkdir()
        # A backup can receive a fresh confirmation token after another tab
        # edits the live library. Its private directory identity stays fixed.
        item = {'kind': kind, 'database': database_key(), 'created': time.monotonic(), 'directory': directory,
                'directory_key':token,'running': True}
        previews[token] = item
        return token, item

    async def save_upload(upload: UploadFile, path: Path, limit: int) -> int:
        size = 0
        try:
            with path.open('wb') as output:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, '上传超过大小限制')
                    output.write(chunk)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            await upload.close()
        return size

    @router.get('/api/todos')
    def todos(status: Literal['open', 'resolved', 'all'] = 'open', annotation_type: Literal['QUESTION', 'CORRECTION', 'IMPORTANT'] | None = None, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
        args: list[Any] = [backend.DEMO_USER_ID]
        where = "c.owner_id=? AND a.author_id=c.owner_id AND a.annotation_type IN ('QUESTION','CORRECTION','IMPORTANT')"
        if status != 'all':
            where += ' AND a.is_resolved=?'
            args.append(int(status == 'resolved'))
        if annotation_type:
            where += ' AND a.annotation_type=?'
            args.append(annotation_type)
        joins = 'FROM annotation a JOIN message m USING(message_id) JOIN conversation c USING(conversation_id) JOIN course co USING(course_id)'
        with backend.connect() as db:
            total = db.execute(f'SELECT COUNT(*) {joins} WHERE {where}', args).fetchone()[0]
            items = [dict(row) for row in db.execute(f'SELECT a.*,m.seq_no,c.conversation_id,c.title,co.course_name {joins} WHERE {where} ORDER BY a.updated_at DESC,a.annotation_id DESC LIMIT ? OFFSET ?', (*args, limit, offset))]
        return {'items': items, 'total': total, 'limit': limit, 'offset': offset}

    @router.get('/api/reviews/cards')
    def cards(status: Literal['ACTIVE', 'SUSPENDED', 'COMPLETED'] | None = None, limit: int = Query(20, ge=1, le=100),
              offset: int = Query(0, ge=0),editable: bool = False):
        args: list[Any] = [backend.DEMO_USER_ID]
        condition = 'r.owner_id=? AND c.owner_id=r.owner_id'
        if status:
            condition += ' AND r.status=?'
            args.append(status)
        joins = 'FROM review_card r JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)'
        with backend.connect() as db:
            db.execute('BEGIN IMMEDIATE' if editable else 'BEGIN')
            total = db.execute(f'SELECT COUNT(*) {joins} WHERE {condition}', args).fetchone()[0]
            items = [dict(row) for row in db.execute(f'SELECT r.*,c.conversation_id,c.title {joins} WHERE {condition} ORDER BY r.due_at,r.review_card_id LIMIT ? OFFSET ?', (*args, limit, offset))]
            if editable:
                for row in items:
                    key=backend.study_share.source_identity(db,'card',row['review_card_id'],create=True)
                    row['edit_guard']={'key':card_edit_key(key),'versions':{f:field_version(row[f]) for f in ('question','answer','status','due_at')}}
        return {'items': items, 'total': total, 'limit': limit, 'offset': offset}

    @router.patch('/api/reviews/cards/{card_id}')
    def edit_card(card_id: int, payload: CardPatch):
        values = payload.model_dump(exclude_none=True,exclude={'guard'})
        if not values:
            raise HTTPException(400, '请提供要修改的卡片信息')
        for field in ('question', 'answer'):
            if field in values:
                values[field] = values[field].strip()
                if not values[field]:
                    raise HTTPException(400, '问题和答案不能为空')
        if payload.due_at:
            if payload.due_at.tzinfo is None:
                raise HTTPException(400, '到期时间必须包含时区')
            values['due_at'] = payload.due_at.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        with backend.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = backend.owned_card(db, card_id)
            if not old:
                raise HTTPException(404, '复习卡不存在或无权访问')
            if payload.guard:
                if payload.guard.key!=card_edit_key(backend.study_share.source_identity(db,'card',card_id)):
                    raise HTTPException(409,{'code':'card_replaced','message':'原复习卡已被替换，请复制需要保留的草稿，再重新打开卡片。'})
                if set(payload.guard.versions)!=set(values):
                    raise HTTPException(422,'请提供各个修改字段的编辑版本')
                conflicts={}
                for name,value in values.items():
                    version=field_version(old[name])
                    if value!=old[name] and version!=payload.guard.versions[name]:
                        conflicts[name]={'value':old[name],'version':version}
                if conflicts:
                    raise HTTPException(409,{'code':'card_changed','message':'这些字段已有新的修改，请核对后保存。',
                                             'fields':conflicts})
                values={name:value for name,value in values.items() if value!=old[name]}
                if not values:
                    return dict(old)
            assignments = ','.join(f'{name}=?' for name in values)
            db.execute(f'UPDATE review_card SET {assignments} WHERE review_card_id=?', (*values.values(), card_id))
            db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,before_data,after_data) VALUES(?,'EDIT_CARD','review_card',?,?,?)", (backend.DEMO_USER_ID, card_id, json.dumps(dict(old), ensure_ascii=False), json.dumps(values, ensure_ascii=False)))
            return dict(db.execute('SELECT * FROM review_card WHERE review_card_id=?', (card_id,)).fetchone())

    @router.post('/api/library/favorite')
    def favorite(payload: FavoriteInput):
        with backend.connect() as db:
            require_conversation(db, payload.conversation_id)
            db.execute('INSERT INTO conversation_state(owner_id,conversation_id,is_favorite) VALUES(?,?,?) ON CONFLICT(owner_id,conversation_id) DO UPDATE SET is_favorite=excluded.is_favorite', (backend.DEMO_USER_ID, payload.conversation_id, int(payload.is_favorite)))
        return payload.model_dump()

    @router.post('/api/library/progress')
    def progress(payload: ProgressInput):
        with backend.connect() as db:
            require_conversation(db, payload.conversation_id)
            if payload.message_id is not None and not db.execute('SELECT 1 FROM message WHERE message_id=? AND conversation_id=?', (payload.message_id, payload.conversation_id)).fetchone():
                raise HTTPException(400, '阅读消息不属于该会话')
            db.execute('INSERT INTO conversation_state(owner_id,conversation_id,last_message_id,last_opened_at) VALUES(?,?,?,?) ON CONFLICT(owner_id,conversation_id) DO UPDATE SET last_message_id=COALESCE(excluded.last_message_id,conversation_state.last_message_id),last_opened_at=excluded.last_opened_at', (backend.DEMO_USER_ID, payload.conversation_id, payload.message_id, backend.now()))
        return {'saved': True}

    @router.get('/api/library/recent')
    def recent_reading():
        with backend.connect() as db:
            return [dict(row) for row in db.execute('SELECT cs.*,c.title FROM conversation_state cs JOIN conversation c USING(conversation_id) WHERE cs.owner_id=? AND c.owner_id=? AND cs.last_opened_at IS NOT NULL ORDER BY cs.last_opened_at DESC LIMIT 8', (backend.DEMO_USER_ID, backend.DEMO_USER_ID))]

    @router.get('/api/preferences')
    def preferences():
        with backend.connect() as db:
            row = db.execute('SELECT library_state FROM user_preference WHERE user_id=?', (backend.DEMO_USER_ID,)).fetchone()
        return json.loads(row[0]) if row else {}

    @router.post('/api/preferences')
    def save_preferences(payload: LibraryPreferences):
        with backend.connect() as db:
            db.execute('INSERT INTO user_preference(user_id,library_state) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET library_state=excluded.library_state', (backend.DEMO_USER_ID, payload.model_dump_json()))
        return {'saved': True}

    def snapshot(destination: Path):
        with backend.connect() as source:
            with closing(sqlite3.connect(destination)) as target:
                source.backup(target)

    def counts(db):
        return {name: db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0] for name in (
            'conversation', 'message', 'annotation', 'annotation_point', 'point_note',
            'review_card','review_log','conversation_state','user_preference','import_batch','message_origin',
            'study_material','qa_turn','topic_folder','topic_folder_message','saved_library_search','answer_comparison',
            'exam_plan','exam_task','exam_source_question','rehearsal_round','local_group_membership')}

    @router.get('/api/backup')
    def download_backup():
        path = temp_root / f'{uuid.uuid4().hex}.sqlite3'
        snapshot(path)
        return FileResponse(path, filename='studyvault-complete.sqlite3', media_type='application/vnd.sqlite3', background=BackgroundTask(path.unlink, missing_ok=True))

    def validate_backup(uploaded: Path, prepared: Path):
        backup_store.prepare(backend, uploaded, prepared)
        with closing(sqlite3.connect(prepared)) as db:
            return counts(db)

    def prepare_backup(token,item,path):
        prepared = item['directory']/'prepared.sqlite3'
        try:
            item['counts'] = validate_backup(path,prepared)
            with prepared.open('rb') as binary:
                item['fingerprint'] = hashlib.file_digest(binary,'sha256').digest()
            with backup_store.live_snapshot(backend) as db:
                session(token,'backup')
                current = counts(db)
                item['live_signatures']=backup_store.learning_signatures(db)
            session(token,'backup')
        except (sqlite3.Error, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc
        item['prepared'] = prepared
        return {'token':token,'counts':item['counts'],'current_counts':current,'confirmation_required':True}

    def verified_backup(token,item):
        source = None
        try:
            with item['prepared'].open('rb') as binary:
                if hashlib.file_digest(binary,'sha256').digest() != item['fingerprint']:
                    raise ValueError('预览内容变化')
            # This is a closed, privately prepared file, not a live WAL database.
            source = sqlite3.connect(item['prepared'].as_uri()+'?mode=ro&immutable=1',uri=True)
            source.execute('BEGIN')
            if counts(source) != item['counts']:
                raise ValueError('预览内容变化')
            return source
        except (OSError,ValueError,sqlite3.Error) as exc:
            if source is not None:
                source.close()
            discard_session(token)
            raise HTTPException(410,'已校验的临时备份已失效，请重新核对备份') from exc

    @router.post('/api/backup/preview')
    async def preview_backup(file: UploadFile = File(...)):
        token,item = new_session('backup')
        path = item['directory']/'upload.sqlite3'
        try:
            await save_upload(file,path,200 * 1024 * 1024)
            return await run_in_threadpool(prepare_backup,token,item,path)
        except BaseException:
            discard_session(token)
            raise
        finally:
            path.unlink(missing_ok=True)
            item['running'] = False

    @router.get('/api/backup/safety')
    def most_recent_safety():
        return {'latest':backup_store.latest_safety(backend.DB_PATH)}

    @router.post('/api/backup/safety/{backup_id}/preview')
    def preview_safety(backup_id:str):
        path = backup_store.find_safety(backend.DB_PATH,backup_id)
        if path is None:
            raise HTTPException(404,'这份安全快照不在当前个人库中')
        token,item = new_session('backup')
        try:
            return prepare_backup(token,item,path)
        except BaseException:
            discard_session(token)
            raise
        finally:
            item['running'] = False

    def replace_database(source):
        backup_id = uuid.uuid4().hex
        safety = backup_store.new_safety_path(backend.DB_PATH,backup_id)
        safety.parent.mkdir(parents=True, exist_ok=True)
        partial = safety.with_suffix('.partial')
        try:
            snapshot(partial)
            partial.rename(safety)
        finally:
            partial.unlink(missing_ok=True)
        with closing(sqlite3.connect(safety.as_uri()+'?mode=ro',uri=True)) as rollback:
            rollback.execute('BEGIN')
            rollback.execute('SELECT 1 FROM app_user LIMIT 1').fetchone()
            backend.knowledge.invalidate_index_jobs(backend.DB_PATH)
            try:
                with closing(sqlite3.connect(backend.DB_PATH)) as target:
                    source.backup(target)
                    if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or target.execute('PRAGMA foreign_key_check').fetchone():
                        raise ValueError('恢复后的完整性检查失败')
                backend.init_db()
            except BaseException:
                with closing(sqlite3.connect(backend.DB_PATH)) as target:
                    rollback.backup(target)
                raise
        return backup_id

    def ensure_no_imports():
        with task_lock:
            if any(task['database'] == database_key() and task['status'] in {'queued','running'} for task in tasks.values()):
                raise HTTPException(409,'请先等待导入完成或停止导入，再恢复备份')

    @contextmanager
    def checked_live_data():
        with backup_store.live_snapshot(backend) as db:
            version=db.execute('PRAGMA data_version').fetchone()[0]
            baseline=backup_store.learning_signatures(db),counts(db)
            db.rollback()
            with backend.DATA_LOCK:
                # Compare twice on this *same* connection. If someone wrote
                # while the read-only scan was underway, capture the latest
                # state under the replacement lock before using the result.
                if db.execute('PRAGMA data_version').fetchone()[0]!=version:
                    db.execute('BEGIN')
                    baseline=backup_store.learning_signatures(db),counts(db)
                    db.rollback()
                yield baseline

    @router.post('/api/backup/restore')
    def restore_backup(payload: RestoreInput):
        session(payload.token,'backup')
        ensure_no_imports()
        with checked_live_data() as (signatures,current):
            item = session(payload.token,'backup')
            ensure_no_imports()
            item['running'] = True
            try:
                with closing(verified_backup(payload.token,item)) as source:
                    changed=sorted(name for name,value in signatures.items() if value!=item['live_signatures'].get(name))
                    if changed:
                        # Rotate the token. A duplicate POST from the old
                        # confirmation must never approve the updated view.
                        fresh=uuid.uuid4().hex
                        previews[fresh]=previews.pop(payload.token)
                        item['live_signatures']=signatures
                        item['created']=time.monotonic()
                        preview={'token':fresh,'counts':item['counts'],'current_counts':current,
                                 'confirmation_required':True,'changed_since_preview':changed}
                        raise HTTPException(409,{'code':'live_backup_changed','message':'预览后当前库有新的学习记录变动，请重新核对。',
                                                 'preview':preview})
                    backup_id = replace_database(source)
                    prior_generation = backup_store.advance_generation(backend.DB_PATH)
            finally:
                item['running'] = False
            discard_session(payload.token)
            for token,preview in list(previews.items()):
                if preview['database']==prior_generation and not preview.get('running'):
                    discard_session(token)
            with backend.connect() as db:
                restored_counts = counts(db)
        return {'restored': True, 'counts': restored_counts, 'safety_backup_id': backup_id, 'safety_backup_url': f'/api/backup/safety/{backup_id}'}

    @router.get('/api/backup/safety/{backup_id}')
    def safety_backup(backup_id: str):
        path = backup_store.find_safety(backend.DB_PATH,backup_id,legacy=True)
        if path is None:
            raise HTTPException(404, '恢复前备份不存在')
        return FileResponse(path, filename=f'studyvault-before-restore-{backup_id}.sqlite3', media_type='application/vnd.sqlite3')

    def detect_platform(path: Path):
        for record in itertools.islice(backend.iter_records(path), 40):
            kind = record.get('type')
            if kind in {'session_meta', 'response_item'}:
                return 'Codex'
            if kind in {'user/message', 'assistant/message', 'session/title'}:
                return 'DeepSeek'
            if isinstance(record.get('messages'), list) and any(m.get('type') in {'gemini', 'user'} for m in record['messages'] if isinstance(m, dict)):
                return 'Gemini CLI'
            if kind in {'user', 'assistant'} and isinstance(record.get('message'), dict):
                return 'Claude Code'
            if kind == 'message' and isinstance(record.get('message'), dict):
                return 'Pi'
        raise ValueError('未识别出支持的 Agent 格式，请选择来源平台后重试')

    def inspect_import(path, name, platform, file_index, start):
        source = platform
        web = None
        if platform == 'ChatGPT' or (platform == 'auto' and path.suffix == '.json'):
            document = json.loads(path.read_text(encoding='utf-8-sig', errors='replace'))
            if platform == 'ChatGPT' or backend.is_chatgpt_export(document):
                source = 'ChatGPT'
                web = backend.chatgpt_candidates(path, document)
        if source == 'auto':
            source = detect_platform(path)
        parsed_rows = web if web is not None else ((r, None) for r in backend.parse_file(path, source, source_name=name))
        return inspect_records(parsed_rows,name,source,file_index,start)

    def inspect_records(parsed_rows,name,source,file_index,start,*,spool=None,archive_name=None,member_name=None):
        rows = []
        while (first := next(parsed_rows,None)) is not None:
            with backend.connect() as db:
                source_id = backend.source_row(db, source)['source_id']
                for parsed, error in itertools.chain((first,), itertools.islice(parsed_rows,31)):
                    row = {'index': start+len(rows), 'file_index':file_index, 'file_name':name, 'platform':source, 'message_count':0}
                    if archive_name is not None:
                        row.update(archive_name=archive_name,member_name=member_name,upload_position=file_index+1)
                    if parsed:
                        parsed['path'] = f'upload/{name}'
                        if archive_name is not None:
                            parsed.update(archive_name=archive_name,member_name=member_name,upload_position=file_index+1)
                        row['_source_id'] = parsed['source_id']
                        row.update(title=parsed['title'], message_count=len(parsed['messages']))
                        if parsed.get('inferred_tip'):
                            row['inferred_path']=True
                        existing = db.execute('SELECT conversation_id FROM conversation WHERE owner_id=? AND source_id=? AND source_conversation_id=?',
                                              (backend.DEMO_USER_ID, source_id, parsed['source_id'])).fetchone()
                        cid = existing[0] if existing else None
                        try:
                            plan = backend.import_history.plan(db,cid,parsed)
                            row.update(status=plan['status'], new_messages=plan['ids'].count(None),
                                       needs_alignment=plan.get('needs_alignment', False), parsed=parsed,can_compare=True,
                                       _review=import_delta.preview_basis(db,cid,parsed,plan))
                            if plan.get('new_identities'):
                                row['new_identities']=len(plan['new_identities'])
                            if plan.get('new_models'):
                                row['new_models']=len(plan['new_models'])
                            if plan.get('source_state'):
                                row['source_state']=plan['source_state']
                            if plan.get('alignment_position') or any(plan.get('anchor_ids',())):
                                row['partial_alignment'] = True
                        except import_delta.IdentityConflict as exc:
                            error = str(exc)
                            row.update(can_compare=True,parsed=parsed,_review={'conversation_id':cid,
                                       'conflict':import_delta.conflict_detail(db,cid,parsed,exc)})
                        except ValueError as exc:
                            error = str(exc)
                    if error:
                        row.update(status='INVALID', error=error)
                    if spool is not None and row.get('parsed'):
                        row['_stored'] = chatgpt_archive.store_parsed(spool,row.pop('parsed'))
                    rows.append(row)
        if not rows:
            raise ValueError('该文件中没有可导入的用户或助手消息')
        return rows

    async def inspect_uploads(files,platform,item):
        candidates, archives = [], []
        total_bytes = parsed_bytes = 0
        for file_index, upload in enumerate(files):
            name = Path((upload.filename or 'unnamed').replace('\\', '/')).name
            suffix = Path(name).suffix.lower()
            if suffix not in {'.json', '.jsonl','.zip'}:
                candidates.append({'index': len(candidates), 'file_index':file_index, 'file_name': name, 'status': 'INVALID', 'message_count': 0, 'error': '支持 JSON、JSONL 会话文件和 ChatGPT 导出的 ZIP'})
                await upload.close()
                continue
            folder = item['directory'] / str(file_index)
            folder.mkdir()
            path = folder / ('uploaded' + suffix)
            remaining = chatgpt_archive.MAX_BATCH_BYTES - parsed_bytes
            uploaded = await save_upload(upload, path, chatgpt_archive.MAX_BATCH_BYTES - total_bytes)
            total_bytes += uploaded
            try:
                if suffix == '.zip':
                    spool = item['directory']/f'conversations-{file_index}.cache'
                    found,archive = await run_in_threadpool(chatgpt_archive.inspect,path,name,platform,file_index,len(candidates),
                                                            spool,remaining,backend,inspect_records)
                    candidates.extend(found)
                    archives.append(archive)
                    parsed_bytes += archive['conversation_bytes']
                else:
                    if uploaded > remaining:
                        raise chatgpt_archive.ArchiveSizeError('这批会话文件解压后合计超过 100 MiB，请分批上传')
                    parsed_bytes += uploaded
                    candidates.extend(await run_in_threadpool(inspect_import, path, name, platform, file_index, len(candidates)))
            except chatgpt_archive.ArchiveSizeError as exc:
                raise HTTPException(413,str(exc)) from exc
            except (*chatgpt_archive.READ_ERRORS, TypeError, AttributeError, KeyError, OverflowError) as exc:
                candidates.append({'index': len(candidates), 'file_index':file_index, 'file_name': name, 'status': 'INVALID', 'message_count': 0, 'error': str(exc).replace(str(item['directory']), '上传文件')})
            finally:
                path.unlink(missing_ok=True)
                folder.rmdir()
        return candidates,archives

    @router.post('/api/import/preview')
    async def preview_import(files: list[UploadFile] = File(...), platform: str = Form('auto'),
                             page_size: int | None = Form(None, ge=1, le=100)):
        if not 1 <= len(files) <= 20 or platform not in {'auto', *backend.PLATFORMS}:
            raise HTTPException(400, '每批请选择 1–20 个文件和有效来源平台')
        if sum(upload.size or 0 for upload in files)>chatgpt_archive.MAX_BATCH_BYTES:
            raise HTTPException(413,'所选上传文件合计超过 100 MiB。可从 ZIP 中选出会话 JSON 并分批上传。')
        token,item = new_session('import')
        try:
            candidates,archives = await inspect_uploads(files,platform,item)
            session(token,'import')
        except BaseException:
            discard_session(token)
            raise
        finally:
            item['running'] = False
        item['candidates'] = candidates
        seen_sources = {}
        for row in candidates:
            if '_source_id' in row and row['status'] != 'INVALID':
                identity = (row['platform'], row['_source_id'])
                seen_sources.setdefault(identity, []).append(row)
        for same in seen_sources.values():
            if len(same) > 1:
                for row in same:
                    row['same_source_count'] = len(same)
        counts = {status: sum(row['status'] == status for row in candidates) for status in ('NEW', 'DUPLICATE', 'INVALID')}
        updates = sum(row['status'] == 'UPDATE' for row in candidates)
        if updates:
            counts['UPDATE'] = updates
        response = {'token':token, 'counts':counts, 'unaligned_count':sum(bool(r.get('needs_alignment')) for r in candidates),
                    **import_tasks.candidate_page(candidates, 0, page_size)}
        if archives:
            response['archives']=archives
        if page_size is not None:
            response['default_selected'] = [r['index'] for r in candidates if r['status'] in {'NEW','UPDATE'}]
        return response

    @router.get('/api/import/previews/{token}')
    def preview_page(token: str, offset: int = Query(0, ge=0), limit: int = Query(24, ge=1, le=100),
                     status: Literal['','NEW','UPDATE','DUPLICATE','UNALIGNED','INVALID'] = '', q: str = Query('', max_length=200)):
        item = session(token, 'import')
        return import_tasks.candidate_page(item['candidates'], offset, limit, status, q)

    @router.get('/api/import/previews/{token}/candidates/{index}/changes')
    def preview_changes(token:str,index:int,category:Literal['','ADDED','MATCHED','RETAINED','BRANCH','IDENTITY','MODEL','UNALIGNED']='',
                        offset:int=Query(0,ge=0),limit:int=Query(18,ge=1,le=60)):
        item = session(token,'import')
        if index<0 or index>=len(item['candidates']):
            raise HTTPException(404,'找不到这个候选项')
        row = item['candidates'][index]
        with backend.connect() as db:
            db.execute('BEGIN')
            basis = row.get('_review')
            parsed = chatgpt_archive.load_parsed(row) if basis and not row.get('_receipt') else None
            if row.get('_receipt'):
                receipt = db.execute('SELECT item_id FROM import_receipt WHERE receipt_id=?',(row['_receipt'],)).fetchone()
                if not receipt:
                    raise HTTPException(404,'这份写入记录已移除')
                return import_delta.item_page(db,backend.DEMO_USER_ID,receipt[0],row['_receipt'],category,offset,limit)
            if not parsed or not basis:
                raise HTTPException(410,'此项的临时预览已释放，可重新上传或在批次查看已导入的变化')
            if basis['conversation_id'] is not None:
                require_conversation(db,basis['conversation_id'])
            groups = None
            if not basis.get('conflict'):
                cached = item.get('_review_cache')
                if cached and cached[0] == index and cached[1] is basis:
                    groups = cached[2]
                else:
                    groups = import_delta.preview_index(parsed,basis)
                    if row.get('_review') is basis and not item.get('used'):
                        item['_review_cache'] = (index,basis,groups)
            delta = import_delta.preview_page(db,parsed,basis,groups,category,offset,limit)
            return {**delta,'file_name':row['file_name'],'title':row['title'],'platform':row['platform'],
                    'same_source_count':row.get('same_source_count',1),
                    **{key:row[key] for key in ('archive_name','member_name','upload_position','source_state') if key in row}}

    def worker(task_id: str, item, selected, database: str):
        with task_lock:
            task = tasks[task_id]
            task['status'] = 'running'
        keeper = None
        try:
            # SQLite checkpoints a WAL when its last connection closes. An idle
            # connection spans the batch so each individual conversation can
            # still commit, roll back or be cancelled independently.
            with backend.DATA_LOCK:
                if database_key() == database:
                    try:
                        keeper = sqlite3.connect(backend.DB_PATH.resolve().as_uri() + '?mode=rw', uri=True)
                        keeper.execute('SELECT 1 FROM app_user LIMIT 1').fetchone()
                    except sqlite3.Error:
                        if keeper is not None:
                            keeper.close()
                        keeper = None
            for index in selected:
                candidate = item['candidates'][index]
                with task_lock:
                    if task['cancel_requested']:
                        break
                    task.update(current_file=candidate['file_name'], current_file_index=candidate['file_index'],
                                current_title=candidate.get('title', ''))
                try:
                    parsed = chatgpt_archive.load_parsed(candidate)
                    if parsed is None:
                        raise ValueError('临时会话内容已释放，请重新上传文件')
                    with backend.DATA_LOCK:
                        if database_key() != database:
                            raise ValueError('当前数据库已切换，停止导入')
                        parsed = {**parsed, 'batch_token': task_id, 'batch_label': '文件上传',
                                  'append_without_overlap': index in item['append_without_overlap']}
                        try:
                            result = backend.import_parsed(parsed, candidate['platform'])
                        except import_delta.IdentityConflict as exc:
                            with backend.connect() as db:
                                source = backend.source_row(db,candidate['platform'])
                                same = db.execute('SELECT conversation_id FROM conversation WHERE owner_id=? AND source_id=? AND source_conversation_id=?',
                                    (backend.DEMO_USER_ID,source['source_id'],parsed['source_id'])).fetchone()
                                cid = same[0] if same else None
                                candidate['_review'] = {'conversation_id':cid,'conflict':import_delta.conflict_detail(db,cid,parsed,exc)}
                            raise
                    outcome = {'file_name': candidate['file_name'], 'title': candidate.get('title', ''), 'status': result['status'],
                               'result_code': result.get('result_code'), 'messages': result['messages'], 'batch_id': result.get('batch_id'),
                               'receipt_id':result.get('receipt_id')}
                    candidate['_receipt'] = result.get('receipt_id')
                    if result.get('new_identities'):
                        outcome['new_identities']=result['new_identities']
                    if result.get('new_models'):
                        outcome['new_models']=result['new_models']
                    if result.get('source_state'):
                        outcome['source_state']=result['source_state']
                    candidate.pop('_review',None)
                    candidate.pop('_stored',None)
                    candidate['parsed'] = None
                except import_delta.IdentityConflict as exc:
                    outcome = {'file_name':candidate['file_name'],'title':candidate.get('title',''),'status':'FAILED','error':str(exc),
                               'conflict_index':index}
                except Exception as exc:
                    outcome = {'file_name': candidate['file_name'], 'title': candidate.get('title', ''), 'status': 'FAILED', 'error': str(exc)}
                with task_lock:
                    import_tasks.add_outcome(task, {**outcome, 'index':index, 'file_index':candidate['file_index']})
        finally:
            if keeper is not None:
                keeper.close()
            with task_lock:
                task['status'] = 'completed' if task['processed'] == task['total'] else 'cancelled'
                task['_finished_at'] = time.monotonic()
                item['running'] = False
                if not task['failed'] and task['processed']==task['total']:
                    for spool in item['directory'].glob('conversations-*.cache'):
                        try:
                            spool.unlink(missing_ok=True)
                        except PermissionError:
                            pass  # A request may still be reading its preview. Session expiry cleans it up.

    @router.post('/api/import/tasks')
    def start_import(payload: ImportInput):
        item = session(payload.preview_token, 'import')
        selected = list(dict.fromkeys(payload.selected))
        if payload.use_defaults:
            excluded = set(payload.excluded)
            recommended = {r['index'] for r in item['candidates'] if r['status'] in {'NEW','UPDATE'}}
            if not excluded.issubset(recommended):
                raise HTTPException(400, '排除列表包含不属于推荐选择的记录')
            selected = sorted((recommended - excluded) | set(selected))
        elif payload.excluded:
            raise HTTPException(400, '仅推荐选择模式支持排除列表')
        if not selected:
            raise HTTPException(400, '请至少选择一条会话')
        if any(index < 0 or index >= len(item['candidates']) or item['candidates'][index]['status'] == 'INVALID' for index in selected):
            raise HTTPException(400, '选择中包含不可导入的文件')
        chosen = set(selected)
        if any(i not in chosen or not item['candidates'][i].get('needs_alignment') for i in payload.append_without_overlap):
            raise HTTPException(400, '仅能对所选的无重叠片段确认追加')
        with backend.DATA_LOCK:
            item = session(payload.preview_token, 'import')
            with task_lock:
                if item.get('used'):
                    existing = tasks.get(item.get('task_id'))
                    if existing and payload.request_id and item.get('request_id') == payload.request_id and existing['_selection'] == selected and item['append_without_overlap'] == set(payload.append_without_overlap):
                        return {'task_id': existing['task_id']}
                    raise HTTPException(409, '该预览已启动过导入，请重新预览')
                item['append_without_overlap'] = set(payload.append_without_overlap)
                item.pop('_review_cache',None)
                item['used'] = item['running'] = True
                task_id = uuid.uuid4().hex
                item.update(task_id=task_id, request_id=payload.request_id)
                tasks[task_id] = {'task_id':task_id, 'database':database_key(), 'status':'queued', 'total':len(selected),
                                  'attempt':1, 'created_at':backend.now(), '_selection':selected, '_token':payload.preview_token}
                import_tasks.reset_counts(tasks[task_id], item['candidates'])
                for candidate in item['candidates']:
                    if candidate['index'] not in chosen:
                        candidate['parsed'] = None
                        candidate.pop('_stored',None)
                        candidate.pop('_review',None)
            threading.Thread(target=worker, args=(task_id, item, selected, database_key()), daemon=True).start()
        return {'task_id': task_id}

    def get_task(task_id):
        task = tasks.get(task_id)
        if not task or task['database'] != database_key():
            raise HTTPException(404, '导入任务不存在或不属于当前数据库')
        return task

    @router.get('/api/import/tasks')
    def recent_tasks(limit: int = Query(12, ge=1, le=30)):
        with task_lock:
            visible = [task for task in reversed(tasks.values()) if task['database'] == database_key()]
            return {'items':[{'task_id':t['task_id'], 'status':t['status'], 'processed':t['processed'],
                              'total':t['total'], 'failed':t['failed'], 'created_at':t['created_at'],
                              'file_name':next(iter(t['_files'].values()))['file_name']} for t in visible[:limit]]}

    @router.get('/api/import/tasks/{task_id}')
    def task_status(task_id: str, compact: bool = False):
        with task_lock:
            return import_tasks.public_task(get_task(task_id), compact)

    @router.get('/api/import/tasks/{task_id}/results')
    def task_results(task_id: str, status: Literal['','SUCCESS','SKIPPED','FAILED'] = '',
                     offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
        with task_lock:
            task = get_task(task_id)
            results = [r for r in task['results'] if r['status'] == status] if status else task['results']
            return {'total':len(results), 'items':results[offset:offset+limit]}

    @router.get('/api/import/tasks/{task_id}/results/{index}/changes')
    def outcome_changes(task_id:str,index:int):
        with task_lock:
            task=get_task(task_id)
            if index not in task['_selection']:
                raise HTTPException(404,'该项未参与此次导入')
            token=task['_token']
        return preview_changes(token,index,'',0,18)

    @router.post('/api/import/tasks/{task_id}/retry')
    def retry(task_id: str):
        with backend.DATA_LOCK:
            with task_lock:
                task = get_task(task_id)
                if task['status'] in {'queued','running'}:
                    return {'task_id':task_id, 'attempt':task['attempt']}
                item = session(task['_token'], 'import')
                retained = [r for r in task['results'] if r['status'] != 'FAILED']
                done = {r['index'] for r in retained}
                remaining = [i for i in task['_selection'] if i not in done]
                if not remaining:
                    return {'task_id':task_id, 'attempt':task['attempt']}
                import_tasks.reset_counts(task, item['candidates'], retained)
                task.update(status='queued', attempt=task['attempt']+1, _finished_at=None)
                item['running'] = True
            threading.Thread(target=worker, args=(task_id,item,remaining,database_key()), daemon=True).start()
        return {'task_id':task_id, 'attempt':task['attempt']}

    @router.post('/api/import/tasks/{task_id}/cancel')
    def cancel_task(task_id: str):
        with task_lock:
            get_task(task_id)['cancel_requested'] = True
        return {'cancel_requested': True}

    return router
