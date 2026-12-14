# StudyVault 数据边界

StudyVault 把会话写进本地 SQLite，默认只在 `127.0.0.1` 提供服务。数据进来有两条路：扫描本机 AI 工具的会话目录（由 `app.py` 的 `SOURCE_ROOTS` 定义，可用 `*_DATA_ROOT` 环境变量覆盖），或由用户自己上传文件，包括 ChatGPT 网页版导出的 `conversations.json`。浏览器 Cookie、网页缓存、密码管理器和代理配置不在扫描范围内。

脱敏规则集中在 `privacy.py`，分两级：

- 凭据在导入时就替换成 `<已脱敏>`，个人库里也不保留：口令（“密码是 …”“password: …”）、`名称=值` 形式的 key、token、secret，常见密钥格式（`sk-`、GitHub、GitLab、Slack、AWS、Google、Hugging Face、JWT、Bearer），私钥块，带口令的链接，以及 vless、vmess、trojan 等代理分享链接。
- 个人信息在个人库里保留原文，分享到小组、同步错题本和发布语料时才隐去：邮箱、手机号、身份证号、学号、自我介绍里的姓名、公网 IP 地址、主目录路径里的用户名、微信号和 QQ 号。分享时可以逐条选择保留。

规则认不出真实姓名、学校、主机名这类词，可以写进本机词表 `.private_terms.local`（每行一个词，被 `.gitignore` 排除），小组同步和发布语料时一并隐去。

导入时还会移除运行时上下文和 Agent 工具的包装内容（系统提示、IDE 打开文件的提示、技能说明、“Request interrupted”）。IDE 里选中的代码保留为“选中 文件名 第 N 行：…”，不带路径。ChatGPT 导出里的工具调用、代码执行结果和隐藏的系统消息不会入库。

## 什么会发给大模型

两个已有功能支持调用配置的外部模型，需要在 `.env.local` 里配置 `DEEPSEEK_API_KEY`（或 `STUDYVAULT_LLM_*`），没配时都退回本地规则：

- 问答（Text2SQL）：发送的是表结构说明和用户输入的问题，不发送任何会话内容。生成的 SQL 在只读连接上执行，查询结果不回传给模型。
- AI 建议知识点：发送的是**这段会话的标题、摘要和前约 3000 字的消息**。它只在用户点击“AI 建议”或“用 AI 建议知识点”时运行，导入时从不自动调用；按钮旁写明了会发送什么。

`.env.local` 被 `.gitignore` 排除，不要把 key 写进任何被跟踪的文件。

## 本地模型与小组数据

用户建立向量索引时，个人服务将消息正文交给本机 Ollama 的 `bge-m3`。中文混合查询会向本机模型发送检索词。资料问答只从用户勾选的来源取证；选择模型后，将问题与检索到的片段发给本机 Ollama。离线证据模式直接显示选中资料的引文。

默认在 `127.0.0.1:8766` 的小组服务使用独立的 SQLite 库。用户可预览姓名、邮箱和学号等命中，手选发布范围并查看最终文本。共享库保存发布的片段和成员昵称。个人备份还包括材料、已保存问答与小组成员凭据；恢复小组服务本身需要其独立数据库。备考资料的外部链接由用户在浏览器打开。

## 仓库附带的数据

仓库附带的演示数据是**合成数据**，不是任何真实对话：

- `staging/structured_manifest_final.jsonl`、`staging/manual_annotations_all.jsonl` 和两份统计报告：90 段学习对话及其会话级标注，供 `--restore-bundled` 恢复。
- `staging/demo_activity.jsonl`：一学期的模拟学习记录（批注、复习卡、复习历史、收藏、阅读进度），供 `--demo` 在恢复后补上。
- `staging/demo_corpus_raw.jsonl` 与 `staging/demo_corpus_rejected.jsonl`：生成过程的原始结果和核查记录。
- `staging/classmates_corpus_raw.jsonl`：小组演示用的虚构同学对话（21 段，按小林、小周、小吴三种说话风格生成；演示里小林、小周的归小王，小吴的归小胡），由 `staging/generate_classmates_corpus.py` 用同样的流程生成和核查。`tools/seed_group_demo.py` 用它在 `demo/group/` 下搭出四个个人库和一个小组库；这个目录不进仓库，随时可以重建。

这些对话由 `staging/generate_demo_corpus.py` 生成：课程、知识点、话题以及每段“AI 答错”对话里 AI 要说错的那句话由人手写，对话正文由大模型按话题写出，再由推理模型逐段核查，有计划外错误的会被修正后重新核查。它们不含真实人名、账号或私人对话，可以公开。

## 脱敏后的真实样本

`staging/real_sample_manifest.jsonl` 和 `staging/real_sample_annotations.jsonl` 是例外：作者从本机的 Claude Code 会话里挑出的 5 段学习会话（85 条消息），用来检验体检规则在真实说话方式上的表现（结果见 `eval/mistake_detect_result.md`）。运行 `python app.py --real-sample` 把它们加进当前库。处理方式：

1. 只挑学习问答（后训练概念、PyTorch、注意力、学习方法、论文精读），不挑涉及服务器、账号、网络配置和未发表研究的会话；同一段会话里转入个人研究资料的部分整段不要。
2. 用 `tools/export_real_sample.py` 导出：会话 ID 换成哈希，时间只保留到分钟，标题和摘要人工重写，正文过 `privacy.py` 的全部规则和本机词表。
3. 人工逐条读完导出后的全文，再用 `tools/redact_corpus.py check` 扫描，没有命中才提交。

以后要增加真实样本，按同样三步走，并且先征得会话作者同意。

## 只在本机的数据

除上面的真实样本外，真实的会话清单、标注和由其构建的数据库**只保存在本机**，绝不提交到版本库：`studyvault.db`、`staging/` 下除上述演示文件和脚本外的一切（包括 `staging/private_real_backup/`）都被 `.gitignore` 排除。删除本地数据时，停止服务后删除 `studyvault.db`，再运行 `python app.py --init` 建立空库；需要演示数据时执行 `--demo`。

更新演示数据前，应确认新内容同样是合成的或已按上面三步脱敏。提交前对 `staging/` 和 `docs/` 跑一遍 `uv run python tools/redact_corpus.py check staging/*.jsonl docs/*.md`。导出接口生成的 JSON 和完整备份也应按本地数据处理，不上传到公共位置。
