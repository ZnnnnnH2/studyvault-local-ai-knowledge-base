"""ZIP upload and CLI parity, source receipts, independent shards and byte limits."""
import copy
import io
import json
import sqlite3
import time
import warnings
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient

import app
import chatgpt_archive
from test_chatgpt_export import export_fixture
from test_workflows import DatabaseTest


def packet(entries):
    stream=io.BytesIO()
    with ZipFile(stream,'w',ZIP_DEFLATED) as archive, warnings.catch_warnings():
        warnings.simplefilter('ignore',UserWarning)
        for name,document in entries:
            raw=document if isinstance(document,bytes) else json.dumps(document,ensure_ascii=False).encode()
            archive.writestr(name,raw)
    return stream.getvalue()


class ChatGPTArchiveTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.client=self.enterContext(TestClient(app.app))

    def preview(self,*files,**form):
        result=self.client.post('/api/import/preview',files=[('files',f) for f in files],data={'page_size':'24',**form})
        result.raise_for_status()
        return result.json()

    def commit(self,preview,selected=None):
        request=self.client.post('/api/import/tasks',json={'preview_token':preview['token'],
                                 'selected':preview['default_selected'] if selected is None else selected})
        request.raise_for_status()
        return self.complete(request.json()['task_id'])

    def complete(self,task_id):
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            task=self.client.get('/api/import/tasks/'+task_id).json()
            if task['status']=='completed':
                return task
            time.sleep(.01)
        self.fail('未完成导入')

    def test_select_shards_and_restore_actual_source_and_branch(self):
        first,second,hidden=export_fixture()
        name='课堂 ChatGPT 导出.zip'
        data=packet([('chatgpt/conversations_10.json',[second,hidden]),('conversations-2.json',[first]),
                     ('index.html',b'viewer'),('user.json',{'subject':'private'}),
                     ('attachments/conversations.json',[second]),('assets/lecture.png',b'image')])
        opened=[]
        original=ZipFile.open
        def read(archive,entry,*args,**kwargs):
            opened.append(entry.filename)
            return original(archive,entry,*args,**kwargs)
        with patch.object(ZipFile,'open',read):
            preview=self.preview((name,data))
        self.assertEqual(opened,['conversations-2.json','chatgpt/conversations_10.json'])
        self.assertEqual(preview['counts'],{'NEW':2,'DUPLICATE':0,'INVALID':0})
        self.assertEqual((preview['archives'][0]['members'],preview['archives'][0]['ignored_files']),(2,4))
        rows=preview['candidates']
        self.assertEqual((rows[0]['archive_name'],rows[1]['member_name']),(name,'chatgpt/conversations_10.json'))
        self.assertTrue(all('upload/' not in r['file_name'] for r in rows))
        changes=self.client.get(f"/api/import/previews/{preview['token']}/candidates/0/changes").json()
        self.assertEqual((changes['counts']['ADDED'],changes['counts']['BRANCH']),(6,2))
        status=self.commit(preview)
        self.assertEqual((status['imported'],status['added_messages'],len(status['files'])),(2,8,1))
        self.assertEqual((status['files'][0]['file_name'],status['files'][0]['total']),(name,2))
        listing=self.client.get('/api/history/batches').json()['items'][0]
        self.assertEqual((listing['uploads'],listing['files'],listing['conversations'],listing['messages']),(1,2,2,8))
        result=status['results'][0]
        receipt_url=f"/api/history/receipts/{result['receipt_id']}/changes"
        receipt=self.client.get(receipt_url).json()
        self.assertEqual((receipt['archive_name'],receipt['member_name'],receipt['upload_position']),(name,'conversations-2.json',1))
        branch=next(row for row in receipt['items'] if row['after_main']==0)
        source_url=f"/api/history/messages/{branch['message_id']}/sources"
        source=self.client.get(source_url).json()
        self.assertEqual((source['items'][0]['file_name'],source['items'][0]['member_name']),(rows[0]['file_name'],'conversations-2.json'))
        self.assertEqual(source['message']['source_conversation_id'],'chatgpt-conv-1')
        again=self.preview(('另存的归档.zip',data),('单独导出.json',json.dumps([first]).encode()))
        self.assertEqual((again['counts']['DUPLICATE'],again['default_selected']),(3,[]))
        skipped=self.commit(again,[0,1,2])
        self.assertEqual((skipped['skipped'],skipped['added_messages']),(3,0))
        self.assertEqual(self.client.get('/api/history/batches').json()['total'],1)
        backup=self.client.get('/api/backup').content
        ids={'batch_ids':[result['batch_id']]}
        confirmation=self.client.post('/api/history/delete-preview',json=ids).json()['confirmation']
        self.client.post('/api/history/delete',json={**ids,'confirmation':confirmation}).raise_for_status()
        self.assertEqual(self.client.get(source_url).status_code,404)
        restore=self.client.post('/api/backup/preview',files={'file':('archive.sqlite3',backup)}).json()
        self.client.post('/api/backup/restore',json={'token':restore['token']}).raise_for_status()
        self.assertEqual(self.client.get(source_url).json(),source)
        self.assertEqual(self.client.get(receipt_url).json(),receipt)
        with app.connect() as db:
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_bad_member_rolls_back_only_its_own_preview_and_cli_validates_before_writing(self):
        first,second,_=export_fixture()
        good_data=json.dumps([first],ensure_ascii=False).encode()
        raw=packet([('conversations_03.json',good_data[:-1]),('conversations_02.json',[None,second]),
                    ('conversations_04.json',good_data+b' extra'),('conversations_01.json',[first])])
        preview=self.preview(('混合.zip',raw))
        self.assertEqual(preview['counts'],{'NEW':2,'DUPLICATE':0,'INVALID':3})
        self.assertEqual(preview['default_selected'],[0,2])
        self.assertIn('第 1 条',preview['candidates'][1]['error'])
        self.assertIn('多余内容',preview['candidates'][4]['error'])
        path=self.directory/'mixed.zip'
        path.write_bytes(raw)
        with self.assertRaisesRegex(ValueError,'第 1 条'):
            app.import_export_file(path,'ChatGPT')
        self.assertEqual(self.client.get('/api/history/batches').json()['total'],0)
        status=self.commit(preview,[2])
        self.assertEqual((status['added_messages'],status['files'][0]['total']),(2,1))
        self.assertEqual(self.client.get(f"/api/import/previews/{preview['token']}/candidates/0/changes").status_code,410)
        path.write_bytes(packet([('conversations.json',[first,second])]))
        imported=app.import_export_file(path,'ChatGPT')
        self.assertEqual([r['status'] for r in imported],['SUCCESS','SKIPPED'])
        receipt=self.client.get(f"/api/history/receipts/{imported[0]['receipt_id']}/changes").json()
        self.assertEqual((receipt['archive_name'],receipt['member_name']),(path.name,'conversations.json'))

    def test_mislabeled_archives_duplicate_members_and_non_chatgpt_platform(self):
        first=export_fixture()[0]
        wrong=self.preview(('not-a-zip.zip',b'not a zip'),('materials.zip',packet([('user.json',{}),('folder/conversations.json',[first])])))
        self.assertEqual(wrong['counts']['INVALID'],2)
        self.assertIn('下载是否完整',wrong['candidates'][0]['error'])
        self.assertIn('没有会话 JSON',wrong['candidates'][1]['error'])
        dupes=packet([('conversations.json',[first]),('CONVERSATIONS.JSON',[first]),('conversations_01.json',[first])])
        result=self.preview(('重复文件.zip',dupes))
        self.assertEqual((result['counts']['INVALID'],result['counts']['NEW']),(2,1))
        wrong_source=self.preview(('ChatGPT.zip',dupes),platform='Codex')
        self.assertIn('请选择自动识别或 ChatGPT',wrong_source['candidates'][0]['error'])

    def test_shared_uncompressed_budget_and_ignored_attachments(self):
        first=export_fixture()[0]
        one=json.dumps(first,ensure_ascii=False).encode()
        bundle=packet([('conversations.json',one),('assets/a.txt',b'a'*120000)])
        with patch.object(chatgpt_archive,'MAX_BATCH_BYTES',len(one)+100):
            allowed=self.preview(('one.zip',bundle))
            self.assertEqual(allowed['default_selected'],[0])
            response=self.client.post('/api/import/preview',files=[('files',('one.zip',bundle)),('files',('two.zip',bundle))])
            self.assertEqual(response.status_code,413,response.text)
            self.assertIn('解压后',response.json()['detail'])
        with app.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM import_batch').fetchone()[0],0)

    def test_chunk_boundaries_long_strings_and_repeated_conversation_identifier(self):
        first=export_fixture()[1]
        later=copy.deepcopy(first)
        later['mapping']['b1']['message']['metadata']={'model_slug':'课程模型'}
        content='中文，逗号、引号 "、方括号 ] 和换行\n'*80
        for chat in (first,later):
            chat['mapping']['q']['message']['content']['parts']=[content]
        with patch.object(chatgpt_archive,'CHUNK',7):
            blob=packet([('conversations_2.json',[later]),('conversations_1.json',first)])
            preview=self.preview(('内容.zip',blob))
        self.assertEqual([r['same_source_count'] for r in preview['candidates']],[2,2])
        status=self.commit(preview)
        self.assertEqual((status['imported'],status['updated'],status['added_messages']),(2,1,2))
        receipt=self.client.get(f"/api/history/receipts/{status['results'][1]['receipt_id']}/changes").json()
        self.assertEqual((receipt['counts']['MODEL'],receipt['member_name']),(1,'conversations_2.json'))

    def test_identically_named_uploads_have_distinct_source_positions_within_the_batch(self):
        first=export_fixture()[1]
        later=copy.deepcopy(first)
        later['mapping']['b1']['message']['metadata']={'model_slug':'课程模型'}
        originals=[packet([('conversations.json',[chat])]) for chat in (first,later)]
        status=self.commit(self.preview(*[('export.zip',data) for data in originals]))
        self.assertEqual((status['imported'],status['updated'],len(status['files'])),(2,1,2))
        listing=self.client.get('/api/history/batches').json()['items'][0]
        self.assertEqual((listing['uploads'],listing['files'],listing['conversations']),(2,2,1))
        receipts=[self.client.get(f"/api/history/receipts/{row['receipt_id']}/changes").json() for row in status['results']]
        self.assertEqual([r['upload_position'] for r in receipts],[1,2])
        self.assertEqual(receipts[0]['item_id'],receipts[1]['item_id'])
        origins=self.client.get(f"/api/history/messages/{receipts[0]['items'][0]['message_id']}/sources").json()
        self.assertEqual([r['upload_position'] for r in origins['items']],[1,2])
        self.assertEqual((origins['source_items'],origins['source_documents'],origins['source_batches']),(1,2,1))

    def test_export_archive_state_is_per_receipt_and_separate_from_local_batch_archive(self):
        chat=export_fixture()[1]
        def sample(name):
            return self.preview((name,packet([('conversations.json',[chat])])))
        local=sample('早期缺少来源状态.zip')
        initial=self.commit(local)['results'][0]
        chat['is_archived']=False
        backfill=sample('本周未归档.zip')
        self.assertEqual(backfill['candidates'][0]['source_state'],{'reported':False,'previous':None})
        self.assertEqual((backfill['counts']['UPDATE'],backfill['candidates'][0]['new_messages']),(1,0))
        second=self.commit(backfill)['results'][0]
        chat['is_archived']=True
        third=self.commit(sample('平台上已归档.zip'))['results'][0]
        self.assertEqual(third['source_state'],{'reported':True,'previous':False})
        self.assertEqual(third['messages'],0)
        url=f"/api/history/receipts/{third['receipt_id']}/changes"
        receipt=self.client.get(url).json()
        self.assertEqual(receipt['source_state'],{'reported':True,'previous':False})
        change_group=self.client.get(f"/api/history/batches/{third['batch_id']}/changes",params={'category':'STATE'}).json()
        self.assertEqual((change_group['total'],change_group['summary']['state_changes'],change_group['items'][0]['receipt_id']),(1,1,third['receipt_id']))
        origins_url=f"/api/history/messages/{receipt['items'][0]['message_id']}/sources"
        self.assertEqual([e['source_archived'] for e in self.client.get(origins_url).json()['items']],[None,0,1])
        self.assertEqual(self.client.get('/api/conversations').json()['total'],1)
        repeat=sample('同状态另存.zip')
        self.assertEqual((repeat['counts']['DUPLICATE'],repeat['default_selected']),(1,[]))
        for unknown in ('false',None,0):
            chat['is_archived']=unknown
            row=sample('未知.zip')['candidates'][0]
            self.assertEqual(row['status'],'DUPLICATE')
            self.assertNotIn('source_state',row)
        body={'batch_ids':[third['batch_id']]}
        token=self.client.post('/api/history/delete-preview',json=body).json()['confirmation']
        self.client.post('/api/history/delete',json={**body,'confirmation':token}).raise_for_status()
        chat['is_archived']=False
        self.assertEqual(sample('仍未归档.zip')['counts']['DUPLICATE'],1)
        self.client.post('/api/history/archive',json={'batch_ids':[initial['batch_id'],second['batch_id']],'archived':True}).raise_for_status()
        self.assertEqual(self.client.get('/api/conversations').json()['total'],0)
        self.assertEqual(self.client.get(origins_url).json()['items'][-1]['source_archived'],0)

    def test_failed_zip_write_retains_only_projected_data_for_retry(self):
        first,second=export_fixture()[:2]
        cache=set()
        write=chatgpt_archive.store_parsed
        def track(stream,parsed):
            cache.add(Path(stream.name))
            return write(stream,parsed)
        bundle=packet([('conversations.json',[first,second]),('user.json',{'private':'hidden-account-data'})])
        with patch.object(chatgpt_archive,'store_parsed',track):
            preview=self.preview(('导出.zip',bundle))
        self.assertEqual(len(cache),1)
        stored=cache.pop()
        self.assertEqual(list(stored.parent.iterdir()),[stored])
        self.assertNotIn(b'hidden-account-data',stored.read_bytes())
        commit=app.import_parsed
        def fail_second(parsed,platform):
            if parsed['source_id']==second['id']:
                raise sqlite3.OperationalError('synthetic temporary write failure')
            return commit(parsed,platform)
        with patch.object(app,'import_parsed',fail_second):
            state=self.commit(preview)
        self.assertEqual((state['imported'],state['failed'],state['retryable']),(1,1,True))
        self.assertTrue(stored.exists())
        self.client.post(f"/api/import/tasks/{state['task_id']}/retry").raise_for_status()
        finished=self.complete(state['task_id'])
        self.assertEqual((finished['attempt'],finished['imported'],finished['added_messages']),(2,2,8))
        self.assertFalse(stored.exists())
        with app.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM import_receipt_archive').fetchone()[0],2)
