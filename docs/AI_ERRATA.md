# AI 勘误、学情简报与闭卷验证

学生现在卡住了多半去问 AI，不再问老师和助教。这带来两个问题，这一页说明 StudyVault 怎么处理。

1. **老师看不到全班卡在哪，也看不到 AI 教错了什么。** 同一门课里，AI 会把同一个错误说法讲给好几个学生（演示语料里“HAVING 在 GROUP BY 之前执行”出现在 4 个人的库里）。单个学生发现不了，就算有人发现了，别人也不知道。
2. **问过 AI 不等于自己会。** 作业交上去了，知识点却是 AI 替你过的，到闭卷考试才暴露。

对应的三个功能：

- **AI 勘误**（小组库）：成员提交一条 AI 错误说法，组内确认后，每个人在自己电脑上回扫个人库，找出说了这句话的 AI 回答，以及由它派生出的批注、复习卡和专题夹，然后在一个事务里统一修订，修订可以撤销。小组只收到数量。
- **学情简报**（小组库）：给老师或助教看的一页，列出卡住人数最多的知识点、影响人数最多的 AI 错误，以及多人遇到但还没整理成勘误的 AI 答错。可以导出 Markdown。
- **闭卷验证**（复习备考）：按知识点统计你问了几天 AI、隔几天又回来问了几次、几次一上来就要答案，再看你离开 AI 闭卷答对过几次。没验证过的知识点，用你当时问 AI 的原话出题，作答时不显示 AI 的回答。

## 隐私：原文不出本机

| 数据 | 存在哪 | 小组能看到吗 |
| --- | --- | --- |
| 会话原文、批注、复习卡 | 个人库（本机 SQLite） | 看不到 |
| 勘误：知识点、错误说法、正确说法、依据 | 小组库 | 能看到；提交前先过 `privacy.py`，姓名、学号、邮箱等会被隐去 |
| 投票（同意、有异议） | 小组库 | 只显示票数 |
| 回扫结果 | 小组库 `erratum_report` | 只有数量：几处回答、几条批注、几张复习卡、是否已修订。这张表里没有会话编号、标题或原文字段，测试会检查这一点 |

“让 AI 核对”是可选的，要点一下才会发生。它只发送规则选出的那句话和前后各一句（先过隐私规则），以及勘误本身，不发送整段会话。

## 数据库设计

### 小组库（`group_errata.py`）

```
erratum(erratum_id, group_id, erratum_key, author_id, course, point, topic_key, claim_key,
        wrong_claim, correct_claim, basis, created_at, withdrawn_at)
  部分唯一索引 erratum_live_claim(group_id, topic_key, claim_key) WHERE withdrawn_at IS NULL
erratum_vote(erratum_id, member_id, verdict)            PK(erratum_id, member_id)
erratum_report(erratum_id, member_id, answers, notes, cards, fixed)   PK(erratum_id, member_id)
group_member.role  'owner' | 'member'
```

- **状态不存，由视图算出。** `erratum_state` 用两个 CTE 分别聚合投票和回扫报告：两票同意，或者小组创建者同意，就是“已确认”；异议票不少于同意票是“有异议”；撤回的不显示。规则改了只需要改视图，不用迁移数据。
- **同一句错误说法只留一条。** 部分唯一索引只约束未撤回的勘误。重复提交会变成投一票同意，撤回之后可以重新提交。
- **回扫报告每人每条一行**，用 `INSERT … ON CONFLICT DO UPDATE` 覆盖，重扫不会重复计数。

### 个人库（`errata_schema.sql`、`errata.py`）

**派生关系图 `lineage_edge` 是视图**，每一行是一条“由 src 派生出 dst”的边，全部来自已有外键：

```
message ──annotation.message_id──▶ annotation ──review_origin──▶ review_card
message ──review_card.message_id──▶ review_card
message ──topic_folder_message──▶ topic_folder
```

影响范围用递归 CTE 从命中的回答出发沿这些边往下走，`UNION` 去重，可以防止环：

```sql
WITH RECURSIVE walk(node_type, node_id, depth) AS (
    SELECT 'message', :message_id, 0
    UNION
    SELECT e.dst_type, e.dst_id, w.depth + 1
    FROM walk w JOIN lineage_edge e ON e.src_type = w.node_type AND e.src_id = w.node_id
    WHERE w.depth < 6)
SELECT node_type, node_id, MIN(depth) FROM walk WHERE depth > 0 GROUP BY node_type, node_id;
```

往上则沿 `message_origin → import_item → import_batch` 找到这条回答是哪一批导入的。每张复习卡另外统计 `review_log` 里答对的次数，也就是你按错误答案答对过几次。

