"""Capture the README screenshot of the home page (错题本) from the bundled synthetic demo.

Builds a throwaway database exactly like ``app.py --demo``, runs the import checkup so the
inbox shows what a fresh import looks like, serves it on a free local port and saves the first
screen to ``docs/readme-home.png``. Never touches studyvault.db.

    uv run --group dev python tools/capture_home.py
    CHROME_PATH=/usr/bin/google-chrome uv run --group dev python tools/capture_home.py

The GitHub workflow ``.github/workflows/readme-screenshot.yml`` runs this after every push to
main that changes the UI, so the README always shows the current home page.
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
WORK = Path(tempfile.mkdtemp(prefix="studyvault-shot-"))
os.environ["STUDYVAULT_DB"] = str(WORK / "demo.db")   # set before app is imported
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

import app  # noqa: E402
import mistake_detect  # noqa: E402


def browser_options() -> dict:
    """CHROME_PATH wins; then a Chrome/Chromium on PATH; then Edge (the project's Windows default)."""
    path = os.getenv("CHROME_PATH") or next(filter(None, map(shutil.which, ["google-chrome", "chromium", "chromium-browser"])), None)
    return {"executable_path": path} if path else {"channel": "msedge"}


def build() -> None:
    app.restore_bundled()
    app.seed_demo_activity()
    with app.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        mistake_detect.scan(db, app.DEMO_USER_ID)


async def shoot(url: str, output: Path, width: int, height: int, scale: float) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**browser_options())
        page = await browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale,
                                      color_scheme="light", locale="zh-CN", timezone_id="Asia/Shanghai")
        await page.goto(url + "/#mistakes", wait_until="networkidle")
        await page.wait_for_function("window.studyReady === true")
        await page.wait_for_selector("#eb-groups .eb-group")
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(output))
        await browser.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--scale", type=float, default=1.5)
    args = parser.parse_args()
    try:
        build()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app.app, log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        deadline = time.monotonic() + 15
        while not server.started:
            if not worker.is_alive() or time.monotonic() > deadline:
                raise SystemExit("本地服务没有启动")
            time.sleep(.05)
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            asyncio.run(shoot(f"http://127.0.0.1:{sock.getsockname()[1]}", args.output, args.width, args.height, args.scale))
        finally:
            server.should_exit = True
            worker.join(10)
            sock.close()
        print(f"wrote {args.output.relative_to(ROOT) if args.output.is_relative_to(ROOT) else args.output}")
    finally:
        shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    main()
