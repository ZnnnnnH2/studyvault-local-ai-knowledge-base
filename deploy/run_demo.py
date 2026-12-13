"""公网演示：一台机器上跑一个小组服务和四个人（三个学生加助教）的个人库，可以一键或定时恢复到初始演示数据。

    小组服务  127.0.0.1:8766   demo/group/group.db
    小张      127.0.0.1:9001   me.db      闭卷验证、错题本
    小王      127.0.0.1:9002   wang.db    提交勘误
    小胡      127.0.0.1:9003   hu.db      回扫勘误、修订
    助教      127.0.0.1:9004   ta.db      学情简报、确认勘误
    重置      127.0.0.1:9009   POST /reset

演示库只用 tools/seed_group_demo.py 生成的合成数据。启动时从 SNAPSHOT 目录复制到 WORK 目录，
重置就是停掉全部服务、重新复制、再启动。对外只由 nginx（口令 + 按身份 cookie 转发）暴露。

    STUDYVAULT_DEMO_SNAPSHOT=/opt/studyvault/snapshot STUDYVAULT_DEMO_WORK=/opt/studyvault/work \\
        uv run python deploy/run_demo.py
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = Path(os.environ.get("STUDYVAULT_DEMO_SNAPSHOT", ROOT / "demo" / "group"))
WORK = Path(os.environ.get("STUDYVAULT_DEMO_WORK", ROOT / "demo" / "work"))
RESET_HOUR = int(os.environ.get("STUDYVAULT_DEMO_RESET_HOUR", "4"))   # every night, Asia/Shanghai
ROLES = [
    ("小张", "me", 9001, "zhang", "student"),
    ("小王", "wang", 9002, "wang", "student"),
    ("小胡", "hu", 9003, "hu", "student"),
    ("助教", "ta", 9004, "ta", "teacher"),
]
GROUP_PORT = 8766

lock = threading.Lock()
children: list[subprocess.Popen] = []
last_reset = None


def spawn(module: str, port: int, env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "uvicorn", module, "--host", "127.0.0.1", "--port", str(port),
                             "--log-level", "warning"], cwd=ROOT, env={**os.environ, **env})


def wait_ready(port: int, timeout: float = 60) -> None:
    import socket
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(.3)
    raise RuntimeError(f"端口 {port} 没有启动")


def stop() -> None:
    for child in children:
        child.terminate()
    for child in children:
        try:
            child.wait(10)
        except subprocess.TimeoutExpired:
            child.kill()
    children.clear()


def start() -> None:
    global last_reset
    WORK.mkdir(parents=True, exist_ok=True)
    for old in WORK.glob("*.db*"):
        old.unlink()
    for name in ["group.db", *(f"{slug}.db" for _, slug, *_ in ROLES)]:
        shutil.copy2(SNAPSHOT / name, WORK / name)
    group_url = f"http://127.0.0.1:{GROUP_PORT}"
    children.append(spawn("group_server:app", GROUP_PORT, {"STUDYVAULT_GROUP_DB": str(WORK / "group.db")}))
    wait_ready(GROUP_PORT)
    for alias, slug, port, cookie_slug, portal in ROLES:
        children.append(spawn("app:app", port, {
            "STUDYVAULT_DB": str(WORK / f"{slug}.db"),
            "STUDYVAULT_GROUP_URL": group_url,
            "STUDYVAULT_DEMO_ROLE": alias,
            "STUDYVAULT_DEMO_SLUG": cookie_slug,
            "STUDYVAULT_DEMO_PORTAL": portal,
        }))
    for _, _, port, *_ in ROLES:
        wait_ready(port)
    last_reset = datetime.now(ZoneInfo("Asia/Shanghai"))
    print(f"[{last_reset:%F %T}] 演示数据已就绪", flush=True)


def reset() -> None:
    with lock:
        stop()
        start()


class Admin(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/reset":
            self.send_error(404)
            return
        reset()
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()

    def do_GET(self):
        body = f'{{"last_reset": "{last_reset:%Y-%m-%d %H:%M}"}}'.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def nightly() -> None:
    while True:
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        target = now.replace(hour=RESET_HOUR, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        time.sleep((target - now).total_seconds())
        reset()


def watchdog() -> None:
    """Restart everything if one of the services dies."""
    while True:
        time.sleep(15)
        with lock:
            if any(child.poll() is not None for child in children):
                print("有服务退出，重新启动", flush=True)
                stop()
                start()


def main() -> None:
    start()
    signal.signal(signal.SIGTERM, lambda *_: (stop(), sys.exit(0)))
    threading.Thread(target=nightly, daemon=True).start()
    threading.Thread(target=watchdog, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 9009), Admin).serve_forever()


if __name__ == "__main__":
    main()
