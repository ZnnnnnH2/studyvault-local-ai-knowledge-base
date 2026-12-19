# StudyVault 项目报告

《数据库系统概论》课程大作业，参考选题 2“个人学习空间”。后端 FastAPI，数据库 SQLite。

系统分两端。学生端 `app.py` 每人一个进程、一个库（[schema.sql](../schema.sql)：13 张表、1 张 FTS5 全文索引表、7 个触发器、1 个视图），班级服务 `server.py` 全班共用一个库（[server_schema.sql](../server_schema.sql)：5 张表、2 个触发器、1 个视图）。单元测试 62 个，全部通过。Text2SQL 在 35 道题上，用 `step-5` 模型，直接生成的 baseline 对 31 道，C3 方法对 32 道（第六节）。

## 背景

### 一个学生和 AI 的问答会经过哪几步

作业的应用背景是：学生借助大模型理解知识点、解题、写代码，问答散在不同平台，难以按课程整理和反复查阅。我们按一个学生实际会做的事把系统定成四步：

1. 学生照常在自己的环境里问 AI（ChatGPT 网页、DeepSeek、Codex、Claude Code 等），问完从 ChatGPT 导出 ZIP，或者让 StudyVault 扫描本机 Agent 工具的会话文件，导入本机库。
2. 导入后由 STEP 5（一个推理模型；没配密钥时用本机规则）逐段分析：学生在问什么（课程、知识点、提问原话）、卡在哪、结果是弄懂了（understood）、没懂（stuck）还是 AI 答错（ai_wrong）。每条结果是一张待确认的复习卡，正面是学生自己的提问，背面是 AI 的回答。
3. 学生确认卡片后开始复习：先在框里写自己的答案，再翻面看 AI 当时的回答，自评答对没有，系统按 SM-2 排下次复习。学生再勾选卡片上传给班级。上传的内容有提问、AI 回答、卡在哪和结果，上传前用 `privacy.redact` 隐去学号、姓名、手机号、邮箱等个人信息，学生在预览里能看到隐去后的全文。
4. 老师（或助教）看各知识点有几个学生卡住、几张卡 AI 答错，打开学生上传的卡看提问和 AI 回答。发现 AI 说错了，就写一条勘误下发；发现很多人在同一处卡住，就写一张补充卡下发。学生收到勘误后，本机里说了这句错话的卡被改成正确说法，并在原回答上加一条老师的纠错批注，可以撤销；补充卡直接加进复习。学生处理完会自动回执，老师能看到谁看过、谁处理了、改了几张卡。

演示数据里的一条线：小胡在 ChatGPT 上问“幻读和不可重复读有什么区别”，AI 在第一条回答里说“在可重复读（REPEATABLE READ）级别下，幻读是不会发生的”。这是 MySQL InnoDB 的实际表现，SQL 标准在可重复读这一级是允许幻读的，只有可串行化才禁止。小胡没看出来，回了一句“懂了”。小王在 DeepSeek 上问 MySQL 的隔离级别，AI 先说了同样的话，后面又说可串行化才防幻读，小王追问“你是在骗我吧，前面说 rr 没幻读，现在又说 serializable 才防，到底哪个对”，AI 承认把 InnoDB 的实现当成了标准。STEP 5 把小王这段对话分析成“AI 答错”，上传后助教在汇总里看到“事务与并发”下有 AI 答错的卡，打开小王那张，写勘误下发给全班。小胡打开「班级 → 下发」，系统在他本机的卡里找到了那句原话，他点「应用」，那张卡的背面改成了助教写的正确说法，下次复习时翻面会先看到“老师勘误”。

### 为什么从 66 张表减到 13 张

第一版做了很多功能：词库（标签和知识点的别名、合并）、导入体检、错题本、分享包、收藏和阅读进度、章节复习、依赖复查、闭卷验证、Anki 导出、小组共性问题、AI 勘误回扫等。学生端的建表语句分在 8 个文件里，共 66 张表：`schema.sql` 32 张、`import_history_schema.sql` 15 张、`knowledge_schema.sql` 7 张、`study_share_schema.sql` 6 张、`errata_schema.sql` 和 `rehearsal_schema.sql` 各 2 张、`errorbook_schema.sql` 和 `selfcheck_schema.sql` 各 1 张。小组服务另有 10 张（`group_server.py` 7 张、`group_errata.py` 3 张）。

把上面四步写下来以后，我们逐张表问它服务哪一步，答不上来的删掉，功能也跟着删。剩下的表和它们对应的步骤：

| 步骤 | 学生端 | 班级服务 |
| --- | --- | --- |
| 1 导入 | source、import_batch、conversation、message | |
| 2 分析 | course、knowledge_point（归类），tag、conversation_tag（关键词），card（待确认） | |
| 3 复习与上传 | card、review_log，group_membership（上传用的身份） | class_group、member、uploaded_card |
| 4 下发与回执 | card_change（勘误改卡前的原值），annotation（老师纠错批注） | notice、notice_receipt |

annotation 同时也是学生自己写笔记、疑问、纠错的地方，这是作业要求的“批注”。

### 演示数据

仓库里只有合成数据。`staging/demo_corpus.jsonl` 由 `tools/gen_demo_corpus.py` 生成：先按固定随机种子排出每段对话的学生、课程、知识点、日期和要埋的内容；再逐轮生成，学生的下一句由一次“学生模拟”调用写，AI 的回答由一次普通聊天调用写；最后另起一次调用审校整段对话，除了故意埋的错误不能有别的事实错误，埋的那句话也要确实出现在指定的那一条里，不通过就重来。生成用的模型是 `step-5`（见 `staging/demo_corpus_report.json`）。

结果是 20 段对话、136 条消息：小胡 12 段，小王、小林、小周、小吴各 2 段；16 段来自 ChatGPT，4 段来自 DeepSeek；18 段属于数据库系统概论。埋的内容：

- 小胡、小王、小周、小吴的对话里，AI 都说了“可重复读下不会幻读”或意思相同的话，只有小王发现并追问。
- 小林的对话里 AI 说“一个关系模式只要达到 3NF，它就必然达到 BCNF”。
- 小胡和小周各有一段在 3NF 主属性上一直没弄懂的对话。

`tools/seed_demo.py` 用这些对话走一遍真实接口，生成演示库：助教建班，六名学生加入，各自导入、分析、确认、按日期模拟复习、上传，助教对“幻读”下发勘误。

## 一、数据库设计

### 1.1 E-R 图

学生端（`schema.sql`）。`||` 表示恰好一个，`|o` 表示零或一个，`o{` 表示零到多个。

