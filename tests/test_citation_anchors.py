import hashlib
import json
import sqlite3
from contextlib import closing
import unittest

from fastapi.testclient import TestClient

import app
from citation_anchors import passage_ranges, resolve, save, whole_graphemes
from test_workflows import DatabaseTest


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def cite(body, phrase, start=None):
    start = body.index(phrase) if start is None else start
    return {"quote":phrase, "source_fingerprint":fingerprint(body), **save(body,start,start+len(phrase))}


class AnchorTests(unittest.TestCase):
    def test_long_excerpts_and_private_ranges_preserve_grapheme_boundaries(self):
        for cluster in ["e\u0301","👩\u200d💻","🇨🇳","✈️","👍🏽","क्\u200dष"]:
            for boundary in (279,359):
                with self.subTest(cluster=cluster,boundary=boundary):
                    text="甲"*boundary+cluster+"乙"*400
                    pieces=list(passage_ranges(text))
                    self.assertTrue(any(a<=boundary and b>=boundary+len(cluster) for a,b in pieces))
                    self.assertTrue(all(not boundary<x<boundary+len(cluster) for span in pieces for x in span))
                    self.assertTrue(whole_graphemes(text,[boundary,boundary+len(cluster)]))
                    self.assertFalse(whole_graphemes(text,[boundary+1]))
        source="e"+"\u0301"*600+"完整定义。"
        self.assertEqual([source[a:b] for a,b in passage_ranges(source)],["完整定义。"])

    def test_original_line_labels_accept_non_lf_line_breaks(self):
        text="第一行\r第二行\u2028外键。"
        citation=cite(text,"外键。")
        self.assertEqual(resolve(citation,text,fingerprint(text))["match"]["line"],3)

    def test_unicode_offsets_follow_original_lines_and_overlapping_chunks(self):
        text = "🙂甲\r\n \t课程🙂\r\n" + "界"*278 + "📚无损分解"*30
        ranges=list(passage_ranges(text))
        self.assertEqual([text[a:b] for a,b in ranges[:2]],["🙂甲","课程🙂"])
        self.assertEqual(text[ranges[3][0]:ranges[2][1]],text[ranges[2][0]:ranges[2][1]][280:])
        self.assertEqual(ranges[1],(6,9))

    def test_verified_second_occurrence_and_context_after_insert(self):
        phrase = "外键维护参照完整性。"
        text = "🙂第一案例中引用："+phrase+"\r\n  "+phrase+"\n以上是第二案例的结论。"
        start = text.rindex(phrase)
        citation = cite(text,phrase,start)
        unchanged = resolve(citation,text,fingerprint(text))
        self.assertEqual((unchanged["state"],unchanged["match"]["start"]),("position",start))
        update = "新增说明与日期。\n"+text
        relocated = resolve(citation,update,fingerprint(update))
        self.assertEqual((relocated["state"],relocated["match"]["start"]),("relocated",update.rindex(phrase)))

    def test_equal_context_allows_original_position_only_in_the_same_revision(self):
        text=("甲"*42+"外键"+"乙"*42+"\n")*12
        citation=cite(text,"外键",text.rindex("外键"))
        self.assertTrue(citation["repeated_context"])
        same=resolve(citation,text,fingerprint(text))
        self.assertEqual(same["match"]["start"],text.rindex("外键"))
        update="新增\n"+text
        first=resolve(citation,update,fingerprint(update))
        second=resolve(citation,update,fingerprint(update),6)
        self.assertEqual((first["state"],first["total"],len(first["candidates"])),("review",12,6))
        self.assertLess(first["candidates"][-1]["start"],second["candidates"][0]["start"])
        self.assertEqual(second["candidates"][-1]["start"],update.rindex("外键"))

    def test_edit_with_same_flanks_is_a_candidate_never_an_exact_replacement(self):
        phrase="外键维护两张表的参照完整性。"
        text="前文注明了约束的适用范围。\n"+phrase+"\n这里接着讲事务隔离。"
        citation=cite(text,phrase)
        updated=text.replace("两张表","关联表")
        found=resolve(citation,updated,fingerprint(updated))
        self.assertEqual((found["state"],found["total"]),("review",1))
        self.assertEqual(found["candidates"][0]["kind"],"edited")
        self.assertEqual(found["candidates"][0]["exact"],"外键维护关联表的参照完整性。")
        absent=resolve(citation,"此处讨论完全不同的课程。",fingerprint("其他"))
        self.assertEqual((absent["state"],absent["total"]),("missing",0))

    def test_copied_paragraph_competes_with_edited_original(self):
        phrase="外键维护两张表的参照完整性。"
        body="甲"*45+"约束前提明确。"+phrase+"课堂结论完整。"+"乙"*45
        citation=cite(body,phrase)
        current=body.replace("两张表","关联表")+"\n附录复制整段\n"+body
        result=resolve(citation,current,fingerprint(current))
        self.assertEqual(result["state"],"review")
        self.assertEqual({(m["kind"],m["start"]) for m in result["candidates"]},
                         {("edited",body.index(phrase)),("exact",current.rindex(phrase))})
        self.assertNotIn("match",result)

    def test_many_similar_contexts_prioritize_saved_position_and_disclose_partial_comparison(self):
        left="甲"*28+"前文注明适用范围。"
        right="下面继续解释约束。"+"乙"*28
        phrase="外键维护两张表的参照完整性。"
        other="外键维护关联表的参照完整性。"
        before=(left+other+right+"\n")*100+left+phrase+right
        citation=cite(before,phrase)
        current=before.replace(phrase,other)
        result=resolve(citation,current,fingerprint(current))
        self.assertEqual(result["state"],"review")
        self.assertTrue(result["partial"])
        self.assertEqual(result["candidates"][0]["start"],current.rindex(other))
        self.assertLessEqual(result["total"],64)

    def test_legacy_duplicate_never_uses_first_occurrence(self):
        text="外键，又称外键。"
        legacy={"quote":"外键","source_fingerprint":fingerprint(text)}
        self.assertEqual(resolve(legacy,text,fingerprint(text))["state"],"review")
        unique=dict(legacy,quote="又称")
        self.assertEqual(resolve(unique,text,fingerprint(text))["state"],"unique")
        self.assertEqual(resolve(unique,text+"后来补充。",fingerprint(text+"后来补充。"))["state"],"review")


