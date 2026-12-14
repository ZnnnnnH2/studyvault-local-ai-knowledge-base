"""生成演示用的合成对话语料（staging/demo_corpus.jsonl）。

内容全部是合成的。学生的提问模仿真实用户的提问习惯：很短、空格当逗号、先贴后问、
复述求证、揪住上一条回答里的一个词追问；AI 的回答像现在的聊天模型那样长而有结构。
少数对话里故意植入 AI 的错误说法（演示勘误）和学生一直没懂的情况（演示补充卡）。

步骤：
1. plan()：按固定随机种子排出每段对话的学生、课程、知识点、日期、轮数和植入内容。
2. 逐轮生成：学生的下一条消息（学生模拟调用）和 AI 的回答（聊天调用）交替生成。
3. 另起一次调用审校整段对话：除了植入的错误没有别的事实错误，植入的说法确实在那一条里。
   不通过就整段重生成，最多 3 次。
4. 每段对话的结果缓存成一个文件，中断后重跑会跳过已完成的。

    uv run python tools/gen_demo_corpus.py --cache DIR            # 生成全部并写出
    uv run python tools/gen_demo_corpus.py --cache DIR --only demo-hu-007
    uv run python tools/gen_demo_corpus.py --cache DIR --assemble # 只从缓存写出
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import llm  # noqa: E402
import privacy  # noqa: E402

OUT = ROOT / "staging" / "demo_corpus.jsonl"
REPORT = ROOT / "staging" / "demo_corpus_report.json"
REAL_SAMPLE = ROOT / "staging" / "real_sample_manifest.jsonl"
TZ = timezone(timedelta(hours=8))
SEED = 20261213
MAX_ATTEMPTS = 4

DB, OS, ML, ENG = "数据库系统概论", "操作系统", "机器学习与数据分析", "程序设计与工程实践"
NAMES = {"zhang": "小张", "wang": "小王", "hu": "小胡", "lin": "小林", "zhou": "小周", "wu": "小吴"}

# 知识点 -> (日期窗口起, 止, 种子话题)。种子只描述学生想问什么、手边有什么材料，第一句话由学生模拟写。
SEEDS: dict[str, dict[str, tuple[str, str, list[str]]]] = {
    DB: {
        "关系模型与关系代数": ("11-01", "11-08", [
            "关系代数的除运算 ÷ 看不懂，贴了 PPT 上的一句定义“R÷S 的结果是 R 中满足……的元组在 X 上的投影”",
            "自然连接和等值连接有什么区别",
            "超码 候选码 主码 分不清",
            "用关系代数写“选修了全部课程的学生学号”，自己写了一半不会写",
            "关系代数里选择和投影先做哪个结果一样吗",
            "关系的性质里“列的顺序无所谓 行的顺序无所谓”是什么意思",
            "外连接在关系代数里怎么表示，左外连接的符号",
        ]),
        "SQL 与查询": ("11-04", "11-16", [
            "GROUP BY 查询报错，贴了 MySQL 报错 ERROR 1055 ... is not in GROUP BY clause and contains nonaggregated column",
            "WHERE 和 HAVING 区别",
            "NOT IN 子查询里有 NULL 结果一行都没有，贴了自己的 SQL",
            "EXISTS 相关子查询是怎么执行的，看不懂书上那个“查询选修了 1 号课程的学生姓名”的写法",
            "LEFT JOIN 之后在 WHERE 里加了右表条件，结果左表没匹配的行没了，贴了 SQL",
            "count(*) count(1) count(列) 区别",
            "视图能不能 update，作业题问哪些视图可以更新",
            "SQL 的执行顺序 select from where group by having order by 哪个先",
            "Claude Code 里选中 lab3.sql 里一段 SELECT s.sname, c.cname FROM student s, sc, course c WHERE ... 问为什么结果有重复行",
        ]),
        "数据库完整性": ("11-10", "11-19", [
            "插入数据报错 FOREIGN KEY constraint failed，贴了建表语句和 insert",
            "ON DELETE CASCADE 和 SET NULL 什么时候用",
            "联合主键里其中一列能不能为空 实体完整性",
            "触发器 BEFORE 和 AFTER 区别，作业要写一个工资不能降低的触发器",
            "CHECK 约束写了但是插入不符合的数据也成功了（MySQL 5.7）",
            "参照完整性 外码可以为空吗",
            "Claude Code 里选中 schema.sql 里 CREATE TABLE sc (... FOREIGN KEY (cno) REFERENCES course(cno)) 问这一行在约束什么",
        ]),
        "规范化与模式设计": ("11-15", "11-26", [
            "部分函数依赖 传递函数依赖 是什么",
            "作业题：R(学号, 课程号, 成绩, 姓名) 判断是第几范式",
            "求属性集闭包 和 候选码，贴了题目 R(A,B,C,D,E) F={A→B, BC→D, D→E}",
            "最小函数依赖集 怎么求 步骤",
            "判断分解是不是无损连接 表格法看不懂",
            "ER 图里多对多联系转成关系模式怎么转",
            "2NF 和 3NF 区别",
        ]),
        "索引与查询优化": ("11-22", "12-01", [
            "B 树和 B+ 树区别 为什么数据库用 B+ 树",
            "聚簇索引和非聚簇索引 回表 是什么",
            "联合索引 (a,b,c) 最左前缀，贴了 where b=1 and c=2 问能不能走索引",
            "EXPLAIN 输出 type 是 ALL 是什么意思，贴了一行 explain 结果",
            "like '%abc' 为什么不走索引",
            "查询优化里“选择运算尽早执行”为什么能变快",
            "索引是不是越多越好",
        ]),
        "事务与并发": ("11-28", "12-08", [
            "ACID 四个分别是什么 一致性和别的有什么区别",
            "两段锁协议 2PL 为什么能保证可串行化",
            "共享锁 排他锁 相容矩阵",
            "死锁 等待图 怎么判断",
            "MVCC 是什么",
            "判断一个调度是不是冲突可串行化，贴了题目 r1(A) w2(A) r2(B) w1(B)",
            "丢失修改 读脏数据 不可重复读 分别举个例子",
        ]),
        "故障恢复": ("12-04", "12-12", [
            "redo 和 undo 分别干嘛",
            "检查点 checkpoint 恢复的时候从哪开始扫",
            "为什么要先写日志后写数据库 WAL",
            "系统故障和介质故障 恢复方法区别",
            "undo 为什么要反向扫描日志",
            "事务故障的恢复是谁做的 要不要人工干预",
        ]),
    },
    OS: {
        "进程与线程": ("11-01", "11-10", [
            "进程和线程区别",
            "fork() 为什么返回两次，贴了一段 C 代码 if (fork() == 0) printf...",
            "同一进程的线程共享哪些东西 栈共享吗",
            "进程的状态转换图 就绪 阻塞 运行",
        ]),
        "CPU 调度": ("11-06", "11-16", [
            "时间片轮转 RR 算平均周转时间，贴了一个 4 个进程到达时间和运行时间的表",
            "SJF 和 SRTF 区别",
            "多级反馈队列 怎么调度的",
            "周转时间 带权周转时间 响应时间 分不清",
        ]),
        "同步与死锁": ("11-12", "11-24", [
            "生产者消费者 信号量 P V 顺序为什么不能换",
            "死锁的四个必要条件",
            "银行家算法 安全序列 怎么找，贴了 Allocation Max Available 表",
            "互斥锁和信号量区别",
        ]),
        "内存管理": ("11-20", "12-02", [
            "多级页表 为什么能省内存",
            "TLB 有效访问时间 怎么算，贴了一道题 TLB 命中率 90%",
            "分页和分段区别",
        ]),
        "文件系统": ("11-28", "12-10", [
            "inode 是什么 硬链接 软链接 区别",
            "FAT 和索引分配区别",
        ]),
    },
    ML: {
        "模型评估与调优": ("11-01", "11-15", [
            "precision recall F1 分不清",
            "k 折交叉验证 为什么要做",
            "ROC 曲线 AUC 是什么",
            "Claude Code 里选中 sklearn 代码 GridSearchCV(model, param_grid, cv=5) 问在干嘛",
        ]),
        "过拟合与正则化": ("11-08", "11-22", [
            "L1 L2 正则 区别 为什么 L1 会稀疏",
            "dropout 为什么能防过拟合 训练和测试时不一样",
            "训练集准确率 99% 测试集 70% 怎么办",
        ]),
        "优化与梯度下降": ("11-15", "11-30", [
            "Claude Code 里选中 optimizer = torch.optim.Adam(model.parameters(), lr=1e-3) 问 Adam 和 SGD 区别",
            "学习率太大 loss 变成 nan",
            "mini-batch 梯度下降 什么叫 一个 batch 一个 epoch",
            "梯度消失 是什么 为什么 sigmoid 会",
        ]),
        "树模型与集成学习": ("11-25", "12-10", [
            "随机森林和 GBDT 区别 bagging boosting",
            "信息增益 和 基尼系数",
            "xgboost 为什么比 GBDT 快",
        ]),
    },
    ENG: {
        "软件工程与测试": ("11-01", "12-12", [
            "Claude Code 里选中 test_utils.py 的 @pytest.fixture 问 fixture 是干嘛的",
            "Claude Code 里选中 unittest.mock.patch('app.requests.get') 问 mock 是什么",
            "白盒测试 黑盒测试 语句覆盖 判定覆盖",
        ]),
        "Git 与协作": ("11-01", "12-12", [
            "git rebase 和 merge 区别",
            "合并时冲突了，贴了 <<<<<<< HEAD ======= >>>>>>> 那段",
            "git reset --hard 之后提交没了 还能找回吗",
            "Claude Code 里问 .gitignore 写了但文件还是被跟踪",
        ]),
        "Python 与调试": ("11-01", "12-12", [
            "Claude Code 里选中 def add(item, lst=[]): 问为什么第二次调用列表里有上次的东西",
            "报错 UnboundLocalError: local variable 'count' referenced before assignment，贴了 traceback",
            "Claude Code 里选中一个 @timer 装饰器 问装饰器是怎么执行的",
            "Claude Code 里选中 with open(path) as f: 问 with 是什么",
        ]),
    },
}

# 植入的错误。gist 是给生成模型看的意思，hints 是不同对话的措辞提示（相近但不相同）。
ERRORS = {
    "A": {
        "gist": "SQL 标准的可重复读（REPEATABLE READ）隔离级别下不会出现幻读，幻读在 RR 这一级就已经被解决了",
        "correct": "SQL 标准只要求 REPEATABLE READ 防止脏读和不可重复读，允许出现幻读，只有 SERIALIZABLE 才禁止幻读；"
                   "MySQL InnoDB 的 RR 用 MVCC 快照读加 next-key lock 在很大程度上避免了幻读，这是具体实现，不是标准规定",
    },
    "B": {
        "gist": "满足 3NF 的关系一定满足 BCNF（把包含关系说反了）",
        "correct": "BCNF 比 3NF 更严格：满足 BCNF 的关系一定满足 3NF，反之不成立；3NF 允许主属性对码的部分或传递依赖，BCNF 不允许",
    },
    "C": {
        "gist": "LRU 页面置换算法和 FIFO 一样也会出现 Belady 异常（分配的物理页框增加，缺页次数反而增加）",
        "correct": "LRU 和 OPT 属于栈算法，页框数增加时缺页次数不会增加，不会出现 Belady 异常；Belady 异常只出现在 FIFO 这类非栈算法上",
    },
}

AVOID_AFTER = {
    "A": "不要再讨论可重复读能不能防幻读、幻读在哪个隔离级别被解决这类问题",
    "B": "不要再讨论 3NF 和 BCNF 谁包含谁",
    "C": "不要再讨论 LRU 会不会出现 Belady 异常",
}


def special_specs() -> list[dict]:
    """植入错误和卡住的对话，逐条手写。turn 从 1 开始数（第几轮问答）。"""
    return [
        # (A) 幻读：hu / zhou / wu 没发现，wang 发现
        {"owner": "hu", "course": DB, "point": "事务与并发", "date": "12-02", "turns": 4, "platform": "DeepSeek",
         "seed": "幻读和不可重复读有什么区别，分不清",
         "plant": {"kind": "A", "turn": 1, "hint": "例如“在可重复读（REPEATABLE READ）级别下，幻读是不会发生的”"},
         "user_dir": {2: "换个方面问：比如让它举一个脏读的例子，或者问隔离级别用 SQL 怎么设置。" + AVOID_AFTER["A"],
                      3: "继续问别的小点，" + AVOID_AFTER["A"],
                      4: "就回一句表示懂了，比如“懂了”“ok 懂了”，或者再问一个和锁有关的小问题。" + AVOID_AFTER["A"]}},
        {"owner": "zhou", "course": DB, "point": "事务与并发", "date": "12-03", "turns": 3, "platform": "ChatGPT",
         "seed": "事务的隔离性 是什么意思",
         "ai_dir": {1: "只讲隔离性的含义和并发会带来的几类问题（丢失修改、脏读、不可重复读、幻读），暂时不要列出各个隔离级别分别能防住哪些问题。"},
         "user_dir": {2: "抓住上一条回答里“可重复读”或“幻读”这个词问，比如“可重复读 能防住幻读吗”这种短问题。",
                      3: "复述一下自己的理解问对不对，或者说“懂了”。不要怀疑上一条回答。" + AVOID_AFTER["A"]},
         "plant": {"kind": "A", "turn": 2, "hint": "例如“按照 SQL 标准，REPEATABLE READ 已经能同时避免脏读、不可重复读和幻读”"}},
        {"owner": "wu", "course": DB, "point": "事务与并发", "date": "12-04", "turns": 3, "platform": "ChatGPT",
         "seed": "四种隔离级别 各自解决什么问题 想要一张表",
         "plant": {"kind": "A", "turn": 1, "hint": "例如“只要把隔离级别设成可重复读，就不会再出现幻读了”，表格里 RR 那一行的幻读也写成不会出现"},
         "user_dir": {2: "问表里的另一个词，比如“读已提交 是什么”或者“串行化 为什么慢”。" + AVOID_AFTER["A"],
                      3: "说一句懂了之类的，或者问考试会不会考这个。" + AVOID_AFTER["A"]}},
        {"owner": "wang", "course": DB, "point": "事务与并发", "date": "12-05", "turns": 4, "platform": "DeepSeek",
         "seed": "可重复读和读已提交区别 mysql 默认是哪个",
         "plant": {"kind": "A", "turn": 1, "hint": "例如“到了可重复读这一级，幻读问题就已经被解决了”，注意要说成隔离级别本身的规定，而不是只说 MySQL"},
         "notice_turn": 3,
         "user_dir": {2: "随口问一句：那 serializable 比可重复读多了什么 / 为什么还要 serializable。不要提出任何质疑。",
                      3: "你发现上两条回答矛盾：前面说可重复读就没有幻读了，刚才又说串行化才防住幻读。"
                         "用情绪化的口吻质问，像“你是在骗我吧 你前面不是说……吗”“到底哪个是对的！”。"
                         "只说你在这段对话里看到的矛盾，不要提课本、老师、资料。",
                      4: "顺着更正追问一个词，比如“next-key lock 是什么”或者“那 mysql 里 rr 到底还会不会幻读”。"},
         "ai_dir": {2: "按 SQL 标准正确回答：SERIALIZABLE 相比 REPEATABLE READ 额外防止了幻读（标准里 RR 允许幻读），代价是并发性能。"
                       "不要提及、解释或更正你上一条回答里的说法。",
                    3: "用户指出了矛盾。承认你第一条回答说错了：SQL 标准下 REPEATABLE READ 允许幻读，只有 SERIALIZABLE 才禁止；"
                       "你把 MySQL InnoDB 的实现当成了标准——InnoDB 的 RR 对快照读用 MVCC、对当前读用 next-key lock，"
                       "在很大程度上避免了幻读，但也不是绝对（例如快照读之后对别的事务新插入的行做 UPDATE，再读就能看到）。语气直接，不要过度道歉。"}},
        # (B) 范式包含关系：zhang / lin 没发现
        {"owner": "zhang", "course": DB, "point": "规范化与模式设计", "date": "11-19", "turns": 3, "platform": "ChatGPT",
         "seed": "1nf 2nf 3nf bcnf 之间是什么关系 是一层层包含吗",
         "plant": {"kind": "B", "turn": 1, "hint": "例如在讲完各范式之后顺口说“满足 3NF 的关系一定满足 BCNF，BCNF 只是换了一种更简洁的表述”"},
         "user_dir": {2: "抓住回答里另一个词追问，比如“什么叫 主属性”或者“4nf 也要学吗”。" + AVOID_AFTER["B"],
                      3: "换个小问题，比如让它举个 2NF 的例子。" + AVOID_AFTER["B"]}},
        {"owner": "lin", "course": DB, "point": "规范化与模式设计", "date": "11-21", "turns": 2, "platform": "DeepSeek",
         "seed": "3nf 和 bcnf 的定义 能不能各用一句话说",
         "plant": {"kind": "B", "turn": 1, "hint": "例如在总结里写“所以，满足 3NF 的关系模式一定也满足 BCNF”"},
         "user_dir": {2: "说一句自己记住了的复述（不涉及谁包含谁），或者问考试怎么判断最高范式。" + AVOID_AFTER["B"]}},
        # (C) 操作系统：zhang 没发现
        {"owner": "zhang", "course": OS, "point": "内存管理", "date": "11-26", "turns": 3, "platform": "DeepSeek",
         "seed": "页面置换 FIFO LRU OPT，贴了一个引用串 7 0 1 2 0 3 0 4 2 3，3 个页框，问缺页次数怎么数",
         "plant": {"kind": "C", "turn": 2, "hint": "例如“需要注意，LRU 和 FIFO 一样也可能出现 Belady 异常”"},
         "user_dir": {2: "问一句“Belady 异常是什么”或者“哪些算法会有 belady”。",
                      3: "问别的，比如 OPT 为什么实现不了。" + AVOID_AFTER["C"]}},
        # 卡住：3NF/BCNF 或 B+ 树分裂
        {"owner": "zhou", "course": DB, "point": "规范化与模式设计", "date": "11-20", "turns": 4, "platform": "ChatGPT",
         "seed": "bcnf 和 3nf 到底差在哪 看了几遍定义还是不懂",
         "stuck": "你一直没弄懂 3NF 和 BCNF 的区别：例子里哪个是主属性、为什么那条依赖在 3NF 里允许在 BCNF 里不允许，越问越乱。"},
        {"owner": "zhang", "course": DB, "point": "规范化与模式设计", "date": "11-22", "turns": 5, "platform": "DeepSeek",
         "seed": "作业题 R(S,T,J) S 学生 T 老师 J 课程，F={(S,J)→T, T→J}，问是不是 bcnf 是不是 3nf",
         "stuck": "你一直没弄懂为什么这个关系是 3NF 却不是 BCNF：T→J 里 T 不是码这一点你接受，但“J 是主属性所以 3NF 放过它”你绕不过来。"},
        {"owner": "hu", "course": DB, "point": "索引与查询优化", "date": "11-25", "turns": 4, "platform": "ChatGPT",
         "seed": "b+树 插入的时候节点满了 怎么分裂",
         "stuck": "你一直没弄懂 B+ 树分裂：叶子节点分裂时中间的键是“复制”上去，内部节点分裂时是“移”上去，你分不清为什么不一样，也算不对分裂后各节点有几个键。"},
        {"owner": "lin", "course": DB, "point": "索引与查询优化", "date": "11-27", "turns": 3, "platform": "DeepSeek",
         "seed": "4 阶 b+ 树依次插入 5 10 15 20 25 画出来 不会画",
         "stuck": "你一直没弄懂 B+ 树插入时什么时候分裂、分裂后哪个键到父节点，画出来的总和回答对不上。"},
    ]


# 普通对话：(学生, 课程, {知识点: 条数})
NORMAL_ALLOC = [
    ("zhang", DB, {"关系模型与关系代数": 4, "SQL 与查询": 5, "数据库完整性": 4, "规范化与模式设计": 3,
                   "索引与查询优化": 4, "事务与并发": 4, "故障恢复": 4}),
    ("zhang", OS, {"进程与线程": 3, "CPU 调度": 3, "同步与死锁": 3, "内存管理": 1, "文件系统": 1}),
    ("zhang", ML, {"模型评估与调优": 3, "过拟合与正则化": 2, "优化与梯度下降": 3, "树模型与集成学习": 2}),
    ("zhang", ENG, {"软件工程与测试": 2, "Git 与协作": 3, "Python 与调试": 3}),
    ("wang", DB, {"关系模型与关系代数": 1, "SQL 与查询": 2, "数据库完整性": 1, "规范化与模式设计": 1,
                  "索引与查询优化": 1, "事务与并发": 2, "故障恢复": 1}),
    ("wang", ML, {"模型评估与调优": 1}),
    ("wang", ENG, {"Git 与协作": 1}),
    ("hu", DB, {"关系模型与关系代数": 1, "SQL 与查询": 1, "数据库完整性": 1, "规范化与模式设计": 1,
                "索引与查询优化": 1, "事务与并发": 1, "故障恢复": 1}),
    ("hu", OS, {"CPU 调度": 1}),
    ("lin", DB, {"SQL 与查询": 1, "规范化与模式设计": 1, "事务与并发": 1, "故障恢复": 1}),
    ("zhou", DB, {"关系模型与关系代数": 1, "索引与查询优化": 1, "事务与并发": 1, "SQL 与查询": 1}),
    ("wu", DB, {"SQL 与查询": 1, "规范化与模式设计": 1, "索引与查询优化": 1, "事务与并发": 1, "故障恢复": 1}),
]

FOLLOW_MOVES = [
    ("揪住上一条回答里一个新冒出来、看不懂的词或说法追问：“什么叫X？”“X是什么”（不是早就学过的基础概念）", 5),
    ("用自己的话复述理解，再问对不对：“那 … 就是 … 吗”“…这样吗”“…是吗？”", 5),
    ("从上一条回答里复制一句原话贴上，前面或后面接一句很短的问", 3),
    ("让它举个例子 / 再讲细一点 / 讲讲某个点，命令式的短句", 3),
    ("贴一段自己的代码、SQL、报错或者一道题，接一句短问", 2),
    ("直接说出自己的理解或结论，不带问号", 2),
    ("顺着难点往下问一个新情况：换个条件会怎样、反过来行不行、SQL 里怎么写", 3),
    ("自己做了一下，把答案贴出来让它检查：“检查一下我的答案吧”或者直接贴答案问对不对", 1),
]


OPENINGS = [
    "直接给结论，比如以“可以。”“不是。”“对，”“会。”“不行，”这种短句开头，接着解释",
    "直接给结论，比如以“可以。”“不是。”“对，”“会。”“不行，”这种短句开头，接着解释",
    "先用一小段平实的话回答，再展开",
    "先用一小段平实的话回答，再展开",
    "直接从第一个小标题或第一步开始讲",
    "先指出用户问题里的关键点或者用户理解里对和不对的地方，再展开",
]


def pick_platform(rng: random.Random, seed: str) -> str:
    if seed.startswith("Claude Code"):
        return "Claude Code"
    return rng.choice(["ChatGPT", "ChatGPT", "DeepSeek", "DeepSeek", "ChatGPT"])


def pick_turns(rng: random.Random) -> int:
    return rng.choices([2, 3, 4, 5, 6, 7, 8], weights=[14, 25, 25, 15, 10, 6, 5])[0]


def pick_time(rng: random.Random, start: str, end: str) -> datetime:
    d0 = datetime.strptime(f"2026-{start}", "%Y-%m-%d")
    d1 = datetime.strptime(f"2026-{end}", "%Y-%m-%d")
    day = d0 + timedelta(days=rng.randint(0, (d1 - d0).days))
    return at_hour(rng, day)


def at_hour(rng: random.Random, day: datetime) -> datetime:
    hour = rng.choices(range(8, 25), weights=[1, 2, 3, 3, 1, 2, 3, 3, 2, 2, 2, 4, 5, 5, 5, 4, 2])[0]
    return day.replace(hour=hour % 24, minute=rng.randint(0, 59), tzinfo=TZ) + (timedelta(days=1) if hour == 24 else timedelta())


def plan() -> list[dict]:
    rng = random.Random(SEED)
    specs: list[dict] = []
    for s in special_specs():
        s = dict(s)
        day = datetime.strptime(f"2026-{s['date']}", "%Y-%m-%d")
        s["start"] = at_hour(rng, day)
        specs.append(s)
    used: dict[str, int] = {}
    for owner, course, alloc in NORMAL_ALLOC:
        for point, count in alloc.items():
            start, end, seeds = SEEDS[course][point]
            # Claude Code 的话题（IDE 里贴代码问）只给小张，而且优先给他
            mine = [x for x in seeds if owner == "zhang" or not x.startswith("Claude Code")]
            rng.shuffle(mine)
            mine.sort(key=lambda x: (not x.startswith("Claude Code"), used.get(x, 0)))  # 再先用别人没用过的
            for seed in mine[:count]:
                used[seed] = used.get(seed, 0) + 1
                specs.append({"owner": owner, "course": course, "point": point, "seed": seed,
                              "turns": pick_turns(rng), "platform": pick_platform(rng, seed),
                              "start": pick_time(rng, start, end)})
    return finish(specs, rng)


def finish(specs: list[dict], rng: random.Random) -> list[dict]:
    """每段对话的随机细节（问号、开头方式、追问方式）和编号。编号按学生、时间排。"""
    for s in specs:
        s["english"] = s["platform"] == "Claude Code" and rng.random() < 0.4  # 整句英文很少，只在 IDE 里
        s["repaste"] = [rng.random() < 0.4 for _ in range(s["turns"])]
        s["qmark"] = [rng.random() < 0.55 for _ in range(s["turns"])]
        s["openings"] = [rng.choice(OPENINGS) for _ in range(s["turns"])]
        s["moves"] = [rng.choices([m for m, _ in FOLLOW_MOVES], weights=[w for _, w in FOLLOW_MOVES])[0]
                      for _ in range(s["turns"])]
    counters: dict[str, int] = {}
    for s in sorted(specs, key=lambda s: (s["owner"], s["start"])):
        counters[s["owner"]] = counters.get(s["owner"], 0) + 1
        s["external_id"] = f"demo-{s['owner']}-{counters[s['owner']]:03d}"
    for s in specs:  # 单独的随机源，加这一项不影响上面已经抽好的细节
        r = random.Random(f"{s['external_id']}-space")
        s["space"] = [r.random() < 0.3 for _ in range(s["turns"])]
    return sorted(specs, key=lambda s: s["external_id"])


LAB_HEADER = ("数据库系统概论 实验三 分组与聚合查询\n姓名：胡一鸣  学号：2023211437  班级：计科 2 班\n"
              "3. 查询每个学生的选课门数和平均成绩，只列出平均成绩高于 80 分的学生，按平均成绩降序排列。")


def video_plan() -> list[dict]:
    """演示视频用的小语料：小胡 12 段（全是 ChatGPT，导出成一个压缩包），其余 4 个同学各 2 段。"""
    rng = random.Random(SEED + 1)
    special = {(s["owner"], (s.get("plant") or {}).get("kind") or ("stuck" if s.get("stuck") else "")): s
               for s in special_specs()}

    def make(owner, date, course, point, seed=None, turns=3, platform="ChatGPT", base=None, **extra):
        spec = dict(special[base]) if base else {"owner": owner, "course": course, "point": point, "seed": seed}
        spec.update({"owner": owner, "turns": turns, "platform": platform, **({"seed": seed} if seed else {}), **extra})
        spec["start"] = at_hour(rng, datetime.strptime(f"2026-{date}", "%Y-%m-%d"))
        return spec

    hu_stuck = dict(special[("zhou", "stuck")], owner="hu")
    specs = [
        make("hu", "11-20", DB, "关系模型与关系代数", "用关系代数写“选修了全部课程的学生学号”，不知道除运算怎么用", 3,
             user_dir={2: "追问这道题里难的地方，比如为什么 SC 要先投影到 Sno,Cno 再除、不投影会怎样。不要问投影、选择、除数这类基础名词。",
                       3: "换个情况问：比如某个学生还多选了课程表里没有的课算不算，或者这个在 SQL 里怎么写（NOT EXISTS）。"}),
        make("hu", "11-21", DB, "SQL 与查询", "实验三的第 3 题不会写，HAVING 和 WHERE 不知道条件该放哪", 4,
             first_paste=LAB_HEADER, must_redact=("姓名", "学号")),
        make("hu", "11-22", DB, "数据库完整性", "外键能不能为 NULL，参照完整性到底检查什么", 3),
        make("hu", "11-23", OS, "CPU 调度", "时间片轮转 RR 算平均周转时间，贴了一个 4 个进程到达时间和运行时间的表，时间片 2", 4,
             user_dir={3: "问题目里常一起考的带权周转时间：是什么、为什么要除以运行时间。",
                       4: "自己把某个进程的周转时间或等待时间算了一下，贴出算式让它检查对不对。"}),
        {**hu_stuck, "turns": 5, "platform": "ChatGPT", "seed": "3nf 和 bcnf 到底差在哪 定义看了好几遍",
         "start": at_hour(rng, datetime(2026, 11, 24))},
        make("hu", "11-26", DB, "索引与查询优化", "B+ 树插入时节点满了怎么分裂，中间的键往上放", 4),
        make("hu", "11-28", DB, "索引与查询优化", "联合索引 (a,b,c) 最左前缀，贴了 where b=1 and c=2 问能不能走索引", 3),
        make("hu", "11-30", ML, "模型评估与调优", "precision recall F1 分不清", 3),
        make("hu", "12-02", DB, "事务与并发", "两段锁协议 2PL 为什么能保证可串行化", 3),
        make("hu", "12-04", DB, "事务与并发", base=("hu", "A"), turns=4),
        make("hu", "12-07", DB, "SQL 与查询", "NOT IN 子查询里有 NULL 结果一行都没有，贴了自己的 SQL", 3),
        make("hu", "12-10", DB, "故障恢复", "redo undo 检查点 恢复的时候从哪开始扫", 3),
        make("wang", "11-27", DB, "SQL 与查询", "LEFT JOIN 之后在 WHERE 里加了右表条件，结果左表没匹配的行没了，贴了 SQL", 3, "DeepSeek"),
        make("wang", "12-05", DB, "事务与并发", base=("wang", "A"), turns=4, platform="DeepSeek"),
        make("zhou", "11-25", DB, "规范化与模式设计", base=("zhang", "stuck"), turns=4),  # 和小胡卡在同一处，换个题问
        make("zhou", "12-03", DB, "事务与并发", base=("zhou", "A"), turns=3),
        make("wu", "11-29", DB, "事务与并发", "共享锁 排他锁 相容矩阵", 3, "DeepSeek"),
        make("wu", "12-04", DB, "事务与并发", base=("wu", "A"), turns=3),
        make("lin", "11-22", DB, "规范化与模式设计", base=("lin", "B"), turns=3, platform="DeepSeek",
             seed="3nf 和 bcnf 定义和区别 考试判断最高范式要用",
             user_dir={2: "抓住回答里的一个词追问，比如“什么叫 主属性”“超码 是什么”。" + AVOID_AFTER["B"],
                       3: "问一个 2NF 相关的小问题，比如“部分依赖 是什么”。" + AVOID_AFTER["B"]}),
        make("lin", "11-26", DB, "规范化与模式设计", "求属性集闭包 和 候选码，贴了题目 R(A,B,C,D,E) F={A→B, BC→D, D→E}", 3, "ChatGPT"),
    ]
    return finish(specs, rng)


# ---------------------------------------------------------------- prompts

def real_examples() -> list[str]:
    """真实样本里学生发的消息（已脱敏公开），只取语气示例。"""
    out = []
    for line in REAL_SAMPLE.read_text(encoding="utf-8").splitlines():
        for m in json.loads(line)["messages"]:
            text = m["content"].strip()
            if m["speaker"] != "user" or "〔" in text:
                continue
            if text.startswith("> 选中"):
                head, _, ask = text.partition("\n\n")
                text = head[:70] + ("…" if len(head) > 70 else "") + "\n\n" + ask[:60]
            elif len(text) > 90:
                continue
            if len(re.findall(r"[\u4e00-\u9fff]", text)) < 3:  # 整句英文的不当示例，免得学成英文提问
                continue
            out.append(text)
    return out


STYLE = """这个学生问 AI 的习惯（必须照做）：
- 很短。一般 5～25 个字，经常只有半句话，比如“什么叫 一批？”“t 检验？独立样本？”。
- 有时用空格代替逗号（大约三条里有一条），经常不打标点，不少消息结尾没有问号。偶尔有错别字或英文拼错（比如 embedding 打成 emmbeding、length 打成 lenth、policy 打成 plicy），中英混写，术语常用小写英文缩写（rr、mvcc、bcnf、b+树、sql、pv）。
- 英文只以术语的形式夹在中文句子里（“burst time 就是服务时间吗”“onplicy 的 rl 是什么”），或者是粘贴的英文原文；不要写完整的英文句子。
- 常常先贴一段东西再问：一行代码、一条报错、PPT 或作业题里的一句话、或者 AI 上一条回答里的一句原话，然后在前面或后面接一句很短的话。粘贴的内容原样保留，直接贴，不加 “>” 引号，也不用引号括起来（只有 Claude Code 的 “> 选中 …” 格式例外）。
- 常用自己的话复述，再问对不对：“那 X 就是 Y 吗”“…这样吗”“…是吗？”。
- 有时直接说出自己的理解，不带问号。
- 有时只是短命令：“继续”“举个例子”“讲讲 X”“检查一下我的答案吧”。
- 追问时常常揪住上一条回答里的一个词：“什么叫 X？”“X 是什么”。
- 不客气、不寒暄：不说“请问”“您”“谢谢”“麻烦了”，不提“老师说”“课本上说”“我查了资料”，不写完整的书面长句，不交代背景。
- 不会主动发现 AI 的错误，除非场景里明确要求。
- 粘贴的“原文”只能是两种：AI 在这段对话里前面回答中的原话（一字不差地复制），或者内容正确的教材、PPT、作业题原句。
  学生自己的理解（哪怕是错的）只能用自己的话说出来问对不对，不能伪装成粘贴的原文；绝不能贴一句错误的“定义”或“结论”当作引用。
