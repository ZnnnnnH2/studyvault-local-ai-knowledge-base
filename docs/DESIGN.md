# StudyVault 设计（第二版）

## 1. 流程

1. 学生在自己的环境里问 AI，从 ChatGPT 网页导出对话，或者让本机扫描 Codex、Claude Code 等工具的会话文件。
2. 导入后用模型（STEP 5，没配密钥时用本机规则）逐段分析：在问什么（课程、知识点、提问原话）、卡在哪、结果（弄懂了 / 没懂 / AI 答错）。每条结果是一张待确认的复习卡：正面是学生的提问，背面是 AI 的回答。
3. 学生确认卡片，复习时先自己写答案再翻面。学生勾选卡片上传给老师（含 AI 回答，上传前脱敏）。
4. 老师看各知识点的汇总和学生上传的卡，决定要不要补充讲解。发现 AI 答错就下发勘误，发现漏掉的内容就下发补充卡。学生收到后，勘误在本机改掉对应卡片（可撤销），补充卡进入复习。

两端：学生端是本机网页程序（`app.py` + `schema.sql`，13 张表），班级服务是一个 JSON 接口（`server.py` + `server_schema.sql`，5 张表）。老师也用 `app.py`，以老师身份启动（`STUDYVAULT_PORTAL=teacher`），它把老师的操作转发给班级服务。

## 2. 表

学生端 `schema.sql`：

| 表 | 内容 |
|---|---|
| course | 课程 |
| knowledge_point | 知识点，属于一门课 |
| source | 来源平台 |
| import_batch | 一次导入；删掉一行就撤销这次导入 |
| conversation | 会话；course_id、point_id 由分析或手动填写 |
| message | 消息；batch_id 是导入这条消息的批次 |
| tag / conversation_tag | 标签；分析抽出的关键词 origin='analysis' |
| annotation | 批注：笔记 note、疑问 question、纠错 correction；老师勘误加的纠错 author='teacher' |
| card | 复习卡：front 提问，back 回答，stuck 卡在哪，outcome 结果，origin 来源，status 状态，SM-2 排期 |
| review_log | 复习记录：翻面前自己写的答案、答对没有、排期前后 |
| card_change | 勘误改卡前的原值，撤销用 |
| group_membership | 加入的班级（只有一行） |

视图 `point_progress`：每个知识点的会话数、各结果卡数、到期卡数、复习答对率；卡和复习都只算 active 的卡。

班级服务 `server_schema.sql`：class_group、member、uploaded_card、notice、notice_receipt，视图 `point_summary`。

约定：
- 时间一律存 UTC 文本 `YYYY-MM-DD HH:MM:SS`（`db.sql_time()`），和 `datetime('now')` 同格式，可按文本比较。
- outcome：`understood` 弄懂了、`stuck` 没懂、`ai_wrong` AI 答错。
- card.status：`pending` 待确认、`active` 复习中、`dismissed` 已删除。

## 3. 学生端接口（app.py）

所有接口返回 JSON。出错返回 4xx，`{"detail": "中文说明"}`，说明写成给用户看的一句话。分页参数 `page`（从 1 开始）和 `size`（默认 20，最大 100），返回 `{"items": [...], "total": n, "page": p, "size": s}`。

环境变量：`STUDYVAULT_DB` 数据库路径（默认 data/studyvault.db），`STUDYVAULT_PORTAL` student|teacher，`STUDYVAULT_SERVER_URL` 班级服务地址（默认 http://127.0.0.1:8766），`STUDYVAULT_DEMO_ROLES` 演示用身份列表（JSON，见 3.9）。

### 3.1 身份
`GET /api/me` →
```json
{"portal": "student", "name": "小胡", "llm": {"enabled": true, "model": "step-5"},
 "group": {"group_name": "数据库期末", "alias": "小胡", "role": "student", "invite_code": null} ,
 "counts": {"conversations": 8, "unanalyzed": 2, "pending_cards": 3, "due_cards": 5, "new_notices": 1},
 "demo": {"current": "hu", "roles": [{"slug": "ta", "name": "助教"}, {"slug": "hu", "name": "小胡"}]}}
```
group 未加入时为 null；new_notices 连不上班级服务时为 null；demo 未配置时为 null。老师端 counts 只有 `{"new_uploads": n}`。