```mermaid
erDiagram
  COURSE ||--o{ KNOWLEDGE_POINT : "包含"
  SOURCE ||--o{ CONVERSATION : "来自"
  IMPORT_BATCH ||--o{ CONVERSATION : "新建"
  IMPORT_BATCH ||--o{ MESSAGE : "导入"
  COURSE |o--o{ CONVERSATION : "归属"
  KNOWLEDGE_POINT |o--o{ CONVERSATION : "归属"
  CONVERSATION ||--o{ MESSAGE : "包含"
  CONVERSATION ||--o{ CONVERSATION_TAG : "附有"
  TAG ||--o{ CONVERSATION_TAG : "标注"
  MESSAGE ||--o{ ANNOTATION : "批注"
  CONVERSATION |o--o{ CARD : "分析出"
  MESSAGE |o--o{ CARD : "提问"
  MESSAGE |o--o{ CARD : "回答"
  COURSE |o--o{ CARD : "归属"
  KNOWLEDGE_POINT |o--o{ CARD : "归属"
  CARD ||--o{ REVIEW_LOG : "复习"
  CARD ||--o{ CARD_CHANGE : "被勘误"
  ANNOTATION |o--o{ CARD_CHANGE : "纠错批注"

  COURSE {
    INTEGER course_id PK
    TEXT course_name UK
  }
  KNOWLEDGE_POINT {
    INTEGER point_id PK
    INTEGER course_id FK
    TEXT point_name
  }
  SOURCE {
    INTEGER source_id PK
    TEXT platform UK
  }
  IMPORT_BATCH {
    INTEGER batch_id PK
    TEXT file_name
    TEXT imported_at
    INTEGER added
    INTEGER updated
    INTEGER skipped
  }
  CONVERSATION {
    INTEGER conversation_id PK
    INTEGER source_id FK
    INTEGER batch_id FK
    TEXT external_id
    TEXT title
    TEXT started_at
    INTEGER course_id FK
    INTEGER point_id FK
    TEXT analyzed_at
  }
  MESSAGE {
    INTEGER message_id PK
    INTEGER conversation_id FK
    INTEGER batch_id FK
    INTEGER seq_no
    TEXT speaker "user/assistant"
    TEXT content
    TEXT created_at
  }
  TAG {
    INTEGER tag_id PK
    TEXT tag_name UK
  }
  CONVERSATION_TAG {
    INTEGER conversation_id PK
    INTEGER tag_id PK
    TEXT origin "manual/analysis"
  }
  ANNOTATION {
    INTEGER annotation_id PK
    INTEGER message_id FK
    TEXT kind "note/question/correction"
    TEXT content
    TEXT author "me/teacher"
  }
  CARD {
    INTEGER card_id PK
    TEXT card_key UK
    INTEGER conversation_id FK
    INTEGER question_message_id FK
    INTEGER answer_message_id FK
    TEXT front
    TEXT back
    TEXT stuck
    TEXT outcome "understood/stuck/ai_wrong"
    TEXT origin "analysis/manual/teacher"
    TEXT status "pending/active/dismissed"
    TEXT due_at
    INTEGER interval_days
    REAL ease
  }
  REVIEW_LOG {
    INTEGER review_id PK
    INTEGER card_id FK
    TEXT my_answer
    TEXT grade "correct/wrong"
  }
  CARD_CHANGE {
    INTEGER change_id PK
    INTEGER card_id FK
    TEXT notice_key
    INTEGER annotation_id FK
    TEXT back_before
    TEXT undone_at
  }
  GROUP_MEMBERSHIP {
    INTEGER membership_id PK "固定为 1"
    TEXT server_url
    TEXT alias
    TEXT role "student/teacher"
    TEXT token
  }
```

GROUP_MEMBERSHIP 不和其他表相连，它只记录这台电脑加入的班级和令牌。作业参考 E-R 图里的六个实体（课程、来源、会话、消息、标签、批注）分别是 course、source、conversation、message、tag、annotation，参考图里的联系“包含”“附有”“归属”“标注”也都保留了：会话属于一个来源、可以归到一门课，会话包含消息，会话和标签多对多（conversation_tag），批注附在消息上。

班级服务（`server_schema.sql`）：

```mermaid
erDiagram
  CLASS_GROUP ||--o{ MEMBER : "成员"
  MEMBER ||--o{ UPLOADED_CARD : "上传"
  CLASS_GROUP ||--o{ NOTICE : "下发"
  MEMBER ||--o{ NOTICE : "撰写"
  UPLOADED_CARD |o--o{ NOTICE : "由此发起"
  NOTICE ||--o{ NOTICE_RECEIPT : "发给"
  MEMBER ||--o{ NOTICE_RECEIPT : "收到"

  CLASS_GROUP {
    INTEGER group_id PK
    TEXT name
    TEXT invite_code UK
  }
  MEMBER {
    INTEGER member_id PK
    INTEGER group_id FK
    TEXT alias
    TEXT role "student/teacher"
    TEXT token_hash UK
  }
  UPLOADED_CARD {
    INTEGER upload_id PK
    INTEGER member_id FK
    TEXT card_key
    TEXT course
    TEXT point
    TEXT question
    TEXT answer
    TEXT outcome
  }
  NOTICE {
    INTEGER notice_id PK
    TEXT notice_key UK
    INTEGER group_id FK
    INTEGER author_id FK
    TEXT kind "erratum/supplement"
    TEXT wrong_claim
    TEXT front
    TEXT body
    INTEGER upload_id FK
  }
  NOTICE_RECEIPT {
    INTEGER notice_id PK
    INTEGER member_id PK
    TEXT seen_at
    TEXT applied_at
    INTEGER cards_changed
  }
```

两端之间没有外键，靠两个编号对上：学生本机 `card.card_key` 上传后存成 `uploaded_card.card_key`；老师下发的 `notice.notice_key` 在学生本机存成补充卡的 `card.notice_key` 和勘误改卡记录的 `card_change.notice_key`。

### 1.2 关系模式

下划线表示主键。所有表都是 `CREATE TABLE IF NOT EXISTS`，`db.init_db()` 每次启动执行一遍整份 `schema.sql`，并插入 6 个来源平台。

学生端：

| 关系模式 | 外键 | 唯一和检查约束 |
| --- | --- | --- |
| course(<u>course_id</u>, course_name) | | course_name UNIQUE，去空格后 1–60 字 |
| knowledge_point(<u>point_id</u>, course_id, point_name) | course_id → course，ON DELETE CASCADE | UNIQUE(course_id, point_name)；point_name 1–60 字 |
| source(<u>source_id</u>, platform) | | platform UNIQUE，只能是 ChatGPT、Codex、Claude Code、DeepSeek、Gemini CLI、Pi |
| import_batch(<u>batch_id</u>, file_name, imported_at, added, updated, skipped) | | added、updated、skipped ≥ 0 |
| conversation(<u>conversation_id</u>, source_id, batch_id, external_id, title, started_at, course_id, point_id, analyzed_at) | source_id → source；batch_id → import_batch CASCADE；course_id → course SET NULL；point_id → knowledge_point SET NULL | UNIQUE(source_id, external_id)；external_id 非空；title 1–200 字；point_id 不为空时 course_id 也不能为空 |
| message(<u>message_id</u>, conversation_id, batch_id, seq_no, speaker, content, created_at) | conversation_id → conversation CASCADE；batch_id → import_batch CASCADE | UNIQUE(conversation_id, seq_no)；seq_no ≥ 1；speaker 只能是 user、assistant；content 非空 |
| tag(<u>tag_id</u>, tag_name) | | tag_name UNIQUE COLLATE NOCASE，1–30 字 |
| conversation_tag(<u>conversation_id, tag_id</u>, origin) | conversation_id → conversation CASCADE；tag_id → tag CASCADE | origin 只能是 manual、analysis |
| annotation(<u>annotation_id</u>, message_id, kind, content, author, created_at, updated_at) | message_id → message CASCADE | kind 只能是 note、question、correction；content 1–2000 字；author 只能是 me、teacher |
| card(<u>card_id</u>, card_key, conversation_id, question_message_id, answer_message_id, course_id, point_id, front, back, stuck, outcome, origin, notice_key, status, due_at, interval_days, ease, streak, lapses, uploaded_at, created_at) | conversation_id → conversation CASCADE；question_message_id、answer_message_id → message SET NULL；course_id → course SET NULL；point_id → knowledge_point SET NULL | card_key UNIQUE，默认 32 位随机十六进制；notice_key UNIQUE；front 1–1000 字，back 1–8000 字，stuck ≤ 500 字；outcome、origin、status 限定取值；interval_days、streak、lapses ≥ 0，ease ≥ 1.3；`(origin = 'teacher') = (notice_key IS NOT NULL)`；不是老师补充的卡必须有 conversation_id；status 为 active 时 due_at 不能为空；point_id 不为空时 course_id 也不能为空 |
| review_log(<u>review_id</u>, card_id, reviewed_at, my_answer, grade, interval_before, interval_after, ease_before, ease_after) | card_id → card CASCADE | my_answer ≤ 4000 字；grade 只能是 correct、wrong；interval_before ≥ 0，interval_after ≥ 1，ease_after ≥ 1.3 |
| card_change(<u>change_id</u>, card_id, notice_key, annotation_id, back_before, outcome_before, status_before, due_before, interval_before, ease_before, streak_before, applied_at, undone_at) | card_id → card CASCADE；annotation_id → annotation SET NULL | notice_key 长 32；outcome_before、status_before 限定取值 |
| group_membership(<u>membership_id</u>, server_url, group_id, group_name, alias, role, token, invite_code, joined_at) | | membership_id = 1（一台电脑只加入一个班级）；role 只能是 student、teacher |

