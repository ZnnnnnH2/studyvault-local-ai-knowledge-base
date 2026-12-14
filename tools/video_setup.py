"""演示视频的录制环境：从空库开始。

    uv run python tools/video_setup.py export       # 生成小胡的 ChatGPT 导出包 demo/video/<名字>.zip
    uv run python tools/video_setup.py serve        # 清空 demo/video/work，启动班级服务、助教、小胡（Ctrl-C 结束）
    uv run python tools/video_setup.py classmates   # 助教在镜头里建好班级后运行：小王、小周、小吴、小林加入、导入、分析、上传
    uv run python tools/video_setup.py notices      # 助教下发以后运行：小王处理下发（应用勘误、加入补充卡），小林、小周只打开看了，小吴没看
    uv run python tools/video_setup.py snapshot     # 录完以后：把 work 里的库（含「全班提问」归类）复制到 demo/snapshot，供 deploy.sh 发布

端口：班级服务 8766，小胡 9003，助教 9004。对话来自 staging/demo_corpus.jsonl。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
VIDEO = ROOT / "demo" / "video"
WORK = VIDEO / "work"
CORPUS = Path(os.getenv("STUDYVAULT_VIDEO_CORPUS", ROOT / "staging" / "demo_corpus.jsonl"))
SERVER_URL = "http://127.0.0.1:8766"
CLASSMATES = ("wang", "zhou", "wu", "lin")
SERVICES = [("server:app", 8766, {"STUDYVAULT_SERVER_DB": str(WORK / "server.db")}),
            ("app:app", 9004, {"STUDYVAULT_DB": str(WORK / "ta.db"), "STUDYVAULT_PORTAL": "teacher", "STUDYVAULT_DEMO_SLUG": "ta"}),
            ("app:app", 9003, {"STUDYVAULT_DB": str(WORK / "hu.db"), "STUDYVAULT_PORTAL": "student", "STUDYVAULT_DEMO_SLUG": "hu"})]


def corpus(owner: str) -> list[dict]:
    rows = [json.loads(line) for line in CORPUS.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r["owner"] == owner]


def epoch(text: str | None) -> float | None:
    return datetime.fromisoformat(text).timestamp() if text else None


def chatgpt_conversation(conv: dict) -> dict:
    """按 ChatGPT 网页导出的格式写一段会话：消息是一棵树，current_node 指向当前显示的最后一条。"""
    root = str(uuid.uuid5(uuid.NAMESPACE_URL, conv["external_id"]))
    mapping = {root: {"id": root, "message": None, "parent": None, "children": []}}
    parent = root
    for i, m in enumerate(conv["messages"]):
        node = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{conv['external_id']}/{i}"))
        role = "user" if m["speaker"] == "user" else "assistant"
        mapping[node] = {"id": node, "parent": parent, "children": [], "message": {
            "id": node, "author": {"role": role, "name": None, "metadata": {}},
            "create_time": epoch(m.get("created_at")), "update_time": None,
            "content": {"content_type": "text", "parts": [m["content"]]},
            "status": "finished_successfully", "end_turn": role == "assistant", "weight": 1.0,
            "metadata": {"model_slug": "gpt-5"} if role == "assistant" else {}, "recipient": "all"}}
        mapping[parent]["children"].append(node)
        parent = node
    created = epoch(conv["started_at"])
    updated = epoch(conv["messages"][-1].get("created_at")) or created
    cid = str(uuid.uuid5(uuid.NAMESPACE_DNS, conv["external_id"]))
    return {"title": conv["title"], "create_time": created, "update_time": updated, "mapping": mapping,
            "moderation_results": [], "current_node": parent, "plugin_ids": None, "conversation_id": cid, "id": cid,
            "default_model_slug": "gpt-5", "is_archived": False}


def export() -> Path:
    convs = sorted(corpus("hu"), key=lambda c: c["started_at"], reverse=True)
    if not convs:
        raise SystemExit("语料里没有小胡的对话")
    VIDEO.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(convs[0]["started_at"]).strftime("%Y-%m-%d-%H-%M-%S")
    target = VIDEO / f"chatgpt-export-{stamp}.zip"
    for old in VIDEO.glob("chatgpt-export-*.zip"):
        old.unlink()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("conversations.json", json.dumps([chatgpt_conversation(c) for c in convs], ensure_ascii=False))
        archive.writestr("message_feedback.json", "[]")
        archive.writestr("shared_conversations.json", "[]")
    print(f"{target}  {len(convs)} 段会话")
    return target


def serve() -> None:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    roles = json.dumps([{"slug": "ta", "name": "助教"}, {"slug": "hu", "name": "小胡"}], ensure_ascii=False)
    children = []
    try:
        for module, port, env in SERVICES:
            children.append(subprocess.Popen(
                [sys.executable, "-m", "uvicorn", module, "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
                cwd=ROOT, env={**os.environ, "STUDYVAULT_SERVER_URL": SERVER_URL, "STUDYVAULT_DEMO_ROLES": roles, **env}))
        print("班级服务 8766，助教 http://127.0.0.1:9004，小胡 http://127.0.0.1:9003", flush=True)
        while all(c.poll() is None for c in children):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for c in children:
            c.terminate()


def classmates(use_llm: bool) -> None:
    server_db = WORK / "server.db"
    with sqlite3.connect(server_db) as conn:
        row = conn.execute("SELECT invite_code FROM class_group ORDER BY group_id DESC LIMIT 1").fetchone()
    if not row:
        raise SystemExit("还没有班级：先在助教页面新建班级")
    from seed_demo import ALIAS, Demo
    (ROOT / "demo" / ".analysis_cache").mkdir(parents=True, exist_ok=True)
    # 同学的库留在 work 里，notices 那一步还要用
    demo = Demo(WORK, use_llm, ROOT / "demo" / ".analysis_cache", kept=CLASSMATES, in_process_server=False)
    demo.report = {}
    for who in CLASSMATES:
        convs = corpus(who)
        if not convs:
            continue
        demo.ok(demo.as_(who).post("/api/group/join", json={"invite_code": row[0], "alias": ALIAS[who], "server_url": SERVER_URL}))
        demo.import_and_analyze(who, convs)
        demo.confirm_and_review(who)
        demo.upload(who)
        print(f"{ALIAS[who]}：{len(convs)} 段会话，已上传", flush=True)
    shutil.rmtree(demo.tmp, ignore_errors=True)


def notices() -> None:
    """同学们各自处理助教刚发的下发，走的是自己本机的接口，回执由班级服务记下。"""
    from seed_demo import ALIAS, Demo
    demo = Demo(WORK, False, ROOT / "demo" / ".analysis_cache", kept=CLASSMATES, in_process_server=False)
    plan = {"wang": ("erratum", "supplement"), "lin": ("erratum",), "zhou": ()}   # 小周只打开看了，小吴没看
    for who, todo in plan.items():
        client = demo.as_(who)
        for n in demo.ok(client.get("/api/group/notices"))["items"]:
            key = n["notice_key"]
            preview = demo.ok(client.post(f"/api/group/notices/{key}/preview"))   # 打开即记为已查看
            if n["kind"] not in todo or (n["kind"] == "erratum" and not preview["matches"]):
                print(f"{ALIAS[who]}：看了{n['kind']}", flush=True)
                continue
            changed = demo.ok(client.post(f"/api/group/notices/{key}/apply", json={}))["changed"]
            print(f"{ALIAS[who]}：应用{n['kind']}，改了 {changed} 张", flush=True)
    shutil.rmtree(demo.tmp, ignore_errors=True)


def snapshot() -> None:
    """录完以后的状态就是公网演示的初始数据。用 SQLite 的备份接口复制，serve 还开着也不会抄到半截。"""
    target = ROOT / "demo" / "snapshot"
    target.mkdir(parents=True, exist_ok=True)
    for old in [*target.glob("*.db"), *target.glob("*.questions.json")]:
        old.unlink()
    for name in ("server", "ta", "hu", "wang"):
        with sqlite3.connect(WORK / f"{name}.db") as src, sqlite3.connect(target / f"{name}.db") as dst:
            src.backup(dst)
    for extra in WORK.glob("*.questions.json"):
        shutil.copy2(extra, target / extra.name)
    print(f"{target}：", " ".join(sorted(p.name for p in target.iterdir())))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["export", "serve", "classmates", "notices", "snapshot"])
    parser.add_argument("--rules", action="store_true", help="同学的会话用规则分析，不调模型")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "tools"))
    {"export": export, "serve": serve, "classmates": lambda: classmates(not args.rules),
     "notices": notices, "snapshot": snapshot}[args.step]()


if __name__ == "__main__":
    main()