### 3.2 导入
- `POST /api/import`，multipart：`files`（可多个，单个不超过 100 MiB，一次最多 20 个），`platform`（auto 或平台名）→
  `{"batch_id": 3, "file_name": "conversations.json", "added": 5, "updated": 1, "skipped": 2, "conversation_ids": [..新建和续上的..], "errors": ["第 4 段会话缺少编号"]}`
  已有的会话（同 source + external_id）：新消息多于库里且前面逐条一致就续上，属于本批次；否则跳过。一次请求是一个批次，没有新建也没有续上时不留批次（batch_id 为 null）。
- `POST /api/import/scan` → 同上，file_name 为 "本机扫描"。
- `GET /api/batches?page&size` → items：`{"batch_id","file_name","imported_at","added","updated","skipped","conversations","messages"}`，按时间倒序。
- `DELETE /api/batches/{batch_id}` → `{"conversations": 删掉的会话数, "messages": 删掉的消息数}`。

### 3.3 分析
`POST /api/analyze`，body `{"conversation_ids": [..]}`（最多 50 个；不给就分析最近的未分析会话，最多 20 段）→
```json
{"source": "llm", "model": "step-5", "cards_added": 4,
 "items": [{"conversation_id": 12, "title": "...", "course_name": "数据库系统概论", "point_name": "事务与并发",
            "tags": ["可重复读", "幻读"], "cards": [<card>], "source": "llm", "error": null}]}
```
- 每段会话单独发一次请求，最多 8 段并发，单段失败改用规则，`items[].source` 记实际用的方法，`error` 记模型失败原因。
- 发给模型前每条消息先 `privacy.redact`。
- 模型输出（JSON）：`course`（从已有课程中选）、`point`（从该课程已有知识点中选，没有合适的可以给新名字，不超过 20 字）、`tags`（3 到 6 个关键词）、`findings`：每条 `{"question_seq", "answer_seq", "stuck", "outcome"}`。一段会话最多 3 条。stuck 是一句话，用学生的口吻写卡在哪，弄懂了可以为 null。
- 写库：会话的 course_id/point_id、analyzed_at；标签（先删掉这段会话旧的 analysis 标签）；删掉这段会话旧的 pending 分析卡，再按 findings 插入 pending 卡（front = 提问原文，超过 1000 字截断；back = AI 回答原文，超过 8000 字截断）。已经确认或删掉过的同一提问不再插入（`card_one_per_question`）。
- 规则兜底：学生反驳或 AI 承认说错 → ai_wrong；学生说没懂、还是不明白 → stuck；其余取第一问 → understood。课程按关键词猜，知识点不填。

### 3.4 会话库
- `GET /api/conversations?q&course_id&point_id&tag_id&platform&analyzed(0|1)&page&size` → items：
  `{"conversation_id","title","platform","started_at","course_id","course_name","point_id","point_name","tags":[{"tag_id","tag_name"}],"messages","cards","analyzed_at","snippet"}`。q 长度 ≥ 3 走 `message_fts`（trigram），更短用 LIKE，标题也用 LIKE 匹配；snippet 是命中消息的前后片段，没有 q 时为 null。按 started_at 倒序。
- `GET /api/conversations/{id}` → `{"conversation": {同上}, "messages": [{"message_id","seq_no","speaker","content","created_at","annotations":[{"annotation_id","kind","content","author","created_at"}]}], "cards": [<card>]}`
- `PATCH /api/conversations/{id}` body `{"title"?, "course_id"?, "point_id"?}` → conversation
- `POST /api/conversations/{id}/tags` `{"name"}` → `{"tag_id","tag_name"}`；`DELETE /api/conversations/{id}/tags/{tag_id}`
- `GET /api/courses` → `[{"course_id","course_name","points":[{"point_id","point_name"}]}]`；`POST /api/courses` `{"name"}`；`POST /api/courses/{course_id}/points` `{"name"}`
- `GET /api/tags` → `[{"tag_id","tag_name","conversations"}]`
- `GET /api/sources` → `[{"source_id","platform","conversations"}]`
- `POST /api/annotations` `{"message_id","kind","content"}`；`PATCH /api/annotations/{id}` `{"kind"?,"content"?}`；`DELETE /api/annotations/{id}`