另有：

- 全文索引 `message_fts`：FTS5 外部内容表，`content='message'`，`tokenize='trigram'`，正文只存一份在 message 里。
- 7 个触发器：`message_fts_insert`、`message_fts_delete`、`message_fts_update` 让索引跟着 message 增删改；`conversation_point_in_course_insert/update` 和 `card_point_in_course_insert/update` 在插入或改课程、知识点时检查知识点属于这门课，不属于就 `RAISE(ABORT, '知识点不属于这门课')`。
- 2 个部分唯一索引：`card_one_per_question ON card(question_message_id) WHERE origin = 'analysis'`，`card_change_live ON card_change(card_id, notice_key) WHERE undone_at IS NULL`。
- 9 个普通索引：conversation(course_id, point_id)、conversation(batch_id)、message(batch_id)、conversation_tag(tag_id)、annotation(message_id)、card(status, due_at)、card(point_id)、card(conversation_id)、review_log(card_id, reviewed_at)。
- 视图 `point_progress`：每个知识点的会话数、复习中的卡数、没懂和 AI 答错的卡数、到期卡数、复习次数和答对率，都只算复习中的卡。统计页和 Text2SQL 都用它（SQL 见第四节）。

班级服务：

| 关系模式 | 外键 | 唯一和检查约束 |
| --- | --- | --- |
| class_group(<u>group_id</u>, name, invite_code, created_at) | | invite_code UNIQUE，长度 ≥ 6；name 1–60 字 |
| member(<u>member_id</u>, group_id, alias, role, token_hash, joined_at) | group_id → class_group CASCADE | UNIQUE(group_id, alias)；token_hash UNIQUE，长 64；role 只能是 student、teacher；alias 1–30 字 |
| uploaded_card(<u>upload_id</u>, member_id, card_key, course, point, question, answer, stuck, outcome, asked_at, uploaded_at) | member_id → member CASCADE | UNIQUE(member_id, card_key)；card_key 长 32；question 1–1000 字，answer 1–8000 字，stuck ≤ 500 字；outcome 限定取值 |
| notice(<u>notice_id</u>, notice_key, group_id, author_id, kind, course, point, wrong_claim, front, body, basis, upload_id, created_at) | group_id → class_group CASCADE；author_id → member；upload_id → uploaded_card SET NULL | notice_key UNIQUE；kind 只能是 erratum、supplement；wrong_claim 4–300 字；body 1–4000 字；basis ≤ 200 字；勘误必须有 wrong_claim 且没有 front，补充必须有 front 且没有 wrong_claim |
| notice_receipt(<u>notice_id, member_id</u>, seen_at, applied_at, cards_changed) | notice_id → notice CASCADE；member_id → member CASCADE | cards_changed ≥ 0 |

另有触发器 `notice_author_is_teacher`（只有本班老师能插入 notice）和 `notice_receipt_same_group`（回执只能发给同班学生），视图 `point_summary`，3 个索引：uploaded_card(course, point)、notice(group_id, created_at)、notice_receipt(member_id, notice_id)。

### 1.3 设计取舍

- **撤销导入就是删一行。** conversation 和 message 都有 batch_id，外键都是 ON DELETE CASCADE。续导进来的消息属于后来那个批次，所以删掉后来的批次只删续上的消息，删掉最初的批次会删掉整段会话（连同后来续上的消息、它分析出的卡和复习记录）。`library.delete_batch` 只执行 `DELETE FROM import_batch WHERE batch_id=?`，其余交给外键。
- **卡片存一份正文副本。** card 有 question_message_id、answer_message_id 指回原消息，同时把提问和回答复制到 front、back。老师勘误要改的是卡片背面，原消息不能动；老师补充的卡没有对应的会话；上传时发的也是卡片上的文字。所以原消息被撤销导入删掉时，指针 SET NULL，卡片本身随会话 CASCADE 删除。
- **同一个提问只出一张分析卡，删掉的也留着。** 部分唯一索引 `card_one_per_question` 只约束 origin = 'analysis' 的卡。学生删掉（status = 'dismissed'）的分析卡还在表里占着这个提问，重新分析同一段会话时 `analysis.save` 先查一遍，不会再提出来；手动做的卡和老师补充的卡不受这个限制。
- **跨表的条件用触发器。** “知识点属于这门课”涉及两张表，CHECK 写不了，所以用四个 BEFORE 触发器。班级服务的“只有老师能下发”“回执只发给同班学生”也是这样。
- **勘误改卡要能撤销。** card_change 保存改之前的 back、outcome、status、due_at、interval_days、ease、streak 和加的那条批注编号。撤销时按原值写回、删掉批注、填上 undone_at。部分唯一索引 `card_change_live` 保证同一条勘误对同一张卡同时只有一次生效的修改，撤销后可以再应用。
- **一台电脑一个班级。** group_membership 的主键加了 `CHECK (membership_id = 1)`，表里最多一行。令牌存在这里；Text2SQL 的只读连接用授权器禁止读这张表。
- **班级服务只存令牌的哈希。** 令牌是 32 字节随机数的十六进制，只在加入或创建时返回一次，库里存 sha256。
- **上传的卡用名字记课程和知识点。** 每个学生本机的 course_id、point_id 各不相同，所以 uploaded_card.course、point 存的是名字，老师汇总按名字分组。同一张卡重复上传按 UNIQUE(member_id, card_key) 覆盖。
- **时间一律存 UTC 文本。** 格式 `YYYY-MM-DD HH:MM:SS`，和 SQLite 的 `datetime('now')` 一样，可以直接按文本比较大小；按周统计时再用 `'localtime'` 换成本地日期。
- **中文搜索用 trigram。** FTS5 的 trigram 分词不需要中文词典，但查询词至少 3 个字符。少于 3 个字（比如“幻读”）时改用 LIKE。

## 二、导入与存储

