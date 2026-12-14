# StudyVault：AI 对话错题本

学生跟 AI 来回问得最多的地方，往往就是自己没懂的地方。StudyVault 把散在 ChatGPT、DeepSeek 和各种 Agent 工具里的学习对话导入本地 SQLite，让你在读对话时随手记下**没弄懂的疑问**和**AI 答错的地方**，再把它们和**复习时答错过的卡**一起收进“错题本”，按知识点排出先后，复习到连续答对为止。

《数据库系统概论》课程大作业（参考选题 2“个人学习空间”）。FastAPI + SQLite，默认只在 `127.0.0.1` 运行。

![StudyVault 首页：错题本，顶部是导入体检找出的候选](docs/readme-home.png)

<sub>首页截图用附带的合成演示数据生成；界面有改动并推送到 main 后，GitHub Actions 会自动重拍（`tools/capture_home.py`）。</sub>

第一次使用可以直接打开[带截图的系统使用说明](docs/系统使用说明.md)。手册按任务列出操作步骤，最后一节提供一条从匿名评答、纠错制卡到验证数据库事务的课堂演示路线。

## 运行

需要 Python 3.11 或更新版本和 [uv](https://docs.astral.sh/uv/)。

```powershell
uv sync
uv run python app.py --demo
uv run uvicorn app:app --host 127.0.0.1 --port 8765
```

打开 [本机个人库](http://127.0.0.1:8765) 即可使用错题本。使用小组库时，在第二个 PowerShell 窗口运行：

```powershell
uv run uvicorn group_server:app --host 127.0.0.1 --port 8766
```

两个服务分别存储个人学习记录和用户确认发布的小组片段。个人端从“小组库”进入。

打开“答案对比 → 载入课堂同题示例”可加入一段标明为合成的分支会话，含两条不同模型标签的回答、一条纠错和一张从该纠错生成的卡片，适合现场演示。

`--demo` 做两件事：

1. 恢复仓库附带的 90 段合成学习对话（4 门课、6 个来源平台、一学期的时间跨度），等同于 `--restore-bundled`。
2. 在其上补一学期的模拟学习记录：疑问、AI 答错的纠错、重点、复习卡和每次复习的结果、收藏和阅读进度。复习历史经由真实的调度函数重放，并整体平移到今天，所以复习队列里有当天到期的卡。

只想要对话、不要模拟记录时用 `--restore-bundled`。这些数据全部是合成的，生成和核查方式见 [DATA_POLICY.md](DATA_POLICY.md)。

再加 `uv run python app.py --real-sample`，会追加 5 段作者本人的真实学习会话（已脱敏，标签“真实会话”），并对它们做导入体检。合成对话里学生质疑 AI 的说法比较规整，真实会话里更多是“你是在骗我吧”这样的直接质问，两者可以对照着看。数据库默认写在项目目录的 `studyvault.db`（被 Git 忽略），可用环境变量 `STUDYVAULT_DB` 指定别处。

### 导入自己的对话

- ChatGPT 网页版可在“设置 → 数据控制 → 导出数据”下载 ZIP，在数据管理页直接选择 ZIP 或会话 JSON，预览后勾选要导入的会话。命令行可运行 `uv run python app.py --import-file export.zip` 导入全部有效会话。系统读取会话 JSON、保留可见分支和来源文件名，跳过账户资料、网页、附件、工具调用与隐藏消息。阅读页默认显示当前主线，分支树可打开其他回答。
- Agent 工具：点右上角“扫描本机”或运行 `uv run python app.py --import-local`，扫描下表目录；也可以在“导入”页上传单个文件。

| 来源 | 默认扫描位置 | 可覆盖的环境变量 |
| --- | --- | --- |
| Codex | `%USERPROFILE%\.codex` 下的 `sessions`、`archived_sessions` | `CODEX_DATA_ROOT` |
| Claude Code | `%USERPROFILE%\.claude` 下的 `projects`、`transcripts` | `CLAUDE_DATA_ROOT` |
| Pi | `%USERPROFILE%\.pi\agent\sessions` | `PI_DATA_ROOT` |
| DeepSeek | `%USERPROFILE%\.dsh\sessions` | `DEEPSEEK_DATA_ROOT` |
| Gemini CLI | `%USERPROFILE%\.gemini\tmp` 下的 `chats` | `GEMINI_DATA_ROOT` |

`.jsonl.zst` 优先用 Python 的 `zstandard` 依赖解压（`uv sync` 已装），没有它才退回 PATH 里的 `zstd`；读取时逐帧校验，截断或损坏的文件按解压失败处理，不会把半个会话写进库。导入时做确定性的凭据脱敏，相同记录复用原消息 ID，可对齐的续聊会追加新消息。上传文件时先看新建、增量、重复或冲突的预览，卡片、批注和来源批次可以相互追踪。

### 大模型（可选）

“问答 → 数据查询”和“AI 建议知识点”可使用云模型。在项目根目录的 `.env.local` 中配置 `DEEPSEEK_API_KEY=...` 后，数据查询向模型发送表结构及问题，知识点建议会在点击时发送标题、摘要与前约 3000 字。未配置时，数据查询使用内置 SQL 模板，知识点建议使用关键词规则。“问答 → 资料问答”默认在本地检索勾选的材料，也可以手动选择本机 Ollama 生成带引用的回答。

## 页面

- 错题本：三种错按知识点分组，组内优先级 = 疑问 ×3 + AI 答错 ×2 + 不稳的卡 ×2 + 逾期 ×1。疑问和 AI 答错可以标“标为已掌握”、一键出复习卡、跳回原消息；答错过的卡连续答对 3 次才算攻克。
- 导入体检：导入时本机规则自动找出“你指出后 AI 承认说错”和“到最后还没懂”的地方，列在错题本顶部，确认后才进错题本。刚导入、一条批注都没有的库也能马上用起来。
- 小组共性问题：成员各自预览后把错题本同步到小组（隐私在本机隐去），小组按知识点统计几个人卡住、归并不同人对同一问题的不同问法、列出 AI 对好几个人说过的同一个错误，可导出给老师的 Markdown；“回查你的会话”用别人的发现找出自己没注意到的 AI 错误。见 [导入体检与小组共性问题](docs/GROUP_INSIGHTS.md)。
- AI 勘误：成员提交一条 AI 错误说法，组内确认后，每人在本机回扫自己的会话，看到这句错话派生出的批注、复习卡（以及按错误答案答对过几次）和专题夹，在一个事务里统一修订，可撤销；小组只收到数量。学情简报给老师列出卡住人数最多的知识点和 AI 最常说错的地方。见 [AI 勘误、学情简报与闭卷验证](docs/AI_ERRATA.md)。
- 闭卷验证：按知识点统计问了几天 AI、隔几天又回来问、几次一上来就要答案，再看离开 AI 闭卷答对过几次。用你当时问 AI 的原话出题，作答时不显示 AI 的回答。
- 会话库：关键词、课程、来源、知识点、批注和复习状态筛选，后端分页；键盘 `j/k` 移动、`o` 打开、`f` 收藏、`/` 搜索。正文渲染 Markdown、公式和代码。每条消息下可以记疑问、AI 答错、重点或笔记，可以出复习卡；批注可以直接关联到一个或多个知识点。会话的标签和知识点从词库里选，可确认、拒绝、移除，或让 AI 提建议。
- 词库：标签和知识点各一套词库。输入时先列已有词，同名直接复用，“外键”和“外键约束”这类相近名称要明确确认才会新建；可以重命名、合并，旧名留作别名，以后导入或恢复快照时仍落到合并后的那一项。每个知识点有自己的笔记页，汇总关联到它的消息批注，也能写不依赖消息的独立笔记。
- 复习：先看问题，空格揭晓，`1` 答错、`2` 答对。调度是 SM-2：答错次日再来并把这张卡的难度系数降 0.2，所以常错的卡以后间隔也长得慢。另有逐次复习记录和卡片管理。
- 总览、统计：数量、课程/来源/知识点分布、每周新记下和弄懂的错及复习答对率。
- 问答的“数据查询”页签将自然语言转为只读 SQL。默认使用 C3 方法（相关表、纠偏提示、采样 5 条投票），可切换到基线对比。“资料问答”页签可勾选材料、查看原文引用、继续追问或从历史回答建立分支。
- 导入：上传预览、后台导入进度、完整 SQLite 备份与恢复。

### 新增的学习工具

- **知识整理** 从课程课件目录进入章节和原会话，支持跨课程专题夹、中文混合检索与“知识点名称 → 课程”的样本检验。可以在本机使用 Ollama 的 `bge-m3` 建立消息向量索引。
- **答案对比** 可从有多个回答的原题选取一对，按打乱的顺序阅读。用鼠标选中文字或用键盘逐句选择，提交结论和原句后揭晓来源。
- **备考** 可导入计划 JSON，按章节、考试日期和每日可用分钟排期，还能指定某天休息。调整考试日期会保留完成记录。计划旁的“导出日历 .ics”可生成考试和学习活动的全天事件。薄弱考题列出依据，点击未解疑问或常错卡可定位到具体消息。
- **统计** 按课程、模型和月份查看回答分布，点图表可以核对每条原消息。选择日期可下载所在自然周的 Markdown 周报，含上周对照和本周错题。缺失的模型名显示为“未记录模型”。
- **问答与小组库** 在勾选的会话、笔记或材料内查找引用，支持本机模型；在发布界面逐项审阅隐私命中、选择片段，随后分享给同组成员。

## 验证

```powershell
uv run --group dev python -m unittest discover -s tests -v
uv run --group dev python tests/browser_check.py
uv run --group dev python tests/additional_browser_check.py
uv run --group dev python tests/usability_browser_check.py
uv run --group dev python tests/vocabulary_browser_check.py
uv run --group dev python tests/annotation_points_browser_check.py
uv run --group dev python tests/knowledge_browser_check.py
uv run --group dev python tests/import_history_browser_check.py
uv run --group dev python tests/study_share_browser_check.py
uv run --group dev python tests/learning_lab_browser_check.py
```

单元测试和浏览器检查使用临时数据库和合成材料。知识整理的浏览器检查附加 `--local-model` 时，会实际调用本机 Ollama 的 `bge-m3`。浏览器检查默认使用本机 Microsoft Edge。`tests/browser_check.py --capture-report` 会在临时库里跑 `--demo` 并重拍 `docs/screenshots/`；词库和笔记关联的截图分别由 `tests/vocabulary_browser_check.py`、`tests/annotation_points_browser_check.py` 生成。

Text2SQL 评测会真实调用模型、消耗 token：

```powershell
uv run python eval/run_text2sql_eval.py
```

它在临时目录构建与 `--demo` 相同的库，对 40 道题分别跑基线和 C3，结果写入 `eval/text2sql_eval_result.md`。

## 文档

[16 项课程需求与验收](docs/COURSE_EXTENSION.md) · [导入与分支](docs/IMPORT_HISTORY.md) · [小组与问答](docs/STUDY_SHARE.md) · [导入体检与小组共性问题](docs/GROUP_INSIGHTS.md) · [AI 勘误、学情简报与闭卷验证](docs/AI_ERRATA.md) · [勘误回扫评测](eval/errata_scan_result.md) · [公网演示部署](deploy/README.md) · [体检规则评测](eval/mistake_detect_result.md) · [中文检索评估](eval/knowledge_search_eval_result.md)

- [项目报告](docs/PROJECT_REPORT.md)：立意、E-R 图与关系模式、逐功能的输入输出/设计/实现位置/效果、关键 SQL、截图、评测和限制。
- [基础结构](schema.sql)、[批次与分支](import_history_schema.sql)、[知识整理](knowledge_schema.sql) 和 [个人材料与小组成员](study_share_schema.sql) 共同组成个人库 DDL。小组服务单独建库。
- [七项可用性增强](docs/USABILITY_FEATURES.md)、[附加功能与相关研究](docs/ADDITIONAL_FEATURES.md)、[主题词库](docs/VOCABULARY_FEATURES.md)、[笔记与知识点关联](docs/ANNOTATION_POINTS.md)：报告的附录。
- [docs/archive/](docs/archive/)：开发过程中的核查、计划和验收记录。
- [DATA_POLICY.md](DATA_POLICY.md)：什么数据留在本地、什么会发给大模型、演示数据怎么来的。