### 3.5 复习卡
card 的 JSON：
```json
{"card_id": 7, "card_key": "32 位", "conversation_id": 12, "conversation_title": "...",
 "question_message_id": 101, "answer_message_id": 102,
 "course_id": 1, "course_name": "...", "point_id": 5, "point_name": "...",
 "front": "...", "back": "...", "stuck": "...", "outcome": "ai_wrong", "origin": "analysis",
 "status": "active", "due_at": "...", "interval_days": 3, "ease": 2.5, "streak": 1, "lapses": 0,
 "uploaded_at": null, "created_at": "...", "notice_key": null,
 "change": {"change_id": 2, "notice_key": "...", "applied_at": "..."}}
```
change 是这张卡当前生效的勘误修改，没有为 null。
- `GET /api/cards?status&due(1)&outcome&course_id&point_id&uploaded(0|1)&origin&q&page&size` → 分页，另带 `"counts": {"pending","active","due","dismissed"}`。due=1 表示 active 且 due_at ≤ 现在。
- `POST /api/cards` `{"message_id", "front"?, "back"?, "stuck"?, "outcome"?}` → 手动做卡（status active，due 现在）。message 是 AI 回答时，正面取它前面最近的学生提问；是学生提问时，背面取它后面第一条 AI 回答。
- `PATCH /api/cards/{id}` `{"front"?,"back"?,"stuck"?,"outcome"?,"course_id"?,"point_id"?,"status"?}`。status 改成 active 时 due_at 设为现在。
- `POST /api/cards/confirm` `{"card_ids":[..]}`、`POST /api/cards/dismiss` `{"card_ids":[..]}` → `{"changed": n}`
- `GET /api/review/next?course_id` → `{"card": <card>|null, "remaining": n}`，取到期最早的一张。
- `POST /api/cards/{id}/review` `{"grade": "correct"|"wrong", "my_answer"?}` → `{"card": <card>, "review": <review>}`。SM-2：答错 → 1 天后，ease −0.2（下限 1.3），streak 归零，lapses+1；答对 → streak+1，第一次 3 天，之后 max(上次+1, round(上次×ease))，上限 365 天。
- `GET /api/cards/{id}/reviews` → `[{"review_id","reviewed_at","my_answer","grade","interval_before","interval_after"}]`

### 3.6 统计与导出
- `GET /api/stats` → `{"totals": {"conversations","messages","cards","active","due","reviews","correct_rate"}, "by_point": [point_progress 的行], "by_platform": [{"platform","conversations"}], "by_week": [{"week_start","new_cards","reviews","correct"}]}`（最近 12 周，周一开始）。
- `GET /api/export/cards.csv`（全部 active 卡），`GET /api/export/stats.md`。

### 3.7 Text2SQL
- `GET /api/text2sql/schema` → `{"schema": "给模型看的表结构文本", "model": "..."}`
- `POST /api/text2sql` `{"question", "method": "baseline"|"c3"}` → `{"sql","columns","rows","truncated","method","model","elapsed_ms", "c3": {...}|null}`。只读执行，200 行上限。

### 3.8 班级（学生端和老师端共用）
- `POST /api/group/join` `{"invite_code","alias","server_url"?}` → membership
- `POST /api/group/create` `{"name","alias","server_url"?}`（老师）→ membership，含 invite_code
- `GET /api/group` → membership 或 null；`DELETE /api/group` 退出（只删本机记录）
- membership：`{"group_id","group_name","alias","role","invite_code","server_url","joined_at"}`

学生：
- `POST /api/group/upload/preview` `{"card_ids":[..]}` → `{"items":[{"card_id","card_key","course","point","question","answer","stuck","outcome","hidden":["手机号"]}]}`，内容已脱敏。
- `POST /api/group/upload` `{"card_ids":[..]}` → `{"uploaded": n}`，卡片记 uploaded_at。只能上传 active 卡。
- `POST /api/group/upload/withdraw` `{"card_ids":[..]}` → `{"withdrawn": n}`：逐张删掉班级服务上的上传，清空 uploaded_at；没上传过的跳过，班级服务返回 404 的也算撤回。
- `GET /api/group/notices` → `{"items":[{"notice_key","kind","course","point","wrong_claim","front","body","basis","author","created_at","state","cards_changed"}]}`。state：`new` 还没处理，`applied` 已改卡或已加卡，`undone` 改了又全部撤销，`no_match` 处理过但本机没有对应的卡。
- `POST /api/group/notices/{key}/preview` → 勘误：`{"matches":[{"card": <card>, "sentence": "回答里对应的那句话", "score": 0.8}]}`；补充：`{"card": {"front","back","course","point"}}`
- `POST /api/group/notices/{key}/apply` `{"card_ids"?}` → `{"changed": n}`。勘误：对选中的卡（默认全部匹配）记 card_change，在 answer_message 上加一条老师纠错批注（`AI 说「…」不对。正确：…`，有依据就加 `依据：…`），卡片 back 改成正确说法加依据，outcome=ai_wrong，status=active，重新排期（due 现在，interval 0，streak 0）。补充：新建 origin='teacher' 的 active 卡。最后向班级服务回执。
- `POST /api/group/changes/{change_id}/undo` → `{"card": <card>}`，按原值恢复，删掉那条批注，再回执。

