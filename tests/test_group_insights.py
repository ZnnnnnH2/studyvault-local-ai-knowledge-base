import sqlite3
from contextlib import closing
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import group_insights
from test_study_share import group_service
from test_workflows import DatabaseTest


class ClusterTest(DatabaseTest):
    def test_topic_key_folds_spelling(self):
        self.assertEqual(group_insights.topic_key("数据库系统概论", "SQL 与查询"), group_insights.topic_key("数据库系统概论 ", "sql与查询"))
        self.assertNotEqual(group_insights.topic_key("操作系统", "SQL 与查询"), group_insights.topic_key("数据库系统概论", "SQL 与查询"))

    def test_template_words_do_not_glue_unrelated_errors(self):
        texts = ["学生指出：课本说投影要去重\nAI 随后承认：你说得对，投影会去掉重复元组",
                 "学生指出：HAVING 在分组之后\nAI 随后承认：你说得对，HAVING 在 GROUP BY 之后过滤",
                 "学生指出：投影应该去重吧\nAI 随后承认：抱歉，关系代数投影会去重"]
        rows = [{"content": t, "grams": group_insights.grams(t), "member_id": n, "resolved": 0, "kind": "correction"}
                for n, t in enumerate(texts)]
        weight = group_insights.gram_weights([r["grams"] for r in rows])
        groups = sorted(sorted(r["member_id"] for r in g) for g in group_insights.clusters(rows, weight))
        self.assertEqual(groups, [[0, 2], [1]])