对应作业任务 2。解析在 `importers.py`，不碰数据库；写库在 `library.store_conversations`。

- **ChatGPT 导出。** 网页版“设置 → 数据控制 → 导出数据”得到一个 ZIP，里面的 `conversations.json`（或拆开的 `conversations-001.json` 等）是会话数组。每段会话的消息是一棵树，改问题、重新生成都会分叉，`project_chatgpt_tree` 从 `current_node` 往根走，只取当前显示的那条路径，跳过系统消息和工具调用。
- **本机 Agent 工具。** `scan_local` 扫描 Codex（`~/.codex` 下的 sessions、archived_sessions）、Claude Code（`~/.claude` 下的 projects、transcripts）、Pi、DeepSeek、Gemini CLI 的会话文件，支持 `.jsonl`、`.jsonl.zst` 和 `.json`。目录可以用 `CODEX_DATA_ROOT` 等环境变量改。Claude Code 包在消息外面的系统提示、IDE 打开文件提示等会被去掉，IDE 里选中的代码保留为“选中 文件名 第 N 行：…”。
- **凭据在导入时就去掉。** 密码、API 密钥、令牌、私钥、带口令的链接替换成 `<已脱敏>`（`privacy.scrub_credentials`），本机库里不保留。学号、姓名这类个人信息在本机保留原文，发给模型和上传时才隐去。
- **查重和续导。** 每段会话按 (source_id, external_id) 查重，这对列上有 UNIQUE。库里已有这段会话时：新导入的消息比库里多、而且前面逐条一样，就把多出来的消息续在后面（算 updated）；否则跳过（算 skipped）。一次请求是一个批次，没有新建也没有续上任何会话时把批次删掉，返回 batch_id 为 null。
- **时间。** 各平台给的时间（秒数、带时区的 ISO 文本）统一转成 UTC 文本。

## 三、功能需求与实现

### 作业要求在哪里

| 作业要求 | 在本系统里 |
| --- | --- |
| 真实关系数据库，查询、分页和统计在后端和数据库里做 | SQLite；列表接口都是 `LIMIT ? OFFSET ?` 分页并返回 total；统计用 SQL 聚合和视图 point_progress、point_summary |
| 关系模式与 E-R 图，组织课程、来源、会话、消息、标签和批注 | course、source、conversation、message、tag（+ conversation_tag）、annotation，见 1.1、1.2 |
| DDL 建表脚本，主外键和一致性约束 | `schema.sql`、`server_schema.sql`：主键、外键（CASCADE / SET NULL）、UNIQUE、CHECK、部分唯一索引、触发器 |
| 从网页平台或 Agent 工具导出聊天记录并导入 | ChatGPT 导出 ZIP、本机扫描 5 种工具，见第二节和 R01 |
| 课程与知识点、记录导入、检索与阅读、批注与复习、统计与导出 | R01–R05、R09 |
| Text2SQL | R10，评测见第六节 |

下面按需求拆成功能，格式照作业示例。截图编号对应第五节。

### R01 记录导入

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R01-F01 解析上传文件 | 输入：ZIP、JSON 或 Agent 会话文件，最多 20 个，单个 ≤ 100 MiB；平台“自动识别”或指定<br>输出：统一格式的会话列表和出错说明<br>异常：ZIP 里没有 conversations.json、JSON 无效、超大，写进 errors，不影响其他文件 | 按扩展名和内容判断平台；ChatGPT 取当前分支<br>`app.py:import_files`、`importers.py:parse_upload`、`parse_chatgpt_payload`、`project_chatgpt_tree` | 「导入」页上传后显示新增、续上、跳过数和出错说明（截图 03） |
| R01-F02 扫描本机 | 输入：无<br>输出：同上，批次文件名为“本机扫描” | `app.py:import_scan`、`importers.py:scan_local`、`source_files` | 「扫描本机」按钮 |
| R01-F03 查重与续导 | 输入：会话列表<br>输出：新建 conversation、message 行；import_batch 记 added、updated、skipped | UNIQUE(source_id, external_id)；前缀逐条比对<br>`library.py:store_conversations`、`insert_messages` | 同一个 ZIP 再导一次全部算跳过；聊天续了几轮再导，只追加新消息 |
| R01-F04 导入记录与撤销 | 输入：batch_id<br>输出：删掉的会话数和消息数 | 删 import_batch 一行，外键级联<br>`library.py:list_batches`、`delete_batch` | 「导入记录」里点「撤销」，确认框写明会删掉几段会话和几条消息（截图 17） |

### R02 分析（STEP 5）

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R02-F01 取会话并脱敏 | 输入：会话编号；不给就取最近 20 段未分析的<br>输出：每段一个任务（标题、消息、现有课程和知识点目录） | 每条消息先 `privacy.redact`，按字数上限逐级截断，总长不超过 30000 字<br>`analysis.py:prepare`、`transcript`、`user_prompt` | |
| R02-F02 请求模型 | 输入：任务<br>输出：course、point、tags、findings（每段最多 3 条：提问编号、回答编号、卡在哪、结果）<br>异常：请求失败或输出不合格时这一段改用规则，error 记原因 | 每段单独请求，最多 8 段并发；请求期间不占数据库<br>`analysis.py:run`、`analyze_one`、`parse_llm`，`llm.py:chat` | 分析结果里每段会话显示用的是模型还是本机规则 |
| R02-F03 本机规则 | 输入：消息列表<br>输出：同上格式的 findings | 学生反驳且 AI 下一条承认说错，或 AI 主动更正 → ai_wrong；AI 答过后学生说“还是没懂”等 → stuck，记在最初那个提问上；都没有就取第一问 → understood。课程按关键词猜，知识点不填<br>`analysis.py:rule_findings`、`rule_result`、`guess_course` | 没配密钥时也能出卡 |
| R02-F04 写回 | 输入：分析结果<br>输出：conversation 的 course_id、point_id、analyzed_at；analysis 标签；pending 卡 | 先删这段会话旧的 analysis 标签和 pending 分析卡，再插入；同一提问已有分析卡的跳过（`card_one_per_question`）<br>`analysis.py:save`、`cards.py:create`、`library.py:ensure_point` | 「导入」页显示每段会话的课程、知识点、标签和新卡（截图 04） |

### R03 课程、知识点与标签

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R03-F01 预置课程和知识点 | 启动时插入 4 门课、19 个知识点，已有的不动 | `INSERT OR IGNORE`<br>`library.py:seed` | |
| R03-F02 新建课程、知识点 | 输入：名字<br>异常：重名 409 | `library.py:add_course`、`add_point` | |
| R03-F03 改会话归类 | 输入：course_id、point_id<br>输出：会话和跟着它归类的卡一起改<br>异常：知识点不属于这门课 | 触发器 `conversation_point_in_course_update` 兜底<br>`library.py:update_conversation`、`resolve_course_point` | 会话详情的属性块里改 |
| R03-F04 标签 | 输入：标签名<br>输出：tag 行和 conversation_tag 行 | 标签名大小写不敏感唯一；手动加上分析出的标签时 origin 改成 manual，重新分析不会删；没人用的标签自动删除<br>`library.py:add_tag`、`remove_tag`、`list_tags` | 会话库按标签筛选 |