**修订是一个事务**（`BEGIN IMMEDIATE`），依次做下面几件事：

1. 在回答上加一条 `CORRECTION` 批注，以“小组勘误：”开头，于是它会进入错题本。
2. 受影响的复习卡在答案后面写上正确说法，`due_at` 改为现在，`interval_days` 改为 1，`review_count` 改为 0，重新开始学。
3. 你的批注和专题夹标记为来源有误。
4. 每一处原值写进 `erratum_fix_change(before_json)`。
5. 写一条 `audit_log`。

中途任何一步出错都会整体回滚，测试 `test_failed_fix_leaves_nothing_behind` 专门检查这一点。撤销按 `before_json` 把卡片恢复原样，并删掉添加的批注。`erratum_fix` 上有部分唯一索引 `(owner_id, erratum_key, message_id) WHERE undone_at IS NULL`，同一处回答不能按同一条勘误修订两次，撤销后可以再修订。

### 闭卷验证（`selfcheck_schema.sql`、`selfcheck.py`）

视图 `point_reliance` 给每个知识点算一行：

- `ai_days`：在几天里问过 AI。
- `returns`：隔了两天以上又回来问的次数。用窗口函数 `LAG(started_at) OVER (PARTITION BY owner_id, point_id ORDER BY started_at)` 取同一知识点相邻两段会话的间隔。
- `outsourced`：第一句提问就是要答案的会话数。“直接要答案”的用语放在视图 `outsource_phrase` 里，用 `instr` 匹配。
- `pass_days`：最后一次问 AI 之后，闭卷答对的不同天数。

状态同样由视图算出：

- **已验证**：最后一次问 AI 之后，在两个不同的日子闭卷答对。
- **需重验**：答对过，但之后又去问了 AI。
- **验证中**：只有一天答对，或者最近一次没答对。
- **待验证**：从没答对过。

闭卷作答交卷后才显示当时的 AI 回答作对照。如果那条回答已被标成 AI 答错（包括按小组勘误修订的），会先显示更正，免得照着错答案给自己判对。

“直接要答案”和“回头问”都是规则估计，只作排序和提示，不打分，也不加权。

## 回扫准确率

用演示语料里预埋的 22 处 AI 错误说法当标准答案，共 32 条 AI 回答，分布在 4 个人的库里。每处写两种勘误：

- **原句**：照抄 AI 的原话，相当于成员从自己的会话里摘抄。
- **转述**：用自己的话重写，这部分手写在 `eval/run_errata_eval.py` 里，写的时候没看对话正文。

| 勘误写法 · 步骤 | 召回率 | 精确率 |
| --- | ---: | ---: |
| 原句 · 本机规则 | 91% | 72% |
| 原句 · 规则 + AI 核对 | 91% | 97% |
| 转述 · 本机规则 | 88% | 46% |
| 转述 · 规则 + AI 核对 | 88% | 100% |

“原句 · 规则 + AI 核对”的那 1 条误报其实是对的：同一段会话里，AI 在标准答案之前就已经说过一遍这句错话。

本机规则的做法：

- 把勘误切成相邻两字。
- 按分句窗口找覆盖最多的一句。
- 否定词个数奇偶不同的句子算反驳。比如“不一定不会增加”对“一定不会增加”。
- “误解”“不对”“说错”这类句子算在讨论，不算陈述。
- 出现反义词的句子不算，比如勘误说“之前”，句子说“之后”。

规则召回高、误报多，所以界面先列出规则结果，用户可以再点“让 AI 核对”。漏掉的多是意思相同、否定方式不同的说法，例如“初值为 0 时 P 操作不会阻塞”和“会直接通过”。逐条结果见 [errata_scan_result.md](../eval/errata_scan_result.md)。

```bash
uv run python eval/run_errata_eval.py      # 需要 DeepSeek 密钥才跑第二步
```

## 演示

```bash
uv run python tools/seed_group_demo.py --force    # demo/group/：助教 + 小陈、小林、小周、小吴
```

种子数据的状态：

- “HAVING”和“幻读”两条勘误已确认，小陈、小林、小周回扫过，小林已经修订。
- 小林提交的“2PL 能防止死锁”还在待确认。
- 小吴没发现 AI 在 2PL 上说错，还在那条回答上记了口诀，做了复习卡并答对 5 次，收进了“期末必背”。
- 小陈有闭卷作答记录：一个知识点已验证，一个需重验，一个验证中。

演示顺序：

1. 助教打开学情简报，确认 2PL 勘误。
2. 小吴回扫，看到派生链，然后修订，再去复习页看改过的卡。
3. 小陈打开闭卷验证，作答一题。

公网演示见 [deploy/README.md](../deploy/README.md)。
