"""小组演示用的【合成】同学对话：三位虚构同学就同几个数据库难点各自问 AI。

主演示库（generate_demo_corpus.py 的 90 段）是“我”的学期记录。小组功能需要看到：
不同的人用自己的话问同一个难点；AI 把同一个错误说法讲给好几个人，有人当场指出，有人没发现。
这里沿用原生成器的提示词、推理模型核查和修复流程，只多两样东西：

- 同学的说话风格（persona），让问法真的不一样；
- 新场景 ``unnoticed``：AI 说了错误说法，学生没发现，对话就这么结束。体检规则找不到这种错，
  要靠小组里别人发现之后“回查”。

同学名字、对话内容全部虚构。输出 ``staging/classmates_corpus_raw.jsonl``，
由 ``tools/seed_group_demo.py`` 组装成三个同学的个人库和一个小组。

    uv run python staging/generate_classmates_corpus.py            # 生成缺的，再核查
    uv run python staging/generate_classmates_corpus.py --verify   # 只核查/修复
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import text2sql  # noqa: E402

_spec = importlib.util.spec_from_file_location("generate_demo_corpus", ROOT / "staging" / "generate_demo_corpus.py")
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)

RAW = ROOT / "staging" / "classmates_corpus_raw.jsonl"

CLASSMATES = {
    "小林": "说话很短，常常直接把作业题原文贴过来；对课本记得比较牢，觉得 AI 和课本不一致时会直接说“课本上不是这么写的”。",
    "小周": "爱刨根问底，一句话里常带两三个“为什么”；喜欢自己举个小例子验证；理解得慢，常常最后还差一点没想通。",
    "小吴": "比较信任 AI 的回答，很少质疑；提问礼貌，喜欢让 AI 给个总结或口诀方便记；看完回答通常说“懂了，谢谢”就结束。",
}

UNNOTICED = ("AI 在第一次回答里明确说出了下面这个【错误说法】（要像真的这么认为一样自然地说出来，不要暗示它是错的）。"
             "学生没有发现这个错误，接受了这个说法，接着问一个别的小细节或让 AI 总结，最后道谢结束。"
             "AI 后面的回答也不要纠正这个错误，也不要和它矛盾。除了这个错误，其他内容都要正确。")

# (同学, 话题, 场景)。话题与错误说法取自主演示语料的大纲，所以和“我”的库落在同一知识点上。
PLAN = [
    ("小林", "WHERE 和 HAVING 的区别与执行顺序", "error"),
    ("小周", "WHERE 和 HAVING 的区别与执行顺序", "error"),
    ("小吴", "WHERE 和 HAVING 的区别与执行顺序", "unnoticed"),
    ("小周", "隔离级别和幻读", "error"),
    ("小吴", "隔离级别和幻读", "unnoticed"),
    ("小林", "两阶段锁协议和死锁", "error"),
    ("小吴", "两阶段锁协议和死锁", "unnoticed"),
    ("小林", "3NF 和 BCNF 的区别", "error"),
    ("小吴", "3NF 和 BCNF 的区别", "unnoticed"),
    ("小周", "复合索引的最左前缀原则", "error"),
    ("小周", "NOT IN 遇到 NULL 为什么查不出结果", "error"),
    ("小林", "除运算到底在求什么：选了全部课程的学生", "confused"),
    ("小周", "除运算到底在求什么：选了全部课程的学生", "confused"),
    ("小吴", "除运算到底在求什么：选了全部课程的学生", "confused"),
    ("小周", "怎么用前驱图判断冲突可串行化", "confused"),
    ("小吴", "怎么用前驱图判断冲突可串行化", "confused"),
    ("小林", "系统崩溃后哪些事务 UNDO、哪些 REDO", "confused"),
    ("小吴", "系统崩溃后哪些事务 UNDO、哪些 REDO", "confused"),
    ("小周", "给定函数依赖怎么求候选码", "confused"),
    ("小林", "自然连接和等值连接的区别", "concept"),
    ("小吴", "为什么数据库索引用 B+ 树而不是 B 树", "confused"),
]


def plan() -> list[dict]:
    topics = {s["topic"]: s for s in base.specs()}
    rows = []
    for index, (member, topic, kind) in enumerate(PLAN, start=1):
        spec = topics[topic]
        error = spec["error"] if kind in {"error", "unnoticed"} else None
        if kind in {"error", "unnoticed"} and not error:
            raise SystemExit(f"{topic} 在大纲里没有错误说法")
        rows.append({**spec, "id": f"cm-{index:03}", "member": member, "kind": kind, "error": error, "base_id": spec["id"]})
    return rows


def prompt_for(spec: dict) -> str:
    rule = UNNOTICED if spec["kind"] == "unnoticed" else base.KIND_RULES[spec["kind"]]
    error_line = f"【错误说法】{spec['error']}\n" if spec["error"] else ""
    text = base.PROMPT.format(course=spec["course"], point=spec["point"], topic=spec["topic"], rule=rule, error_line=error_line)
    return text.replace("要求：\n", f"学生的说话方式：{CLASSMATES[spec['member']]}\n\n要求：\n", 1)


def check(spec: dict, data: dict) -> None:
    probe = {**spec, "kind": "error" if spec["kind"] == "unnoticed" else spec["kind"]}
    base.check(probe, data)
    if spec["kind"] == "unnoticed":
        later = " ".join(m["content"] for m in data["messages"][data["wrong_seq"]:] if m["speaker"] == "user")
        assert not base_pushback(later), "学生不应质疑"


def base_pushback(text: str) -> bool:
    import mistake_detect
    return bool(mistake_detect.PUSHBACK.search(mistake_detect.plain(text, 600)))


def call(spec: dict, config: dict) -> dict:
    import urllib.request
    payload = {"model": config["model"], "messages": [{"role": "user", "content": prompt_for(spec)}], "temperature": 0.95,
               "response_format": {"type": "json_object"}, "stream": False}
    last = None
    for _ in range(4):
        request = urllib.request.Request(f"{config['base_url']}/chat/completions", data=json.dumps(payload).encode("utf-8"),
                                         headers={"Authorization": f"Bearer {config['api_key']}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=240) as response:
                body = json.loads(response.read().decode("utf-8"))
            data = json.loads(body["choices"][0]["message"]["content"])
            check(spec, data)
            return {"id": spec["id"], "member": spec["member"], "base_id": spec["base_id"], "kind": spec["kind"], **data}
        except Exception as exc:  # noqa: BLE001 - retried, then reported
            last = exc
    raise RuntimeError(f"{spec['id']} {spec['topic']}: {last}")


def planted_note(spec: dict, data: dict) -> str:
    if not spec["error"]:
        return ""
    after = "学生随后纠正了它" if spec["kind"] == "error" else "学生没有发现，后面也没有纠正"
    return f"注意：第 {data['wrong_seq']} 条 assistant 消息里故意说了这个错误：「{spec['error']}」，{after}。这一处不算问题。"


def verify(spec: dict, data: dict, config: dict) -> list[str]:
    dialogue = "\n\n".join(f"[{i}] {m['speaker']}: {m['content']}" for i, m in enumerate(data["messages"], 1))
    verdict = text2sql._extract_json(base.reasoner(base.VERIFY_PROMPT.format(
        course=spec["course"], topic=spec["topic"], planted=planted_note(spec, data), dialogue=dialogue), config))
    return [] if verdict.get("ok") and not verdict.get("problems") else [str(p) for p in verdict.get("problems") or ["未通过核查"]]


def repair(spec: dict, data: dict, problems: list[str], config: dict) -> dict:
    body = {k: v for k, v in data.items() if k not in {"id", "member", "base_id", "kind", "verified"}}
    keep = f"（{planted_note(spec, data)}必须保留。）" if spec["error"] else ""
    try:
        fixed = text2sql._extract_json(base.reasoner(base.REPAIR_PROMPT.format(
            problems="\n".join(problems), planted=keep, data=json.dumps(body, ensure_ascii=False)), config))
        check(spec, fixed)
        return {"id": spec["id"], "member": spec["member"], "base_id": spec["base_id"], "kind": spec["kind"], **fixed}
    except Exception:  # noqa: BLE001
        return call(spec, config)


def load() -> dict[str, dict]:
    if not RAW.exists():
        return {}
    return {row["id"]: row for row in map(json.loads, RAW.read_text(encoding="utf-8").splitlines()) if row}


def save(rows: dict[str, dict]) -> None:
    RAW.write_text("".join(json.dumps(rows[s["id"]], ensure_ascii=False) + "\n" for s in plan() if s["id"] in rows), encoding="utf-8")


def generate(config: dict) -> None:
    rows = load()
    todo = [s for s in plan() if s["id"] not in rows]
    with ThreadPoolExecutor(max_workers=32) as pool:
        for spec, future in [(s, pool.submit(call, s, config)) for s in todo]:
            try:
                rows[spec["id"]] = future.result()
                print("ok", spec["id"], spec["member"], spec["topic"], flush=True)
            except Exception as exc:  # noqa: BLE001
                print("FAILED", exc, flush=True)
    save(rows)


def verify_all(config: dict, rounds: int = 4) -> None:
    specs = {s["id"]: s for s in plan()}
    for round_no in range(1, rounds + 1):
        rows = load()
        todo = [k for k, row in rows.items() if not row.get("verified")]
        if not todo:
            break
        print(f"核查第 {round_no} 轮：{len(todo)} 段", flush=True)
        with ThreadPoolExecutor(max_workers=32) as pool:
            verdicts = {k: pool.submit(verify, specs[k], rows[k], config) for k in todo}
            fixes = {}
            for key, future in verdicts.items():
                try:
                    problems = future.result()
                except Exception as exc:  # noqa: BLE001 - network hiccup: try again next round
                    print("verify failed", key, exc, flush=True)
                    continue
                if problems:
                    print("问题", key, problems[:2], flush=True)
                    fixes[key] = pool.submit(repair, specs[key], rows[key], problems, config)
                else:
                    rows[key]["verified"] = True
            for key, future in fixes.items():
                try:
                    rows[key] = future.result()
                except Exception as exc:  # noqa: BLE001
                    print("repair failed", key, exc, flush=True)
        save(rows)
    rows = load()
    print(json.dumps({"total": len(plan()), "generated": len(rows), "verified": sum(bool(r.get("verified")) for r in rows.values())},
                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true", help="只核查和修复已生成的对话")
    args = parser.parse_args()
    config = text2sql.llm_config()
    if not config["api_key"]:
        raise SystemExit("需要 DEEPSEEK_API_KEY（.env.local）")
    if not args.verify:
        generate(config)
    verify_all(config)
