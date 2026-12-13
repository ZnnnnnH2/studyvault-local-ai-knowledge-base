# 导入体检与小组共性问题

中期展示时老师提了两点：一是能不能给出**多人问题的汇总**，二是能不能从多个人的问题里看出**共同的发现**，让几个人一起用起来。这一页说明 StudyVault 为此做的三件事：

1. **导入体检**：刚导入的几百段对话里还没有任何批注，错题本是空的。体检用本机规则在对话里找“你指出后 AI 承认说错”“到最后还说没懂”的地方，作为候选列在错题本顶部，学生确认后才算错题。
2. **小组共性问题汇总**：每个成员把错题本同步到小组（发送前逐条预览，隐私在本机隐去）。小组按知识点统计几个人卡住、几个人已弄懂，把不同人用不同说法问的同一个问题归成一组，列出 AI 对好几个人说过的同一个错误说法。汇总可以导出成 Markdown 交给老师。
3. **组内回查**：别人发现的 AI 错误，你可能也听过，只是当时没发现。回查会在你同一知识点的 AI 回答里找相似的说法，并标出是哪一句。

三件事都不调用大模型，只读本机数据库，规则和阈值都写在代码里。

## 演示：三个学生加助教的数据库期末互助组

演示数据全部是合成的。“我”（小张）用附带的 90 段演示对话。小王、小胡的对话由 `staging/generate_classmates_corpus.py` 生成：DeepSeek 按三种说话风格写对话，推理模型逐段核查，有问题就修复，直到全部通过。其中两种风格（语料里叫小林、小周，对课本熟、爱追问）的对话归小王，两人都问过的同一道题只留一段；第三种（信任 AI）归小胡。

三人问的是同几个难点，比如 HAVING 的执行顺序、2PL 和死锁、可重复读与幻读、3NF 和 BCNF。其中 AI 在小胡的 4 段对话里说了错误说法，他都没发现。

```powershell
uv run python tools/seed_group_demo.py          # 生成 demo/group/ 下的 5 个库（小组、助教、三个学生），已在 .gitignore 里
```

脚本让每个人都走一遍真实流程：

1. 导入对话，然后体检。
2. 本人把待确认的错题加入错题本，或者忽略。
3. 把一部分标成“标为已掌握”。
4. 加入小组，预览后同步。

“我”的待确认错题不做处理，留着在演示时现场确认。

然后开三个窗口（或者用 `uv run python deploy/run_demo.py` 一次启动全部）：

```powershell
# 小组服务
$env:STUDYVAULT_GROUP_DB = 'demo/group/group.db'; uv run uvicorn group_server:app --host 127.0.0.1 --port 8766
# 小张（我）
$env:STUDYVAULT_DB = 'demo/group/me.db'; uv run uvicorn app:app --host 127.0.0.1 --port 8765
# 小胡
$env:STUDYVAULT_DB = 'demo/group/hu.db'; uv run uvicorn app:app --host 127.0.0.1 --port 8767
```

| 步骤 | 打开 | 看什么 |
| --- | --- | --- |
| 1 | 小张 · 错题本 | 顶部“待确认的错题”列出 8 条，每条写明检测依据（例如“会话结束时仍有疑问”）。点“加入错题本”，或者先“编辑”再加入；点“忽略”的条目以后不会再提示。 |
| 2 | 小张 · 小组库 | “共性问题汇总”默认显示组里人最多的那门课。左侧按未掌握的人数排序：事务与并发 3 人未掌握，SQL 与查询 2 人。点一个知识点，右侧列出常见疑问和 AI 在这里答错过的地方。 |
| 3 | 同一面板 | “多人遇到的 AI 答错”：HAVING 的执行顺序、2PL 能否防死锁等 5 处，各有 2 人发现。 |
| 4 | 同一面板 | 点“同步错题本…”，对话框逐条列出将发送的内容，可以取消勾选，也可以改成“只同步数量”。 |
| 5 | 同一面板 | 点“导出 Markdown”，得到一份按知识点排好的汇总，不含任何人的昵称。 |
| 6 | 小胡 · 小组库 | 点“回查你的会话”。别人发现的 4 处 AI 错误，在小胡自己的会话里都找到了对应的回答，并引出原句，例如“关于死锁，2PL 可以保证不会发生死锁……”。点“加入待确认”，回到错题本确认。 |

![错题本顶部的待确认错题：每条写明检测依据，可以加入、编辑或忽略](screenshots-group/01-checkup-inbox.png)

![共性问题汇总：左侧按未掌握的人数排序，右侧是所选知识点的常见疑问和 AI 答错过的地方](screenshots-group/02-group-summary.png)