### R04 检索与阅读

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R04-F01 关键词搜索 | 输入：q<br>输出：命中的会话和命中消息前后 40 字的片段 | q ≥ 3 字走 `message_fts MATCH`，更短用 LIKE；标题也用 LIKE<br>`library.py:list_conversations`、`message_hits`、`snippet_of` | 小胡在会话库搜“幻读”，列出他库里提到幻读的会话和命中片段（截图 06） |
| R04-F02 筛选与分页 | 输入：course_id、point_id、tag_id、platform、analyzed、page、size<br>输出：items、total、page、size | 先 `SELECT COUNT(*) FROM (...)`，再 `LIMIT ? OFFSET ?`；size 最大 100 | |
| R04-F03 会话详情 | 输入：conversation_id<br>输出：会话、全部消息（带批注）、这段会话的卡 | `library.py:get_conversation` | 右侧面板显示消息，Markdown、公式、代码块都渲染 |

### R05 批注与复习

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R05-F01 批注 | 输入：message_id、kind（笔记、疑问、纠错）、内容<br>输出：annotation 行 | `library.py:add_annotation`、`update_annotation`、`delete_annotation` | 消息下面「写批注」（截图 06） |
| R05-F02 确认和删除待确认卡 | 输入：card_ids<br>输出：改了几张 | 确认：status = 'active'，due_at = 现在；删除：status = 'dismissed'<br>`cards.py:confirm`、`dismiss` | 「待确认」页逐张或全部确认（截图 05） |
| R05-F03 手动做卡 | 输入：message_id，可改正面背面<br>输出：active 卡 | 点的是 AI 回答，就配它前面最近的学生提问；点的是提问，就配后面第一条回答<br>`cards.py:create_manual` | 消息上「做成卡片」 |
| R05-F04 复习 | 输入：grade（correct / wrong）、my_answer<br>输出：更新后的卡和一条 review_log<br>异常：卡未确认 409 | 取到期最早的一张；SM-2：答错 1 天后再来、ease −0.2（不低于 1.3）、lapses+1；答对第一次 3 天，之后 max(上次+1, round(上次×ease))，最多 365 天<br>`cards.py:review_next`、`schedule_next`、`review` | 「复习」页先写答案再翻面，`Ctrl+Enter` 翻面，`1` 答对、`2` 没答对（截图 07） |
| R05-F05 复习记录 | 输入：card_id<br>输出：每次复习的时间、写的答案、评分、间隔变化 | `cards.py:reviews` | 卡片详情里的“复习记录” |

### R06 上传到班级

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R06-F01 建班和加入 | 老师输入班级名、昵称；学生输入邀请码、昵称<br>输出：本机 group_membership 一行；班级服务 class_group、member 行<br>异常：邀请码不存在 404，昵称重复 409，本机已加入 409 | 邀请码 8 位，去掉了容易看错的 I、L、O、0、1；令牌只存哈希<br>`group.py:create`、`join`，`server.py:create_group`、`join_group` | 截图 01、02 |
| R06-F02 上传预览 | 输入：card_ids（最多 200，只能是 active 卡）<br>输出：脱敏后的提问、AI 回答、卡在哪，以及隐去了哪些类型 | `privacy.redact`：凭据、邮箱、身份证号、学号、手机号、姓名、IP、用户名、微信号、QQ 号，再加本机词表<br>`group.py:_upload_items`、`upload_preview` | 每张卡标出“已隐藏：学号”这类标签（截图 08） |
| R06-F03 上传 | 输入：同上<br>输出：班级服务 uploaded_card 行；本机 card.uploaded_at | `INSERT … ON CONFLICT(member_id, card_key) DO UPDATE`<br>`group.py:upload`、`server.py:upload` | 卡片列表“已上传” |
| R06-F04 撤回上传 | 输入：card_ids（没上传过的跳过）<br>输出：班级服务删掉这些 uploaded_card；本机 card.uploaded_at 清空<br>异常：班级服务那边已经没有这张卡（404）时照样清空本机标记 | 逐张 `DELETE /uploads/{card_key}`，只删自己的；notice.upload_id 是 SET NULL，已发的下发不受影响<br>`group.py:withdraw`、`server.py:delete_upload` | 「班级 → 上传」勾选后「撤回上传」 |

### R07 老师汇总与下发

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R07-F01 汇总 | 输入：course（可选）<br>输出：学生数、上传过的学生数、卡片和没懂、AI 答错张数；每个知识点一行 | 视图 point_summary，按有问题的学生数排序<br>`server.py:summary`，`group.py:teacher_summary` | 「汇总」页（截图 09） |
| R07-F02 学生上传 | 输入：course、point、outcome、member_id、分页<br>输出：上传的卡和已对它发过的下发 | `server.py:list_uploads` | 「学生上传」，点开看提问和 AI 回答 |
| R07-F03 勘误草稿 | 输入：upload_id<br>输出：wrong_claim、body、basis 草稿 | 模型从回答里找最主要的一处错误，照抄原句；没配模型时摘回答第一句<br>`group.py:teacher_draft`、`rule_wrong_claim` | 「写勘误」打开时自动填草稿，老师改完再发（截图 10） |
| R07-F04 下发 | 输入：kind、课程、知识点、wrong_claim 或 front、body、basis、收件人（默认全班学生）<br>输出：notice 一行，每个收件人一行 notice_receipt<br>异常：班里没有学生、收件人不是本班学生 400 | 同一事务里插入；触发器再检查一遍作者和收件人<br>`server.py:create_notice` | 截图 10、11 |
| R07-F05 下发记录与回执 | 输出：每条下发的收件人数、已查看数、已处理数、改卡总数；点开看每个学生的明细 | `server.py` 的 TEACHER_NOTICES 查询、`get_notice` | 「下发记录」（截图 14） |

### R08 学生收下发

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R08-F01 下发列表 | 输出：每条下发和本机状态 new / applied / undone / no_match | 只拉列表不算查看，学生点开一条（详情、预览、应用）时班级服务才填 seen_at；状态由本机 card_change 和 card.notice_key 算出<br>`group.py:_notices`、`_local_state` | 侧栏「班级」上的数字是还没处理的条数 |
| R08-F02 匹配勘误 | 输入：一条勘误<br>输出：本机说了这句错话的卡、对应原句、相似度 | 只看 active 和 pending 的卡；在 back 和原回答里逐句比字符二元组，按一到三个分句算重合率，≥ 0.6（同知识点 ≥ 0.45），否定词个数要一致；含“误解”“说法错”这类句子的跳过<br>`group.py:match_cards`、`best_sentence` | 每张匹配的卡高亮那句原话（截图 12） |
| R08-F03 应用勘误 | 输入：选中的卡（默认全部匹配）<br>输出：card_change 行、老师纠错批注、卡片更新、回执 | `group.py:apply_notice`、`_apply_change` | 卡片背面变成正确说法和依据，结果改成“AI 答错”，立刻到期（截图 13） |
| R08-F04 撤销勘误 | 输入：change_id<br>输出：恢复后的卡；回执里改卡数相应减少 | `group.py:undo_change` | 卡片详情或下发详情里点「撤销」 |
| R08-F05 加入补充卡 | 输入：一条补充<br>输出：origin = 'teacher' 的 active 卡<br>异常：已经加过 409 | 课程、知识点按名字找本机的，没有就建<br>`group.py:apply_notice`、`_topic_ids` | 复习时翻面显示“老师补充” |

