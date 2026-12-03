"""Rebuild a runtime-only StudyVault environment from uv's cache, then export over HTTP."""
import io
import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path


ROOT=Path(__file__).resolve().parents[1]


def exercise(directory):
    env=dict(os.environ,UV_PROJECT_ENVIRONMENT=str(directory/"venv"),UV_LINK_MODE="copy",
             STUDYVAULT_DB=str(directory/"personal.sqlite3"),PYTHONUTF8="1")
    subprocess.run(["uv","sync","--frozen","--offline","--no-dev"],cwd=ROOT,env=env,check=True,capture_output=True)
    scripts=directory/"venv"/("Scripts" if os.name=="nt" else "bin")
    python=str(scripts/("python.exe" if os.name=="nt" else "python"))
    seed="""
from importlib.util import find_spec
import app
assert find_spec('anki') is None and find_spec('httpx') is None
app.init_db()
app.import_parsed({'path':'demo.jsonl','source_id':'offline-fixture','title':'离线学习',
    'started_at':None,'messages':[{'speaker':'user','content':'能在本地使用吗？','created_at':None}]},'Codex')
with app.connect() as db:
    db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'复习','offline')")
    db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(1,1)")
    db.execute("INSERT INTO review_card(owner_id,message_id,question,answer,due_at) VALUES(1,1,'离线安装','可以离线导出。','2099-01-01')")
"""
    subprocess.run([python,"-c",seed],cwd=ROOT,env=env,check=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",0))
        port=probe.getsockname()[1]
    serve="""
import sys, threading, uvicorn
server=uvicorn.Server(uvicorn.Config('app:app',host='127.0.0.1',port=int(sys.argv[1]),log_level='error'))
def shutdown():
    sys.stdin.readline()
    server.should_exit=True
threading.Thread(target=shutdown,daemon=True).start()
server.run()
"""
    server=subprocess.Popen([python,"-c",serve,str(port)],cwd=ROOT,env=env,stdin=subprocess.PIPE,
                            text=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    origin=f"http://127.0.0.1:{port}"
    http=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        for _ in range(120):
            try:
                with http.open(origin+"/api/summary",timeout=1):
                    break
            except urllib.error.URLError:
                if server.poll() is not None:
                    raise RuntimeError("临时服务退出")
                time.sleep(.1)
        else:
            raise TimeoutError("临时服务启动超时")
        def packet(action,**options):
            payload=json.dumps({"anki":True,**options}).encode()
            request=urllib.request.Request(origin+"/api/study-packets/1/"+action,data=payload,headers={"Content-Type":"application/json"})
            with http.open(request,timeout=20) as response:
                return response.read()
        preview=json.loads(packet("preview"))
        assert preview["counts"]["anki_cards"]==1
        with zipfile.ZipFile(io.BytesIO(packet("download",expected=preview["fingerprint"]))) as archive:
            assert archive.testzip() is None and "可以离线导出。" in archive.read("anki/cards.txt").decode()
            assert archive.read("anki/StudyVault.apkg").startswith(b"PK")
    finally:
        try:
            server.communicate(input="stop\n",timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
    with socket.socket() as closed:
        assert closed.connect_ex(("127.0.0.1",port))!=0
    return {"port":port,"port_released":True,"installed_from_cache":True,"official_anki_in_server":False,
            "anki_cards":preview["counts"]["anki_cards"],"contains":["cards.txt","StudyVault.apkg"]}


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="studyvault-offline-install-") as temporary:
        print(json.dumps(exercise(Path(temporary))))