class GroupIssuesTest(DatabaseTest):
    """Two private libraries, one group service: sync, aggregate, privacy, mirror semantics."""

    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))
        self.url = self.enterContext(group_service(self.directory / "group.db"))

    def note(self, message_seq, kind, content):
        with app.connect() as db:
            mid = db.execute("""SELECT m.message_id FROM message m JOIN conversation c USING(conversation_id)
                                WHERE c.source_id=(SELECT source_id FROM conversation_source WHERE platform_name='Codex')
                                ORDER BY m.message_id LIMIT 1 OFFSET ?""", (message_seq,)).fetchone()[0]
        response = self.client.post("/api/annotations", json={"message_id": mid, "annotation_type": kind, "content": content})
        response.raise_for_status()
        return response.json()["annotation_id"]

    def sync(self, member, mode="text", exclude=()):
        preview = self.client.get(f"/api/study/groups/{member['membership_id']}/issues/preview", params={"mode": mode}).json()
        result = self.client.post(f"/api/study/groups/{member['membership_id']}/issues/sync",
                                  json={"mode": mode, "receipt": preview["receipt"], "exclude": list(exclude)})
        result.raise_for_status()
        return preview, result.json()

    def test_two_members_share_a_stuck_point(self):
        # Member A: creates the group and notes two doubts, one with a student ID in it.
        a = self.client.post("/api/study/groups", json={"name": "数据库互助组", "alias": "甲"}).json()
        invite = self.client.get("/api/study/groups").json()["items"][0]["invite"]
        first = self.note(0, "QUESTION", "外键为什么能维护参照完整性？我的学号：A2026001")
        self.note(1, "CORRECTION", "AI 说外键可以引用任意列，其实要引用主键或唯一键")
        preview, synced = self.sync(a)
        self.assertEqual((synced["added"], synced["sent"]), (2, 2))
        item = next(i for i in preview["items"] if i["kind"] == "question")
        self.assertNotIn("A2026001", item["content"])
        self.assertIn("学号", item["hidden"])
        with closing(sqlite3.connect(self.directory / "group.db")) as db:
            stored = [r[0] for r in db.execute("SELECT content FROM shared_issue")]
            self.assertFalse(any("A2026001" in c for c in stored))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shared_issue WHERE content LIKE '%SQL 外键学习%'").fetchone()[0], 0)

        # Member B: a separate private library joins with the invite and asks a similar question.
        with patch.object(app, "DB_PATH", self.directory / "member-b.db"):
            app.restore_bundled(self.manifest, self.annotations)
            b = self.client.post("/api/study/groups/join", json={"invite": invite, "alias": "乙"}).json()
            self.note(0, "QUESTION", "外键为什么可以维护参照完整性")
            self.note(1, "CORRECTION", "AI 说外键能引用任意列，其实只能引用主键或唯一键")
            self.sync(b)
            seen_by_b = self.client.get(f"/api/study/groups/{b['membership_id']}/issues/summary").json()

        summary = self.client.get(f"/api/study/groups/{a['membership_id']}/issues/summary").json()
        self.assertEqual((summary["members"], summary["synced_members"]), (2, 2))
        topic = summary["topics"][0]
        self.assertEqual((topic["point"], topic["members"], topic["stuck"], topic["me"]), ("SQL 与查询", 2, 2, "stuck"))
        shared = [c for c in topic["clusters"] if c["members"] == 2]
        self.assertEqual(sorted(c["family"] for c in shared), ["correction", "question"])
        self.assertEqual(summary["totals"]["shared_errors"], 1)
        self.assertNotIn("甲", str(summary["topics"]))
        self.assertEqual(seen_by_b["totals"], summary["totals"])

        # A resolves the doubt and re-syncs: the group sees one stuck member on that question.
        self.client.post(f"/api/annotations/{first}/resolve").raise_for_status()
        _, again = self.sync(a)
        self.assertEqual((again["updated"], again["added"], again["removed"]), (1, 0, 0))
        question = next(c for c in self.client.get(f"/api/study/groups/{a['membership_id']}/issues/summary").json()["topics"][0]["clusters"]
                        if c["family"] == "question")
        self.assertEqual((question["members"], question["open_members"]), (2, 1))

        # Excluding an item on the next sync removes it from the group; count-only mode sends no text.
        _, trimmed = self.sync(a, exclude=[i["issue_key"] for i in preview["items"] if i["kind"] == "correction"])
        self.assertEqual((trimmed["removed"], trimmed["skipped"]), (1, 1))
        _, counted = self.sync(a, mode="count")
        with closing(sqlite3.connect(self.directory / "group.db")) as db:
            self.assertEqual(db.execute("""SELECT COUNT(*) FROM shared_issue i JOIN group_member m USING(member_id)
                                           WHERE m.alias='甲' AND content IS NOT NULL""").fetchone()[0], 0)

        report = self.client.get(f"/api/study/groups/{a['membership_id']}/issues/report")
        self.assertEqual(report.status_code, 200)
        self.assertIn("# 数据库互助组 · 共性问题汇总", report.text)
        self.assertIn("SQL 与查询", report.text)
        self.assertIn("attachment", report.headers["content-disposition"])

    def test_recheck_finds_an_unnoticed_error_from_the_group(self):
        """B never noticed the AI's mistake; A's finding on the same point surfaces it as a 体检 candidate."""
        with app.connect() as db:
            answer, cid = db.execute("""SELECT m.message_id, m.conversation_id FROM message m JOIN conversation c USING(conversation_id)
                                       WHERE c.source_id=(SELECT source_id FROM conversation_source WHERE platform_name='Codex')
                                       AND m.speaker='assistant' ORDER BY m.message_id LIMIT 1""").fetchone()
            claim = "外键可以引用被参照表里的任意一列，不必是主键或唯一键"
            db.execute("UPDATE message SET content=? WHERE message_id=?", (f"简单说：{claim}。所以建表时随便挑一列就行。", answer))
        a = self.client.post("/api/study/groups", json={"name": "回查组", "alias": "甲"}).json()
        invite = self.client.get("/api/study/groups").json()["items"][0]["invite"]
        self.client.post("/api/annotations", json={"message_id": answer, "annotation_type": "CORRECTION",
                                                    "content": f"AI 说「{claim}」，不对：外键只能引用主键或唯一键"}).raise_for_status()
        self.sync(a)
        with patch.object(app, "DB_PATH", self.directory / "member-b.db"):
            app.restore_bundled(self.manifest, self.annotations)
            with app.connect() as db:
                db.execute("UPDATE message SET content=? WHERE message_id=?", (f"简单说：{claim}。所以建表时随便挑一列就行。", answer))
            b = self.client.post("/api/study/groups/join", json={"invite": invite, "alias": "乙"}).json()
            self.sync(b)
            found = self.client.get(f"/api/study/groups/{b['membership_id']}/issues/recheck").json()
            self.assertEqual(len(found["items"]), 1)
            match = found["items"][0]["matches"][0]
            self.assertEqual(match["message_id"], answer)
            flagged = self.client.post(f"/api/study/groups/{b['membership_id']}/issues/recheck/flag",
                                       json={"message_id": answer, "text": found["items"][0]["text"], "members": 1})
            flagged.raise_for_status()
            self.assertEqual(flagged.json()["proposed"], 1)
            cand = self.client.get("/api/mistakes/candidates").json()["items"][0]
            self.assertEqual((cand["rule"], cand["message_id"]), ("group_recheck", answer))
            # Once it is a candidate, the next recheck does not offer the same answer again.
            self.assertEqual(self.client.get(f"/api/study/groups/{b['membership_id']}/issues/recheck").json()["items"], [])
            # A's own library is untouched, and A (who found it) is not offered their own finding.
        self.assertEqual(self.client.get(f"/api/study/groups/{a['membership_id']}/issues/recheck").json()["items"], [])

    def test_stale_preview_is_rejected(self):
        a = self.client.post("/api/study/groups", json={"name": "回执组", "alias": "甲"}).json()
        self.note(0, "QUESTION", "第一条疑问")
        preview = self.client.get(f"/api/study/groups/{a['membership_id']}/issues/preview").json()
        self.note(1, "QUESTION", "预览之后又记的一条")
        stale = self.client.post(f"/api/study/groups/{a['membership_id']}/issues/sync",
                                 json={"mode": "text", "receipt": preview["receipt"]})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["detail"]["code"], "ISSUES_CHANGED")

    def test_outsider_cannot_read_summary(self):
        self.client.post("/api/study/groups", json={"name": "封闭组", "alias": "甲"}).raise_for_status()
        import study_share
        with self.assertRaises(Exception):
            study_share.json_http(self.url + "/groups/1/issues/summary", token="x" * 43)
