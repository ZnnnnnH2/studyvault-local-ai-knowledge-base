"""测试公用：临时数据库、合成会话和 ChatGPT 导出。内容全是编的。"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("TZ", "Asia/Shanghai")
# 测试里不连模型：清掉所有密钥变量，llm.py 读 .env.local 时用 setdefault，不会覆盖空值。
for _key in ("STUDYVAULT_LLM_API_KEY", "STEP_API_KEY", "step_key", "DEEPSEEK_API_KEY"):
    os.environ[_key] = ""
_TMP = tempfile.mkdtemp(prefix="sv-test-")
os.environ["STUDYVAULT_DB"] = str(Path(_TMP) / "default.db")
os.environ["STUDYVAULT_PRIVATE_TERMS"] = str(Path(_TMP) / "no-terms.local")

import db  # noqa: E402
import library  # noqa: E402

DB_QA = [
    ("user", "可重复读隔离级别下为什么还会出现幻读？"),
    ("assistant", "可重复读只保证同一行读两次结果一样。别的事务新插入满足条件的行时，范围查询会多出一行，这就是幻读。"),
    ("user", "那 MySQL 的 InnoDB 在可重复读下能防住幻读吗？"),
    ("assistant", "InnoDB 用间隙锁和 next-key lock，当前读时可以挡住大部分幻读。"),
]
WRONG_QA = [
    ("user", "第三范式要求消除哪种依赖？"),
    ("assistant", "第三范式要求消除非主属性对码的部分函数依赖。"),
    ("user", "不对吧，课本上说消除部分依赖是第二范式的要求，第三范式是消除传递依赖。"),
    ("assistant", "你说得对，我前面说错了。第三范式要求消除非主属性对码的传递函数依赖。"),
]
STUCK_QA = [
    ("user", "页表和 TLB 是什么关系？"),
    ("assistant", "TLB 是页表的高速缓存，命中时不用访问内存里的页表。"),
    ("user", "还是没懂，TLB 未命中以后具体发生了什么？"),
    ("assistant", "未命中时由硬件或操作系统查页表，把结果填进 TLB，再重新访问。"),
]


def conversation(external_id: str, messages, title: str = "测试会话", platform: str = "ChatGPT",
                 started_at: str = "2026-12-01T08:00:00+00:00") -> dict:
    return {"platform": platform, "external_id": external_id, "title": title, "started_at": started_at,
            "messages": [{"speaker": s, "content": c, "created_at": None} for s, c in messages]}


def chatgpt_item(conv_id: str, title: str, messages, create_time: float = 1764576000.0) -> dict:
    mapping = {"root": {"id": "root", "message": None, "parent": None, "children": []}}
    parent = "root"
    for n, (speaker, text) in enumerate(messages, 1):
        key = f"{conv_id}-n{n}"
        mapping[key] = {"id": key, "parent": parent, "children": [], "message": {
            "author": {"role": speaker}, "create_time": create_time + n * 60,
            "content": {"content_type": "text", "parts": [text]}, "metadata": {}}}
        mapping[parent]["children"].append(key)
        parent = key
    return {"id": conv_id, "conversation_id": conv_id, "title": title, "create_time": create_time,
            "current_node": parent, "mapping": mapping}


class DBTestCase(unittest.TestCase):
    """每个测试一个新数据库，已建表并预置课程。self.conn 是普通连接，测试结束时提交并关闭。"""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="sv-case-")
        self.db_path = Path(self.tmp) / "test.db"
        os.environ["STUDYVAULT_DB"] = str(self.db_path)
        db.init_db()
        with db.connect() as conn:
            library.seed(conn)
        self._ctx = db.connect()
        self.conn = self._ctx.__enter__()

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def store(self, *convs) -> dict:
        return library.store_conversations(self.conn, list(convs), "test.json")
