# 课程需求与验收

StudyVault 的核心只有一条线：把和 AI 的学习对话导进来，从里面找出没懂的地方和 AI 答错的地方，收进错题本，复习到掌握为止。其余功能都是为这条线服务的，或者是课程《需求分析.md》里三组 16 项需求要求的扩展。这份文档先说明功能怎么分层，再逐项对照需求、说明关键的关系设计，最后给出验证结果。使用步骤见[带截图的系统使用说明](系统使用说明.md)。

## 功能分层

| 层次 | 功能 | 在界面上的位置 |
| --- | --- | --- |
| 核心 | 导入会话 → 导入体检提出待确认的错题 → 错题本按知识点排序 → 生成复习卡 → SM-2 复习到连续答对 | 资料管理 › 导入，复习备考 › 错题本、复习 |
| 支撑 | 会话库阅读与批注、搜索、知识点与标签词库、统计、Text2SQL 问答 | 会话库，知识管理 › 词库，问答与统计 |
| 小组 | 同步错题本、多人共性问题汇总、用组内发现的 AI 错误回查自己的会话、分享片段前的隐私预览 | 知识管理 › 小组库 |
| 课程扩展 | 章节与专题夹、增量导入与批次管理、资料问答、答案对比、备考计划、函数依赖检验、数据库实验 | 知识管理 › 知识整理，问答与统计 › 答案对比，复习备考 › 备考 |

演示和汇报只需要走核心这一行，必要时打开小组库。课程扩展的功能按下面的需求表逐项验收，演示时挑一两个和数据库设计有关的展示即可。

## 需求对照

| 需求 | 使用路径与可观察结果 | 数据关系或实现位置 |
| --- | --- | --- |
| 一·1 统一归类 | 批注明确选择知识点时，错题本、笔记和统计使用同一关联；未选时继承会话主知识点 | `effective_annotation_point`、`effective_card_point`、`knowledge.point_statistics` |
| 一·2 增量导入 | 上传续聊，预览后保留已有消息 ID，原笔记和卡片继续可用 | `app.import_parsed`、`import_history`、`message_origin` |
| 一·3 中文混合搜索 | 在会话库切换中文混合搜索并打开命中消息；知识整理可建立本地向量索引 | `knowledge_search.py`、`message_embedding` |
| 一·4 课程章节 | 从第 0 至第 11 章下钻到相关会话，支持导入章节目录并查看无记录的章节 | `syllabus_chapter`、`knowledge.chapter_matches` |
| 一·5 跨课程专题夹 | 同条消息可同时收进两个专题夹，仍能打开同一份原文 | `topic_folder`、`topic_folder_message` |
| 一·6 双答案对比 | 挑选已有回答、打乱顺序、提交结论与原句，再揭晓模型与平台 | `message_question`、`answer_comparison`、`learning_lab.comparison_result` |
| 一·7 双向来源追踪 | 卡片追溯到来源批注、消息、文件、批次；从批次统计后续笔记和卡片 | `review_origin`、`message_origin`、`import_item` |
| 一·8 图形统计与周报 | 统计页按课程、模型和月份展示回答条数；按自然周生成可下载周报 | `message_model`、`review_log`、`learning_lab.weekly` |
| 一·9 函数依赖 | 从当前样本检验“知识点名 → 课程”，添加跨课程同名词后可查看冲突双方 | `knowledge.py`、`knowledge_point`，由样本实时计算 |
| 二·1 资料问答 | 勾选会话或资料，查看回答引用并打开出处，可选择本机模型 | `study_material`、`study_share.retrieve`、`study_share.answer_question` |
| 二·2 分支树 | 对 ChatGPT 可见分支按父链阅读。资料问答也可从旧回答分叉追问 | `imported_branch_link`、`message_question`、`qa_turn` |
| 二·3 批次管理 | 批量归档可恢复；整批删除前预览影响，仍由其他批次引用的记录保留 | `archived_conversation`、`import_history.deletion_impact` |
| 三·1 复习计划 | 填写或导入日期、章节、每日预算，生成逐日清单，勾选后刷新仍保存 | `exam_plan`、`exam_task`、`learning_lab.schedule` |
| 三·2 薄弱考题 | 核对往年题和网络资料，结合尚未解决的疑问及常错卡选题，可回到历史会话 | `exam_source_question`、`learning_lab.practice_questions` |
| 三·3 小组知识库 | 两个个人库以不同成员身份加入同一小组，读取已发布内容 | 个人服务默认端口 8765，小组服务 8766，`group_server.py` |
| 三·4 隐私预览 | 查看个人原文与待发布文本、确认命中项、限定摘录范围，再提交分享 | `study_share.review`、`privacy.py` 与小组发布接口 |