### R09 统计与导出

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R09-F01 统计 | 输出：会话、消息、卡片、复习中、到期、复习次数、答对率；按知识点（point_progress）；按平台；最近 12 周每周新卡、复习、答对 | `cards.py:stats` | 「统计」页（截图 15） |
| R09-F02 导出 | 输出：全部复习中卡片的 CSV（带 BOM，Excel 直接打开）；统计 Markdown；老师端的班级汇总 Markdown | `cards.py:export_csv`、`export_stats_md`，`group.py:teacher_export` | 「导出卡片 CSV」「导出统计 Markdown」「导出 Markdown」 |

### R10 Text2SQL

| 功能 | 输入、输出与异常 | 设计与实现位置 | 实现效果 |
| --- | --- | --- | --- |
| R10-F01 生成 SQL | 输入：问题，方式 baseline 或 c3（默认 c3）<br>输出：SQL、列、行（最多 200 行）、耗时、C3 的选表和投票情况 | baseline 把整库表结构放进提示词；C3 先选表、再选列，加一组固定的提示规则，高温采样 5 条，各自执行后按结果投票<br>`text2sql.py:generate_baseline`、`generate_c3`、`vote_candidates` | 「SQL 查询」页（截图 16） |
| R10-F02 只读执行 | 异常：多条语句、非 SELECT/WITH、含写操作关键字、读 group_membership、执行太久，都拒绝并给中文说明 | 语句校验；`mode=ro` 连接加 `PRAGMA query_only`；授权器只放行读；进度回调限步<br>`text2sql.py:validate_sql`、`run_readonly`、`_authorizer` | |
| R10-F03 没有模型时 | 按关键词选 12 个内置查询模板之一；模型连不上时也退回模板 | `text2sql.py:fallback_sql` | |

## 四、关键 SQL

### Q01 会话搜索和分页（`library.py:list_conversations`）

搜“可重复读”（4 个字，走全文索引）、每页 20 条、第 1 页时执行的语句：

```sql
SELECT c.conversation_id, c.title, s.platform, c.started_at, c.course_id, co.course_name,
       c.point_id, kp.point_name, c.analyzed_at,
       (SELECT COUNT(*) FROM message m WHERE m.conversation_id = c.conversation_id) AS messages,
       (SELECT COUNT(*) FROM card ca WHERE ca.conversation_id = c.conversation_id AND ca.status <> 'dismissed') AS cards
FROM conversation c
JOIN source s ON s.source_id = c.source_id
LEFT JOIN course co ON co.course_id = c.course_id
LEFT JOIN knowledge_point kp ON kp.point_id = c.point_id
WHERE (c.conversation_id IN (
         SELECT conversation_id FROM (
           SELECT m.message_id, m.conversation_id, m.seq_no
           FROM message_fts f JOIN message m ON m.message_id = f.rowid
           WHERE message_fts MATCH '"可重复读"'))
       OR c.title LIKE '%可重复读%' ESCAPE '\')
ORDER BY c.started_at IS NULL, c.started_at DESC, c.conversation_id DESC
LIMIT 20 OFFSET 0;
```

total 用同一个 WHERE 套一层 `SELECT COUNT(*) FROM (...)` 算。查询词用双引号包成 FTS5 短语，里面的双引号写两遍。搜“幻读”只有 2 个字，trigram 索引查不了，`message_hits` 换成 `m.content LIKE '%幻读%' ESCAPE '\'`。

### Q02 视图 point_progress（`schema.sql`）

```sql
CREATE VIEW point_progress AS
SELECT co.course_id, co.course_name, kp.point_id, kp.point_name,
       (SELECT COUNT(*) FROM conversation c WHERE c.point_id = kp.point_id) AS conversations,
       COUNT(DISTINCT ca.card_id) AS cards,
       COUNT(DISTINCT ca.card_id) FILTER (WHERE ca.outcome = 'stuck') AS stuck_cards,
       COUNT(DISTINCT ca.card_id) FILTER (WHERE ca.outcome = 'ai_wrong') AS ai_wrong_cards,
       COUNT(DISTINCT ca.card_id) FILTER (WHERE ca.due_at <= datetime('now')) AS due_cards,
       COUNT(rl.review_id) AS reviews,
       ROUND(AVG(rl.grade = 'correct') * 100) AS correct_rate
FROM knowledge_point kp
JOIN course co ON co.course_id = kp.course_id
LEFT JOIN card ca ON ca.point_id = kp.point_id AND ca.status = 'active'
LEFT JOIN review_log rl ON rl.card_id = ca.card_id
GROUP BY kp.point_id;
```

`ca.status = 'active'` 写在 LEFT JOIN 的 ON 里而不是 WHERE 里：写在 WHERE 里，没有复习中卡片的知识点整行会被滤掉；写在 ON 里，这些知识点照样出现，卡数为 0。删掉的卡连不进来，它的复习记录也就不算进复习次数和答对率。card 和 review_log 一起连进来，一张卡复习过几次就会出现几行，所以卡数用 `COUNT(DISTINCT ca.card_id)`。会话数用相关子查询单独算，免得被连接放大。`AVG(rl.grade = 'correct')` 里比较结果是 0 或 1，没有复习记录的行是 NULL，AVG 不算它。

### Q03 复习一张卡（`cards.py:review`）

`schedule_next` 在 Python 里算出新的间隔、连续答对次数和 ease，然后在同一个事务里：

```sql
UPDATE card SET interval_days = ?, streak = ?, ease = ?, lapses = lapses + ?, due_at = ?
WHERE card_id = ?;

INSERT INTO review_log(card_id, reviewed_at, my_answer, grade, interval_before, interval_after, ease_before, ease_after)
VALUES (?, ?, ?, ?, ?, ?, ?, ?);
```

答错时 lapses 加 1。review_log 记下改之前和之后的间隔与 ease，统计和复习记录都从这里读。下一张卡（`cards.py:review_next`）：

```sql
SELECT card_id FROM card WHERE status = 'active' AND due_at <= ? ORDER BY due_at, card_id LIMIT 1;
```

索引 `card_status_due ON card(status, due_at)` 正好覆盖这个条件和排序。

### Q04 同一提问只出一张分析卡（`schema.sql`、`analysis.py:save`）

```sql
CREATE UNIQUE INDEX card_one_per_question ON card(question_message_id) WHERE origin = 'analysis';
```

重新分析一段会话时，`analysis.save` 先删掉还没确认的分析卡，已经确认和已经删掉的保留：

```sql
DELETE FROM card WHERE conversation_id = ? AND origin = 'analysis' AND status = 'pending';
-- 每条 finding 插入前：
SELECT 1 FROM card WHERE question_message_id = ? AND origin = 'analysis';
```

查到就跳过，所以学生删掉的卡不会再出现；就算代码漏查，插入也会被唯一索引拒绝。

### Q05 撤销导入（`library.py:delete_batch`）

```sql
SELECT COUNT(*) FROM conversation WHERE batch_id = ?;
SELECT COUNT(*) FROM message WHERE batch_id = ?
   OR conversation_id IN (SELECT conversation_id FROM conversation WHERE batch_id = ?);
DELETE FROM import_batch WHERE batch_id = ?;
```

前两句算出要告诉用户的数字，最后一句删除，其余由外键级联：conversation、message 跟着 import_batch 删，card、conversation_tag、annotation 跟着会话和消息删，review_log、card_change 跟着卡删，message_fts 由 `message_fts_delete` 触发器同步。