![多人遇到的 AI 答错，可以导出给老师，也可以用来回查自己的会话](screenshots-group/03-shared-ai-errors.png)

![同步前逐条预览：可取消勾选，或只同步数量；隐去的个人信息会标出来](screenshots-group/04-sync-preview.png)

![小胡的回查结果：组里发现的 4 处 AI 错误，在他自己的会话里都找到了说错的那一句](screenshots-group/05-recheck.png)

## 隐私：小组收到什么、收不到什么

同步的单位是错题本里的一条错题。小组只收到这些字段：

- 课程名、知识点名、类型（疑问 / AI 答错 / 常错卡）
- 一句话内容（≤400 字）
- 是否已弄懂
- 一个不透明编号

不发送会话标题、原消息和个人库里的编号。

| 环节 | 做法 |
| --- | --- |
| 发送前 | 内容先过本机隐私规则：凭据（API key、口令）、姓名、学号、邮箱、手机号、身份证号一律替换成「〔学号已隐去〕」这类占位。预览里标出每条隐去了什么。 |
| 预览与同步 | 预览返回全部条目和一个回执（条目列表的 SHA-256）。同步时个人库重新生成列表，回执对不上（错题本在这期间变了）就返回 409，要求重新预览，所以发出去的一定是你看过的。 |
| 只同步数量 | 内容字段留空，小组只能统计人数，不能看到问题原文。 |
| 不透明编号 | `HMAC(本机密钥, [服务器, 小组, 类型, 本地编号, 知识点])` 取前 32 位。同一条错题再同步时能对上，小组却推不出本地编号；换一个小组，编号也不同。 |
| 汇总 | 只显示人数，不显示昵称；“我也在其中”只在自己的页面上显示。 |
| 撤回 | 每次同步都是整体对齐：取消勾选或删掉的条目会从小组移除，弄懂了的条目状态随之更新。 |

## 数据库设计

个人库新增 `mistake_candidate`（`errorbook_schema.sql`）：

```sql
CREATE TABLE mistake_candidate (
    candidate_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    annotation_type TEXT NOT NULL CHECK(annotation_type IN ('QUESTION','CORRECTION')),
    rule TEXT NOT NULL CHECK(rule IN ('pushback_admitted','self_corrected','ends_confused','repeated_confusion','group_recheck')),
    evidence TEXT NOT NULL, suggestion TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PROPOSED' CHECK(status IN ('PROPOSED','CONFIRMED','REJECTED')),
    annotation_id INTEGER UNIQUE REFERENCES annotation(annotation_id) ON DELETE SET NULL,
    detected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, decided_at TEXT,
    UNIQUE(owner_id, message_id, annotation_type),            -- 同一条消息同一类只提一次
    CHECK(status = 'PROPOSED' OR decided_at IS NOT NULL),     -- 处理过的必须有处理时间
    CHECK(annotation_id IS NULL OR status = 'CONFIRMED'));    -- 只有确认的才挂批注
```

候选只是建议，错题本仍然只读 `annotation`。

- **确认**：在同一事务里写入一条批注，并把候选状态改成 `CONFIRMED`。
- **拒绝**：候选记录保留，下次体检时 `ON CONFLICT DO NOTHING` 会跳过它，确认率可以直接用 `COUNT` 算出来。
- **已有批注**：已经记过同类批注的消息不再提候选。

导入时 `import_parsed` 在同一个事务里对新会话跑一次体检。

小组库新增两张表（`group_server.py`）：

- `shared_issue(member_id, issue_key, kind, course, point, topic_key, content, resolved)`，约束 `UNIQUE(member_id, issue_key)`，索引 `(topic_key, member_id)`。
- `member_issue_sync(member_id, synced_at, item_count)`：记录谁同步过，用来区分“没同步”和“同步了但没有错题”。

`topic_key` 是课程名加知识点名做 Unicode 折叠后的结果，所以“SQL 与查询”和“sql与查询”算同一个知识点。

“几个人卡住”用一条 CTE 算出：先按“知识点 × 成员”聚合，再按知识点汇总。

```sql
WITH scoped AS (SELECT i.* FROM shared_issue i JOIN group_member m USING(member_id)
                WHERE m.group_id = :group AND (:course IS NULL OR i.course = :course)),
per_member AS (SELECT topic_key, member_id, COUNT(*) AS items, SUM(resolved = 0) AS open_items
               FROM scoped GROUP BY topic_key, member_id)
SELECT topic_key, COUNT(*) AS members,
       SUM(open_items > 0) AS stuck,      -- 还有没弄懂的条目
       SUM(open_items = 0) AS cleared     -- 记过错、现在都弄懂了
FROM per_member GROUP BY topic_key ORDER BY stuck DESC, open_items DESC;
```