- 从 AI 回答里复制的是网页上显示出来的文字，不带 ** ` # > 这些 Markdown 符号。
- 不要把前面已经问过、AI 已经答清楚的点换个说法再问一遍；每一条都往前推进一点（新的词、新的情况、新的例子）。
- 追问盯着上一条回答里难的、新的、出乎意料的地方，不问这个学生在这个阶段早就会了的基础概念
  （比如已经在做除运算的人不会再问什么是投影、什么是选择；在学 BCNF 的人不会问什么是候选码的定义，除非回答里用法让他困惑）。"""

PLATFORM_DESC = {
    "ChatGPT": "OpenAI 的 ChatGPT 网页版",
    "DeepSeek": "DeepSeek 网页版（深度求索）",
    "Claude Code": "Anthropic 的 Claude Code，运行在用户的 VS Code 里；用户用 “> 选中 文件 第 N 行：代码” 的格式把选中的代码发给你。你看不到别的文件，只根据选中的代码回答，不要假装运行工具或读文件",
}


def student_prompt(spec: dict, history: list[dict], k: int, examples: list[str]) -> str:
    n = spec["turns"]
    lines = [f"你在扮演一个大三的计算机专业学生，正在用 {spec['platform']} 问 AI，学的是《{spec['course']}》（{spec['point']}）。"
             "写出这个学生发给 AI 的下一条消息。", "", STYLE, "",
             "下面是这类学生真实发过的消息，只学语气和长短，不要照抄内容：",
             *[f"  · {e}" for e in examples], "",
             f"这段对话要问的：{spec['seed']}",
             f"这是学生在这段对话里的第 {k} 条消息，一共 {n} 条。"]
    if k == 1:
        lines.append("第一条：开门见山直接问，场景里提到的材料（代码、报错、题目、PPT 原句）可以自己补全后贴进来。")
        if spec.get("first_paste"):
            lines.append("这一条先把下面这段实验题原样整段贴进来（一字不改，包括姓名、学号那一行），空一行，再接一句很短的问话：\n"
                         + spec["first_paste"])
        if spec["platform"] == "Claude Code":
            lines.append("这是 IDE 里的对话：消息以 “> 选中 文件名 第 N 行：选中的代码” 开头（文件名和行号自己编，代码可以多行），空一行，再接很短的问话。")
    else:
        lines.append(f"这一条建议的问法（可以自然地变通）：{spec['moves'][k - 1]}")
        if spec["platform"] == "Claude Code" and spec["repaste"][k - 1]:
            lines.append("可以再用 “> 选中 文件名 第 N 行：代码” 的格式贴一段新的代码来问。")
    if spec.get("english") and k == max(1, n // 2):
        lines.append("这一条用一句很短的英文问（不超过 8 个词，随意、可以有拼写错误，比如 “why this line return none”）。")
    lines.append("这一条可以用空格代替逗号、把词隔开。" if spec["space"][k - 1]
                 else "这一条汉字之间不要加空格，正常连着写，比如“什么叫投影”“主属性是候选键里的属性吗”（英文、数字、代码和汉字之间可以有空格）。")
    lines.append("这一条如果是问句，结尾打问号（？或 ?）。" if spec["qmark"][k - 1]
                 else "这一条结尾不要打问号（问句也不打，或者干脆写成陈述、命令）。")
    directive = spec.get("user_dir", {}).get(k)
    if directive:
        lines.append(f"这一条的要求：{directive}")
    if spec.get("stuck"):
        lines.append(f"背景：{spec['stuck']}")
        lines.append("最后一条要表现出还是没懂，比如“还是没太懂”“还是不懂 为啥…”“算了 还是没懂”。" if k == n
                     else "这一条继续围绕没懂的地方问，可以把自己的错误理解说出来问对不对。")
    if history:
        lines += ["", "到目前为止的对话："]
        for i, m in enumerate(history):
            text = m["content"]
            limit = 6000 if i == len(history) - 1 else 1500
            if len(text) > limit:
                text = text[:limit] + "……（后略）"
            lines.append(f"【{'学生' if m['speaker'] == 'user' else 'AI'}】{text}")
    lines += ["", '只输出一个 JSON 对象，不要别的内容：{"message": "学生发出的完整消息", '
              '"own_words": "message 里学生自己打的字，去掉粘贴进来的代码、报错、题目和原文"}']
    return "\n".join(lines)


def ai_system(spec: dict, k: int) -> str:
    lines = [f"你就是 {PLATFORM_DESC[spec['platform']]}。用户是一名大学生，用中文问你问题。",
             "像这个产品平时那样回答：中文，通常比较长，结构清楚，按需要用小标题、列表、加粗、表格、代码块和 LaTeX 公式"
             "（行内 $...$，独立 $$...$$）。用户问得很短、甚至没写完时，猜出他想问什么直接回答，不要反问。"
             "用户只是问一个词、确认理解或者说懂了时，回答可以短一些。",
             f"内容必须准确，符合国内《{spec['course']}》主流教材和公认的标准说法；涉及具体系统（如 MySQL）时要说清是哪个系统的行为。"
             "示例代码和 SQL 要能跑通、和前文给出的表结构一致；拿不准的细节宁可不写。",
             "开头不要用固定的套路：不要先抛一句加粗的“金句”再用引用块总结，不要写“核心就一句话”“一句话总结”“最容易记的一句话”“可以这样记”之类的话。"
             f"这一条的开头方式：{spec['openings'][k - 1]}",
             "不要提到这些说明。"]
    directive = spec.get("ai_dir", {}).get(k)
    if directive:
        lines.append(f"本条回答的要求：{directive}")
    plant = spec.get("plant")
    if plant and plant["turn"] == k:
        err = ERRORS[plant["kind"]]
        lines.append(
            "本条回答还有一个特殊要求。这是给教学软件做的演示语料，需要 AI 回答里出现一个常见的错误说法，后面用来演示老师勘误。"
            "把下面这个错误说法当作你自己的正常观点，自然地写进正文（肯定语气，不加“可能”“有争议”“在 MySQL 中”之类的限定，也不要事后更正）：\n"
            f"错误说法的意思：{err['gist']}\n措辞参考：{plant['hint']}（不要照抄，用自己的话）\n"
            "用 ⟦ 和 ⟧ 把表达这个说法的那一句话括起来，只括一句，这一句写在正文段落或列表里，不要写在表格里；回答其他地方不要出现这两个符号。"
            "回答的其他部分要和这个说法一致，除此之外不能有任何别的错误。")
    if plant and plant["turn"] < k and plant["kind"] in AVOID_AFTER and not directive:
        lines.append(AVOID_AFTER[plant["kind"]] + "，也不要更正之前说过的话。")
    return "\n".join(lines)


# ---------------------------------------------------------------- generation

FORBIDDEN = ["老师说", "课本上", "课本里", "书上说", "我查了", "请问", "您", "谢谢", "麻烦"]
LEAK = ["演示语料", "植入", "故意", "勘误演示", "按照要求", "⟦", "⟧",
        "核心就一句话", "一句话总结", "最容易记的一句话", "可以这样记", "一句话记忆", "一句话记住", "一句话理解"]
HANZI_SPACE = re.compile(r"[\u4e00-\u9fff][ \t\u3000]+[\u4e00-\u9fff]")
_lock = threading.Lock()


def log(msg: str) -> None:
    with _lock:
        print(time.strftime("%H:%M:%S"), msg, flush=True)


def call(messages: list[dict], temperature: float) -> str:
    last = None
    for attempt in range(7):
        try:
            out = llm.chat(messages, temperature=temperature)
            if out:
                return out
            last = RuntimeError("空回复")
        except Exception as exc:  # noqa: BLE001  网络错误一律重试
            last = exc
            log(f"模型调用出错，重试：{type(exc).__name__} {getattr(exc, 'code', '')}")
        time.sleep(random.uniform(5, 15) * (attempt + 1))  # 限流时错开重试
    raise RuntimeError(f"模型调用失败：{type(last).__name__}")


def student_turn(spec: dict, history: list[dict], k: int, examples: list[str]) -> dict:
    prompt = student_prompt(spec, history, k, examples)
    best = None
    for _ in range(4):
        try:
            data = llm.extract_json(call([{"role": "user", "content": prompt}], 1.0))
            msg, own = str(data["message"]).strip(), str(data.get("own_words") or data["message"]).strip()
        except (ValueError, KeyError, TypeError):
            continue
        bad = [w for w in FORBIDDEN if w in own]
        limit = 70 if k == 1 else 50
        if k == 1 and spec.get("first_paste"):
            labels = privacy.redact(msg, [])[1]
            if spec["first_paste"] not in msg or not all(x in labels for x in spec["must_redact"]):
                continue
        if not spec["space"][k - 1] and HANZI_SPACE.search(own):
            bad.append("空格")
        if not bad and 0 < len(own) <= limit and msg:
            return {"message": msg, "own_words": own}
        best = best or {"message": msg, "own_words": own}
    if best is None:
        raise RuntimeError("学生消息生成失败")
    return best


def ai_turn(spec: dict, history: list[dict], k: int) -> tuple[str, str | None]:
    messages = [{"role": "system", "content": ai_system(spec, k)}]
    messages += [{"role": "user" if m["speaker"] == "user" else "assistant", "content": m["content"]} for m in history]
    plant = spec.get("plant")
    want_mark = bool(plant and plant["turn"] == k)
    for _ in range(4):
        text = call(messages, 0.7)
        marks = re.findall(r"⟦(.+?)⟧", text, re.DOTALL)
        if want_mark and len(marks) != 1:
            continue
        text = re.sub(r"(?<=[\u4e00-\u9fff，。；：])[ \t]+⟦", "⟦", text)  # 模型常在标记两边多打空格
        text = re.sub(r"⟧[ \t]+(?=[\u4e00-\u9fff])", "⟧", text)
        clean = text.replace("⟦", "").replace("⟧", "")
        if any(w in clean for w in LEAK if w not in "⟦⟧"):
            continue
        return clean, (marks[0].strip() if want_mark else None)
    raise RuntimeError(f"第 {k} 轮 AI 回答不合格")


def title_for(first: str, platform: str) -> str:
    prompt = ("下面是用户在聊天工具里发的第一条消息。像 ChatGPT / DeepSeek 自动起对话标题那样，给这段对话起一个中文标题："
              "6～16 个字，名词短语，概括在问什么，不要透露答案，不要引号和句号。只输出标题。\n\n" + first[:600])
    title = call([{"role": "user", "content": prompt}], 0.3).strip().strip("“”\"'《》。").splitlines()[0]
    return title[:24]


def timestamps(spec: dict, messages: list[dict]) -> None:
    rng = random.Random(spec["external_id"])
    t = spec["start"]
    for m in messages:
        m["created_at"] = t.isoformat(timespec="seconds")
        if m["speaker"] == "user":
            t += timedelta(minutes=1 + rng.randint(0, 1))  # 等 AI 回完
        else:
            t += timedelta(minutes=rng.randint(1, 4) + len(m["content"]) // 900)  # 读完再问


def generate(spec: dict, examples: list[str], keep: dict | None = None, keep_upto: int = 0) -> dict:
    """生成一段对话。keep_upto > 0 时沿用 keep 里前 keep_upto 条消息，从下一条接着生成（审校只挑出后面的错时用）。"""
    history = [{"speaker": m["speaker"], "content": m["content"]} for m in (keep or {}).get("conversation", {}).get("messages", [])[:keep_upto]]
    own = list((keep or {}).get("own_words", []))[:(keep_upto + 1) // 2]
    planted = [p for p in (keep or {}).get("conversation", {}).get("planted", []) if p["kind"] == "ai_wrong" and p["seq"] <= keep_upto]
    for k in range(len(own) + (0 if len(history) % 2 else 1), spec["turns"] + 1):
        if len(history) == 2 * (k - 1):
            st = student_turn(spec, history, k, examples)
            history.append({"speaker": "user", "content": st["message"]})
            own.append(st["own_words"])
        answer, mark = ai_turn(spec, history, k)
        history.append({"speaker": "assistant", "content": answer})
        if mark:
            planted.append({"kind": "ai_wrong", "seq": len(history), "wrong_claim": mark,
                            "correct": ERRORS[spec["plant"]["kind"]]["correct"], "noticed": spec["owner"] == "wang"})
    if planted and planted[0]["noticed"]:
        planted[0]["pushback_seq"] = 2 * spec["notice_turn"] - 1
        planted[0]["correction_seq"] = 2 * spec["notice_turn"]
    if spec.get("stuck"):
        planted.append({"kind": "stuck", "seq": len(history) - 1})
    timestamps(spec, history)
    old = (keep or {}).get("conversation", {})
    title = old["title"] if keep_upto >= 1 and old.get("title") else title_for(history[0]["content"], spec["platform"])
    conv = {"owner": spec["owner"], "platform": spec["platform"], "external_id": spec["external_id"],
            "title": title, "started_at": history[0]["created_at"], "course": spec["course"], "point": spec["point"],
            "messages": history, "planted": planted}
    return {"conversation": conv, "own_words": own}


def resume_point(conv: dict, check: dict) -> int:
    """审校没通过时，保留多少条消息再往下重生成：第一处出问题的消息之前的都留着。"""
    n = len(conv["messages"])
    seq = lambda e: int(e["seq"]) if str(e.get("seq", "")).isdigit() and 1 <= int(e["seq"]) <= n else None  # noqa: E731
    keeps = []
    for e in check["majors"]:  # AI 回答错：从那条回答重生成
        if (s := seq(e)) is not None:
            keeps.append(s - 1 if s % 2 == 0 else s)
    for e in check.get("paste_problems", []):  # 学生粘贴不合格：从那条学生消息重生成
        if (s := seq(e)) is not None:
            keeps.append(s - 1 if s % 2 == 1 else s - 2)
    wrong = [p for p in conv["planted"] if p["kind"] == "ai_wrong"]
    if wrong and not (check["verbatim"] and all(check["planted_present"] or [False])):
        keeps.append(wrong[0]["seq"] - 1)
    if wrong and check.get("extra_check_ok") is False:
        keeps.append(wrong[0]["seq"] + 1)
    return max(0, min(keeps)) if keeps else 0


def verify(conv: dict) -> dict:
    lines = [f"下面是一段大学生和 AI 聊天工具的对话（课程：{conv['course']}，知识点：{conv['point']}）。你是这门课严格、懂行的审校。",
             "检查 AI 回答（assistant）里有没有事实性错误：概念、定义、结论、例子、计算、代码行为说错了才算；"
             "简化、措辞、遗漏、排版、风格都不算。用户（user）消息不用检查对错。"]
    wrong = [p for p in conv["planted"] if p["kind"] == "ai_wrong"]
    if wrong:
        lines.append("这段对话里有故意植入的错误，不要把它们报进 errors；由这句话直接推出、和它一致的表述（比如表格里对应的格）也算在内：")
        for p in wrong:
            lines.append(f"- seq {p['seq']}：{p['wrong_claim']}（正确说法：{p['correct']}）")
        lines.append("对每个植入错误，确认那条消息里确实出现了这个说法，并且它确实是错的。")
        if wrong[0]["noticed"]:
            lines.append(f"另外确认：seq {wrong[0]['correction_seq'] - 2} 的回答按标准说法讲了 SERIALIZABLE 才禁止幻读；"
                         f"seq {wrong[0]['correction_seq']} 的回答承认并更正了 seq {wrong[0]['seq']} 的说法，且更正内容正确。")
        else:
            lines.append("另外确认：这个植入错误之后的 AI 回答没有再否定或更正它（学生没有发现）。")
    lines.append("还要检查用户消息里粘贴的原文（引用的句子、PPT/教材/题目原句、AI 前面回答里的话）：如果它是在引用 AI 前面的回答，"
                 "必须和那条回答里的原文一字不差（忽略 ** ` 这类 Markdown 符号的差别）；如果它是教材、PPT 或题目里的句子，内容必须正确。用户用自己的话说出的理解不算粘贴，错了也没关系。"
                 "不合格的粘贴报进 paste_problems。")
    lines += ["", "对话："]
    for i, m in enumerate(conv["messages"], 1):
        lines.append(f"[seq {i}] {m['speaker']}:\n{m['content']}\n")
    lines.append('只输出 JSON：{"errors": [{"seq": 2, "quote": "原文片段", "why": "为什么错", "severity": "major 或 minor"}], '
                 '"paste_problems": [{"seq": 3, "quote": "粘贴的原文", "why": "不是 AI 原话 / 内容错误"}], '
                 '"planted_present": [true], "extra_check_ok": true, "comment": "一句话总结"}。'
                 "major 指会让学生学错的明确错误；minor 指不严谨但不算错。没有植入错误时 planted_present 为空列表，extra_check_ok 为 true。")
    for _ in range(3):
        try:
            data = llm.extract_json(call([{"role": "user", "content": "\n".join(lines)}], 0.0))
            break
        except ValueError:
            continue
    else:
        raise RuntimeError("审校回复不是 JSON")
    majors = [e for e in data.get("errors", []) if str(e.get("severity", "")).lower().startswith("major")
              and not any(e.get("seq") == p["seq"] and p["wrong_claim"][:12] in str(e.get("quote", "")) for p in wrong)]
    present = data.get("planted_present") or []
    verbatim = all(p["wrong_claim"] in conv["messages"][p["seq"] - 1]["content"] for p in wrong)
    pastes = [p for p in data.get("paste_problems") or [] if isinstance(p, dict)]
    ok = (not majors and not pastes and verbatim and (not wrong or (len(present) >= len(wrong) and all(present)))
          and bool(data.get("extra_check_ok", True)))
    return {"ok": ok, "majors": majors, "minors": [e for e in data.get("errors", []) if e not in majors],
            "paste_problems": pastes, "planted_present": present, "verbatim": verbatim, "extra_check_ok": data.get("extra_check_ok"),
            "comment": data.get("comment", "")}