class SavedCitationTests(DatabaseTest):
    def test_forked_backups_cannot_rebind_open_turn_scope_or_slow_answer(self):
        from unittest.mock import patch
        import study_share
        self.restore()
        with TestClient(app.app) as c:
            def restore(blob):
                plan=c.post("/api/backup/preview",files={"file":("snapshot.sqlite3",blob)})
                plan.raise_for_status()
                c.post("/api/backup/restore",json={"token":plan.json()["token"]}).raise_for_status()
            def create(text):
                scope=c.post("/api/study/materials",json={"title":"课程讲义","content":text}).json()
                answer=c.post("/api/study/ask",json={"question":"完整性","sources":[scope]}).json()
                return scope,answer
            base=c.get("/api/backup").content
            a,first=create("甲库：外键维护参照完整性。")
            original=c.get("/api/backup").content
            restore(base)
            b,other=create("乙库：主键确保实体完整性。")
            self.assertEqual((a["id"],first["turn_id"]),(b["id"],other["turn_id"]))
            self.assertNotEqual((a["source_key"],first["turn_key"]),(b["source_key"],other["turn_key"]))
            tid=first["turn_id"]
            for url in (f"/api/study/turns/{tid}",f"/api/study/threads/{tid}",f"/api/study/turns/{tid}/citations/0"):
                rejected=c.get(url,params={"turn_key":first["turn_key"]})
                self.assertEqual((rejected.status_code,rejected.json()["detail"]["code"]),(409,"TURN_REPLACED"))
            current=c.get(f"/api/study/turns/{tid}/citations/0",params={"turn_key":other["turn_key"]}).json()
            self.assertIn("乙库",current["match"]["exact"])
            self.assertEqual(c.post("/api/study/sources/labels",json={"sources":[a]}).json()["items"],[])
            reads=c.get(f"/api/study/source/material/{a['id']}",params={"source_key":a["source_key"]})
            self.assertEqual(reads.status_code,410)
            def ask(sources,**options):
                return c.post("/api/study/ask",json={"question":"继续说明完整性","sources":sources,**options})
            self.assertEqual(ask([a]).json()["detail"]["code"],"SOURCE_SELECTION_CHANGED")
            self.assertEqual(ask([b],parent_turn_id=tid,parent_turn_key=first["turn_key"]).json()["detail"]["code"],"TURN_REPLACED")
            real_answer=study_share.answer_question
            def swap_while_answering(*args):
                restore(original)
                return real_answer(*args)
            with patch.object(study_share,"answer_question",side_effect=swap_while_answering):
                interrupted=ask([b])
            self.assertEqual(interrupted.json()["detail"]["code"],"SOURCE_SELECTION_CHANGED")
            recovered=c.get(f"/api/study/turns/{tid}/citations/0",params={"turn_key":first["turn_key"]}).json()
            self.assertIn("甲库",recovered["match"]["exact"])
            self.assertEqual(c.get(f"/api/study/threads/{tid}").json()["nodes"][0]["turn_key"],first["turn_key"])
            self.assertEqual(c.get("/api/study/threads").json()["items"][0]["turns"],1)

    def test_deleted_id_is_not_the_old_source_and_full_backup_restores_its_identity(self):
        self.restore()
        with TestClient(app.app) as c:
            material={"title":"同名材料","content":"外键维护参照完整性。"}
            mid=c.post("/api/study/materials",json=material).json()["id"]
            query={"question":"外键","sources":[{"kind":"material","id":mid}]}
            answer=c.post("/api/study/ask",json=query).json()
            url=f"/api/study/turns/{answer['turn_id']}/citations/0"
            backup=c.get("/api/backup").content
            c.delete(f"/api/study/materials/{mid}").raise_for_status()
            self.assertEqual(c.post("/api/study/materials",json=material).json()["id"],mid)
            self.assertEqual(c.get(url).status_code,404)
            self.assertEqual(c.post("/api/study/ask",json={**query,"parent_turn_id":answer["turn_id"]}).status_code,409)
            def restore(blob):
                plan=c.post("/api/backup/preview",files={"file":("personal.sqlite3",blob)})
                self.assertEqual(plan.status_code,200,plan.text)
                restored=c.post("/api/backup/restore",json={"token":plan.json()["token"]})
                self.assertEqual(restored.status_code,200,restored.text)
            restore(backup)
            self.assertEqual(c.get(url).json()["state"],"position")
            # A phase-two backup had neither logical source keys nor text selectors.
            old=self.directory/"old-anchors.sqlite3";old.write_bytes(backup)
            with closing(sqlite3.connect(old)) as legacy:
                result=legacy.execute("SELECT response_json,sources_json FROM qa_turn WHERE turn_id=?",(answer["turn_id"],)).fetchone()
                response,sources=map(json.loads,result)
                for citation in response["citations"]:
                    for field in ("selectors","repeated_context","source_key"):
                        citation.pop(field,None)
                for source in sources:
                    source.pop("source_key",None)
                legacy.execute("UPDATE qa_turn SET response_json=?,sources_json=? WHERE turn_id=?",
                               (json.dumps(response),json.dumps(sources),answer["turn_id"]))
                legacy.execute("DROP TABLE study_source_identity");legacy.commit()
            restore(old.read_bytes())
            restored=c.get(url).json()
            self.assertTrue(restored["legacy"])
            self.assertEqual((restored["state"],restored["total"]),("review",1))
            c.delete(f"/api/study/materials/{mid}").raise_for_status()
            self.assertEqual(c.post("/api/study/materials",json=material).json()["id"],mid)
            unchanged_copy=c.get(url).json()
            self.assertEqual(unchanged_copy["state"],"review")
            self.assertNotIn("match",unchanged_copy)

    def test_reused_message_id_in_the_same_conversation_does_not_restore_a_deleted_citation(self):
        self.restore()
        with TestClient(app.app) as c:
            with app.connect() as db:
                row=dict(db.execute("SELECT * FROM message WHERE speaker='assistant' ORDER BY message_id LIMIT 1").fetchone())
            result=c.post("/api/study/ask",json={"question":"外键","sources":[{"kind":"conversation","id":row["conversation_id"]}]}).json()
            index=next(i for i,x in enumerate(result["citations"]) if x["message_id"]==row["message_id"])
            with app.connect() as db:
                db.execute("DELETE FROM message WHERE message_id=?",(row["message_id"],))
                db.execute(f"INSERT INTO message({','.join(row)}) VALUES ({','.join('?' for _ in row)})",list(row.values()))
            self.assertEqual(c.get(f"/api/study/turns/{result['turn_id']}/citations/{index}").status_code,404)

    def test_retrieve_saved_positions_edit_and_owner_boundary(self):
        self.restore()
        phrase="外键保障参照完整性。"
        body="🙂举例："+phrase+"\r\n  "+phrase+"\n最后一段说明。"
        with TestClient(app.app) as c:
            mid=c.post("/api/study/materials",json={"title":"复习讲义","content":body}).json()["id"]
            answer=c.post("/api/study/ask",json={"question":"外键","sources":[{"kind":"material","id":mid}]}).json()
            index=next(i for i,k in enumerate(answer["citations"]) if k["quote"]==phrase)
            url=f"/api/study/turns/{answer['turn_id']}/citations/{index}"
            found=c.get(url).json()
            self.assertEqual(found["match"]["start"],body.rindex(phrase))
            self.assertNotIn("_origin",json.dumps(answer))
            with app.connect() as db:
                db.execute("UPDATE study_material SET content=? WHERE material_id=?",("🙂新增引言。\n"+body,mid))
            self.assertEqual(c.get(url).json()["state"],"relocated")
            self.assertEqual(c.get(f"/api/study/turns/{answer['turn_id']}/citations/999").status_code,404)
            with app.connect() as db:
                db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'other','其他')")
                db.execute("UPDATE study_material SET owner_id=2 WHERE material_id=?",(mid,))
            self.assertEqual(c.get(url).status_code,404)
            with app.connect() as db:
                db.execute("UPDATE qa_turn SET owner_id=2 WHERE turn_id=?",(answer["turn_id"],))
            self.assertEqual(c.get(url).status_code,404)