## 规则与算法

### 体检规则（`mistake_detect.py`）

| 规则 | 触发条件 | 记为 |
| --- | --- | --- |
| `pushback_admitted` | 学生反驳（“不对”“课本上说”“有反例”），紧接着 AI 承认（“你说得对”“抱歉，我前面说错了”） | 被反驳的那条 AI 回答，类型为 AI 答错 |
| `self_corrected` | AI 在后面主动更正，而且必须指回前文（“我前面说错了”“更正一下之前的结论”）；条件句（“若……我会更正”）不算 | 被更正的回答，类型为 AI 答错 |
| `ends_confused` | 最后一条学生消息还在说“还是没懂”“我卡在……” | 那条提问，类型为疑问 |
| `repeated_confusion` | 同一段对话里两次以上说没懂 | 最后一次，类型为疑问 |
| `group_recheck` | 组内回查后，学生手动加入 | 那条 AI 回答，类型为 AI 答错 |

规则只扫描每条消息开头的 600 字（承认语只扫 320 字），并跳过代码块。

### 相似问题归组（`group_insights.py`）

只在同一知识点、同一类（疑问 / AI 答错）内比较，步骤如下：

1. 去掉标签（“你：”“AI 更正：”“其他成员发现：”，以及旧版的“学生指出：”）、客套话和疑问词。
2. 把剩下的文字切成相邻两个字一组的片段，按 IDF 加权。文本少于 10 条时频率没有意义，改为等权。
3. 两条文本加权重叠系数 ≥ 0.25 时连一条边，用并查集合并成组。

每组的代表句取“与组内其他条目最相似的那条未弄懂条目”，其余不同说法作为变体列出。

### 组内回查（`group_issues.py`）

1. 只取别人发现、我自己还没记过的 AI 错误。
2. 只看我在同一知识点、还没标过 AI 答错的 AI 回答。
3. 每种说法单独计算覆盖率：发现文本的双字片段有多少比例出现在我的回答里。不合并计算，是为了避免一条长笔记稀释一条简短准确的说法。
4. 覆盖率 ≥ 0.3，而且不低于最佳匹配的 80%，才列出来。
5. 在命中的回答里，用余弦相似度找出最像的一句展示出来。markdown 表格行跳过。

## 效果

| 项目 | 结果 | 怎么得到 |
| --- | --- | --- |
| 体检 · AI 答错 | 合成语料 22 处植入的错误全部找到，22 处都落在出错的那条消息上；68 段没有植入错误的对话里误报 0 次 | `uv run python eval/run_mistake_detect_eval.py`，详见 [eval/mistake_detect_result.md](../eval/mistake_detect_result.md) |
| 体检 · 疑问 | 17 段“到最后还没懂”的对话找到 16 段；73 段其他对话里误报 0 次 | 同上 |
| 体检 · 留出集 | 规则定下后才生成的 21 段同学对话：学生指出的 AI 错误找回 6/7，“到最后没懂”找回 8/9，真正的误报 1 处；学生没发现的 4 处 AI 错误，规则一处也没提（本来就看不到） | 同上，“留出集”一节附逐条错误分析 |
| 体检 · 真实对话 | 在作者本机的真实对话上，收紧规则后命中 18 个不同句子，人工逐条看过，没有明显误报。只报告计数，内容不出本机 | `--real-db` 参数，只读打开 |
| 小组汇总 | 3 人里，事务与并发 3 人卡住、SQL 与查询 2 人；HAVING 执行顺序这个 AI 错误 2 人发现，第 3 人（小胡）没发现 | `tools/seed_group_demo.py` 输出 |
| 组内回查 | 小胡没发现的 4 处 AI 错误全部找回，每处给出的原句都是 AI 说错的那一句；另外多列出 1 条正确的口诀回答，学生看原文后可以忽略 | 同上，并在页面上核对 |

体检的规则是在附带的 90 段合成语料上调过的，所以第一、二行的数字偏乐观；留出集和真实对话这两行更能说明在没见过的数据上表现如何。

## 限制

- 体检只认中文的反驳和承认语。学生没反驳、AI 也没改口的错误，规则看不出来，这正是组内回查要补的。
- 归组用的是字面相似度：同一个困惑换了完全不同的词，就会分成两组。演示数据里三个人对“除运算”的困惑各不相同，汇总如实显示为三组单人问题，但知识点层面仍算作 3 人卡住。
- 回查只比较同一知识点内的回答，对话没归到知识点上就查不到。在错题本里点“用 AI 建议知识点”可以先补上归类。
