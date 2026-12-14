"""公网演示：一台机器上跑班级服务和三个人（两个学生加助教）的本机程序，可以一键或定时恢复到初始演示数据。

    班级服务  127.0.0.1:8766   server.db
    小王      127.0.0.1:9002   wang.db
    小胡      127.0.0.1:9003   hu.db
    助教      127.0.0.1:9004   ta.db（旁边的 ta.questions.json 是「全班提问」上次的归类）
    重置      127.0.0.1:9009   POST /reset

演示库只用合成数据：tools/video_setup.py snapshot（演示视频录完时的状态）或 tools/seed_demo.py。启动时从 SNAPSHOT 目录复制到 WORK 目录，
重置就是停掉全部服务、重新复制、再启动。对外只由 nginx（口令 + 按身份 cookie 转发）暴露。

    STUDYVAULT_DEMO_SNAPSHOT=/opt/studyvault/snapshot STUDYVAULT_DEMO_WORK=/opt/studyvault/work \\
        uv run python deploy/run_demo.py
"""
from __future__ import annotations

import json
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
SNAPSHOT = Path(os.environ.get("STUDYVAULT_DEMO_SNAPSHOT", ROOT / "demo" / "snapshot"))
WORK = Path(os.environ.get("STUDYVAULT_DEMO_WORK", ROOT / "demo" / "work"))
RESET_HOUR = int(os.environ.get("STUDYVAULT_DEMO_RESET_HOUR", "4"))   # every night, Asia/Shanghai
# (显示名, cookie 和数据库文件名, 端口, 身份)
ROLES = [
    ("助教", "ta", 9004, "teacher"),
    ("小胡", "hu", 9003, "student"),
    ("小王", "wang", 9002, "student"),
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
    for old in [*WORK.glob("*.db*"), *WORK.glob("*.questions.json")]:
        old.unlink()
    for name in ["server.db", *(f"{slug}.db" for _, slug, *_ in ROLES)]:
        shutil.copy2(SNAPSHOT / name, WORK / name)
    for extra in SNAPSHOT.glob("*.questions.json"):
        shutil.copy2(extra, WORK / extra.name)
    server_url = f"http://127.0.0.1:{GROUP_PORT}"
    children.append(spawn("server:app", GROUP_PORT, {"STUDYVAULT_SERVER_DB": str(WORK / "server.db")}))
    wait_ready(GROUP_PORT)
    roles = json.dumps([{"slug": slug, "name": name} for name, slug, *_ in ROLES], ensure_ascii=False)
    for name, slug, port, portal in ROLES:
        children.append(spawn("app:app", port, {
            "STUDYVAULT_DB": str(WORK / f"{slug}.db"),
            "STUDYVAULT_SERVER_URL": server_url,
            "STUDYVAULT_PORTAL": portal,
            "STUDYVAULT_DEMO_ROLES": roles,
            "STUDYVAULT_DEMO_SLUG": slug,
        }))
    for _, _, port, _ in ROLES:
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
