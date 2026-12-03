"""Exercise upload-time comparison and transaction receipts through public APIs."""
import json
import time

from fastapi.testclient import TestClient

import app
from test_chatgpt_export import export_fixture
from test_import_history import codex
from test_workflows import DatabaseTest


class ImportDeltaTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app.app))
        self.base = [("user","SQL 主键"),("assistant","主键唯一识别一行。")]

    def preview(self,*files):
        result=self.client.post("/api/import/preview",files=[("files",pair) for pair in files],data={"page_size":"24"})
        result.raise_for_status()
        return result.json()

    def compare(self,preview,index=0,**params):
        result=self.client.get(f"/api/import/previews/{preview['token']}/candidates/{index}/changes",params=params)
        result.raise_for_status()
        return result.json()

    def commit(self,preview,selected=None,append=()):
        req=self.client.post("/api/import/tasks",json={"preview_token":preview["token"],
            "selected":preview["default_selected"] if selected is None else selected,"append_without_overlap":list(append)})
        req.raise_for_status()
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            task=self.client.get("/api/import/tasks/"+req.json()["task_id"]).json()
            if task["status"]=="completed":
                return task
            time.sleep(.01)
        self.fail("写入未完成")

    def receipt(self,receipt_id,**params):
        result=self.client.get(f"/api/history/receipts/{receipt_id}/changes",params=params)
        result.raise_for_status()
        return result.json()

    def remove(self,bid):
        body={"batch_ids":[bid]}
        confirmation=self.client.post("/api/history/delete-preview",json=body).json()["confirmation"]
        self.client.post("/api/history/delete",json={**body,"confirmation":confirmation}).raise_for_status()

    def test_same_batch_actual_results_use_prior_file_and_survive_backup(self):
        second=self.base+[("user","能否引用空值？"),("assistant","请检查列的约束。")]
        seed=self.preview(("same.jsonl",codex(self.base)),("same.jsonl",codex(second)))
        self.assertEqual(seed["counts"]["NEW"],2)
        self.assertNotIn("_review",str(seed))
        self.assertEqual(self.compare(seed,1)["counts"]["ADDED"],4)
        task=self.commit(seed)
        outputs=task["results"]
        self.assertEqual([r["messages"] for r in outputs],[2,2])
        last=self.compare(seed,1)
        self.assertEqual(last["phase"],"COMMITTED")
        self.assertEqual(last["counts"],{"ADDED":2,"MATCHED":2,"BRANCH":0})
        a,b=(self.receipt(r["receipt_id"]) for r in outputs)
        self.assertEqual(a["item_id"],b["item_id"])
        self.assertEqual(len(b["receipts"]),2)
        self.assertGreater(b["receipt_id"],a["receipt_id"])
        overview=self.client.get(f"/api/history/batches/{b['batch_id']}/changes",params={"q":"same","category":"MATCHED"}).json()
        self.assertEqual((overview["summary"]["writes"],overview["summary"]["added"],overview["summary"]["matched"]),(2,4,2))
        self.assertEqual([r["receipt_id"] for r in overview["items"]],[b["receipt_id"]])
        selected=self.receipt(b["receipt_id"],category="MATCHED",offset=1,limit=1)
        self.assertEqual((selected["total"],selected["items"][0]["seq_no"],selected["items"][0]["excerpt"]),(2,2,self.base[1][1]))
        mid=selected["items"][0]["message_id"]
        events=self.client.get(f"/api/history/messages/{mid}/sources").json()
        self.assertEqual((events["total"],events["source_items"],events["source_batches"]),(2,1,1))
        self.assertEqual([e["outcome"] for e in events["items"]],["ADDED","MATCHED"])
        located=self.client.get(f"/api/history/items/{b['item_id']}/changes",params={"receipt_id":b["receipt_id"],
            "focus_message_id":mid,"category":"MATCHED","limit":1}).json()
        self.assertEqual((located["offset"],located["items"][0]["message_id"]),(1,mid))
        backup=self.client.get("/api/backup").content
        verify=self.client.post("/api/backup/preview",files={"file":("roundtrip.db",backup)})
        self.assertEqual(verify.status_code,200,verify.text)
        self.client.post("/api/backup/restore",json={"token":verify.json()["token"]}).raise_for_status()
        self.assertEqual(self.receipt(b["receipt_id"]),b)

    def test_alignment_is_explicit_and_deleted_earlier_batch_does_not_rewrite_history(self):
        one=self.commit(self.preview(("one.jsonl",codex(self.base))))["results"][0]
        next_turns=self.base+[("user","后续"),("assistant","解释")]
        two=self.commit(self.preview(("two.jsonl",codex(next_turns))))["results"][0]
        self.remove(one["batch_id"])
        actual=self.receipt(two["receipt_id"])
        self.assertEqual([r["outcome"] for r in actual["items"]],["MATCHED","MATCHED","ADDED","ADDED"])
        pending=self.preview(("fragment.jsonl",codex([("user","完全不同的片段")])))
        self.assertEqual(pending["default_selected"],[])
        compare=self.compare(pending)
        self.assertEqual([r["seq_no"] for r in compare["tail"]],[2,3,4])
        self.assertEqual(compare["counts"]["UNALIGNED"],1)
        third=self.commit(pending,[0],[0])["results"][0]
        result=self.receipt(third["receipt_id"])
        self.assertEqual(result["receipts"][0]["mode"],"APPEND")
        self.assertEqual(result["items"][0]["seq_no"],5)
        independent=self.preview(("separate.jsonl",codex(self.base,session="other-source-id")))
        self.assertEqual(self.compare(independent)["counts"]["ADDED"],2)
        self.assertIsNone(self.compare(independent)["conversation_id"])
        with app.connect() as db:
            db.execute("DELETE FROM import_receipt WHERE item_id=?",(actual["item_id"],))
        legacy=self.client.get(f"/api/history/items/{actual['item_id']}/changes").json()
        self.assertEqual(legacy["phase"],"LEGACY")
        self.assertEqual(legacy["counts"],{"SOURCE":4})
        whole=self.client.get(f"/api/history/messages/{legacy['items'][-1]['message_id']}/sources").json()
        self.assertEqual(whole["items"][0]["outcome"],"SOURCE")
        legacy_located=self.client.get(f"/api/history/items/{actual['item_id']}/changes",
            params={"focus_message_id":legacy["items"][-1]["message_id"],"limit":2}).json()
        self.assertEqual((legacy_located["offset"],legacy_located["items"][-1]["seq_no"]),(2,4))
        overview=self.client.get(f"/api/history/batches/{actual['batch_id']}/changes",params={"category":"SOURCE"}).json()
        self.assertEqual((overview["total"],overview["summary"]["legacy"],overview["summary"]["added"]),(1,1,0))

    def test_conflicting_content_shows_exact_location_and_in_file_duplicate_pos(self):
        def keyed(text):
            records=[json.loads(line) for line in codex([("user",text)]).splitlines()]
            records[1]["payload"]["id"]="stable-message"
            return "\n".join(json.dumps(r) for r in records).encode()
        prefix="外键"*300
        self.commit(self.preview(("original.jsonl",keyed(prefix+"甲"))))
        conflict=self.preview(("update.jsonl",keyed(prefix+"乙")))
        self.assertEqual(conflict["candidates"][0]["status"],"INVALID")
        detail=self.compare(conflict)["conflict"]
        self.assertEqual((detail["position"],detail["previous_seq"],detail["difference"]["character"]),(1,1,len(prefix)+1))
        self.assertTrue(detail["difference"]["before"].endswith("甲"))
        self.assertTrue(detail["difference"]["after"].endswith("乙"))
        parts=keyed(prefix).splitlines()
        same_file=self.preview(("bad.jsonl",b"\n".join(parts+[parts[1]])))
        pair=self.compare(same_file)["conflict"]
        self.assertEqual((pair["previous_position"],pair["position"],pair["message_id"]),(1,2,None))
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message").fetchone()[0],1)

    def test_branch_receipt_distinguishes_omitted_nodes_from_deletions(self):
        chat=export_fixture()[0]
        def upload(): return self.preview(("tree.json",json.dumps([chat]).encode()))
        first=self.commit(upload())["results"][0]
        chat["current_node"]="a1-old"
        for key in ("u2","a2"):
            del chat["mapping"][key]
        second=upload()
        prospective=self.compare(second,category="BRANCH")
        self.assertGreaterEqual(prospective["counts"]["BRANCH"],4)
        self.assertEqual(prospective["counts"]["RETAINED"],2)
        updated=self.commit(second)["results"][0]
        self.assertEqual(updated["messages"],0)
        saved=self.receipt(updated["receipt_id"],category="RETAINED")
        self.assertEqual([(r["before_main"],r["after_main"]) for r in saved["items"]],[(1,0),(1,0)])
        self.assertTrue(all(r["position"] is None and r["message_id"] for r in saved["items"]))
        mid=saved["items"][0]["message_id"]
        events=self.client.get(f"/api/history/messages/{mid}/sources").json()
        self.assertEqual((events["total"],events["source_batches"]),(2,1))
        self.assertEqual([e["outcome"] for e in events["items"]],["ADDED","RETAINED"])
        self.remove(first["batch_id"])
        self.assertEqual(self.client.get(f"/api/history/messages/{mid}/sources").status_code,404)
        after=self.receipt(updated["receipt_id"],category="RETAINED")
        self.assertEqual((saved["total"],after["total"]),(2,2))
        self.assertTrue(all(r["message_id"] is None and r["excerpt"] is None for r in after["items"]))
        with app.connect() as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_partial_ids_do_not_match_another_copy_of_repeated_text(self):
        def payload(keys):
            raw=[json.loads(row) for row in codex([("user","同一句提问") for _ in keys]).splitlines()]
            for record,key in zip(raw[1:],keys):
                if key:
                    record["payload"]["id"]=key
            return "\n".join(json.dumps(row) for row in raw).encode()
        first=self.commit(self.preview(("before.jsonl",payload(["k1","k2"]))))["results"][0]
        original=self.receipt(first["receipt_id"])["items"]
        check=self.preview(("partial.jsonl",payload([None,"k1"])))
        self.assertEqual(check["default_selected"],[])
        diff=self.compare(check)
        self.assertEqual((diff["alignment_position"],diff["counts"]["MATCHED"],diff["counts"]["UNALIGNED"]),(2,1,1))
        self.assertEqual(diff["items"][1]["message_id"],original[0]["message_id"])
        after=self.commit(check,[0],[0])["results"][0]
        committed=self.receipt(after["receipt_id"])
        self.assertEqual([r["seq_no"] for r in committed["items"]],[3,1])
        self.assertEqual(committed["counts"],{"ADDED":1,"MATCHED":1,"BRANCH":0})
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM imported_message_key").fetchone()[0],2)

    def test_conversation_and_batch_ownership_both_protect_receipts(self):
        result=self.commit(self.preview(("baseline.jsonl",codex(self.base))))["results"][0]
        receipt=self.receipt(result["receipt_id"])
        new=self.preview(("next.jsonl",codex(self.base+[("user","再问一次")])))
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'other-delta','其他账户')")
            db.execute("UPDATE conversation SET owner_id=2 WHERE conversation_id=?",(receipt["conversation_id"],))
        for path in (f"/api/history/items/{receipt['item_id']}/changes",f"/api/history/receipts/{result['receipt_id']}/changes",
                     f"/api/history/messages/{receipt['items'][0]['message_id']}/sources",
                     f"/api/import/previews/{new['token']}/candidates/0/changes"):
            self.assertEqual(self.client.get(path).status_code,404,path)
        with app.connect() as db:
            db.execute("UPDATE conversation SET owner_id=1 WHERE conversation_id=?",(receipt["conversation_id"],))
            db.execute("UPDATE import_batch SET owner_id=2 WHERE batch_id=?",(result["batch_id"],))
        self.assertEqual(self.client.get(f"/api/history/receipts/{result['receipt_id']}/changes").status_code,404)

    def test_revisited_batch_is_latest_branch_and_deleting_other_batch_keeps_it(self):
        chat=export_fixture()[0]
        def write(label,key):
            chat["current_node"]=key
            path=self.directory/(label+".json")
            path.write_text(json.dumps([chat]),encoding="utf-8")
            parsed=app.parse_file(path,"ChatGPT")[0]
            return app.import_parsed({**parsed,"batch_token":label,"batch_label":label},"ChatGPT")
        first=write("A","a2")
        older=write("B","a1-old")
        other=write("C","a1")
        latest=write("A","u2")
        cid=first["conversation_id"]
        def main():
            tree=self.client.get(f"/api/history/branches/{cid}").json()["nodes"]
            return [n["key"] for n in tree if n["active"]]
        self.assertEqual(write("A","u2")["status"],"SKIPPED")
        self.assertEqual(main(),["u1","a1","u2"])
        with app.connect() as db:
            db.execute("UPDATE import_receipt SET created_at='2026-01-01 12:00:00'")
            mid=db.execute("SELECT message_id FROM imported_message_key WHERE conversation_id=? AND external_key='u1'",(cid,)).fetchone()[0]
        events=self.client.get(f"/api/history/messages/{mid}/sources").json()["items"]
        self.assertEqual([r["receipt_id"] for r in events],[x["receipt_id"] for x in (first,older,other,latest)])
        def impact(bid):
            return self.client.post("/api/history/delete-preview",json={"batch_ids":[bid]}).json()
        self.assertEqual(impact(older["batch_id"])["branch_fallbacks"],0)
        self.remove(older["batch_id"])
        self.assertEqual(main(),["u1","a1","u2"])
        deleting=impact(first["batch_id"])
        self.assertEqual((deleting["branch_fallbacks"],deleting["writes"],deleting["messages"]),(1,2,0))
        self.assertEqual(deleting["branch_examples"][0]["file_name"],"C.json")
        # The survivor receives a newer graph without a change to any message count.
        changed=write("C","a2")
        stale=self.client.post("/api/history/delete",json={"batch_ids":[first["batch_id"]],"confirmation":deleting["confirmation"]})
        self.assertEqual(stale.status_code,409)
        self.assertEqual(impact(first["batch_id"])["branch_fallbacks"],0)
        write("A","a1-old")
        self.assertEqual(main(),["u1-old","a1-old"])
        self.assertEqual(impact(first["batch_id"])["branch_examples"][0]["batch_id"],other["batch_id"])
        self.remove(first["batch_id"])
        self.assertEqual(main(),["u1","a1","u2","a2"])
        self.assertEqual(self.receipt(changed["receipt_id"])["batch_id"],other["batch_id"])

    def test_later_agent_export_fills_partial_ids_on_original_notes_and_cards(self):
        turns=self.base+[("user","外键如何检查"),("assistant","检查引用关系")]
        def payload(keys):
            base=[json.loads(line) for line in codex(turns[:len(keys)]).splitlines()]
            for record,key in zip(base[1:],keys):
                if key:
                    record["payload"]["id"]=key
            return "\n".join(json.dumps(row) for row in base).encode()
        seed=self.commit(self.preview(("early.jsonl",payload(["k1",None,None]))))["results"][0]
        old=self.receipt(seed["receipt_id"])["items"]
        mid=old[1]["message_id"]
        note=self.client.post("/api/annotations",json={"message_id":mid,"annotation_type":"QUESTION","content":"课堂笔记"}).json()
        card=self.client.post(f"/api/mistakes/{note['annotation_id']}/card",json={}).json()["review_card_id"]
        updated=self.preview(("later.jsonl",payload(["k1","k2","k3","k4"])))
        candidate=updated["candidates"][0]
        self.assertEqual((candidate["new_messages"],candidate["new_identities"]),(1,2))
        check=self.compare(updated,category="IDENTITY")
        self.assertEqual([r["message_id"] for r in check["items"]],[old[1]["message_id"],old[2]["message_id"]])
        result=self.commit(updated)["results"][0]
        self.assertEqual((result["messages"],result["new_identities"]),(1,2))
        receipt=self.receipt(result["receipt_id"],category="IDENTITY")
        self.assertEqual((receipt["total"],receipt["counts"]["MATCHED"],receipt["items"][0]["identity_added"]),(2,3,1))
        self.assertEqual(self.receipt(result["receipt_id"])["total"],4)
        batch=self.client.get(f"/api/history/batches/{result['batch_id']}/changes",params={"category":"IDENTITY"}).json()
        self.assertEqual((batch["total"],batch["summary"]["identities"]),(1,2))
        trace=self.client.get(f"/api/history/messages/{mid}/sources").json()
        self.assertEqual((trace["message"]["external_key"],trace["items"][-1]["identity_added"]),("k2",1))
        self.assertEqual(self.client.get(f"/api/history/cards/{card}").json()["message_id"],mid)
        db_file=self.client.get("/api/backup").content
        accepted=self.client.post("/api/backup/preview",files={"file":("with-ids.db",db_file)}).json()
        self.client.post("/api/backup/restore",json={"token":accepted["token"]}).raise_for_status()
        self.assertEqual(self.receipt(result["receipt_id"],category="IDENTITY"),receipt)
        self.assertEqual(self.preview(("again.jsonl",payload(["k1","k2","k3","k4"])))["counts"]["DUPLICATE"],1)

    def test_reordered_mapping_and_old_snapshot_order_do_not_create_empty_batch(self):
        chat=export_fixture()[0]
        def upload(name):
            return self.preview((name,json.dumps([chat]).encode()))
        result=self.commit(upload("original.json"))["results"][0]
        saved=self.receipt(result["receipt_id"])
        # An older version preserved insertion order in its snapshot.
        with app.connect() as db:
            record=db.execute("SELECT item_id,branch_json FROM import_item WHERE item_id=?",(saved["item_id"],)).fetchone()
            db.execute("UPDATE import_item SET branch_json=? WHERE item_id=?",
                       (json.dumps(list(reversed(json.loads(record["branch_json"])))),record["item_id"]))
        chat["mapping"]=dict(reversed(chat["mapping"].items()))
        same=upload("reordered.json")
        self.assertEqual((same["default_selected"],same["counts"]["DUPLICATE"]),([],1))
        forced=self.commit(same,[0])["results"][0]
        self.assertEqual((forced["status"],forced.get("receipt_id")),("SKIPPED",None))
        # Changing the reported tip genuinely changes the reading path.
        chat["current_node"]="a1-old"
        changed=upload("new-tip.json")
        self.assertEqual(changed["default_selected"],[0])
        self.assertGreater(self.compare(changed)["counts"]["BRANCH"],0)
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM import_batch").fetchone()[0],1)

    def test_inferred_path_uses_visible_leaves_and_survives_reordered_source_and_restore(self):
        chat=export_fixture()[0]
        del chat["current_node"]
        for node in chat["mapping"].values():
            if node.get("message"):
                node["message"]["create_time"]=None
        def receive(name):
            return self.preview((name,json.dumps([chat]).encode()))
        incoming=receive("old-export.json")
        self.assertTrue(incoming["candidates"][0]["inferred_path"])
        first=self.commit(incoming)["results"][0]
        saved=self.receipt(first["receipt_id"])
        url=f"/api/history/branches/{saved['conversation_id']}"
        tree=self.client.get(url).json()
        self.assertEqual(tree["inferred_tip"],"a2")
        self.assertEqual({n["key"] for n in tree["nodes"] if n["active"]},{"u1","a1","u2","a2"})
        chat["mapping"]=dict(reversed(chat["mapping"].items()))
        self.assertEqual(receive("same.json")["default_selected"],[])
        chat["mapping"]["a1-old"]["message"]["create_time"]=1757000999
        recent=self.commit(receive("timestamp.json"))["results"][0]
        self.assertEqual(self.client.get(url).json()["inferred_tip"],"a1-old")
        self.remove(recent["batch_id"])
        self.assertEqual(self.client.get(url).json()["inferred_tip"],"a2")
        blob=self.client.get("/api/backup").content
        token=self.client.post("/api/backup/preview",files={"file":("inferred.db",blob)}).json()["token"]
        self.client.post("/api/backup/restore",json={"token":token}).raise_for_status()
        self.assertEqual(self.client.get(url).json(),tree)

    def test_explicit_model_only_update_tracks_unchanged_answer_to_receipt_and_stats(self):
        chat=export_fixture()[0]
        def upload(filename):
            return self.preview((filename,json.dumps([chat]).encode()))
        self.commit(upload("old.json"))
        chat["mapping"]["a1"]["message"]["metadata"]["model_slug"]="模型·甲"
        chat["mapping"]["a1-old"]["message"]["metadata"]["model_slug"]="模型·乙"
        chat["mapping"]["u1"]["message"]["metadata"]["model_slug"]="学生自述"
        later=upload("known.json")
        self.assertEqual((later["default_selected"],later["candidates"][0]["new_models"],later["candidates"][0]["new_messages"]),([0],2,0))
        model_rows=self.compare(later,category="MODEL")
        self.assertEqual((model_rows["total"],model_rows["counts"]["MATCHED"]),(2,6))
        self.assertEqual({r["model_added"] for r in model_rows["items"]},{"模型·甲","模型·乙"})
        first=model_rows["items"][0]["message_id"]
        self.client.post("/api/annotations",json={"message_id":first,"annotation_type":"NOTE","content":"原卡旁注"}).raise_for_status()
        outcome=self.commit(later)["results"][0]
        self.assertEqual((outcome["messages"],outcome["new_models"]),(0,2))
        receipt=self.receipt(outcome["receipt_id"],category="MODEL")
        self.assertEqual([(r["message_id"],r["model_added"]) for r in receipt["items"]],
                         [(r["message_id"],r["model_added"]) for r in model_rows["items"]])
        aggregate=self.client.get(f"/api/history/batches/{outcome['batch_id']}/changes",params={"category":"MODEL"}).json()
        self.assertEqual((aggregate["total"],aggregate["summary"]["models"]),(1,2))
        trace=self.client.get(f"/api/history/messages/{first}/sources").json()
        self.assertEqual(trace["items"][-1]["model_added"],trace["message"]["model_name"])
        self.assertEqual(self.compare(upload("identical.json"))["counts"].get("MODEL",0),0)
        labels={r["label"] for r in self.client.get("/api/learning/analytics").json()["groups"]["model"]}
        self.assertIn("模型·甲",labels)
        self.assertNotIn("学生自述",labels)
        backup=self.client.get("/api/backup").content
        token=self.client.post("/api/backup/preview",files={"file":("models.db",backup)}).json()["token"]
        self.client.post("/api/backup/restore",json={"token":token}).raise_for_status()
        self.assertEqual(self.receipt(outcome["receipt_id"],category="MODEL"),receipt)
        chat["mapping"]["a1"]["message"]["metadata"]["model_slug"]="不同模型"
        conflict=upload("inconsistent.json")
        self.assertEqual((conflict["candidates"][0]["status"],conflict["default_selected"]),("INVALID",[]))
        details=self.compare(conflict)["conflict"]
        self.assertEqual((details["before"]["model_name"],details["after"]["model_name"]),("模型·甲","不同模型"))
        self.assertIsNone(details["difference"])
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message_model").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT message_id FROM annotation WHERE content='原卡旁注'").fetchone()[0],first)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_identity_only_import_uses_anchors_and_does_not_guess_repeated_unkeyed_text(self):
        def payload(seq,session):
            data=[json.loads(line) for line in codex([(speaker,text) for speaker,text,_ in seq],session).splitlines()]
            for rec,(_,_,key) in zip(data[1:],seq):
                if key:
                    rec["payload"]["id"]=key
            return "\n".join(json.dumps(r) for r in data).encode()
        a,b=("user","重复提问",None),("assistant","重复答复",None)
        old=[a,b,("user","重复提问","q2"),b]
        first=self.commit(self.preview(("old.jsonl",payload(old,"anchored"))))["results"][0]
        anchor_id=self.receipt(first["receipt_id"])["items"][3]["message_id"]
        after=self.preview(("keys.jsonl",payload([old[2],("assistant","重复答复","a2")],"anchored")))
        self.assertEqual((after["counts"]["UPDATE"],after["candidates"][0]["new_messages"]),(1,0))
        row=self.commit(after)["results"][0]
        self.assertEqual(self.receipt(row["receipt_id"],category="IDENTITY")["items"][0]["message_id"],anchor_id)
        # A different conversation has no usable alignment anchor. The same
        # two texts occur twice, so neither copy can inherit the new IDs.
        self.commit(self.preview(("repeated.jsonl",payload([a,b,a,b],"unanchored"))))
        uncertain=self.preview(("fragment.jsonl",payload([("user","重复提问","qx"),("assistant","重复答复","ax")],"unanchored")))
        self.assertEqual(uncertain["default_selected"],[])
        self.assertEqual(self.compare(uncertain)["counts"]["UNALIGNED"],2)
        fresh=self.preview(("distinct.jsonl",payload([("user","完全新的一条","more")],"anchored")))
        self.assertEqual((fresh["counts"]["UPDATE"],fresh["candidates"][0]["new_messages"]),(1,1))
