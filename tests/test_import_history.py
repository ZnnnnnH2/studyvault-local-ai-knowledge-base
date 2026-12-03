"""Exercise normal upload, provenance, batch operations and branch readers on temporary databases."""
import json
import time
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import study_share
from test_chatgpt_export import export_fixture
from import_scale_check import export
from test_workflows import DatabaseTest


def codex(turns, session="increment"):
    rows = [{"type": "session_meta", "payload": {"id": session}}]
    for speaker, text in turns:
        rows.append({"type": "response_item", "payload": {"role": speaker, "content": text}})
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows).encode()


class ImportHistoryTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app.app))
        self.turns = [("user", "SQL 外键是什么？"), ("assistant", "外键约束参照完整性。")]

    def upload(self, files, *, append=False):
        preview = self.client.post("/api/import/preview", files=[("files", (name, data)) for name, data in files]).json()
        selected = [c["index"] for c in preview["candidates"] if c["status"] != "INVALID"]
        task = self.client.post("/api/import/tasks", json={"preview_token": preview["token"], "selected": selected,
                                "append_without_overlap": selected if append else []}).json()
        for _ in range(200):
            task = self.client.get("/api/import/tasks/" + task["task_id"]).json()
            if task["status"] == "completed":
                break
            time.sleep(.01)
        self.assertEqual((task["status"], task["failed"]), ("completed", 0), task)
        return preview, task["results"]

    def note_card(self, mid):
        note = self.client.post("/api/annotations", json={"message_id": mid, "annotation_type": "QUESTION", "content": "参照完整性如何检查？"}).json()
        card = self.client.post(f"/api/mistakes/{note['annotation_id']}/card", json={}).json()
        return note["annotation_id"], card["review_card_id"]

    def messages(self, cid):
        return self.client.get(f"/api/conversations/{cid}").json()["messages"]

    def test_increment_overlap_keeps_annotations_and_card_then_safe_batch_deletion(self):
        _, first = self.upload([("initial.jsonl", codex(self.turns))])
        first_batch = first[0]["batch_id"]
        cid = self.client.get("/api/conversations").json()["items"][0]["conversation_id"]
        original_ids = [m["message_id"] for m in self.messages(cid)]
        note, card = self.note_card(original_ids[1])
        preview, second = self.upload([("later.jsonl", codex(self.turns + [("user", "给个例子。")]))])
        second_batch = second[0]["batch_id"]
        self.assertEqual((preview["counts"]["UPDATE"], second[0]["messages"]), (1, 1))
        self.assertEqual([m["message_id"] for m in self.messages(cid)][:2], original_ids)
        trace = self.client.get(f"/api/history/cards/{card}").json()
        self.assertEqual((trace["annotation_id"], trace["message_id"]), (note, original_ids[1]))
        self.assertEqual([o["file_name"] for o in trace["origins"]], ["initial.jsonl", "later.jsonl"])
        for b in (first_batch, second_batch):
            stats = self.client.get(f"/api/history/batches/{b}").json()["summary"]
            self.assertEqual((stats["annotations"], stats["cards"]), (1, 1))
        archive = lambda batches, value: self.client.post("/api/history/archive", json={"batch_ids": batches, "archived": value})
        self.assertEqual(archive([first_batch], True).status_code, 200)
        self.assertEqual(self.client.get("/api/conversations").json()["total"], 1)
        archive([second_batch], True)
        self.assertEqual(self.client.get("/api/conversations").json()["total"], 0)
        archive([first_batch], False)
        self.assertEqual(self.client.get("/api/conversations").json()["total"], 1)
        ids = {"batch_ids": [second_batch]}
        impact = self.client.post("/api/history/delete-preview", json=ids).json()
        self.assertEqual((impact["messages"], impact["shared_messages"], impact["cards"], impact["conversations"]), (1, 2, 0, 0))
        last = self.messages(cid)[-1]["message_id"]
        self.note_card(last)
        self.assertEqual(self.client.post("/api/history/delete", json={**ids, "confirmation": impact["confirmation"]}).status_code, 409)
        impact = self.client.post("/api/history/delete-preview", json=ids).json()
        self.assertEqual((impact["cards"], impact["annotations"]), (1, 1))
        self.assertEqual(self.client.post("/api/history/delete", json={**ids, "confirmation": impact["confirmation"]}).status_code, 200)
        self.assertEqual([m["message_id"] for m in self.messages(cid)], original_ids)
        self.assertEqual(self.client.get(f"/api/history/cards/{card}").json()["annotation_id"], note)
        with app.connect() as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_partial_overlap_and_manual_alignment_do_not_duplicate_repeated_text(self):
        path = self.directory / "talk.jsonl"
        path.write_bytes(codex(self.turns))
        initial = app.import_file(path, "Codex")
        partial = [self.turns[-1], ("user", "再举例"), ("assistant", self.turns[-1][1])]
        path.write_bytes(codex(partial))
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(lambda _: app.import_file(path, "Codex"), range(2)))
        self.assertEqual(sorted(r["messages"] for r in results), [0, 2])
        fragment = [("user", "第三次提问"), ("assistant", "第三个回答")]
        preview, skipped = self.upload([("fragment.jsonl", codex(fragment))])
        self.assertTrue(preview["candidates"][0]["needs_alignment"])
        self.assertEqual(skipped[0]["status"], "SKIPPED")
        _, added = self.upload([("fragment.jsonl", codex(fragment))], append=True)
        self.assertEqual(added[0]["messages"], 2)
        _, duplicate = self.upload([("fragment.jsonl", codex(fragment))])
        self.assertEqual(duplicate[0]["status"], "SKIPPED")
        self.assertEqual([r["content"] for r in self.messages(initial["conversation_id"])], [x[1] for x in self.turns + partial[1:] + fragment])

    def test_batch_delete_rechecks_new_comparisons_and_folder_memberships(self):
        _, first = self.upload([("two-answers.jsonl", codex(self.turns + [("assistant", "另一种回答")]))])
        selection = {"batch_ids": [first[0]["batch_id"]]}
        before = self.client.post("/api/history/delete-preview", json=selection).json()
        with app.connect() as db:
            answers = [r[0] for r in db.execute("SELECT message_id FROM message WHERE speaker='assistant'")]
            folder = db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'复习','复习')").lastrowid
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)", (folder, answers[0]))
            db.execute("INSERT INTO answer_comparison(owner_id,question,answer_a,answer_b) VALUES(1,'同题两解',?,?)", answers)
        stale = self.client.post("/api/history/delete", json={**selection, "confirmation": before["confirmation"]})
        self.assertEqual(stale.status_code, 409)
        verified = self.client.post("/api/history/delete-preview", json=selection).json()
        self.assertEqual((verified["comparisons"], verified["folder_entries"]), (1, 1))
        self.assertEqual(self.client.post("/api/history/delete", json={**selection, "confirmation":verified["confirmation"]}).status_code, 200)
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM topic_folder_message").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM answer_comparison").fetchone()[0], 0)
            self.assertTrue(db.execute("SELECT 1 FROM topic_folder WHERE folder_id=?", (folder,)).fetchone())

    def test_batch_deletion_discloses_practice_links_and_keeps_answered_results(self):
        _, result=self.upload([("practice.jsonl",codex(self.turns))])
        bid=result[0]["batch_id"]
        cid=self.client.get("/api/conversations").json()["items"][0]["conversation_id"]
        self.note_card(self.messages(cid)[0]["message_id"])
        selection={"batch_ids":[bid]}
        first=self.client.post("/api/history/delete-preview",json=selection).json()
        req={"request_id":str(uuid4())}
        self.client.post("/api/rehearsals",json=req).raise_for_status()
        round_url="/api/rehearsals/"+req["request_id"]
        self.client.post(round_url+"/mark",json={"position":1,"outcome":"correct"}).raise_for_status()
        stale=self.client.post("/api/history/delete",json={**selection,"confirmation":first["confirmation"]})
        self.assertEqual(stale.status_code,409)
        verified=self.client.post("/api/history/delete-preview",json=selection).json()
        self.assertEqual((verified["rehearsal_entries"],verified["source_items"],verified["writes"]),(1,1,1))
        self.client.post("/api/history/delete",json={**selection,"confirmation":verified["confirmation"]}).raise_for_status()
        self.assertEqual(self.client.get(round_url).json()["counts"]["correct"],1)
        with app.connect() as db:
            self.assertIsNone(db.execute("SELECT card_id FROM rehearsal_item").fetchone()[0])

    def test_bad_legacy_source_link_cannot_delete_another_conversations_message(self):
        _, records=self.upload([("one.jsonl",codex(self.turns,"one"))])
        self.upload([("two.jsonl",codex(self.turns,"two"))])
        bid=records[0]["batch_id"]
        with app.connect() as db:
            item=db.execute("SELECT item_id FROM import_item WHERE batch_id=?",(bid,)).fetchone()[0]
            other=db.execute("SELECT conversation_id FROM conversation WHERE source_conversation_id='two'").fetchone()[0]
            mid=db.execute("INSERT INTO message(conversation_id,seq_no,speaker,content) VALUES(?,3,'user','单独保存的消息')",(other,)).lastrowid
            db.execute("INSERT INTO message_origin VALUES(?,?)",(item,mid))
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        _,card=self.note_card(mid)
        self.assertEqual(self.client.get(f"/api/history/cards/{card}").json()["origins"],[])
        detail=self.client.get(f"/api/history/batches/{bid}").json()
        self.assertEqual((detail["items"][0]["messages"],detail["summary"]["messages"]),(2,2))
        selection={"batch_ids":[bid]}
        verified=self.client.post("/api/history/delete-preview",json=selection).json()
        self.assertEqual((verified["messages"],verified["cards"],verified["annotations"]),(2,0,0))
        self.client.post("/api/history/delete",json={**selection,"confirmation":verified["confirmation"]}).raise_for_status()
        self.assertEqual(self.client.get(f"/api/history/cards/{card}").json()["message_id"],mid)
        self.assertEqual(self.messages(other)[-1]["content"],"单独保存的消息")

    def test_tree_excludes_tools_preserves_alternatives_and_imports_real_model(self):
        first = export_fixture()[0]
        first["mapping"]["a1"]["message"]["metadata"]["model_slug"] = "fixture-explicit"
        first["mapping"]["a1-old"]["message"]["content"]["parts"][0] = "旧回答 password: secret321"
        path = self.directory / "tree.json"
        path.write_text(json.dumps([first], ensure_ascii=False), encoding="utf-8")
        initial = app.import_export_file(path, "ChatGPT")[0]
        cid = initial["conversation_id"]
        nodes = self.client.get(f"/api/history/branches/{cid}").json()["nodes"]
        tree = {n["key"]: n for n in nodes}
        self.assertEqual(set(tree), {"u1", "a1", "u2", "a2", "u1-old", "a1-old"})
        self.assertEqual((tree["a1"]["parent"], tree["a1-old"]["active"]), ("u1", False))
        self.assertNotIn("secret321", tree["a1-old"]["content"])
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT model_name FROM message_model").fetchone()[0], "fixture-explicit")
        first["current_node"] = "a1-old"
        path.write_text(json.dumps([first], ensure_ascii=False), encoding="utf-8")
        update = app.import_export_file(path, "ChatGPT")[0]
        self.assertEqual(update["messages"], 0)
        tree = {n["key"]: n for n in self.client.get(f"/api/history/branches/{cid}").json()["nodes"]}
        self.assertTrue(tree["a1-old"]["active"])
        self.assertEqual(len(self.messages(cid)), 2)
        alternate = self.client.get(f"/api/conversations/{cid}", params={"focus_message_id": tree["a2"]["message_id"]}).json()["messages"]
        self.assertEqual(len(alternate), 4)
        self.assertEqual(alternate[-1]["message_id"], tree["a2"]["message_id"])

    def test_sibling_answers_share_the_actual_question_for_comparison(self):
        first = export_fixture()[0]
        sibling = first["mapping"]["a1-old"]
        sibling["parent"] = "u1"
        first["mapping"]["u1-old"]["children"] = []
        first["mapping"]["u1"]["children"].append("a1-old")
        path = self.directory / "compare.json"
        path.write_text(json.dumps([first]), encoding="utf-8")
        cid = app.import_export_file(path, "ChatGPT")[0]["conversation_id"]
        tree = {n["key"]: n for n in self.client.get(f"/api/history/branches/{cid}").json()["nodes"]}
        pair = [tree[key]["message_id"] for key in ("a1", "a1-old")]
        with app.connect() as db:
            questions = list(db.execute("SELECT question_id FROM message_question WHERE message_id IN (?,?)", pair))
        self.assertEqual([r[0] for r in questions], [tree["u1"]["message_id"]] * 2)
        comparison = self.client.post("/api/learning/comparisons", json={"answer_ids": pair, "question": "外键和级联删除"})
        self.assertEqual(comparison.status_code, 200, comparison.text)
        self.assertEqual(len(comparison.json()["answers"]), 2)

    def test_qa_forks_use_only_the_selected_ancestry_and_its_material(self):
        def material(title, body):
            return self.client.post("/api/study/materials", json={"title": title, "content": body}).json()["id"]
        a = material("参考", "外键保证参照完整性。")
        b = material("未勾选", "外键另一份文件")
        sources = [{"kind": "material", "id": a}]
        root = self.client.post("/api/study/ask", json={"question": "如何理解外键", "sources": sources}).json()
        payload = {"question": "它如何检查", "sources": sources, "parent_turn_id": root["turn_id"], "request_id": "fixture-one-more-turn"}
        child = self.client.post("/api/study/ask", json=payload).json()
        self.assertEqual(child["parent_turn_id"], root["turn_id"])
        self.assertEqual(self.client.post("/api/study/ask", json=payload).json()["turn_id"], child["turn_id"])
        sibling = self.client.post("/api/study/ask", json={**payload, "request_id": "fixture-sibling-turn", "question": "外键怎样维护唯一哨兵"}).json()
        self.assertNotEqual(child["turn_id"], sibling["turn_id"])
        with patch.object(study_share, "answer_question", wraps=study_share.answer_question) as responder:
            leaf = self.client.post("/api/study/ask", json={**payload, "request_id":"fixture-leaf-turn",
                "parent_turn_id": child["turn_id"], "question":"请举个例子"}).json()
        prompt, evidence, _ = responder.call_args.args
        self.assertIn(child["question"], prompt)
        self.assertNotIn("唯一哨兵", prompt)
        self.assertEqual({item["id"] for item in evidence}, {a})
        self.assertEqual(leaf["root_id"], root["turn_id"])
        forbidden = self.client.post("/api/study/ask", json={"question": "外键", "parent_turn_id": child["turn_id"], "sources": [{"kind":"material","id":b}]})
        self.assertEqual(forbidden.status_code, 409)
        tree = self.client.get(f"/api/study/threads/{root['turn_id']}").json()
        self.assertEqual(len(tree["nodes"]), 4)
        with app.connect() as db:
            db.execute("DELETE FROM study_material WHERE material_id=?", (a,))
        past = self.client.get(f"/api/study/turns/{root['turn_id']}").json()
        self.assertEqual(past["citations"][0]["quote"], "外键保证参照完整性。")
        missing = self.client.post("/api/study/ask", json={"question":"继续", "parent_turn_id": child["turn_id"], "sources": sources})
        self.assertEqual(missing.status_code, 404)

    def test_snapshot_provenance_backup_and_legacy_backfill(self):
        self.restore()
        rows = self.client.get("/api/history/batches").json()["items"]
        self.assertEqual([(r["conversations"], r["messages"]) for r in rows], [(2, 4)])
        backup = self.client.get("/api/backup").content
        preview = self.client.post("/api/backup/preview", files={"file": ("snapshot.sqlite3", backup)})
        self.assertEqual(preview.status_code, 200, preview.text)
        with app.connect() as db:
            db.execute("DELETE FROM import_batch")
        app.init_db()
        rows = self.client.get("/api/history/batches").json()["items"]
        self.assertEqual((len(rows), sum(r["messages"] for r in rows)), (2, 4))
        app.init_db()
        self.assertEqual(self.client.get("/api/history/batches").json()["total"], 2)

    def test_long_branch_window_keeps_the_same_path_across_shared_ancestors(self):
        conversation = json.loads(export(0,1,1600))[0]
        previous = "n1400"
        for i in range(64):
            key = f"side-{i}"
            conversation["mapping"][previous]["children"].append(key)
            conversation["mapping"][key] = {"parent":previous,"children":[], "message":{
                "author":{"role":"assistant" if i%2==0 else "user"},
                "content":{"content_type":"text","parts":[f"备选 {i}："+"核对上下文"*45]},"metadata":{}}}
            previous = key
        path = self.directory/"long-conversation.json"
        path.write_text(json.dumps([conversation],ensure_ascii=False),encoding="utf-8")
        cid = app.import_export_file(path,"ChatGPT")[0]["conversation_id"]
        with app.connect() as db:
            keys = dict(db.execute("SELECT external_key,message_id FROM imported_message_key WHERE conversation_id=?",(cid,)))
        route=f"/api/conversations/{cid}"
        focus=keys["side-0"]
        selected=self.client.get(route,params={"focus_message_id":focus,"window_size":30}).json()
        meta=selected["window"]
        self.assertEqual((meta["total"],meta["start"],meta["path_message_id"]),(1465,1380,focus))
        earlier=self.client.get(route,params={"focus_message_id":meta["previous_message_id"],"path_message_id":focus,"window_size":30}).json()
        self.assertEqual((earlier["window"]["total"],earlier["window"]["start"]),(1465,1350))
        last=self.client.get(route,params={"path_message_id":focus,"window_size":30,"window_start":99999}).json()
        self.assertEqual([r["message_id"] for r in last["messages"]][-1],keys["side-63"])
        self.assertEqual((last["window"]["start"],last["window"]["next_message_id"]),(1440,None))
        self.assertEqual(self.client.get(route,params={"path_message_id":focus,"focus_message_id":keys["n1555"],"window_size":30}).status_code,404)
        self.assertEqual(self.client.get(route,params={"focus_message_id":999999,"window_size":30}).status_code,404)
        compact = self.client.get(f"/api/history/branches/{cid}",params={"compact":True}).json()["nodes"]
        node = next(n for n in compact if n["key"]=="side-0")
        self.assertEqual(len(node["content"]),72)
        full=self.client.get(f"/api/history/branches/{cid}/messages/{focus}").json()["content"]
        self.assertEqual(len(full),node["length"])

    def test_batch_search_and_derived_records_enforce_owner_and_deduplicate_origins(self):
        _, rows = self.upload([("SQL-甲班.jsonl", codex(self.turns))])
        batch = rows[0]["batch_id"]
        cid = self.client.get("/api/conversations").json()["items"][0]["conversation_id"]
        mids = [r["message_id"] for r in self.messages(cid)]
        note, card = self.note_card(mids[1])
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'foreign-note','其他学生')")
            foreign_note = db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,2,'NOTE','其他账户笔记')", (mids[1],)).lastrowid
            db.execute("INSERT INTO review_card(owner_id,message_id,question,answer,due_at) VALUES(2,?,'其他账户卡片','A',CURRENT_TIMESTAMP)", (mids[1],))
            other = db.execute("INSERT INTO import_item(batch_id,conversation_id,file_name) VALUES(?,?,'alternate.jsonl')", (batch,cid)).lastrowid
            db.execute("INSERT INTO message_origin VALUES(?,?)", (other,mids[1]))
        for text in ("sql-甲班", "SQL 外键", f"#{batch}", "alternate"):
            found = self.client.get("/api/history/batches", params={"q":text}).json()
            self.assertEqual([b["batch_id"] for b in found["items"]], [batch])
        info = self.client.get(f"/api/history/batches/{batch}").json()
        self.assertEqual(info["summary"], {"messages":2, "annotations":1, "cards":1})
        for kind, expected_id in (("annotations",note), ("cards",card)):
            data = self.client.get(f"/api/history/batches/{batch}/records", params={"kind":kind, "q":"完整性", "limit":1}).json()
            self.assertEqual((data["total"], data["items"][0]["id"]), (1, expected_id))
            self.assertNotIn("其他账户", json.dumps(data, ensure_ascii=False))
            self.assertFalse(self.client.get(f"/api/history/batches/{batch}/records", params={"kind":kind, "offset":1}).json()["items"])
        with app.connect() as db:
            db.execute("UPDATE review_origin SET annotation_id=? WHERE review_card_id=?", (foreign_note,card))
        trace = self.client.get(f"/api/history/cards/{card}").json()
        self.assertIsNone(trace["annotation"])
        self.assertIsNone(trace["annotation_id"])
        self.client.post("/api/history/archive", json={"batch_ids":[batch], "archived":True})
        self.assertEqual(self.client.get("/api/history/batches", params={"archived":"false"}).json()["total"],0)
        self.assertEqual(self.client.get("/api/history/batches", params={"archived":"true"}).json()["total"],1)
