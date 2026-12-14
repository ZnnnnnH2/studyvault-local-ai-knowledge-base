"""README 首页截图（docs/readme-home.png）：用合成演示语料现生成一套演示库，截小胡的「卡片」页。

全程在临时目录里做，不碰 data/ 和 demo/：tools/seed_demo.py --rules 的流程（不调模型），
班级服务放在同一进程里，学生端起在本机随机端口上，用 Playwright 截第一屏。

    uv run --group dev python tools/capture_home.py
    CHROME_PATH=/usr/bin/google-chrome uv run --group dev python tools/capture_home.py

.github/workflows/readme-screenshot.yml 在界面改动推到 main 后运行它，让 README 的截图跟着界面走。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "docs" / "readme-home.png"
STUDENT = "hu"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))


def browser_options() -> dict:
    """CHROME_PATH 优先；其次 PATH 上的 Chrome/Chromium；都没有就用 Edge（Windows 上的默认）。"""
    path = os.getenv("CHROME_PATH") or next(filter(None, map(shutil.which, ["google-chrome", "chromium", "chromium-browser"])), None)
    return {"executable_path": path} if path else {"channel": "msedge"}


def build(work: Path) -> None:
    import seed_demo
    demo = seed_demo.Demo(work, use_llm=False, cache=work / "cache")
    (work / "cache").mkdir(parents=True, exist_ok=True)
    demo.run(ROOT / "staging" / "demo_corpus.jsonl")
    demo.as_(STUDENT)          # 截图时的学生端库；班级服务仍在进程内（group.transport 已替换）


async def shoot(url: str, output: Path, width: int, height: int, scale: float) -> None:
    from playwright.async_api import async_playwright
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**browser_options())
        page = await browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale,
                                      color_scheme="light", locale="zh-CN", timezone_id="Asia/Shanghai")
        await page.goto(url + "/#cards", wait_until="networkidle")
        await page.wait_for_timeout(800)
        await page.screenshot(path=str(output))
        await browser.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--scale", type=float, default=1.5)
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="studyvault-shot-"))
    try:
        build(work)
        import uvicorn
        import app
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app.app, log_level="error"))
        threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True).start()
        deadline = time.monotonic() + 15
        while not server.started:
            if time.monotonic() > deadline:
                raise SystemExit("学生端 15 秒内没有起来")
            time.sleep(0.1)
        host, port = sock.getsockname()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        asyncio.run(shoot(f"http://{host}:{port}", args.output, args.width, args.height, args.scale))
        server.should_exit = True
        print(f"已保存 {args.output}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