## 关系设计

```mermaid
erDiagram
    IMPORT_BATCH ||--o{ IMPORT_ITEM : contains
    CONVERSATION ||--o{ IMPORT_ITEM : received_in
    IMPORT_ITEM ||--o{ MESSAGE_ORIGIN : includes
    MESSAGE ||--o{ MESSAGE_ORIGIN : observed_in
    MESSAGE ||--o| MESSAGE_MODEL : reports
    REVIEW_CARD ||--o| REVIEW_ORIGIN : derived_from
    ANNOTATION o|--o{ REVIEW_ORIGIN : generates
    MESSAGE ||--o{ TOPIC_FOLDER_MESSAGE : collected_in
    TOPIC_FOLDER ||--o{ TOPIC_FOLDER_MESSAGE : includes
    MESSAGE ||--o{ ANSWER_COMPARISON : answer_a
    MESSAGE ||--o{ ANSWER_COMPARISON : answer_b
    COURSE ||--o{ SYLLABUS_CHAPTER : outlines
    COURSE ||--o{ EXAM_PLAN : studies
    EXAM_PLAN ||--o{ EXAM_TASK : schedules
    KNOWLEDGE_POINT ||--o{ EXAM_SOURCE_QUESTION : tested_by
    QA_TURN o|--o{ QA_TURN : branches
```

**消息与批次是多对多关系。** 重复出现的消息只保存一份正文，关联表记录每次看见它的文件。笔记引用稳定的消息主键，不依赖文件名、批次号或显示顺序。归档只影响可见性；删除前计算影响时，要把其他来源的引用算进去。

**知识点名称只在课程内唯一。** 数据库约束是 `UNIQUE(course_id, point_name)`，两门课可以有同名知识点。当前数据里没有反例，只能说明样本满足“名称决定课程”，所以它作为可检查的函数依赖展示，不设成全局唯一约束。

**对比判断与来源分开返回。** 展示 A/B 前服务器随机分配两侧，隐去平台与模型名称；判断提交前的响应不含两侧的来源。提交时检查引用的原句确实属于所选的一侧。判断是学生的学习记录，系统不据此给模型算正确率。

**备考排序使用两类依据。** 试卷按出处去重，网络资料按链接去重；未解决的疑问、AI 答错和不稳定的复习卡反映个人掌握情况。两类依据都有的知识点排在前面。外校公开练习显示出处与改编说明，本校出题概率没有数据，不给估计值。

## 课程评分对照与演示

课程评分为背景与需求理解 20 分、功能完成与展示 30 分、数据库设计与数据读取 25 分、合理使用大模型辅助 15 分、汇报表达 10 分。

- **背景与需求**：开场用自己测到的数：生成合成语料时，推理模型核查出 90 段里有 27 段“正确答案”带着 51 处计划外的错误（见 [PROJECT_REPORT.md](PROJECT_REPORT.md) 背景一节）。作者 5 段真实学习会话里，有 2 处 AI 答错被学生当场指出（见[体检评测](../eval/mistake_detect_result.md)）。
- **功能展示**：走核心这一行。`--demo` 之后再加 `--real-sample`，错题本里同时有合成和真实会话的待确认错题。
- **数据库**：三个可复现的对照实验。一是先建卡再续导，前后卡片和消息主键不变，只增加来源记录；二是在两门课下建同名知识点，函数依赖从成立变成出现反例，复合唯一约束和原笔记的归属不受影响；三是数据库实验页上，2 万行到期卡查询加索引前后从 64,550 条虚拟机指令降到 195 条，两组有序结果的摘要一致，另用两条真实连接演示提交、外键失败回滚和读事务快照。
- **大模型辅助**：见下一节。

