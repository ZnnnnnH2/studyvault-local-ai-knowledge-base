# 公网演示部署

一台服务器上运行：

- 一个班级服务（`server.py`）；
- 四个人的本机程序（`app.py`）：小张、小王、小胡三个学生和助教，各用一个数据库；
- 一个 nginx 入口。

nginx 负责三件事：口令检查，让访客选择身份，再按身份 cookie 转发到对应的进程。对外只开一个端口 8765。所有数据都是 `tools/seed_demo.py` 用 `staging/demo_corpus.jsonl` 里的合成对话生成的。小张的库是空的，用来演示从导入开始；小林、小周、小吴只在班级里出现（有上传和回执），没有自己的入口。

```
访客 ──8765──▶ nginx（口令，cookie sv_role）──▶ 127.0.0.1:9001 小张
                                               ├▶ 127.0.0.1:9002 小王
                                               ├▶ 127.0.0.1:9003 小胡
                                               └▶ 127.0.0.1:9004 助教 ──▶ 127.0.0.1:8766 班级服务
                /__demo/        选身份页
                /__demo/reset   恢复初始数据（POST）──▶ 127.0.0.1:9009 deploy/run_demo.py
```

`deploy/run_demo.py` 管理这六个进程，具体是：

- 启动时把 `snapshot/` 里的初始库复制到 `work/`；
- 每天 4 点（Asia/Shanghai）自动恢复一次，选身份页上也可以手动恢复；
- 任何一个服务退出就整体重启。

## 发布

```bash
uv run python tools/seed_demo.py                                  # 先生成演示库 demo/snapshot/
DEMO_PASSWORD='临时口令' deploy/deploy.sh aliyun-bj                # 第一次要带口令，用户名是 demo
deploy/deploy.sh aliyun-bj                                         # 之后更新代码
```

`deploy.sh` 用 `git archive` 打包当前提交，所以只会上传 git 里跟踪的文件。本机的 `studyvault.db`、`.env.local` 和私有备份都不会上传。

DeepSeek / STEP 5 大模型配置会从本机 `.env.local` 同步到服务器的 `/opt/studyvault/env`（权限 600，支持 `STUDYVAULT_LLM_*`、`STEP_*`、`DEEPSEEK_API_KEY`）。

服务器上的布局：

- `/opt/studyvault/current`：代码；
- `snapshot/`：初始演示库；
- `work/`：访客正在用的库；
- systemd 服务 `studyvault-demo`；
- docker 容器 `studyvault-proxy`。

## 注意

- 演示版所有访客共用同一份数据。答辩前先在选身份页点“恢复初始演示数据”。
- 口令走的是 HTTP，不是 HTTPS。请用临时口令，不要和其他账号共用。
- 阿里云安全组要放行入方向 TCP 8765。
