"""STEP 5：导入分析、勘误草稿和工作台接口（离线规则 + 模拟模型）。"""
from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import ai_assist
import app
import text2sql
from test_study_share import group_service
from test_workflows import DatabaseTest


class Step5ConfigTest(unittest.TestCase):
    def test_step_env_resolution_priority(self):
        with patch.dict(os.environ, {"step_key": "k-step", "step_url": "https://co.air-outer.com/v1/", "step_model": "step-5"}, clear=True):
            cfg = text2sql.llm_config()
            self.assertEqual(cfg["api_key"], "k-step")
            self.assertEqual(cfg["base_url"], "https://co.air-outer.com/v1")
            self.assertEqual(cfg["model"], "step-5")
            self.assertEqual(cfg["timeout"], 90)

        with patch.dict(
            os.environ,
            {
                "STUDYVAULT_LLM_API_KEY": "k-explicit",
                "STUDYVAULT_LLM_BASE_URL": "https://custom.example/v1",
                "STUDYVAULT_LLM_MODEL": "step-5",
                "step_key": "k-step",
            },
            clear=True,
        ):
            cfg = text2sql.llm_config()
            self.assertEqual(cfg["api_key"], "k-explicit")
            self.assertEqual(cfg["base_url"], "https://custom.example/v1")
            self.assertEqual(cfg["model"], "step-5")


class AiAssistEndpointsTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))
        self.group_db = self.directory / "group.db"
        self.url = self.enterContext(group_service(self.group_db))

    def test_workbench_and_demo_info(self):
        with patch.dict(
            os.environ,
            {"STUDYVAULT_DEMO_ROLE": "助教", "STUDYVAULT_DEMO_SLUG": "ta", "STUDYVAULT_DEMO_PORTAL": "teacher"},
            clear=False,
        ):
            demo = self.client.get("/api/demo").json()
            self.assertEqual(demo["role"], "助教")
            self.assertEqual(demo["slug"], "ta")
            self.assertEqual(demo["portal"], "teacher")
            self.assertIn("llm", demo)

        wb = self.client.get("/api/workbench").json()
        self.assertGreaterEqual(wb["conversations"], 1)
        self.assertIn("selfcheck", wb)
        self.assertIn("llm", wb)

    def test_import_analyze_offline_and_mocked_step5(self):
        with patch.object(text2sql, "llm_config", return_value={"api_key": "", "base_url": "", "model": "step-5", "samples": 5, "timeout": 90}):
            res = self.client.post("/api/ai/import-analyze", json={"limit": 3, "use_llm": True}).json()
            self.assertEqual(res["source"], "rule")
            self.assertGreaterEqual(res["summary"]["conversations"], 1)
            self.assertTrue(res["items"][0]["kept_keywords"])

        with app.connect() as db:
            cid = db.execute("SELECT conversation_id FROM conversation ORDER BY conversation_id DESC LIMIT 1").fetchone()[0]
            seq = db.execute("SELECT seq_no FROM message WHERE conversation_id=? AND speaker='assistant' ORDER BY seq_no LIMIT 1", (cid,)).fetchone()[0]

        mock_reply = json.dumps({
            "items": [{
                "conversation_id": cid,
                "course": "数据库系统概论",
                "point": "事务与并发",
                "kept_keywords": ["可重复读", "幻读", "SQL-92"],
                "filtered_noise": ["你好", "谢谢"],
                "findings": [{
                    "type": "CORRECTION",
                    "seq_no": seq,
                    "reason": "将 InnoDB 实现当作 SQL 标准",
                    "suggestion": "SQL 标准下可重复读允许幻读，不出现幻读是 InnoDB 实现。",
                }],
            }]
        }, ensure_ascii=False)

        with patch.object(text2sql, "llm_config", return_value={"api_key": "k", "base_url": "https://x", "model": "step-5", "samples": 5, "timeout": 90}), \
             patch.object(text2sql, "_chat", return_value=mock_reply):
            res = self.client.post("/api/ai/import-analyze", json={"conversation_ids": [cid], "apply_candidates": True}).json()
            self.assertEqual(res["source"], "llm")
            self.assertEqual(res["model"], "step-5")
            self.assertEqual(res["summary"]["added_candidates"], 1)
            self.assertIn("你好", res["global_noise"])
            self.assertNotIn("ai_summary", res["items"][0])

        with app.connect() as db:
            row = db.execute("SELECT rule, annotation_type FROM mistake_candidate WHERE rule='ai_extracted'").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["annotation_type"], "CORRECTION")

    def test_erratum_draft_sends_only_the_shared_record(self):
        # A private string in the raw chat must never reach the model; only the synced one-line record does.
        secret_sentence = "PRIVATE_RAW_CHAT_TOKEN_998123"
        with app.connect() as db:
            db.execute("UPDATE message SET content = content || ? WHERE message_id = (SELECT MIN(message_id) FROM message)", (secret_sentence,))
        group = self.client.post("/api/study/groups", json={"name": "数据库教研组", "alias": "助教"}).json()
        mid = group["membership_id"]
        record = {"course": "数据库系统概论", "point": "事务与并发", "members": 2,
                  "text": "AI 说「按 SQL 标准，可重复读隔离级别下不会出现幻读」，不对"}

        with patch.object(text2sql, "llm_config", return_value={"api_key": "", "base_url": "", "model": "step-5", "samples": 5, "timeout": 90}):
            fb = self.client.post(f"/api/study/groups/{mid}/errata/draft", json=record).json()
        self.assertEqual(fb["source"], "rule")
        self.assertEqual(fb["wrong_claim"], "按 SQL 标准，可重复读隔离级别下不会出现幻读")
        self.assertEqual(fb["correct_claim"], "")

        captured_prompts: list[str] = []

        def fake_chat(messages, config, temperature=0.0):
            captured_prompts.append(messages[0]["content"])
            return json.dumps({"wrong_claim": "按 SQL 标准，可重复读隔离级别下不会出现幻读",
                               "correct_claim": "SQL 标准下可重复读允许幻读，只有可串行化才禁止",
                               "basis": "教材第 11 章"}, ensure_ascii=False)

        with patch.object(text2sql, "llm_config", return_value={"api_key": "k", "base_url": "https://x", "model": "step-5", "samples": 5, "timeout": 90}), \
             patch.object(text2sql, "_chat", side_effect=fake_chat):
            res = self.client.post(f"/api/study/groups/{mid}/errata/draft", json=record).json()
        self.assertEqual(res["source"], "llm")
        self.assertEqual(res["correct_claim"], "SQL 标准下可重复读允许幻读，只有可串行化才禁止")
        self.assertEqual(res["basis"], "教材第 11 章")
        self.assertEqual(res["point"], "事务与并发")
        self.assertEqual(len(captured_prompts), 1)
        self.assertNotIn(secret_sentence, captured_prompts[0])
        self.assertIn("可重复读隔离级别下不会出现幻读", captured_prompts[0])
