# StudyVault：AI 问答复习卡与班级勘误

《数据库系统概论》课程大作业（参考选题 2“个人学习空间”）。FastAPI + SQLite。

学生平时在 ChatGPT、DeepSeek 等地方问 AI，问完把聊天记录导出来，导入 StudyVault。STEP 5（一个推理模型；没配密钥时用本机规则）逐段读这些对话，找出学生问了什么、卡在哪、最后是弄懂了、没懂还是 AI 答错了，每条结果做成一张待确认的复习卡：正面是学生自己的提问，背面是 AI 的回答。学生确认后开始复习，每次先自己写答案再翻面，按 SM-2 排下次复习的日子。学生再勾选卡片上传到班级服务，上传的内容包括提问和 AI 的回答，上传前隐去学号、姓名、手机号、邮箱等个人信息，上传前能看到隐去后的全文。老师或助教在班级服务上看各知识点的上传汇总，发现 AI 答错就下发勘误，学生本机里说了这句错话的卡会被改成正确说法（可以撤销）；发现大家都卡住的地方就下发一张补充卡。老师能看到每个学生有没有看过、改了几张卡。

![StudyVault：小胡的「卡片」页](docs/readme-home.png)

<sub>截图是演示学生小胡的「卡片」页，用仓库里的合成演示对话生成。界面有改动并推送到 main 后，GitHub Actions（`.github/workflows/readme-screenshot.yml`）运行 `tools/capture_home.py` 重新截图。</sub>

第一次用请看[系统使用说明](docs/系统使用说明.md)，按学生和老师的操作顺序写，带截图。

## 运行

