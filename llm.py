"""大模型调用：读密钥配置、发请求、从回复里取 JSON。导入分析、勘误草稿和 Text2SQL 共用。

密钥放在 .env.local（不进仓库）。优先级：STUDYVAULT_LLM_* > STEP（step_key/step_url/step_model）> DeepSeek。
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent


def _load_env_local() -> None:
    for name in (".env.local", ".env"):
        path = BASE_DIR / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env_local()


def config() -> dict[str, Any]:
    explicit = os.getenv("STUDYVAULT_LLM_API_KEY")
    step = os.getenv("STEP_API_KEY") or os.getenv("step_key")
    if explicit:
        key = explicit
        base = os.getenv("STUDYVAULT_LLM_BASE_URL", "https://api.deepseek.com")
        model = os.getenv("STUDYVAULT_LLM_MODEL", "deepseek-chat")
    elif step:
        key = step
        base = os.getenv("STUDYVAULT_LLM_BASE_URL") or os.getenv("STEP_BASE_URL") or os.getenv("step_url") or "https://co.air-outer.com/v1"
        model = os.getenv("STUDYVAULT_LLM_MODEL") or os.getenv("STEP_MODEL") or os.getenv("step_model") or "step-5"
    else:
        key = os.getenv("DEEPSEEK_API_KEY", "")
        base = os.getenv("STUDYVAULT_LLM_BASE_URL", "https://api.deepseek.com")
        model = os.getenv("STUDYVAULT_LLM_MODEL", "deepseek-chat")
    return {"api_key": key, "base_url": base.rstrip("/"), "model": model,
            "timeout": int(os.getenv("STUDYVAULT_LLM_TIMEOUT", "180")),
            "samples": int(os.getenv("STUDYVAULT_T2S_SAMPLES", "5"))}


def enabled() -> bool:
    return bool(config()["api_key"])


def chat(messages: list[dict[str, str]], cfg: dict[str, Any] | None = None, temperature: float = 0.0) -> str:
    """流式请求，逐块读完再拼起来。

    推理模型先思考很久才出第一个字，非流式请求在这段时间里没有任何数据，
    中间的代理会把连接掐掉；流式请求一直有心跳，timeout 也只管两次数据之间的间隔。
    """
    cfg = cfg or config()
    payload = {"model": cfg["model"], "messages": messages, "temperature": temperature, "stream": True}
    request = urllib.request.Request(
        f"{cfg['base_url']}/chat/completions", data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json",
                 "Accept": "text/event-stream", "User-Agent": "StudyVault/2.0"})
    parts: list[str] = []
    with urllib.request.urlopen(request, timeout=int(cfg.get("timeout", 180))) as response:
        for raw in response:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                delta = json.loads(data)["choices"][0].get("delta") or {}
            except (ValueError, KeyError, IndexError):
                continue
            if delta.get("content"):
                parts.append(delta["content"])
    return "".join(parts).strip()


def extract_json(text: str) -> Any:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    match = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
    return json.loads(match.group(1) if match else text)