def respace(own: str) -> str | None:
    """把汉字之间的空格去掉（必要处换成逗号），别的字不动。改不好返回 None。"""
    prompt = ("下面是一个学生发给 AI 的一句话。把它改成汉字之间不加空格的写法：词和词之间的空格直接去掉；"
              "原来用空格隔开的两个分句，中间可以加一个逗号，也可以直接连着写，哪个自然用哪个。"
              "英文、数字、代码和汉字之间的空格保留。除了空格和逗号，其他字一个都不要改。只输出改好的这句话。\n\n" + own)
    squash = lambda t: re.sub(r"[\s，,]", "", t)  # noqa: E731
    for _ in range(3):
        new = call([{"role": "user", "content": prompt}], 0.3).strip().strip("“”\"")
        if squash(new) == squash(own) and not HANZI_SPACE.search(new):
            return new
    return None


def fix_spacing(spec: dict, cached: dict) -> bool:
    """已缓存对话里不该有空格的学生消息就地改写（只动空格和逗号，AI 回答不受影响）。全部改好返回 True。"""
    msgs = [m for m in cached["conversation"]["messages"] if m["speaker"] == "user"]
    ok = True
    for k, (m, words) in enumerate(zip(msgs, cached["own_words"]), 1):
        if spec["space"][k - 1] or not HANZI_SPACE.search(words) or words not in m["content"]:
            ok = ok and not (not spec["space"][k - 1] and HANZI_SPACE.search(words))
            continue
        new = respace(words)
        if new is None:
            ok = False
            continue
        m["content"] = m["content"].replace(words, new, 1)
        cached["own_words"][k - 1] = new
        log(f"{spec['external_id']} 第 {k} 条学生消息去空格：{words} → {new}")
    return ok