### Q06 应用和撤销勘误（`group.py:_apply_change`、`undo_change`）

应用（每张卡一次，和加批注在同一个事务里）：

```sql
INSERT INTO annotation(message_id, kind, content, author) VALUES (?, 'correction', ?, 'teacher');

INSERT INTO card_change(card_id, notice_key, annotation_id, back_before, outcome_before, status_before,
                        due_before, interval_before, ease_before, streak_before)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);

UPDATE card SET back = ?, outcome = 'ai_wrong', status = 'active', due_at = ?, interval_days = 0, streak = 0
WHERE card_id = ?;
```

撤销：

```sql
UPDATE card SET back = ?, outcome = ?, status = ?, due_at = ?, interval_days = ?, ease = ?, streak = ?
WHERE card_id = ?;                                   -- 参数取自 card_change 的 *_before
DELETE FROM annotation WHERE annotation_id = ?;
UPDATE card_change SET undone_at = ? WHERE change_id = ?;
```

卡片 JSON 里的“当前生效的勘误”用 `LEFT JOIN card_change ch ON ch.change_id = (SELECT MAX(x.change_id) FROM card_change x WHERE x.card_id = ca.card_id AND x.undone_at IS NULL)` 取（`cards.py:CARD_SELECT`）。

### Q07 只有老师能下发（`server_schema.sql`）

```sql
CREATE TRIGGER notice_author_is_teacher
BEFORE INSERT ON notice
WHEN (SELECT role FROM member WHERE member_id = NEW.author_id AND group_id = NEW.group_id) IS NOT 'teacher'
BEGIN
    SELECT RAISE(ABORT, '只有老师能下发');
END;

CREATE TRIGGER notice_receipt_same_group
BEFORE INSERT ON notice_receipt
WHEN (SELECT m.group_id FROM member m WHERE m.member_id = NEW.member_id AND m.role = 'student')
     IS NOT (SELECT n.group_id FROM notice n WHERE n.notice_id = NEW.notice_id)
BEGIN
    SELECT RAISE(ABORT, '只能下发给本班学生');
END;
```

接口层已经检查过身份和收件人（`server.py:caller`、`create_notice`），触发器是数据库这一层的保证：作者不在这个班、或者是学生，子查询结果不是 'teacher'（查不到时是 NULL，`IS NOT` 照样成立），插入被中止。错误信息是中文，`server.py` 的 IntegrityError 处理器直接把它返回给用户。

### Q08 老师汇总（`server_schema.sql` 视图 point_summary，`server.py:summary`）

```sql
CREATE VIEW point_summary AS
SELECT m.group_id, u.course, u.point,
       COUNT(DISTINCT u.member_id) AS students,
       COUNT(*) AS cards,
       COUNT(*) FILTER (WHERE u.outcome = 'stuck') AS stuck,
       COUNT(*) FILTER (WHERE u.outcome = 'ai_wrong') AS ai_wrong,
       COUNT(DISTINCT u.member_id) FILTER (WHERE u.outcome IN ('stuck', 'ai_wrong')) AS students_with_problems,
       MAX(u.uploaded_at) AS last_upload,
       (SELECT COUNT(*) FROM notice n WHERE n.group_id = m.group_id AND n.course = u.course
                                       AND n.point IS u.point) AS notices
FROM uploaded_card u
JOIN member m ON m.member_id = u.member_id
GROUP BY m.group_id, u.course, u.point;
```

```sql
SELECT course, point, students, cards, stuck, ai_wrong, students_with_problems, last_upload, notices
FROM point_summary WHERE group_id = ? AND (? IS NULL OR course = ?)
ORDER BY students_with_problems DESC, stuck + ai_wrong DESC, cards DESC, course, point;
```

知识点可能为空（学生的卡没归到知识点），所以比较用 `n.point IS u.point`，两边都是 NULL 时也算相等。`(? IS NULL OR course = ?)` 让同一条语句既能看全部课程也能只看一门。

### Q09 下发记录与回执统计（`server.py:TEACHER_NOTICES`）

```sql
SELECT n.notice_id, n.notice_key, n.kind, n.course, n.point, n.wrong_claim, n.front, n.body, n.basis,
       n.upload_id, a.alias AS author, n.created_at,
       COUNT(r.member_id) AS recipients,
       COUNT(r.seen_at) AS seen,
       COUNT(r.applied_at) AS applied,
       COALESCE(SUM(r.cards_changed), 0) AS cards_changed
FROM notice n JOIN member a ON a.member_id = n.author_id
LEFT JOIN notice_receipt r ON r.notice_id = n.notice_id
WHERE n.group_id = ?
GROUP BY n.notice_id ORDER BY n.created_at DESC, n.notice_id DESC;
```

`COUNT(列)` 不算 NULL，所以 seen_at、applied_at 还没填的学生不计入“已查看”“已处理”。学生回执（`server.py:receipt`）：

```sql
UPDATE notice_receipt SET seen_at = COALESCE(seen_at, datetime('now')),
       applied_at = CASE WHEN ? THEN datetime('now') END, cards_changed = ?
WHERE notice_id = ? AND member_id = ?;
```

学生把勘误全部撤销后再回执一次，applied 为假，applied_at 清空。

### Q10 上传覆盖（`server.py:upload`）

```sql
INSERT INTO uploaded_card(member_id, card_key, course, point, question, answer, stuck, outcome, asked_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(member_id, card_key) DO UPDATE SET
  course = excluded.course, point = excluded.point, question = excluded.question,
  answer = excluded.answer, stuck = excluded.stuck, outcome = excluded.outcome,
  asked_at = excluded.asked_at, uploaded_at = datetime('now');
```

学生改了卡（或者应用了勘误）再上传，老师那边看到的是最新内容，不会多出一行。

### Q11 按周统计（`cards.py:stats`）

```sql
SELECT date(reviewed_at, 'localtime', 'weekday 0', '-6 days') AS w, COUNT(*), SUM(grade = 'correct')
FROM review_log
WHERE date(reviewed_at, 'localtime') >= ?
GROUP BY w;
```

`'weekday 0'` 把日期推到本周日（已经是周日就不动），再减 6 天就是这周的周一。时间存的是 UTC，先加 `'localtime'` 再取日期，晚上 11 点的复习才不会算到第二天。新卡数用同样的写法统计 card.created_at。

## 五、页面截图

截图用演示数据（全部合成），学生是小胡，老师端是助教。

