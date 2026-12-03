"""Read only conversation documents from a ChatGPT data export using the standard library."""
from __future__ import annotations

import json
import re
from collections import Counter
from contextlib import closing, contextmanager
from io import TextIOWrapper
from tempfile import TemporaryFile
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError


MAX_BATCH_BYTES = 100 * 1024 * 1024
CHUNK = 64 * 1024
MEMBER = re.compile(r"(?:chatgpt/)?conversations(?:[-_]([0-9]+))?\.json", re.IGNORECASE | re.ASCII)
READ_ERRORS = (ValueError, OSError, RuntimeError, EOFError, BadZipFile, CompressionError)


class ArchiveSizeError(ValueError):
    pass


def members(archive):
    """Preserve numeric shard order independently of ZIP entry order."""
    files = [entry for entry in archive.infolist() if not entry.is_dir()]
    selected = []
    for entry in files:
        match = MEMBER.fullmatch(entry.filename)
        if match:
            number = (match[1] or '').lstrip('0')
            selected.append(((match[1] is not None,len(number),number,entry.filename),entry))
    selected.sort(key=lambda pair: pair[0])
    entries = [entry for _,entry in selected]
    duplicates = {name for name,count in Counter(e.filename.casefold() for e in entries).items() if count > 1}
    return entries, duplicates, len(files)-len(entries)


def documents(stream):
    """Decode one object at a time, including when a JSON string crosses a read boundary."""
    decoder = json.JSONDecoder()
    pending = ''
    whitespace = ' \t\r\n'

    def next_token():
        nonlocal pending
        pending = pending.lstrip(whitespace)
        while not pending:
            data = stream.read(CHUNK)
            if not data:
                return ''
            pending = data.lstrip(whitespace)
        return pending[0]

    token = next_token()
    if token not in ('[','{'):
        raise ValueError('会话 JSON 需要以数组或对象开头')
    array = token == '['
    if array:
        pending = pending[1:]
    if array and next_token() == ']':
        pending = pending[1:]
    else:
        while True:
            if not next_token():
                raise ValueError('会话 JSON 结构不完整')
            read_size = CHUNK
            while True:
                try:
                    document, end = decoder.raw_decode(pending)
                    break
                except json.JSONDecodeError as exc:
                    data = stream.read(read_size)
                    if not data:
                        raise ValueError('会话 JSON 结构不完整或格式无效') from exc
                    pending += data
                    read_size *= 2
            pending = pending[end:]
            yield document
            if not array:
                break
            separator = next_token()
            pending = pending[1:]
            if separator == ']':
                break
            if separator != ',':
                raise ValueError('会话 JSON 数组缺少逗号或结束标记')
    if next_token():
        raise ValueError('会话 JSON 末尾含有额外内容')


def source_label(name,member):
    return ' › '.join([name,*member.split('/')])


def conversation_records(archive,entry,parse):
    with archive.open(entry) as binary, TextIOWrapper(binary,encoding='utf-8-sig') as stream:
        for pos,document in enumerate(documents(stream),1):
            if not isinstance(document,dict) or not isinstance(document.get('mapping'),dict):
                yield None,f'第 {pos} 条会话缺少 ChatGPT 消息树'
                continue
            yield from parse(entry.filename,document,first_position=pos)


def store_parsed(stream,parsed):
    position = stream.tell()
    stream.write(json.dumps(parsed,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
    return stream.name,position,stream.tell()-position


def load_parsed(row):
    location = row.get('_stored')
    if not location:
        return row.get('parsed')
    path,position,size = location
    try:
        stream = open(path,'rb')
    except FileNotFoundError:
        return None
    with stream:
        stream.seek(position)
        return json.loads(stream.read(size))


@contextmanager
def contents(path,platform,budget):
    if platform not in ('auto','ChatGPT'):
        raise ValueError('ChatGPT 导出 ZIP 请使用自动识别或 ChatGPT 来源平台')
    try:
        archive = ZipFile(path)
    except BadZipFile as exc:
        raise ValueError('ZIP 无法打开，请检查下载是否完整') from exc
    with archive:
        entries,duplicates,ignored = members(archive)
        if not entries:
            raise ValueError('ZIP 中没有支持的会话 JSON。请选择 conversations.json 或编号分片，也可以单独上传会话文件。')
        size = sum(entry.file_size for entry in entries)
        if size > budget:
            raise ArchiveSizeError('这批会话文件解压后合计超过 100 MiB。可从 ZIP 选出需要的会话 JSON，分批上传。')
        yield archive,entries,duplicates,{'members':len(entries),'ignored_files':ignored,'conversation_bytes':size}


def inspect(path,name,platform,file_index,start,spool_path,budget,backend,inspect_records):
    rows = []
    with contents(path,platform,budget) as (archive,entries,duplicates,summary):
        with spool_path.open('wb') as spool:
            for entry in entries:
                label = source_label(name,entry.filename)
                begin = spool.tell()
                try:
                    if entry.filename.casefold() in duplicates:
                        raise ValueError('ZIP 中存在同名会话文件，请分别上传需要的会话 JSON')
                    with closing(conversation_records(archive,entry,backend.chatgpt_candidates)) as records:
                        found = inspect_records(records,label,'ChatGPT',file_index,start+len(rows),spool=spool,
                                                archive_name=name,member_name=entry.filename)
                except READ_ERRORS as exc:
                    spool.seek(begin)
                    spool.truncate()
                    reason = '压缩内容无法读取，请检查此会话文件' if isinstance(exc,(BadZipFile,CompressionError,EOFError)) else str(exc)
                    found = [{'index':start+len(rows),'file_index':file_index,'file_name':label,'status':'INVALID',
                              'archive_name':name,'member_name':entry.filename,'message_count':0,'error':reason}]
                rows.extend(found)
    return rows,{'name':name,**summary}


def prepared(path,platform,parse):
    """The CLI validates the entire source before committing its first conversation."""
    if path.stat().st_size > MAX_BATCH_BYTES:
        raise ArchiveSizeError('ZIP 超过 100 MiB，可选出需要的会话 JSON 后单独导入')
    with TemporaryFile(mode='w+b') as spool:
        with contents(path,platform,MAX_BATCH_BYTES) as (archive,entries,duplicates,_):
            if duplicates:
                raise ValueError('ZIP 中存在同名会话文件，请分别导入需要的会话 JSON')
            for entry in entries:
                label = source_label(path.name,entry.filename)
                try:
                    for parsed,error in conversation_records(archive,entry,parse):
                        if error:
                            raise ValueError(error)
                        parsed.update(path=label,archive_name=path.name,member_name=entry.filename,upload_position=1)
                        store_parsed(spool,parsed)
                        spool.write(b'\n')
                except READ_ERRORS as exc:
                    raise ValueError(f'{label} 无法导入：{exc}') from exc
        if not spool.tell():
            raise ValueError('ZIP 中没有可导入的用户或助手消息')
        spool.seek(0)
        for record in spool:
            yield json.loads(record)