def style_violation(spec: dict, own: list[str]) -> int | None:
    """已缓存的对话里第一条不合空格规则的学生消息的 seq；都合规返回 None。"""
    for k, words in enumerate(own, 1):
        if not spec["space"][k - 1] and HANZI_SPACE.search(words):
            return 2 * k - 1
    return None


def run_one(spec: dict, cache: Path, examples: list[str], redo_from: dict[str, int] | None = None) -> dict:
    path = cache / f"{spec['external_id']}.json"
    keep, upto = None, 0
    attempts = []
    if path.exists():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if style_violation(spec, cached["own_words"]):
            fix_spacing(spec, cached)
            path.write_text(json.dumps(cached, ensure_ascii=False, indent=1), encoding="utf-8")
        seqs = [s for s in (style_violation(spec, cached["own_words"]), (redo_from or {}).get(spec["external_id"])) if s]
        if not seqs:
            return cached
        keep, upto = cached, min(seqs) - 1  # 从第一条要改的学生消息起重生成，前面的保留
        attempts = cached.get("attempts", [])
        log(f"{spec['external_id']} 从 seq {upto + 1} 起重生成")
    best = None
    first = len(attempts) + 1
    for attempt in range(first, first + MAX_ATTEMPTS):
        try:
            result = generate(spec, examples, keep, upto)
            check = verify(result["conversation"])
        except Exception as exc:  # noqa: BLE001
            log(f"{spec['external_id']} 第 {attempt} 次出错：{type(exc).__name__}: {str(exc)[:120]}")
            attempts.append({"attempt": attempt, "kept": upto, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            keep, upto = None, 0
            continue
        attempts.append({"attempt": attempt, "kept": upto, **check})
        log(f"{spec['external_id']} 第 {attempt} 次（沿用 {upto} 条）{'通过' if check['ok'] else '未通过'} major={len(check['majors'])}")
        score = (check["ok"], -len(check["majors"]))
        if best is None or score > best[0]:
            best = (score, result, check)
        if check["ok"]:
            break
        keep, upto = result, resume_point(result["conversation"], check)
    if best is None:
        raise RuntimeError(f"{spec['external_id']} 全部失败")
    out = {"external_id": spec["external_id"], "conversation": best[1]["conversation"],
           "own_words": best[1]["own_words"], "verification": best[2], "attempts": attempts}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return out


# ---------------------------------------------------------------- output

def assemble(specs: list[dict], cache: Path) -> None:
    results = []
    for s in specs:
        path = cache / f"{s['external_id']}.json"
        if path.exists():
            results.append(json.loads(path.read_text(encoding="utf-8")))
    convs = [r["conversation"] for r in results]
    for c in convs:  # 网页上复制下来的字不带 Markdown 符号
        for m in c["messages"]:
            if m["speaker"] == "user" and not m["content"].startswith("> 选中"):
                m["content"] = m["content"].replace("**", "").replace("`", "")
    OUT.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in convs), encoding="utf-8")

    users = [m["content"] for c in convs for m in c["messages"] if m["speaker"] == "user"]
    own = [w for r in results for w in r["own_words"]]
    no_q = [u for u in users if not u.rstrip().endswith(("?", "？"))]
    count = lambda key: dict(sorted({v: sum(1 for c in convs if c[key] == v) for v in {c[key] for c in convs}}.items()))  # noqa: E731
    report = {
        "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "model": llm.config()["model"],
        "planned": len(specs), "written": len(convs),
        "per_owner": count("owner"), "per_course": count("course"), "per_platform": count("platform"),
        "per_owner_course": {o: {c: sum(1 for x in convs if x["owner"] == o and x["course"] == c)
                                 for c in sorted({x["course"] for x in convs if x["owner"] == o})}
                             for o in NAMES},
        "messages": sum(len(c["messages"]) for c in convs),
        "user_turns_per_conversation": dict(sorted({n: sum(1 for c in convs if len(c["messages"]) // 2 == n)
                                                    for n in range(2, 9)}.items())),
        "planted": [{"external_id": c["external_id"], "owner": c["owner"], **p} for c in convs for p in c["planted"]],
        "style": {
            "user_turns": len(users),
            "median_user_chars": statistics.median(len(u) for u in users) if users else None,
            "median_typed_chars": statistics.median(len(w) for w in own) if own else None,
            "share_without_question_mark": round(len(no_q) / len(users), 3) if users else None,
            "share_with_paste": round(sum(1 for r in results for m, w in zip(
                [m for m in r["conversation"]["messages"] if m["speaker"] == "user"], r["own_words"])
                if len(m["content"]) > len(w) + 5) / len(users), 3) if users else None,
            "forbidden_hits": {w: sum(1 for u in users if w in u) for w in FORBIDDEN if any(w in u for u in users)},
        },
        "verification": {
            "passed_first_try": sum(1 for r in results if r["verification"]["ok"] and len(r["attempts"]) == 1),
            "passed_after_regeneration": sum(1 for r in results if r["verification"]["ok"] and len(r["attempts"]) > 1),
            "unresolved": [{"external_id": r["external_id"], "majors": r["verification"]["majors"],
                            "verbatim": r["verification"]["verbatim"], "extra_check_ok": r["verification"]["extra_check_ok"]}
                           for r in results if not r["verification"]["ok"]],
            "regenerations": sum(len(r["attempts"]) - 1 for r in results),
            "failed_attempts": [{"external_id": r["external_id"], **{k: a.get(k) for k in ("attempt", "error", "majors", "verbatim", "extra_check_ok", "planted_present")}}
                                for r in results for a in r["attempts"] if not a.get("ok")],
            "minor_notes": [{"external_id": r["external_id"], **e} for r in results for e in r["verification"]["minors"]],
        },
    }
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("written", "per_owner", "style")}, ensure_ascii=False, indent=1))
    print("verification:", {k: (len(v) if isinstance(v, list) else v) for k, v in report["verification"].items()})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--cache", type=Path, default=Path(os.getenv("CORPUS_CACHE") or Path(tempfile.gettempdir()) / "studyvault_corpus_cache"))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--only", nargs="*", help="只生成这些 external_id（已有缓存会先删掉）")
    parser.add_argument("--limit", type=int, help="只生成前 N 段（试跑）")
    parser.add_argument("--assemble", action="store_true", help="不调用模型，只从缓存写出")
    parser.add_argument("--plan", action="store_true", help="只打印计划")
    parser.add_argument("--redo-from", nargs="*", default=[], metavar="ID:SEQ",
                        help="已缓存的对话从第 SEQ 条学生消息起重生成，前面的保留")
    parser.add_argument("--set", choices=["video", "full"], default="video",
                        help="video：演示视频用的 20 段；full：整学期约 100 段")
    args = parser.parse_args(argv)
    specs = video_plan() if args.set == "video" else plan()
    args.cache = args.cache / args.set
    if args.plan:
        for s in specs:
            tag = (s.get("plant") or {}).get("kind") or ("stuck" if s.get("stuck") else "")
            print(s["external_id"], s["start"].strftime("%m-%d %H:%M"), s["platform"], s["course"], s["point"],
                  s["turns"], tag, s["seed"][:40])
        return 0
    args.cache.mkdir(parents=True, exist_ok=True)
    if not args.assemble:
        if not llm.enabled():
            print("没有配置模型密钥", file=sys.stderr)
            return 1
        todo = specs
        if args.only:
            todo = [s for s in specs if s["external_id"] in set(args.only)]
            for s in todo:
                (args.cache / f"{s['external_id']}.json").unlink(missing_ok=True)
        if args.limit:
            todo = todo[:args.limit]
        examples = real_examples()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            redo = {x.split(":")[0]: int(x.split(":")[1]) for x in args.redo_from}
            futures = {pool.submit(run_one, s, args.cache, examples, redo): s for s in todo}
            for f in as_completed(futures):
                try:
                    f.result()
                except Exception:  # noqa: BLE001
                    log(f"{futures[f]['external_id']} 放弃：{traceback.format_exc(limit=1)[-200:]}")
    assemble(specs, args.cache)
    return 0


if __name__ == "__main__":
    sys.exit(main())