## 大模型在项目里做了什么

| 环节 | 大模型做的 | 人做的 |
| --- | --- | --- |
| 立意 | 提出改成错题本的方案，指出刚导入的库里错题本是空的 | 决定改成“AI 对话错题本”，决定加导入体检和小组共性问题 |
| 演示数据 | DeepSeek 按话题写对话，deepseek-reasoner 逐段核查并修复计划外错误 | 手写 4 门课、19 个知识点、90 个话题和每段要埋的 22 处 AI 错误 |
| 真实样本 | 无 | 从本机挑 5 段学习会话，逐条读完脱敏结果，标注体检真值 |
| 代码 | Claude Code、Codex 写了大部分实现和测试 | 定需求和验收标准，审阅每个 PR，否决不合格的界面和文案 |
| 产品功能 | Text2SQL（DeepSeek，C3 方法）、AI 建议知识点、资料问答（本机 Ollama） | 决定哪些功能会发送会话内容，并把它们做成点击才运行 |
| 评测 | 无 | Text2SQL 40 题、体检规则在合成、留出和真实样本上的评测，题目和真值都是人写的 |

体检规则本身不调用大模型，是本机规则，所以导入时不会把会话发出去。

## 验证结果

- **自动化测试**：单元与接口测试约 300 项，浏览器检查 34 套，用临时库和合成数据运行。阶段验收的逐项记录见 [PHASE_ONE_ACCEPTANCE.json](PHASE_ONE_ACCEPTANCE.json)、[PHASE_TWO_ACCEPTANCE.json](PHASE_TWO_ACCEPTANCE.json)、[PHASE_THREE_ACCEPTANCE.json](PHASE_THREE_ACCEPTANCE.json)。
- **规模**：2,200 条合成消息、每条 240 个汉字时，完整会话详情响应约 1.98 MB，定位到第 2,150 条消息的 30 条阅读窗口约 28 KB，本机五次请求的中位时间分别为 16.8 毫秒和 6.8 毫秒。[知识检索规模实测](../eval/knowledge_scale_result.md)
- **搜索**：真实 bge-m3 在 10 道有直接来源的留出题中，10 道把对应会话排进前五，9 道排第一。[检索题集与局限](../eval/knowledge_relevance_result.md)
- **资料问答**：24 道合成问题分开发和留出两组。留出组 7 道可回答题，7B 模型收尾版本全部答对且引用正确；5 道资料里没有答案的题，直接摘录模式都只返回摘录，模型仍会在 2 到 3 道上生成回答。[逐题结果](../eval/qa_grounding_result.json)

| 留出集 | 可回答题涵盖全部标注事实且引用正确（共 7 题） | 无答案题明确说明依据不足（共 5 题） | 无答案题返回摘录 | 无答案题仍生成回答 |
| --- | ---: | ---: | ---: | ---: |
| 1.5B 改动前 | 1 | 0 | 0 | 5 |
| 1.5B 收尾版本 | 5 | 1 | 2 | 2 |
| 7B 改动前 | 6 | 0 | 0 | 5 |
| 7B 收尾版本 | 7 | 0 | 2 | 3 |
| 直接摘录 | 7 | 0 | 5 | 0 |

- **体检规则**：合成语料找回 22/22 处 AI 答错，留出集 6/7，真实样本 2/2（真实样本是改规则时看过的，算开发集）。[体检评测](../eval/mistake_detect_result.md)
- **Text2SQL**：40 题评测保留原实验日期与口径。[评测结果](../eval/text2sql_eval_result.md)

各扩展功能的详细说明：[导入与导出](IMPORT_HISTORY.md) · [保存的搜索](SAVED_SEARCHES.md) · [章节归类](CHAPTER_REVIEW.md) · [函数依赖检验](DEPENDENCY_REVIEW.md) · [资料问答与小组知识库](STUDY_SHARE.md) · [体检与小组共性问题](GROUP_INSIGHTS.md)