| 编号 | 内容 | 截图 |
| --- | --- | --- |
| 01 | 助教在「成员」页创建班级，得到邀请码 | ![助教建班、邀请码](screenshots/01-teacher-class.png) |
| 02 | 小胡在「班级」页填邀请码加入 | ![学生加入班级](screenshots/02-join.png) |
| 03 | 「导入」页上传 ChatGPT 导出的 ZIP | ![导入 ChatGPT 导出 ZIP](screenshots/03-import.png) |
| 04 | STEP 5 分析结果：每段会话的课程、知识点、标签和新卡 | ![STEP 5 分析结果](screenshots/04-analysis.png) |
| 05 | 「待确认」页 | ![待确认卡片](screenshots/05-pending.png) |
| 06 | 会话库搜“幻读”，在 AI 回答下写批注 | ![会话库搜索“幻读”、批注](screenshots/06-conversations.png) |
| 07 | 复习：先写答案，再翻面 | ![复习：先作答再翻面](screenshots/07-review.png) |
| 08 | 上传前的预览，个人信息已隐去 | ![上传前的脱敏预览](screenshots/08-upload.png) |
| 09 | 助教的「汇总」，按知识点 | ![老师汇总（按知识点）](screenshots/09-teacher-summary.png) |
| 10 | 助教打开小王的卡写勘误并下发 | ![写勘误并下发](screenshots/10-erratum.png) |
| 11 | 助教写 3NF 和 BCNF 的补充卡 | ![写补充](screenshots/11-supplement.png) |
| 12 | 小胡收到勘误，本机匹配到的卡和原句 | ![学生收到勘误](screenshots/12-erratum-applied.png) |
| 13 | 复习时翻面先看到“老师勘误” | ![复习时看到老师勘误](screenshots/13-review-corrected.png) |
| 14 | 助教的「下发记录」和每个学生的回执 | ![下发记录与回执](screenshots/14-receipts.png) |
| 15 | 「统计」页 | ![统计](screenshots/15-stats.png) |
| 16 | 「SQL 查询」页（Text2SQL） | ![SQL 查询（Text2SQL）](screenshots/16-sql.png) |
| 17 | 「导入记录」里撤销一次导入 | ![撤销导入](screenshots/17-undo-import.png) |

## 六、Text2SQL 评测

### C3 是什么

C3-SQL（Dong et al., 2023）是一种零样本的 Text2SQL 方法，三步：

1. Clear Prompting：先让模型从全部表里选出相关的表，再在这些表里选出相关的列，生成 SQL 时只给它这部分表结构。
2. Calibration with Hints：在提示词前面加一组固定的规则，纠正模型常见的毛病，比如问“多少”时不要把被计数的列也选出来、不要无必要地用 DISTINCT。我们另加了一条“按知识点统计时优先用 point_progress 视图”。
3. Consistency：用较高的温度独立采样多条 SQL（默认 5 条），各自执行，按执行结果分组投票，取票数最多的那组。

baseline 是把整库表结构和问题一次发给模型，让它直接写一条 SQL。实现都在 `text2sql.py`，两种方法用同一套只读执行。

### 评测怎么做

`eval/run_text2sql_eval.py` 在临时目录里用固定随机种子造一个合成库：40 段会话（4 门课，6 个来源平台），分析结果、复习卡（待确认、复习中、已删除都有）、复习记录、批注、标签，还有一条老师勘误改了两张卡、其中一张撤销了。时间按运行时刻往前推，所以“最近 7 天”“现在到期”这类题每次都有答案。

题目在 `eval/text2sql_cases.jsonl`，35 道，每道带标准 SQL：basic 16 道（单表计数为主），learner 19 道（学生会问的：多表连接、时间窗口、比例、反连接、视图）。每道题先执行标准 SQL 得到标准结果，再分别用两种方法生成并执行，结果按“值的多重集合”比较，忽略列名、行序和列序。生成失败、没通过只读校验、结果不同都算错。

### 结果

2026-12-13 运行，模型 `step-5`，C3 采样 5 条（全文见 [eval/text2sql_eval_result.md](../eval/text2sql_eval_result.md)）：

| 方法 | 正确 | 准确率 | basic | learner | 平均耗时 |
| --- | --- | --- | --- | --- | --- |
| baseline | 31/35 | 88.6% | 14/16 | 17/19 | 4.8 秒/题 |
| C3 | 32/35 | 91.4% | 15/16 | 17/19 | 26.5 秒/题 |

逐题看错题（`eval/text2sql_eval_detail.jsonl`）：

- 第 9 题“复习答对和答错各有多少次”，两种方法都把结果写成一行两列（答对数、答错数），标准答案是按 grade 分组的两行。数字都对，比较方式判它错。
- 第 22 题“最近 7 天复习了多少次”，两种方法生成的 SQL 和标准 SQL 一字不差，结果是 10，标准结果是 11。标准 SQL 在评测开始时执行，生成的 SQL 在两三分钟后执行，`datetime('now', '-7 days')` 跟着往后移，恰好有一次复习掉出了窗口。这是评测脚本的问题：应该让两边在同一时刻执行，或者把“现在”固定下来。
- 第 5 题 baseline 多选了一列 course_id，值的集合不同，算错。
- 第 19 题 baseline 请求被限流（HTTP 429），没有生成 SQL。
- 第 35 题 C3 用了 point_progress 视图按课程求和，但视图只包含归到知识点下的卡，没有知识点的卡漏掉了，数字偏少。这是唯一一道真正写错的题。baseline 没有那组提示规则，直接连 card 和 course，答对了；C3 很可能是被我们加的那条“优先用 point_progress”带偏了。

去掉第 9、22 题的比较方式和时间问题，以及第 19 题的限流，两种方法的差别只在第 5 题（baseline 多一列）和第 35 题（C3 用错视图），各错一道。C3 每题要发 7 次请求（选表、选列、5 次采样），平均耗时是 baseline 的 5 倍多。在这个规模的库上，整库表结构放进提示词也不长，C3 的选表选列没有带来明显好处。

## 七、测试

```bash
uv run --group dev python -m unittest discover -s tests
```

69 个测试，全部通过。测试用临时数据库和 `tests/helpers.py` 里编写的几段对话（可重复读与幻读、AI 把第三范式说成消除部分依赖后被学生纠正、TLB 没懂），所有模型密钥变量清空，不连网络；需要模型的地方用替身。

| 文件 | 测试数 | 测什么 |
| --- | --- | --- |
| test_analysis.py | 13 | 规则判断 ai_wrong 和 stuck、条件句里的“更正”不算认错、按关键词猜课程、发给模型前脱敏并编号、超长对话截断、模型失败改用规则、新知识点、重新分析保留已确认和已删除的卡、8 段并发 |
| test_library.py | 13 | 新建、续导、跳过、历史对不上时跳过且不留批次、时间统一成 UTC、撤销批次删掉续上的消息、FTS 和 LIKE 两条搜索路径、筛选分页、标签、改课程知识点、批注、预置课程 |
| test_text2sql.py | 10 | 只读校验、结果指纹忽略行序列名、提示词里有每张表、只读连接和行数上限、12 个模板都能执行、没有模型时用模板、baseline 和 C3 投票（模型替身）、模型连不上时退回模板、35 道题的标准 SQL 都能执行 |
| test_group.py | 9 | 建班、上传、下发勘误和补充、学生预览匹配、应用、撤销、回执全流程；上传只能是复习中的卡并且已脱敏；待确认的卡也能被勘误匹配、只改选中的卡；勘误草稿走模型和模型失败时走规则；逐句匹配、规则草稿、纠错批注的文字 |
| test_app.py | 6 | 从导入到分析、确认、复习、统计的完整流程；会话库接口；所有错误都是中文；老师身份、演示身份、没加入班级；扫描本机；首页 |
| test_cards.py | 6 | SM-2 间隔、卡片 JSON 的字段、手动做卡配对提问和回答、确认删除修改和列表、复习流程、统计和导出 |
| test_server.py | 5 | 建班、加入、令牌只存哈希；老师和学生的权限；上传、汇总、成员；下发和回执；不同班级互相看不到 |

`.github/workflows/readme-screenshot.yml` 在代码、界面或演示语料改动时用 `tools/capture_home.py` 生成一套演示库（规则模式，不调模型）并截 README 首页图，等于在 CI 上把 `seed_demo.py` 的整条流程跑了一遍。