匹配勘误：只看本机 active 和 pending 的卡，在 back 和 answer_message 正文里找与 wrong_claim 最像的一句（字符二元组重合率 ≥ 0.6，同知识点 ≥ 0.45，否定词个数要一致），按分数排序。

老师（portal=teacher，用老师令牌转发到班级服务）：
- `GET /api/teacher/summary?course` → `{"group": {...}, "members": {"students","uploaded"}, "totals": {"cards","stuck","ai_wrong"}, "points": [point_summary 的行]}`
- `GET /api/teacher/uploads?course&point&outcome&member_id&page&size` → items：`{"upload_id","member_id","alias","course","point","question","answer","stuck","outcome","asked_at","uploaded_at","notices":[{"notice_key","kind"}]}`
- `GET /api/teacher/members` → `[{"member_id","alias","role","uploads","last_upload"}]`
- `POST /api/teacher/draft` `{"upload_id"}` → `{"wrong_claim","body","basis","source","model"}`：STEP 5 根据这张卡的提问和回答写勘误草稿，没配模型时 wrong_claim 取回答里的第一句，其余为空。
- `POST /api/teacher/notices` `{"kind","course","point"?,"wrong_claim"?,"front"?,"body","basis"?,"upload_id"?,"member_ids"?}`（member_ids 为空表示全班学生）→ notice
- `GET /api/teacher/notices` → items：notice 加 `"recipients","seen","applied","cards_changed"`
- `GET /api/teacher/notices/{key}` → notice 加 `"receipts":[{"alias","seen_at","applied_at","cards_changed"}]`
- `GET /api/teacher/export.md?course` → Markdown 汇总

### 3.9 演示身份
`STUDYVAULT_DEMO_ROLES='[{"slug":"ta","name":"助教"},{"slug":"hu","name":"小胡"},...]'` 和 `STUDYVAULT_DEMO_SLUG=hu` 时，`/api/me` 返回 demo。前端在侧栏顶部列出身份，点一个就写 cookie `sv_role=<slug>; path=/` 并刷新页面，由 nginx 按 cookie 转到对应进程。

## 4. 班级服务接口（server.py）

JSON，`Authorization: Bearer <token>`。数据库 `STUDYVAULT_SERVER_DB`（默认 data/server.db），端口 8766。错误同样是 `{"detail": "中文说明"}`。令牌是 32 字节随机数的十六进制，库里只存 sha256。

- `POST /groups` `{"name","alias"}` → `{"group_id","name","invite_code","member_id","alias","role":"teacher","token"}`
- `POST /groups/join` `{"invite_code","alias"}` → `{"group_id","name","member_id","alias","role":"student","token"}`。同名 alias 已存在 → 409。
- `GET /me` → `{"member_id","alias","role","group":{"group_id","name","invite_code"(仅老师)}}`
- `POST /uploads`（学生）`{"cards":[{"card_key","course","point","question","answer","stuck","outcome","asked_at"}]}` 最多 200 张 → `{"uploaded": n}`，同 card_key 覆盖。
- `DELETE /uploads/{card_key}`（学生）→ `{"deleted": 1}`；没上传过 → 404。
- `GET /summary?course`（老师）→ 同 3.8 summary
- `GET /uploads?...`（老师）→ 同 3.8 uploads；另可按 `upload_id` 和 `since`（上传时间晚于）筛选，勘误草稿和新上传计数用
- `GET /members`（老师）
- `POST /notices`（老师）→ 建 notice，并为收件学生各插一行 notice_receipt
- `GET /notices`：老师看本班全部（带回执统计）；学生看发给自己的。只拉列表不填 seen_at（学生端侧栏的数字每次都会拉）
- `GET /notices/{key}`：老师带回执明细；学生取一条时填上自己的 seen_at（看详情、预览、应用都经过这里）
- `POST /notices/{key}/receipt`（学生）`{"applied": true, "cards_changed": 2}` → applied 为 true 时填 applied_at，为 false 时清空。

