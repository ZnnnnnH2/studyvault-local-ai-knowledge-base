import json
import os
import socket
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from unittest.mock import patch

import uvicorn
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app
import group_server
import study_share
import text2sql
from test_workflows import DatabaseTest


@contextmanager
def group_service(path):
    """Bind the test socket before launching to avoid a port-selection race."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(group_server.app, log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        url = f"http://127.0.0.1:{port}"
        with patch.dict(os.environ, {"STUDYVAULT_GROUP_DB": str(path), "STUDYVAULT_GROUP_URL": url}):
            worker.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if not worker.is_alive() or time.monotonic() > deadline:
                        raise RuntimeError("小组测试服务未启动")
                    threading.Event().wait(.02)
                yield url
            finally:
                server.should_exit = True
                worker.join(10)


class StudyShareTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))

    def material(self, title, content):
        response = self.client.post("/api/study/materials", json={"title": title, "content": content})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["id"]

    def test_qa_reads_only_checked_sources_and_links_exact_messages(self):
        included = self.material("讲义", "外键可以维护参照完整性。")
        self.material("未选", "外键只允许填入蓝色哨兵。")
        sources = [{"kind": "material", "id": included}]
        found = self.client.post("/api/study/ask", json={"question": "什么是外键？", "sources": sources}).json()
        self.assertEqual(found["mode"], "evidence")
        self.assertNotIn("蓝色哨兵", json.dumps(found, ensure_ascii=False))
        self.assertEqual([c["id"] for c in found["citations"]], [included])
        absent = self.client.post("/api/study/ask", json={"question": "差分隐私", "sources": sources}).json()
        self.assertEqual(absent["mode"], "insufficient")
        cid = self.client.get("/api/conversations").json()["items"][0]["conversation_id"]
        found = self.client.post("/api/study/ask", json={"question": "什么是外键", "sources": [{"kind": "conversation", "id": cid}]}).json()
        self.assertTrue(all(c["conversation_id"] == cid and c["message_id"] for c in found["citations"]))
        self.assertEqual(self.client.post("/api/study/ask", json={"question": "外键", "sources": []}).status_code, 422)
        self.assertEqual(self.client.post("/api/study/ask", json={"question": "外键", "sources": [{"kind": "material", "id": 999999}]}).status_code, 404)

    def test_picker_finds_conversation_body_and_centers_a_literal_match(self):
        phrase = "幻读_%'🙂"
        with app.connect() as db:
            row = db.execute("""SELECT m.message_id,c.conversation_id FROM message m
                              JOIN conversation c USING(conversation_id) WHERE m.speaker!='system' LIMIT 1""").fetchone()
            db.execute("UPDATE message SET content=? WHERE message_id=?", ("正文。" * 180 + phrase + "结尾。", row[0]))
        for kind in ("conversation", "message"):
            found = self.client.get("/api/study/sources", params={"kind": kind, "q": phrase}).json()
            self.assertEqual(found["total"], 1)
            self.assertIn(phrase, found["items"][0]["snippet"])
            self.assertLessEqual(len(found["items"][0]["snippet"]), 110)
        self.assertEqual(self.client.get("/api/study/sources", params={"kind": "conversation", "q": "幻读ABC"}).json()["total"], 0)
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'other','其他')")
            db.execute("UPDATE conversation SET owner_id=2 WHERE conversation_id=?", (row[1],))
        self.assertEqual(self.client.get("/api/study/sources", params={"kind": "conversation", "q": phrase}).json()["total"], 0)

    def test_ranking_preserves_distinct_evidence_across_selected_materials(self):
        ids = [self.material("重复讲义", "外键维护参照完整性。\n" * 100),
               self.material("参照动作", "外键还需要考虑引用动作。"),
               self.material("表之间的关系", "外键涉及被参照表和引用表。")]
        sources = [{"kind": "material", "id": item} for item in ids]
        for question in ["请总结这些材料", "外键"]:
            found = self.client.post("/api/study/ask", json={"question": question, "sources": sources}).json()
            self.assertEqual({c["id"] for c in found["citations"]}, set(ids))
            self.assertEqual(len(set(c["quote"] for c in found["citations"])), len(found["citations"]))

    def test_summary_uses_each_materials_own_content_after_a_shared_outline(self):
        common = "\n".join(f"课程目录第{j}节。" for j in range(10))
        ids = [self.material(f"第{i}讲", common + f"\n专题{i}的独有结论如上。") for i in range(5)]
        asked = self.client.post("/api/study/ask", json={"question":"总结这些材料",
            "sources":[{"kind":"material","id":i} for i in ids]}).json()
        self.assertEqual({c["id"] for c in asked["citations"]}, set(ids))
        self.assertTrue(all("独有结论" in c["quote"] for c in asked["citations"]))

    def test_model_claims_reference_selected_evidence_and_fail_closed(self):
        mid = self.material("讲义", "外键可以维护参照完整性。")
        payload = {"question": "什么是外键", "sources": [{"kind": "material", "id": mid}], "model": "test-local"}
        for citation_num, expected in [(1, "model"), (57, "evidence")]:
            with self.subTest(citation_num=citation_num), patch.object(study_share, "model_names", return_value=["test-local"]):
                reply = {"message": {"content": json.dumps({"claims": [{"sentence": "可维护参照完整性。",
                    "proof":"维护参照完整性","source": citation_num}]})}}
                with patch.object(study_share, "json_http", return_value=reply) as call:
                    found = self.client.post("/api/study/ask", json=payload).json()
                    self.assertEqual(found["mode"], expected)
                    data = json.loads(call.call_args.args[1]["messages"][1]["content"])
                    self.assertEqual([e["text"] for e in data["evidence"]], ["外键可以维护参照完整性。"])
        with patch.dict(os.environ, {"STUDYVAULT_OLLAMA_URL": "https://example.test"}):
            self.assertEqual(self.client.get("/api/study/models").json(), {"models": []})

    def test_source_permissions_unicode_slices_and_overlaps(self):
        mid = self.material("🙂学习笔记", "🙂\r\n这段可分享。邮箱 li@example.org，学号 A2026012。结尾。")
        choice = {"kind": "material", "id": mid, "scope": "whole"}
        detail = self.client.post("/api/study/preview", json={"entries": [choice]}).json()["items"][0]
        self.assertNotIn("\r", detail["original"])
        # Even an incomplete slice of an address still requires review.
        a = detail["original"].index("example")
        partial = dict(choice, scope="fragments", fragments=[{"start": a, "end": a+7}])
        result = self.client.post("/api/study/preview", json={"entries": [partial]}).json()
        self.assertEqual(result["pending"], 1)
        self.assertEqual(result["items"][0]["outgoing"], "〔邮箱已隐去〕")
        overlapping = dict(choice, scope="fragments", fragments=[{"start": 2, "end": 5}, {"start": 3, "end": 6}])
        self.assertEqual(self.client.post("/api/study/preview", json={"entries": [overlapping]}).status_code, 400)
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'other','其他')")
            db.execute("UPDATE study_material SET owner_id=2 WHERE material_id=?", (mid,))
        self.assertEqual(self.client.post("/api/study/preview", json={"entries": [choice]}).status_code, 404)

    def test_fragment_never_expands_a_partial_emoji_into_outgoing_text(self):
        mid=self.material("选区检查","私人🙂👩‍💻。公开定义。")
        choice={"kind":"material","id":mid,"scope":"fragments","fragments":[{"start":3,"end":4}]}
        half=self.client.post("/api/study/preview",json={"entries":[choice]})
        self.assertEqual(half.status_code,400)
        self.assertNotIn("items",half.json())
        choice["fragments"]=[{"start":3,"end":6}]
        self.assertEqual(self.client.post("/api/study/preview",json={"entries":[choice]}).json()["items"][0]["outgoing"],"👩‍💻")

    def test_privacy_rule_precedence_and_many_distinct_occurrences(self):
        ident = "110101200001010011"
        body = "学号：" + ident + "，邮箱：" + "。".join(f"a{i}@example.org" for i in range(1000))
        mid = self.material("生成的命中列表", body)
        choice = {"kind": "material", "id": mid, "scope": "whole"}
        result = self.client.post("/api/study/preview", json={"entries": [choice]}).json()
        hits = result["items"][0]["hits"]
        self.assertEqual(result["pending"], 1001)
        self.assertEqual((hits[0]["kind"], hits[0]["value"]), ("身份证号", ident))
        self.assertTrue(all(a["end"] <= b["start"] for a,b in zip(hits,hits[1:])))
        self.assertTrue(all(body[h["start"]:h["end"]] == h["value"] for h in hits))
        choice.update(scope="fragments", fragments=[{"start": hits[-1]["start"], "end": hits[-1]["end"]}])
        narrow = self.client.post("/api/study/preview", json={"entries":[choice]}).json()
        self.assertEqual([h["key"] for h in narrow["items"][0]["hits"]], [hits[-1]["key"]])

    def test_compact_recheck_keeps_exact_receipt_and_refreshes_changed_source(self):
        mid = self.material("生成讲义", "🙂收件人 a@example.org。" + "课程笔记。" * 4000)
        source = {"kind":"material","id":mid,"scope":"whole"}
        start = self.client.post("/api/study/preview",json={"entries":[source],"known":{}}).json()
        row = start["items"][0]
        self.assertGreater(row["outgoing_length"],12000)
        self.assertEqual(len(row["outgoing"]),550)
        known = {f"material:{mid}":row["basis"]}
        source["decisions"] = {row["hits"][0]["key"]:"redact"}
        compact = self.client.post("/api/study/preview",json={"entries":[source],"known":known}).json()
        full = self.client.post("/api/study/preview",json={"entries":[source]}).json()
        self.assertNotIn("original", compact["items"][0])
        self.assertNotIn("hits", compact["items"][0])
        self.assertEqual(compact["pending"],0)
        self.assertEqual(compact["receipt"],full["receipt"])
        self.assertFalse(compact["ready"])
        with app.connect() as db:
            db.execute("UPDATE study_material SET content=content || '新段落。' WHERE material_id=?", (mid,))
        updated = self.client.post("/api/study/preview",json={"entries":[source],"known":known}).json()
        self.assertTrue(updated["items"][0]["original"].endswith("新段落。"))
        self.assertNotEqual(updated["items"][0]["basis"],row["basis"])
        self.assertNotEqual(compact["receipt"],updated["receipt"])

    def test_reviewed_offsets_reject_a_changed_or_recreated_source(self):
        self.enterContext(group_service(self.directory/"group.db"))
        mid=self.material("初稿","公开选中的定义。另一段。")
        gid=self.client.post("/api/study/groups",json={"name":"课程组","alias":"甲"}).json()["membership_id"]
        url=f"/api/study/groups/{gid}/publish"
        choice={"kind":"material","id":mid,"scope":"whole"}
        viewed=self.client.post("/api/study/preview",json={"entries":[choice]}).json()["items"][0]
        selected={**choice,"scope":"fragments","fragments":[{"start":0,"end":8}],
                  "source_key":viewed["source_key"],"source_version":viewed["source_version"]}
        ready=self.client.post("/api/study/preview",json={"entries":[selected],"destination":gid}).json()
        with app.connect() as db:
            db.execute("UPDATE study_material SET content='这一行是新增的私事。' || content WHERE material_id=?",(mid,))
        for endpoint,body in [("/api/study/preview",{"entries":[selected]}),
                              (url,{"entries":[selected],"destination":gid,"receipt":ready["receipt"]})]:
            error=self.client.post(endpoint,json=body)
            self.assertEqual((error.status_code,error.json()["detail"]["code"]),(409,"SOURCE_CHANGED"))
        self.assertEqual(self.client.get(f"/api/study/groups/{gid}/entries").json()["total"],0)
        self.client.delete(f"/api/study/materials/{mid}").raise_for_status()
        self.assertEqual(self.material("初稿",viewed["original"]),mid)
        replaced=self.client.post("/api/study/preview",json={"entries":[selected]})
        self.assertEqual((replaced.status_code,replaced.json()["detail"]["code"]),(410,"SOURCE_REMOVED"))

    def test_changing_group_requires_new_preview_for_that_destination(self):
        self.enterContext(group_service(self.directory / "group.db"))
        groups = [self.client.post("/api/study/groups",json={"name":name,"alias":"课程助教"}).json()["membership_id"]
                  for name in ("数据库讨论","数学讨论")]
        mid = self.material("第一组的材料","第一组的选句。")
        draft = {"entries":[{"kind":"material","id":mid,"scope":"whole"}],"destination":groups[0]}
        ready = self.client.post("/api/study/preview",json=draft).json()
        wrong_url = f"/api/study/groups/{groups[1]}/publish"
        for metadata in ({}, {"destination":groups[0]}, {"destination":groups[1]}):
            publication = {"entries":draft["entries"],"receipt":ready["receipt"],**metadata}
            self.assertEqual(self.client.post(wrong_url,json=publication).status_code,409)
        self.assertEqual(self.client.get(f"/api/study/groups/{groups[1]}/entries").json()["total"],0)
        self.assertEqual(self.client.post(f"/api/study/groups/{groups[0]}/publish",
                                          json={**draft,"receipt":ready["receipt"]}).status_code,200)

    def test_stale_group_receipt_after_backup_fork_cannot_publish_read_withdraw_or_leave_another_group(self):
        self.enterContext(group_service(self.directory/"group-fork.db"))
        c=self.client
        mid=self.material("给甲班的合成例题","外键维护参照完整性。")
        before=c.get("/api/backup").content
        def join(name):
            c.post("/api/study/groups",json={"name":name,"alias":"课程演示"}).raise_for_status()
            return c.get("/api/study/groups").json()["items"][0]
        def restore(blob):
            plan=c.post("/api/backup/preview",files={"file":("baseline.sqlite3",blob)})
            plan.raise_for_status()
            c.post("/api/backup/restore",json={"token":plan.json()["token"]}).raise_for_status()
        a=join("甲班");aid=a["membership_id"]
        route=f"/api/study/groups/{aid}"
        entries=[{"kind":"material","id":mid,"scope":"whole"}]
        first=c.post("/api/study/preview",json={"entries":entries,"destination":aid}).json()
        legacy=c.post("/api/study/preview",json={"entries":entries}).json()
        original=c.get("/api/backup").content
        restore(before)
        b=join("乙班")
        self.assertEqual(b["membership_id"],aid)
        self.assertNotEqual(b["membership_key"],a["membership_key"])
        for draft in ({"destination":aid,"receipt":first["receipt"]},{"receipt":legacy["receipt"]}):
            self.assertEqual(c.post(route+"/publish",json={**draft,"entries":entries}).status_code,409)
        public={"entries":entries,"destination":aid,"destination_key":b["membership_key"]}
        reviewed=c.post("/api/study/preview",json=public).json()
        c.post(route+"/publish",json={**public,"receipt":reviewed["receipt"]}).raise_for_status()
        entry=c.get(route+"/entries").json()["items"][0]["entry_id"]
        params={"membership_key":a["membership_key"]}
        for url in ("/activity","/entries",f"/entries/{entry}"):
            self.assertEqual(c.get(route+url,params=params).json()["detail"]["code"],"GROUP_CHANGED")
        for url,data in (("/leave",{}),(f"/entries/{entry}/withdraw",{"version":1})):
            self.assertEqual(c.post(route+url,params=params,json=data).json()["detail"]["code"],"GROUP_CHANGED")
        self.assertEqual(c.get(route+"/entries").json()["total"],1)
        restore(original)
        self.assertEqual(c.get(route+"/entries",params=params).json()["total"],0)
        c.post(route+"/publish",json={"entries":entries,"destination":aid,"receipt":first["receipt"]}).raise_for_status()

    def test_two_personal_libraries_publish_only_reviewed_fragments(self):
        shared = self.directory / "group.db"
        url = self.enterContext(group_service(shared))
        mid = self.material("私有标题", "姓名：张三，学号：A203005，邮箱：x@example.org。应该复习外键。未勾选的私人段落。")
        primary = self.client.post("/api/study/groups", json={"name": "课程小组", "alias": "同学甲"}).json()["membership_id"]
        group = self.client.get("/api/study/groups").json()["items"][0]
        self.assertNotIn("member_token", group)
        payload = {"kind": "material", "id": mid, "scope": "whole"}
        original = self.client.post("/api/study/preview", json={"entries": [payload]}).json()["items"][0]["original"]
        payload.update(scope="fragments", fragments=[{"start": 0, "end": original.index("未勾选")}])
        url_publish = f"/api/study/groups/{primary}/publish"
        draft = self.client.post("/api/study/preview", json={"entries": [payload]}).json()
        self.assertEqual(draft["pending"], 3)
        self.assertEqual(self.client.post(url_publish, json={"entries": [payload], "receipt": draft["receipt"]}).status_code, 400)
        payload["decisions"] = {h["key"]: "redact" for h in draft["items"][0]["hits"]}
        ready = self.client.post("/api/study/preview", json={"entries": [payload]}).json()
        self.assertTrue(ready["ready"])
        body = {"entries": [payload], "receipt": ready["receipt"]}
        self.assertEqual(self.client.post(url_publish, json=body).json()["added"], 1)
        self.assertEqual(self.client.post(url_publish, json=body).json()["duplicates"], 1)
        with app.connect() as db:
            db.execute("UPDATE study_material SET content=content || '后来增补' WHERE material_id=?", (mid,))
        self.assertEqual(self.client.post(url_publish, json=body).status_code, 409)
        with patch.object(app, "DB_PATH", self.directory / "second.db"):
            app.init_db()
            self.assertEqual(self.client.get("/api/study/groups").json()["items"], [])
            self.assertEqual(self.client.get(f"/api/study/groups/{primary}/entries").status_code, 404)
            joined = self.client.post("/api/study/groups/join", json={"invite": group["invite"], "alias": "同学乙"}).json()
            feed = self.client.get(f"/api/study/groups/{joined['membership_id']}/entries?q=外键").json()
            self.assertEqual((feed["total"], feed["members"]), (1, 2))
            self.assertEqual(feed["items"][0]["content"], ready["items"][0]["outgoing"])
            self.assertEqual(self.client.get("/api/study/sources?kind=material").json()["total"], 0)
        with closing(sqlite3.connect(shared)) as db:
            outgoing = "".join(db.iterdump())
            for private in ("私有标题", "未勾选", "张三", "A203005", "x@example.org", group["invite"]):
                self.assertNotIn(private, outgoing)
        with self.assertRaises(study_share.error.HTTPError) as denied:
            study_share.json_http(url + "/groups/1/entries")
        self.assertEqual(denied.exception.code, 401)

    def test_empty_selection_and_removed_source_cannot_publish(self):
        self.enterContext(group_service(self.directory / "group.db"))
        mid = self.material("课堂笔记", "公开知识点。个人备注。")
        gid = self.client.post("/api/study/groups", json={"name":"课堂", "alias":"甲"}).json()["membership_id"]
        route = f"/api/study/groups/{gid}/publish"
        item = {"kind":"material", "id":mid, "scope":"fragments", "fragments":[{"start":0, "end":6}]}
        receipt = self.client.post("/api/study/preview", json={"entries":[item]}).json()["receipt"]
        for partial in ({"kind":"material", "id":mid}, dict(item, fragments=[]), dict(item,scope="whole")):
            self.assertEqual(self.client.post(route, json={"entries":[partial], "receipt":receipt}).status_code, 400)
        full = {"kind":"material", "id":mid, "scope":"whole"}
        self.assertEqual(self.client.post(route, json={"entries":[full], "receipt":receipt}).status_code, 409)
        self.assertEqual(self.client.delete(f"/api/study/materials/{mid}").status_code, 200)
        self.assertEqual(self.client.post(route, json={"entries":[item], "receipt":receipt}).status_code, 404)
        self.assertEqual(self.client.get(f"/api/study/groups/{gid}/entries").json()["total"], 0)

    def test_withdrawn_publication_retry_keeps_it_withdrawn_and_never_reuses_its_id(self):
        shared=self.directory/"retry-group.db";self.enterContext(group_service(shared))
        c=self.client
        member=c.post("/api/study/groups",json={"name":"课程研讨","alias":"同学甲"}).json()["membership_id"]
        api=f"/api/study/groups/{member}"
        material=self.material("例题","仅供小组核对的合成例题。")
        draft={"destination":member,"entries":[{"kind":"material","id":material,"scope":"whole"}]}
        body=dict(draft,receipt=c.post("/api/study/preview",json=draft).json()["receipt"],request_id="1"*32)
        real=study_share.group_request
        def lose(*args):
            real(*args);raise HTTPException(503,"合成丢包")
        with patch.object(study_share,"group_request",side_effect=lose):
            self.assertEqual(c.post(api+"/publish",json=body).status_code,503)
        a=c.get(api+"/entries").json()["items"][0]
        old=f"{api}/entries/{a['entry_id']}"
        comparison={"entry_key":a["entry_key"],"version":a["version"]}
        self.assertTrue(c.post(old+"/withdraw",json=comparison).json()["removed"])
        replay=c.post(api+"/publish",json=body).json()
        self.assertEqual((replay["replayed"],replay["active"],replay["withdrawn"]),(True,0,1))
        self.assertEqual(c.get(api+"/entries").json()["total"],0)
        # A separately intended re-share is allowed and receives a new stable row.
        c.post(api+"/publish",json={**body,"request_id":"2"*32}).raise_for_status()
        b=c.get(api+"/entries").json()["items"][0]
        self.assertGreater(b["entry_id"],a["entry_id"]);self.assertNotEqual(b["entry_key"],a["entry_key"])
        self.assertFalse(c.post(old+"/withdraw",json=comparison).json()["removed"])
        self.assertEqual(c.get(api+"/entries").json()["total"],1)
        with closing(sqlite3.connect(shared)) as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shared_entry_identity").fetchone()[0],1)

    def test_group_backup_fork_reuses_numeric_entry_but_stale_view_cannot_change_it(self):
        shared=self.directory/"shared-fork.db";self.enterContext(group_service(shared))
        c=self.client
        member=c.post("/api/study/groups",json={"name":"课程示例","alias":"同学甲"}).json()["membership_id"]
        api=f"/api/study/groups/{member}"
        def copy(src,dst):
            with closing(sqlite3.connect(src)) as a,closing(sqlite3.connect(dst)) as b:
                a.backup(b)
        initial=self.directory/"before-entries.sqlite3";copy(shared,initial)
        def ready(text,target=None):
            mid=self.material("个人讲义",text)
            draft={"destination":member,"entries":[{"kind":"material","id":mid,"scope":"whole"}],"target":target}
            return dict(draft,receipt=c.post("/api/study/preview",json=draft).json()["receipt"])
        c.post(api+"/publish",json=ready("课程旧备份中的条目甲。")).raise_for_status()
        a=c.get(api+"/entries").json()["items"][0]
        first_revision=c.get(api+"/activity").json()
        copy(initial,shared)
        c.post(api+"/publish",json=ready("另一分支中的条目乙。")).raise_for_status()
        b=c.get(api+"/entries").json()["items"][0]
        second_revision=c.get(api+"/activity").json()
        self.assertEqual(first_revision["revision"],second_revision["revision"])
        self.assertNotEqual(first_revision["revision_key"],second_revision["revision_key"])
        self.assertEqual((a["entry_id"],a["version"]),(b["entry_id"],b["version"]))
        self.assertNotEqual(a["entry_key"],b["entry_key"])
        path=f"{api}/entries/{a['entry_id']}"
        old={"entry_key":a["entry_key"],"version":a["version"]}
        target={"membership_id":member,"entry_id":a["entry_id"],**old}
        for response in (c.get(path,params={"entry_key":a["entry_key"]}),c.post(path+"/withdraw",json=old),
                         c.post(path+"/replace",json=ready("甲窗口准备替换的旧文本。",target))):
            self.assertEqual((response.status_code,response.json()["detail"]["code"]),(409,"ENTRY_REPLACED"))
        self.assertEqual(c.get(path,params={"entry_key":b["entry_key"]}).json()["content"],"另一分支中的条目乙。")

    def test_concurrent_reviewed_replacements_preserve_the_winning_version(self):
        path = self.directory / "group.db"
        self.enterContext(group_service(path))
        gid = self.client.post("/api/study/groups",json={"name":"协作研讨","alias":"同学甲"}).json()["membership_id"]
        group = f"/api/study/groups/{gid}"
        choices = [{"kind":"material","scope":"whole","id":self.material("甲的私人标题",text)}
                   for text in ("初始条目","核对过的修订甲","核对过的修订乙")]
        def draft(choice,target=None):
            values = {"entries":[choice], "target":target}
            receipt = self.client.post("/api/study/preview",json=values).json()["receipt"]
            return dict(values,receipt=receipt)
        self.client.post(group+"/publish",json=draft(choices[0])).raise_for_status()
        first = self.client.get(group+"/entries").json()
        entry = first["items"][0]
        route = group+f"/entries/{entry['entry_id']}/replace"
        target = {"membership_id":gid,"entry_id":entry["entry_id"],"version":1}
        self.assertEqual(first["revision"],self.client.get(group+"/activity").json()["revision"])
        # A reviewed ordinary publication cannot be reused as approval to overwrite a group entry.
        self.assertEqual(self.client.post(route,json=dict(draft(choices[1]),target=target)).status_code,409)
        bodies = [draft(x,target) for x in choices[1:]]
        barrier = threading.Barrier(2)
        def write(body):
            barrier.wait()
            return self.client.post(route,json=body).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(write,bodies))
        self.assertEqual(sorted(statuses),[200,409])
        winning = statuses.index(200)
        expected = ["核对过的修订甲","核对过的修订乙"][winning]
        feed = self.client.get(group+"/entries").json()
        self.assertEqual((feed["total"],feed["items"][0]["content"],feed["items"][0]["version"]), (1,expected,2))
        self.assertEqual(feed["revision"],first["revision"]+1)
        self.assertEqual(self.client.post(route,json=bodies[winning]).json(),{"version":2,"changed":False})
        self.assertEqual(self.client.get(group+"/activity").json()["revision"],feed["revision"])
        remove = group+f"/entries/{entry['entry_id']}/withdraw"
        self.assertEqual(self.client.post(remove,json={"version":1}).status_code,409)
        invite = self.client.get("/api/study/groups").json()["items"][0]["invite"]
        with patch.object(app, "DB_PATH", self.directory / "peer.db"):
            app.init_db()
            peer = self.client.post("/api/study/groups/join",json={"invite":invite,"alias":"同学乙"}).json()["membership_id"]
            source = {"kind":"material","scope":"whole","id":self.material("乙的私人标题","乙的一段材料")}
            peer_target = dict(target,membership_id=peer,version=2)
            self.assertEqual(self.client.post(f"/api/study/groups/{peer}/entries/{entry['entry_id']}/replace",
                                              json=draft(source,peer_target)).status_code,404)
        latest=draft(choices[2-winning],dict(target,version=2))
        self.assertEqual(self.client.post(route,json=latest).json()["version"],3)
        self.assertEqual(self.client.post(remove,json={"version":3}).json()["removed"],1)
        with closing(sqlite3.connect(path)) as db:
            self.assertNotIn("私人标题","".join(db.iterdump()))

    def test_group_schema_upgrade_preserves_existing_group_entries(self):
        path=self.directory/"old-group.db"
        token="synthetic-member-credential"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE study_group(group_id INTEGER PRIMARY KEY,name TEXT NOT NULL,invite_hash TEXT NOT NULL UNIQUE);
            CREATE TABLE group_member(member_id INTEGER PRIMARY KEY,group_id INTEGER NOT NULL REFERENCES study_group,
                                      alias TEXT NOT NULL,token_hash TEXT NOT NULL UNIQUE);
            CREATE TABLE shared_entry(entry_id INTEGER PRIMARY KEY,member_id INTEGER NOT NULL REFERENCES group_member,
                                      content TEXT NOT NULL,fingerprint TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                                      UNIQUE(member_id,fingerprint));
            """)
            db.execute("INSERT INTO study_group VALUES(1,'旧组','示例')")
            db.execute("INSERT INTO group_member VALUES(1,1,'原成员',?)",(group_server.digest(token),))
            db.execute("INSERT INTO shared_entry(entry_id,member_id,content,fingerprint) VALUES(1,1,'旧知识条目','示例')")
            db.commit()
        url=self.enterContext(group_service(path))
        data=study_share.json_http(url+"/groups/1/entries",token=token)
        self.assertEqual((data["items"][0]["version"],data["items"][0]["content"],data["revision"]), (1,"旧知识条目",0))

    def test_lost_response_retry_membership_boundaries_leave_and_withdraw(self):
        server = self.enterContext(group_service(self.directory / "group.db"))
        create = {"name":"复习组", "alias":"甲", "request_id":"stable-create-request"}
        send_request = study_share.group_request

        def lose_reply(*args, **kwargs):
            send_request(*args, **kwargs)
            raise HTTPException(503, "模拟服务端提交后断线")

        with patch.object(study_share, "group_request", side_effect=lose_reply):
            self.assertEqual(self.client.post("/api/study/groups", json=create).status_code, 503)
        first = self.client.post("/api/study/groups", json=create).json()["membership_id"]
        info = self.client.get("/api/study/groups").json()["items"][0]
        with app.connect() as db:
            old_auth = db.execute("SELECT member_token FROM local_group_membership WHERE membership_id=?", (first,)).fetchone()[0]
        second = self.client.post("/api/study/groups", json={"name":"另外一组","alias":"甲"}).json()["membership_id"]
        with self.assertRaises(study_share.error.HTTPError) as mismatch:
            study_share.json_http(server + f"/groups/{second}/entries", token=old_auth)
        self.assertEqual(mismatch.exception.code, 403)
        mid = self.material("原件", "可公开的一行文字")
        entries = [{"kind":"material","id":mid,"scope":"whole"}]
        review = self.client.post("/api/study/preview", json={"entries":entries}).json()
        body = {"entries":entries, "receipt":review["receipt"]}
        with patch.object(study_share, "group_request", side_effect=lose_reply):
            self.assertEqual(self.client.post(f"/api/study/groups/{first}/publish", json=body).status_code, 503)
        self.assertEqual(self.client.post(f"/api/study/groups/{first}/publish", json=body).json(), {"added":0,"duplicates":1})
        row = self.client.get(f"/api/study/groups/{first}/entries").json()["items"][0]
        self.assertEqual(row["mine"], 1)
        join = {"invite":info["invite"],"alias":"乙"}
        with patch.object(app, "DB_PATH", self.directory / "second.db"):
            app.init_db()
            with patch.object(study_share, "group_request", side_effect=lose_reply):
                self.assertEqual(self.client.post("/api/study/groups/join", json=join).status_code, 503)
            gid = self.client.post("/api/study/groups/join", json=join).json()["membership_id"]
            feed = self.client.get(f"/api/study/groups/{gid}/entries").json()
            self.assertEqual((feed["members"],feed["items"][0]["mine"]), (2,0))
            self.assertEqual(self.client.post(f"/api/study/groups/{gid}/entries/{row['entry_id']}/withdraw").json()["removed"], 0)
        self.assertTrue(self.client.post(f"/api/study/groups/{first}/leave").json()["left"])
        with self.assertRaises(study_share.error.HTTPError) as inactive:
            study_share.json_http(server + "/groups/1/entries", token=old_auth)
        self.assertEqual(inactive.exception.code, 403)
        rejoined = self.client.post("/api/study/groups/join", json=join | {"alias":"甲"}).json()["membership_id"]
        feed = self.client.get(f"/api/study/groups/{rejoined}/entries").json()
        self.assertEqual((feed["members"], feed["items"][0]["mine"]), (2,1))
        self.assertEqual(self.client.post(f"/api/study/groups/{rejoined}/entries/{row['entry_id']}/withdraw").json()["removed"], 1)
        self.assertEqual(self.client.get(f"/api/study/source/material/{mid}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/study/groups/{rejoined}/entries").json()["total"], 0)

    def test_inflight_membership_cannot_write_after_independent_or_same_origin_restore(self):
        shared = self.directory / "group.db"
        server = self.enterContext(group_service(shared))
        with app.connect() as db:
            db.execute("INSERT INTO group_client_identity(owner_id,secret) VALUES(1,?)", ("a" * 64,))
        original_backup = self.client.get("/api/backup").content
        with patch.object(app, "DB_PATH", self.directory / "independent.db"):
            app.init_db()
            with app.connect() as db:
                db.execute("INSERT INTO group_client_identity(owner_id,secret) VALUES(1,?)", ("b" * 64,))
            self.material("独立的个人库", "这份个人库只有一条合成材料。")
            other_backup = self.client.get("/api/backup").content

        def restore(content):
            preview = self.client.post("/api/backup/preview", files={"file": ("synthetic.sqlite3", content)})
            preview.raise_for_status()
            result = self.client.post("/api/backup/restore", json={"token": preview.json()["token"]})
            result.raise_for_status()

        def remote_counts():
            with closing(sqlite3.connect(shared)) as db:
                return db.execute("""SELECT (SELECT COUNT(*) FROM study_group),
                                            (SELECT COUNT(*) FROM group_member)""").fetchone()

        send = study_share.group_request
        for action in ("create", "join"):
            for origin, backup in (("same", original_backup), ("other", other_backup)):
                with self.subTest(action=action, origin=origin):
                    restore(original_backup)
                    path = "/api/study/groups"
                    name = f"合成组-{action}-{origin}"
                    if action == "create":
                        body = {"name": name, "alias": "甲", "request_id": f"stable-request-{origin}"}
                    else:
                        created = study_share.json_http(server + "/groups", {"name": name, "alias": "组长"})
                        path += "/join"
                        body = {"invite": created["invite"], "alias": "甲"}
                    committed, release = threading.Event(), threading.Event()

                    def delay_after_commit(*args, **kwargs):
                        response = send(*args, **kwargs)
                        committed.set()
                        if not release.wait(15):
                            raise RuntimeError("测试未释放小组回执")
                        return response

                    with patch.object(study_share, "group_request", side_effect=delay_after_commit):
                        with ThreadPoolExecutor(max_workers=1) as worker:
                            pending = worker.submit(self.client.post, path, json=body)
                            try:
                                self.assertTrue(committed.wait(10))
                                before = remote_counts()
                                restore(backup)
                            finally:
                                release.set()
                            late = pending.result(timeout=10)
                    self.assertEqual(late.status_code, 409)
                    self.assertEqual(late.json()["detail"]["code"], "GROUP_LIBRARY_CHANGED")
                    self.assertEqual(self.client.get("/api/study/groups").json()["items"], [])
                    if origin == "other":
                        self.assertEqual(self.client.get("/api/study/sources?kind=material").json()["total"], 1)
                        restore(original_backup)
                    retry = self.client.post(path, json=body)
                    retry.raise_for_status()
                    mid = retry.json()["membership_id"]
                    again = self.client.post(path, json=body)
                    self.assertEqual(again.json()["membership_id"], mid)
                    self.assertEqual(self.client.get(f"/api/study/groups/{mid}/entries").status_code, 200)
                    self.assertEqual(remote_counts(), before)

    def test_restore_preserves_private_material_membership_and_adds_tables_to_older_backup(self):
        self.enterContext(group_service(self.directory / "group.db"))
        mid = self.material("讲义", "关系代数。")
        gid = self.client.post("/api/study/groups", json={"name":"复习组","alias":"甲"}).json()["membership_id"]
        for credential_table in ("group_client_identity", "local_group_membership"):
            self.assertEqual(text2sql._authorizer(sqlite3.SQLITE_READ, credential_table), sqlite3.SQLITE_DENY)
        backup = self.client.get("/api/backup").content
        with app.connect() as db:
            db.execute("DELETE FROM local_group_membership")
            db.execute("DELETE FROM group_client_identity")
            db.execute("DELETE FROM study_material")
        def restore(content):
            preview = self.client.post("/api/backup/preview", files={"file":("private.sqlite3", content)})
            self.assertEqual(preview.status_code, 200, preview.text)
            result = self.client.post("/api/backup/restore", json={"token":preview.json()["token"]})
            self.assertEqual(result.status_code, 200, result.text)
        restore(backup)
        self.assertEqual(self.client.get(f"/api/study/source/material/{mid}").json()["content"], "关系代数。")
        self.assertEqual(self.client.get(f"/api/study/groups/{gid}/entries").json()["members"], 1)
        # Construct the earlier format with the original personal data but no sharing tables.
        legacy = self.directory / "legacy.db"
        legacy.write_bytes(backup)
        with closing(sqlite3.connect(legacy)) as db:
            db.execute("DROP TABLE study_source_identity")
            db.execute("DROP TABLE local_group_membership")
            db.execute("DROP TABLE group_client_identity")
            db.execute("DROP TABLE study_material")
            db.commit()
        restore(legacy.read_bytes())
        self.assertEqual(self.client.get("/api/study/groups").json()["items"], [])
        self.assertEqual(self.client.get("/api/study/sources?kind=material").json()["total"], 0)
        self.assertEqual(self.client.get("/api/conversations").json()["total"], 2)
