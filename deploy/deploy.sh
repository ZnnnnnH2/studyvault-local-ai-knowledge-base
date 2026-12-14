#!/usr/bin/env bash
# 把当前提交和合成演示库发布到演示服务器。只发 git 里跟踪的文件（git archive），本机的
# studyvault.db、.env.local、私有备份都不会上传。
#
#   deploy/deploy.sh aliyun-bj            # 发布当前 HEAD
#   DEMO_PASSWORD=... deploy/deploy.sh aliyun-bj   # 顺便设置/更换访问口令（用户名 demo）
#
# 服务器上：/opt/studyvault/releases/<提交号>/ 是代码，current 指向在用的版本，
# snapshot/ 是初始演示库，work/ 是正在被访客修改的副本，env 里放 DEEPSEEK_API_KEY。
set -euo pipefail
HOST=${1:?用法：deploy/deploy.sh <ssh 主机名>}
cd "$(dirname "$0")/.."
REV=$(git rev-parse --short HEAD)
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "工作区有未提交的改动，先提交再发布"; exit 1; }
for f in server ta wang hu; do [ -f "demo/snapshot/$f.db" ] || { echo "缺 demo/snapshot/$f.db：先运行 tools/video_setup.py snapshot"; exit 1; }; done

TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
git archive --format=tar.gz -o "$TMP/app.tar.gz" HEAD
(cd demo/snapshot && tar -czf "$TMP/snapshot.tar.gz" server.db ta.db wang.db hu.db $(ls *.questions.json 2>/dev/null))
scp -q "$TMP/app.tar.gz" "$TMP/snapshot.tar.gz" "$HOST:/tmp/"
# 大模型配置从本机 .env.local 同步到服务器 /opt/studyvault/env（支持 STEP 5 / STUDYVAULT_LLM_* / DEEPSEEK）。
if [ -f .env.local ]; then
  grep -E '^(STUDYVAULT_LLM_|STEP_|step_|DEEPSEEK_API_KEY=)' .env.local | \
    ssh "$HOST" 'mkdir -p /opt/studyvault && umask 077 && cat > /opt/studyvault/env'
fi

ssh "$HOST" REV="$REV" DEMO_PASSWORD="${DEMO_PASSWORD:-}" 'bash -s' <<'REMOTE'
set -euo pipefail
BASE=/opt/studyvault; UV=/opt/uv/uv
mkdir -p $BASE/releases/$REV $BASE/snapshot $BASE/work
tar -xzf /tmp/app.tar.gz -C $BASE/releases/$REV
rm -f $BASE/snapshot/*.db $BASE/snapshot/*.questions.json && tar -xzf /tmp/snapshot.tar.gz -C $BASE/snapshot
rm -f /tmp/app.tar.gz /tmp/snapshot.tar.gz
cd $BASE/releases/$REV
UV_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ UV_PYTHON_PREFERENCE=only-managed $UV sync --frozen --no-dev -q
ln -sfn $BASE/releases/$REV $BASE/current
touch $BASE/env && chmod 600 $BASE/env

cat > /etc/systemd/system/studyvault-demo.service <<UNIT
[Unit]
Description=StudyVault public demo (class server + three local apps)
After=network-online.target

[Service]
WorkingDirectory=$BASE/current
EnvironmentFile=$BASE/env
Environment=STUDYVAULT_DEMO_SNAPSHOT=$BASE/snapshot
Environment=STUDYVAULT_DEMO_WORK=$BASE/work
Environment=TZ=Asia/Shanghai
ExecStart=$BASE/current/.venv/bin/python deploy/run_demo.py
Restart=always
RestartSec=3
MemoryMax=900M

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q studyvault-demo
systemctl restart studyvault-demo

mkdir -p $BASE/nginx/site
cp deploy/nginx.conf $BASE/nginx/studyvault.conf
cp deploy/demo_index.html $BASE/nginx/site/index.html
if [ -n "$DEMO_PASSWORD" ]; then
  printf 'demo:%s\n' "$(openssl passwd -apr1 "$DEMO_PASSWORD")" > $BASE/nginx/studyvault.htpasswd
fi
[ -f $BASE/nginx/studyvault.htpasswd ] || { echo "还没有访问口令：带 DEMO_PASSWORD=... 再运行一次"; exit 1; }
docker rm -f studyvault-proxy >/dev/null 2>&1 || true
docker run -d --name studyvault-proxy --restart unless-stopped --network host \
  -v $BASE/nginx/studyvault.conf:/etc/nginx/conf.d/default.conf:ro \
  -v $BASE/nginx/studyvault.htpasswd:/etc/nginx/studyvault.htpasswd:ro \
  -v $BASE/nginx/site:/usr/share/nginx/studyvault:ro \
  nginx:stable-alpine >/dev/null
# Keep the three newest releases.
ls -1dt $BASE/releases/* | tail -n +4 | xargs -r rm -rf
for i in $(seq 1 60); do curl -s -o /dev/null http://127.0.0.1:9004/ && break; sleep 1; done
curl -s -o /dev/null -w "本机自检 8765：%{http_code}\n" -u "demo:${DEMO_PASSWORD:-x}" http://127.0.0.1:8765/__demo/
REMOTE
echo "已发布 $REV"
