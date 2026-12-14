# StudyVault 数据边界

这份说明写清楚三件事：完整的聊天记录存在哪里，哪些内容会离开学生的电脑、离开前做了什么处理，仓库里附带的数据是怎么来的。

## 本机存什么

学生导入的全部会话和消息存在本机数据库里（默认 `data/studyvault.db`，可用 `STUDYVAULT_DB` 改；`data/` 被 `.gitignore` 排除）。会话、消息、标签、批注、复习卡、复习记录、加入班级用的令牌都在这个库里。

导入时会去掉两类内容：

- **凭据**，替换成 `<已脱敏>`，本机库里也不保留：口令（“密码是 …”“password: …”）、`名称=值` 形式的 key、token、secret，常见密钥格式（`sk-`、GitHub、GitLab、Slack、AWS、Google、Hugging Face、JWT、Bearer），私钥块，带口令的链接，vless、vmess、trojan 等代理分享链接。规则在 `privacy.py` 的 `scrub_credentials`。
- **Agent 工具包在消息外面的东西**：系统提示、运行环境说明、IDE 打开文件的提示、“Request interrupted”等。IDE 里选中的代码保留为“选中 文件名 第 N 行：…”，不带路径。ChatGPT 导出里的工具调用、代码执行结果和隐藏消息不入库。

学号、姓名这类**个人信息**在本机库里保留原文，在离开电脑之前隐去，见下面两节。隐去的种类：邮箱、身份证号、学号、手机号、自我介绍里的姓名（“我叫…”“姓名：…”）、公网 IP 地址、主目录路径里的用户名、微信号、QQ 号。规则认不出的词（真实姓名、学校、主机名）可以写进本机词表 `.private_terms.local`（每行一个词，被 `.gitignore` 排除，也可以用 `STUDYVAULT_PRIVATE_TERMS` 指到别处），一并隐去。隐去后的文字是“〔学号已隐去〕”这样的标记。规则在 `privacy.py` 的 `redact`。

## 哪些内容会发给大模型

只有在 `.env.local` 里配置了模型密钥（`STUDYVAULT_LLM_API_KEY`、`STEP_API_KEY` 或 `DEEPSEEK_API_KEY`）时才会发，没配时这三处都改用本机规则或模板。`.env.local` 被 `.gitignore` 排除，不要把密钥写进任何被跟踪的文件。

1. **导入后的分析**（学生点「分析」时）：每段会话的标题和全部消息，每条先经过 `privacy.redact` 隐去个人信息，太长时按字数截断，一段最多 30000 字；另附本机的课程和知识点名称。见 `analysis.py:transcript`、`user_prompt`。
2. **勘误草稿**（老师点「写勘误」时）：那张上传卡的课程、知识点、提问和 AI 回答。这些内容上传时已经隐去个人信息。见 `group.py:teacher_draft`。
3. **Text2SQL**（点「运行」时）：表结构说明和用户输入的问题，不发会话内容。生成的 SQL 在本机只读执行，查询结果不发回给模型。

## 哪些内容会上传到班级服务

- 加入班级时：邀请码和昵称。班级服务给回一个令牌，本机存原文，班级服务只存它的 sha256。
- 学生勾选并点「上传」的卡，每张发送：卡片编号（随机生成的 32 位十六进制）、课程名、知识点名、提问、**AI 的回答**、卡在哪、结果（弄懂了 / 没懂 / AI 答错）、提问时间。提问、回答和卡在哪都先经过 `privacy.redact`。上传前的预览显示的就是要发送的全文，并标出隐去了哪几类信息。见 `group.py:_upload_items`。
- 处理下发后：回执，内容是“是否已处理”和“改了几张卡”。

不会上传的：没勾选的卡、待确认的卡、完整的对话、批注、复习记录、自己写的答案。

老师在班级服务上能看到本班学生上传的卡和回执；学生只能看到发给自己的下发。不同班级之间互相看不到。退出班级只删除本机的加入记录，已经上传的卡还留在班级服务上；目前页面上没有撤回上传的按钮（班级服务有 `DELETE /uploads/{card_key}` 接口，学生端还没有接上）。

## 仓库附带的数据

仓库里没有真实的会话库。附带的数据：

- `staging/demo_corpus.jsonl`：演示用的 20 段对话，全部是合成的。由 `tools/gen_demo_corpus.py` 生成：课程、知识点、话题和要埋的错误说法由人手写，学生的每一句由一次“学生模拟”调用写，AI 的回答由一次聊天调用写，最后另起一次调用审校整段对话，除了故意埋的错误不能有别的事实错误。生成记录在 `staging/demo_corpus_report.json`。`tools/seed_demo.py` 和 `tools/video_setup.py` 用它生成演示库，生成的库在 `demo/` 下，不进仓库。
- 测试（`tests/helpers.py`）和 Text2SQL 评测（`eval/run_text2sql_eval.py`）用的对话都是代码里写好的，在临时目录里建库。
- `staging/` 下其余被跟踪的 jsonl（`structured_manifest_final.jsonl`、`manual_annotations_all.jsonl`、`demo_activity.jsonl`、`demo_corpus_raw.jsonl`、`demo_corpus_rejected.jsonl`、`classmates_corpus_raw.jsonl` 和相应报告）是第一版的合成演示数据，现在的代码不再读取。
- `staging/real_sample_manifest.jsonl` 和 `staging/real_sample_annotations.jsonl` 是例外：作者从本机 Claude Code 会话里挑出的 5 段学习问答（85 条消息），会话编号换成哈希，时间只保留到分钟，标题人工重写，正文过了 `privacy.py` 的全部规则和本机词表，再人工逐条读过。现在只有 `tools/gen_demo_corpus.py` 读它，从里面取学生提问的说话方式作为生成演示对话的语气示例。

## 提交前检查

真实的会话、由它们建的数据库、`staging/private_real_backup/` 都只在本机，被 `.gitignore` 排除。更新演示数据或文档前，先确认新内容是合成的，或者已经按上面真实样本的方式处理过，再扫描一遍：

```bash
uv run python tools/redact_corpus.py check staging/*.jsonl docs/*.md
```

有凭据、个人信息或本机词表命中时它会列出来。