需要 Python 3.11 或更新版本和 [uv](https://docs.astral.sh/uv/)。一共两个程序：

- `server.py`：班级服务，只有 JSON 接口，存学生上传的卡、老师的下发和回执。全班共用一个。
- `app.py`：本机网页程序，一个人一个进程、一个数据库。学生用它导入、分析、复习、上传；老师用同一个程序，以老师身份启动，它把老师的操作转发给班级服务。

```bash
uv sync

# 1. 班级服务（默认端口 8766，数据库 data/server.db）
uv run uvicorn server:app --host 127.0.0.1 --port 8766

# 2. 学生端（另开一个终端）
STUDYVAULT_DB=data/student.db uv run uvicorn app:app --host 127.0.0.1 --port 8765

# 3. 老师端（再开一个终端；老师要用自己的数据库）
STUDYVAULT_PORTAL=teacher STUDYVAULT_DB=data/teacher.db uv run uvicorn app:app --host 127.0.0.1 --port 8764
```

PowerShell 里把 `STUDYVAULT_DB=... uv run ...` 换成先执行 `$env:STUDYVAULT_DB = "data\student.db"`，再执行 `uv run ...`。

然后打开 http://127.0.0.1:8764 ，老师在「成员」页创建班级，拿到邀请码；学生打开 http://127.0.0.1:8765 ，在「班级」里填邀请码加入。启动时会自动建表，并预置 4 门课和它们的知识点。

| 环境变量 | 作用 | 默认值 |
| --- | --- | --- |
| `STUDYVAULT_DB` | 本机数据库路径 | `data/studyvault.db` |
| `STUDYVAULT_PORTAL` | `student` 或 `teacher` | `student` |
| `STUDYVAULT_SERVER_URL` | 加入或创建班级时默认填的班级服务地址 | `http://127.0.0.1:8766` |
| `STUDYVAULT_SERVER_DB` | 班级服务的数据库路径 | `data/server.db` |
| `STUDYVAULT_PRIVATE_TERMS` | 本机脱敏词表（每行一个词，上传和发给模型前一并隐去） | `.private_terms.local` |
| `CODEX_DATA_ROOT` 等 | 「扫描本机」时各工具的会话目录，见 `importers.py` 的 `SOURCE_ROOTS` | `~/.codex`、`~/.claude` 等 |

一台电脑上的一个数据库只能加入一个班级，所以同一台电脑上同时当老师和学生，要像上面那样分开数据库和端口。

### 大模型

模型配置写在项目根目录的 `.env.local`（已被 `.gitignore` 排除，不要提交）。`llm.py` 按下面的顺序取第一组配置了密钥的：

1. `STUDYVAULT_LLM_API_KEY`，可配 `STUDYVAULT_LLM_BASE_URL`、`STUDYVAULT_LLM_MODEL`；
2. `STEP_API_KEY`，可配 `STEP_BASE_URL`、`STEP_MODEL`（默认模型 `step-5`）；
3. `DEEPSEEK_API_KEY`（默认 `deepseek-chat`）。

另有 `STUDYVAULT_LLM_TIMEOUT`（两次收到数据之间最多等几秒，默认 180）和 `STUDYVAULT_T2S_SAMPLES`（Text2SQL 的 C3 方法采样几条，默认 5）。三处会调模型：导入后的分析、老师写勘误时的草稿、Text2SQL。都没配时，分析用本机规则，草稿只摘出回答的第一句，Text2SQL 用内置的 12 个查询模板。发给模型的对话会先脱敏，见 [DATA_POLICY.md](DATA_POLICY.md)。

### 能导入什么

- ChatGPT 网页版：设置 → 数据控制 → 导出数据，下载 ZIP，在「导入」页直接上传 ZIP 或其中的 `conversations.json`。
- 本机 Agent 工具：「导入」页点「扫描本机」，读取 Codex、Claude Code、Pi、DeepSeek、Gemini CLI 的会话文件；也可以单独上传这些文件。

一次最多 20 个文件，单个不超过 100 MiB。已经导入过的会话再导入时，新消息接在后面；内容对不上的跳过。每次导入是一个批次，可以整批撤销。

## 演示

演示数据全部是合成的：`staging/demo_corpus.jsonl` 里 20 段对话，小胡 12 段，小王、小林、小周、小吴各 2 段，16 段来自 ChatGPT、4 段来自 DeepSeek。里面埋了两处 AI 的错误说法：

- “可重复读（REPEATABLE READ）级别下不会出现幻读”。这是 MySQL InnoDB 的实际表现，SQL 标准在这一级允许幻读。小胡、小周、小吴的对话里 AI 都这样说了，三人没有发现；小王当场反问，AI 承认说错。
- “一个关系模式只要达到 3NF，就必然达到 BCNF”，在小林的对话里。小胡和小周另有在 3NF 主属性上没弄懂的对话。

在助教那一端，演示库里已经对“幻读”下发了一条勘误，对“3NF 和 BCNF 的区别”下发了一张补充卡。

```bash
# 生成演示库 demo/snapshot/{server,ta,zhang,wang,hu}.db
uv run python tools/seed_demo.py            # 分析走模型，结果缓存在 demo/.analysis_cache
uv run python tools/seed_demo.py --rules    # 不调模型，用本机规则

# 启动班级服务和四个人的程序：小张 9001、小王 9002、小胡 9003、助教 9004
uv run python deploy/run_demo.py
```

`seed_demo.py` 全程调用真实接口：建班、各人导入和分析、确认、按日期模拟复习、上传，助教对“幻读”下发勘误，小王、小周、小吴当天应用；第二天助教对“3NF 和 BCNF”下发补充卡，小王、小周加入复习。这两条小胡都还没看。小张没有对话，用来演示从空库开始导入。`run_demo.py` 把快照复制到 `demo/work/` 后启动，每天 4 点（北京时间）恢复一次。本机可以直接打开上面几个端口；公网部署时由 nginx 按身份 cookie 转发，见 [deploy/README.md](deploy/README.md)。

录演示视频要从空库开始时用 `tools/video_setup.py`：`export` 生成小胡的 ChatGPT 导出 ZIP，`serve` 启动班级服务、助教和小胡，助教在页面上建好班后运行 `classmates`，让其余四名同学加入、导入、分析并上传。

## 测试

```bash
uv run --group dev python -m unittest discover -s tests
```

共 62 个测试，用临时数据库和编写的对话，不连模型。Text2SQL 评测会真实调用模型：

```bash
uv run python eval/run_text2sql_eval.py           # 35 道题，baseline 和 C3 各跑一遍
uv run python eval/run_text2sql_eval.py --check   # 只执行标准 SQL，不调模型
```

结果写在 [eval/text2sql_eval_result.md](eval/text2sql_eval_result.md)。

## 文档

- [系统使用说明](docs/系统使用说明.md)：学生和老师按任务的操作步骤。
- [项目报告](docs/PROJECT_REPORT.md)：E-R 图、关系模式、约束和触发器、关键 SQL、Text2SQL 评测、测试。
- [设计](docs/DESIGN.md)：流程、每张表、每个接口的输入输出和前端规范。
- [schema.sql](schema.sql)（学生端 13 张表）、[server_schema.sql](server_schema.sql)（班级服务 5 张表）。
- [DATA_POLICY.md](DATA_POLICY.md)：哪些内容会上传、哪些会发给模型、仓库里的数据是怎么来的。
- [deploy/README.md](deploy/README.md)：公网演示部署。
- [docs/archive/](docs/archive/)：第一版开发过程中的核查和验收记录，描述的是旧功能。
