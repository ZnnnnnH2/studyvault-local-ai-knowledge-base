import json
import unittest
import urllib.error
from unittest import mock

from helpers import DB_QA, DBTestCase, conversation

import llm
import text2sql as t

CFG = {"api_key": "test", "base_url": "http://127.0.0.1:9", "model": "fake-model", "timeout": 5, "samples": 3}


class ValidateTest(unittest.TestCase):
    def test_validate(self):
        self.assertEqual(t.validate_sql("```sql\nSELECT 1;\n```"), "SELECT 1")
        self.assertTrue(t.validate_sql("WITH x AS (SELECT 1) SELECT * FROM x"))
        for bad in ("DELETE FROM card", "SELECT 1; DROP TABLE card", "PRAGMA table_info(card)", "",
                    "SELECT * FROM card WHERE 1=1 UNION SELECT 1 FROM (DELETE FROM card)"):
            with self.assertRaises(ValueError, msg=bad):
                t.validate_sql(bad)

    def test_signature_ignores_order_and_names(self):
        a = {"columns": ["x", "y"], "rows": [[1, "a"], [2, "b"]]}
        b = {"columns": ["p", "q"], "rows": [["b", 2], ["a", 1]]}
        self.assertEqual(t.result_signature(a), t.result_signature(b))

    def test_schema_text_mentions_every_table(self):
        for name in t.STRUCTURED_SCHEMA:
            self.assertIn(name + "(", t.SCHEMA_PROMPT)
        self.assertNotIn("group_membership", t.SCHEMA_PROMPT)
        focused = t.build_schema_text(["card", "course"], {"card": ["course_id", "outcome"]})
        self.assertIn("card(course_id, outcome)", focused)
        self.assertIn("card.course_id → course.course_id", focused)


class RunTest(DBTestCase):
    def setUp(self):
        super().setUp()
        self.store(conversation("a", DB_QA))
        self.conn.execute("""INSERT INTO group_membership(membership_id, server_url, group_id, group_name, alias, role, token)
                             VALUES (1, 'http://127.0.0.1:8766', 1, '测试班', '小测', 'student', 'secret-token')""")
        self.conn.commit()

    def test_readonly_and_limits(self):
        out = t.run_readonly(self.db_path, "SELECT COUNT(*) AS n FROM message")
        self.assertEqual((out["columns"], out["rows"], out["truncated"]), (["n"], [[4]], False))
        many = t.run_readonly(self.db_path, "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM r WHERE i<300) SELECT i FROM r")
        self.assertEqual((len(many["rows"]), many["truncated"]), (200, True))
        with self.assertRaises(ValueError):
            t.run_readonly(self.db_path, "SELECT token FROM group_membership")
        with self.assertRaises(ValueError):
            t.run_readonly(self.db_path, "SELECT nope FROM card")
        with self.assertRaises(ValueError):
            t.run_readonly(self.db_path, "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM r) SELECT COUNT(*) FROM r")

    def test_fallback_templates_all_run(self):
        for _keywords, sql in t.FALLBACK_TEMPLATES:
            t.run_readonly(self.db_path, t.validate_sql(sql))

    def test_answer_without_llm(self):
        out = t.answer("每门课程有多少会话？", "c3", self.db_path)
        self.assertEqual(set(out), {"sql", "columns", "rows", "truncated", "method", "model", "elapsed_ms", "c3"})
        self.assertEqual((out["method"], out["model"], out["c3"]), ("fallback", None, None))
        with self.assertRaises(ValueError):
            t.answer("天气怎么样", "c3", self.db_path)

    def test_baseline_mocked(self):
        with mock.patch.object(llm, "config", return_value=CFG), \
                mock.patch.object(llm, "chat", return_value="SELECT COUNT(*) FROM conversation"):
            out = t.answer("几个会话", "baseline", self.db_path)
        self.assertEqual((out["rows"], out["method"], out["model"]), ([[1]], "baseline", "fake-model"))

    def test_c3_votes_by_result(self):
        answers = iter(['["conversation", "message"]', '{"message": ["conversation_id"], "bogus": ["x"]}'])
        samples = iter(["SELECT COUNT(*) FROM message", "SELECT COUNT(message_id) FROM message", "SELECT 0"])

        def chat(messages, cfg=None, temperature=0.0):
            return next(samples) if temperature > 0 else next(answers)
        with mock.patch.object(llm, "config", return_value=CFG), mock.patch.object(llm, "chat", side_effect=chat):
            out = t.answer("一共几条消息", "c3", self.db_path)
        self.assertEqual(out["rows"], [[4]])
        self.assertEqual(out["c3"]["linked_tables"], ["conversation", "message"])
        self.assertEqual(out["c3"]["linked_columns"], {"message": ["conversation_id"]})
        self.assertEqual((out["c3"]["votes"], out["c3"]["valid"], out["c3"]["tally"]), (2, 3, [2, 1]))

    def test_unreachable_model_uses_template(self):
        with mock.patch.object(llm, "config", return_value=CFG), \
                mock.patch.object(llm, "chat", side_effect=urllib.error.URLError("down")):
            self.assertEqual(t.answer("各平台会话数", "baseline", self.db_path)["method"], "fallback")
            with self.assertRaises(urllib.error.URLError):
                t.answer("天气怎么样", "baseline", self.db_path)


class EvalCasesTest(unittest.TestCase):
    def test_gold_sql_valid(self):
        import os
        import sys
        import tempfile
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "eval"))
        import run_text2sql_eval as ev
        saved = os.environ["STUDYVAULT_DB"]
        try:
            path = Path(tempfile.mkdtemp(prefix="sv-eval-")) / "eval.db"
            ev.build_eval_db(path)
            for case in ev.CASES:
                t.run_readonly(path, t.validate_sql(case["gold_sql"]))
            self.assertGreaterEqual(len(ev.CASES), 30)
            self.assertEqual(len({c["id"] for c in ev.CASES}), len(ev.CASES))
        finally:
            os.environ["STUDYVAULT_DB"] = saved


if __name__ == "__main__":
    unittest.main()