## 5. 前端

无构建的 ES 模块：`static/index.html`、`static/css/app.css`、`static/js/*.js`。渲染消息用已有的 `static/vendor`（marked、DOMPurify、KaTeX）。

外观照 Notion 日间版。数值取自 2026 年 12 月 notion.site 公开页面的 CSS 变量和实测尺寸：
- 字体 `ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI Variable Display", "Segoe UI", Helvetica, "PingFang SC", "Microsoft YaHei", Arial, sans-serif`；等宽 `"SFMono-Regular", Menlo, Consolas, "Liberation Mono", monospace`。
- 正文色 `#2c2c2b`，次要 `#7d7a75`，再次 `#a19e99`，图标 `#8e8b86`；分隔线和表格线 `rgba(42,28,0,.07)`；悬停底 `rgba(42,28,0,.05)`，选中底 `rgba(42,28,0,.08)`。
- 侧栏底 `#f9f8f7`，右边线 `#f0efed`，宽 240px；条目高 30px、左右 8px、圆角 6px、14px，图标区 20px；底部说明 12px `#91918e`。
- 顶栏 45px，左边面包屑，右边操作。页面内容最宽 900px，左右各留 96px；页面标题 40px、700；正文 16px、行高 1.5。
- 数据库表格视图：视图标签是胶囊（高 32px、内边距 6px 12px、圆角 20px、14px/500、图标 20px，当前视图底 `#f4f3f3`），右侧筛选/排序/搜索（圆角 6px）和蓝色"新建"按钮 `#2383e2`（悬停 `#0077d4`）。表头 36px、14px 次要色、16px 属性图标；单元格 14px、行高 21px、内边距 7.5px 8px；标题列 500，悬停出现"打开"。
- 选项标签（Notion select）：高 20px、圆角 4px、左右 6px、14px。底色/文字：灰 `#e6e5e3/#494846`，棕 `#ebdfd7/#584437`，橙 `#f3ddcb/#6a4222`，黄 `#f2e3b7/#655121`，绿 `#d7e6dd/#2a533c`，蓝 `#cee3f7/#264a72`，紫 `#e8dbf2/#553b69`，粉 `#f4d8e4/#68354e`，红 `#f7d9d5/#6d3531`。结果：弄懂了=绿，没懂=橙，AI 答错=红。
- 打开记录用右侧"侧边预览"面板（宽 50%，最小 520px），阴影 `0 20px 24px #1919190d, 0 5px 8px #19191907, 0 0 0 1px #2a1c0012`；弹出菜单阴影 `0 8px 12px #19191907, 0 2px 6px #19191907, 0 0 0 1px #2a1c0012`。页面顶部是属性块（左列属性名 160px、次要色带图标，右列值）。
- 标注块 callout：底色 `#f9f8f7`，圆角 10px，内边距 12px；带颜色的用浅底：红 `#fce9e7`、蓝 `#e5f2fc`、黄 `#f9f3dc`、紫 `#f3ebf9`。老师勘误批注左侧 2px 红线 `#e56458`。代码块底 `#f7f6f3`。图表色：蓝 `#2783de`、绿 `#46a171`、橙 `#d5803b`、红 `#e56458`。
- 按钮：次要按钮 1px `rgba(42,28,0,.16)` 边、28px 高、圆角 6px；输入框圆角 4px，聚焦时蓝色描边 `rgba(35,131,226,.57)`。
- 提示条在底部居中，深色底。
- 图标用 16px 线条 SVG，不用 emoji。

文案：页面上只有标题、属性名、数据、按钮、空状态（"暂无…"）、报错和危险操作前的后果说明。不写解释功能用途或理念的句子。

学生端侧栏：导入、待确认（数字）、复习（到期数）、卡片、会话库、班级（新下发数）、统计、SQL 查询。
老师端侧栏：汇总、学生上传、下发记录、成员。
