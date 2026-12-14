# Text2SQL 执行准确率：baseline 和 C3-SQL

- 数据库：合成学期库（40 段会话 + 卡片、复习、批注、勘误，固定随机种子） · 模型：`step-5` · C3 采样数：5 · 用例数：35
- 指标：execution accuracy（生成 SQL 的执行结果和标准 SQL 一致，忽略列名、行序、列序）
- 运行时间：2026-12-13 19:15，并发跑完共 172 秒；逐题 SQL 和 C3 诊断见 `eval/text2sql_eval_detail.jsonl`

| 方法 | 正确 | 准确率 | 平均耗时 |
| --- | --- | --- | --- |
| baseline | 31/35 | 88.6% | 4.8 秒/题 |
| c3 | 32/35 | 91.4% | 26.5 秒/题 |

### 分档

| 档 | 题数 | baseline | c3 |
| --- | --- | --- | --- |
| basic | 16 | 14/16 | 15/16 |
| learner | 19 | 17/19 | 17/19 |

## 逐题结果

| # | 档 | 问题 | baseline | C3 | C3 胜出票 / 可执行（分组） | C3 选的表 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | basic | 一共有多少个会话？ | 对 | 对 | 5/5（5） | conversation |
| 2 | basic | 一共有多少条消息？ | 对 | 对 | 5/5（5） | message |
| 3 | basic | 我自己发了多少条消息？ | 对 | 对 | 5/5（5） | message |
| 4 | basic | AI 回复了多少条消息？ | 对 | 对 | 5/5（5） | message |
| 5 | basic | 每门课程各有多少个会话？ | 错 | 对 | 1/1（1） | course, conversation |
| 6 | basic | 每个来源平台各有多少个会话？ | 对 | 对 | 5/5（5） | conversation, source |
| 7 | basic | 笔记、疑问、纠错三类批注各有多少条？ | 对 | 对 | 4/5（4 / 1） | annotation |
| 8 | basic | 复习中的卡片一共有多少张？ | 对 | 对 | 4/4（4） | card |
| 9 | basic | 复习答对和答错各有多少次？ | 错 | 错 | 5/5（5） | review_log |
| 10 | basic | 还没分析过的会话有多少个？ | 对 | 对 | 5/5（5） | conversation |
| 11 | basic | 一共有多少个知识点？ | 对 | 对 | 5/5（5） | knowledge_point |
| 12 | basic | 有多少个不同的标签？ | 对 | 对 | 5/5（5） | tag |
| 13 | basic | 待确认的卡片有多少张？ | 对 | 对 | 2/2（2） | card |
| 14 | basic | 标题里包含“索引”的会话有哪些？列出标题。 | 对 | 对 | 5/5（5） | conversation |
| 15 | basic | 一共导入过几次？ | 对 | 对 | 3/3（3） | import_batch |
| 16 | basic | 老师加的纠错批注有多少条？ | 对 | 对 | 5/5（5） | annotation |
| 17 | learner | 哪门课 AI 答错的卡最多？只给课程名。 | 对 | 对 | 4/5（4 / 1） | card, knowledge_point, course |
| 18 | learner | 每个知识点有几张没懂的卡？只列有的知识点，给知识点名和张数。 | 对 | 对 | 5/5（5） | knowledge_point, card |
| 19 | learner | 现在到期要复习的卡有多少张？ | 错 | 对 | 5/5（5） | card |
| 20 | learner | 逾期超过 3 天还没复习的卡有哪些？列出正面。 | 对 | 对 | 5/5（5） | card |
| 21 | learner | 累计答错 2 次及以上的卡有哪些？列出正面。 | 对 | 对 | 5/5（5） | card |
| 22 | learner | 最近 7 天复习了多少次？ | 错 | 错 | 5/5（5） | review_log |
| 23 | learner | 每门课的复习答对率是多少？列出课程名和答对次数占全部复习次数的比例（0 到 1 的小数，保留两位），没复习过的课不列。 | 对 | 对 | 5/5（5） | review_log, card, conversation, course |
| 24 | learner | 哪些知识点有会话，但还没有复习中的卡？列出知识点名。 | 对 | 对 | 5/5（5） | point_progress, knowledge_point |
| 25 | learner | 已经上传给老师的卡有多少张？ | 对 | 对 | 5/5（5） | card |
| 26 | learner | 来自 ChatGPT 的会话里，有多少个会话至少有一张 AI 答错的卡？ | 对 | 对 | 5/5（5） | card, conversation, source |
| 27 | learner | 每个月各开始了多少个会话？列出月份（形如 2026-09）和数量。 | 对 | 对 | 5/5（5） | conversation |
| 28 | learner | 平均每个会话有多少条消息？保留一位小数。 | 对 | 对 | 4/5（4 / 1） | conversation, message |
| 29 | learner | 被老师勘误改过、而且修改现在还生效的卡有几张？ | 对 | 对 | 5/5（5） | card_change, card |
| 30 | learner | 当前连续答对 3 次及以上的卡有多少张？ | 对 | 对 | 5/5（5） | card |
| 31 | learner | ease 低于 2.5 的卡有几张？ | 对 | 对 | 5/5（5） | card |
| 32 | learner | 我发过的最长的一条消息在哪个会话里？只给会话标题。 | 对 | 对 | 5/5（5） | message, conversation |
| 33 | learner | 每门课各有多少张卡至少答错过一次？列出课程名和张数，没有的课不列。 | 对 | 对 | 4/5（4 / 1） | card, review_log, conversation, course |
| 34 | learner | 写了“卡在哪”的待确认卡有多少张？ | 对 | 对 | 5/5（5） | card |
| 35 | learner | 每门课各有多少张没懂的卡和多少张 AI 答错的卡？列出课程名、没懂张数、AI 答错张数，两者都为 0 的课不列。 | 对 | 错 | 5/5（5） | point_progress, knowledge_point, course |
