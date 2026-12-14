-- StudyVault 学生端数据库（SQLite）。db.init_db() 每次启动执行一遍，所有语句都可以重复执行。
--
-- 作业参考 E-R 图里的六个实体：course、source、conversation、message、tag、annotation。
-- 在它们之上加了知识点、导入批次、复习卡、复习记录、下发改卡记录和班级成员身份。

PRAGMA foreign_keys = ON;

-- 课程
CREATE TABLE IF NOT EXISTS course (
    course_id   INTEGER PRIMARY KEY,
    course_name TEXT NOT NULL UNIQUE CHECK (length(trim(course_name)) BETWEEN 1 AND 60)
);

-- 知识点，属于一门课
CREATE TABLE IF NOT EXISTS knowledge_point (
    point_id   INTEGER PRIMARY KEY,
    course_id  INTEGER NOT NULL REFERENCES course(course_id) ON DELETE CASCADE,
    point_name TEXT NOT NULL CHECK (length(trim(point_name)) BETWEEN 1 AND 60),
    UNIQUE (course_id, point_name)
);

-- 来源平台
CREATE TABLE IF NOT EXISTS source (
    source_id INTEGER PRIMARY KEY,
    platform  TEXT NOT NULL UNIQUE
              CHECK (platform IN ('ChatGPT', 'Codex', 'Claude Code', 'DeepSeek', 'Gemini CLI', 'Pi'))
);

-- 导入批次：一次上传或一次本机扫描。撤销导入就是删掉这一行，
-- 它新建的会话和它续上的消息都通过外键级联删除。
CREATE TABLE IF NOT EXISTS import_batch (
    batch_id    INTEGER PRIMARY KEY,
    file_name   TEXT NOT NULL,
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    added       INTEGER NOT NULL DEFAULT 0 CHECK (added >= 0),    -- 新建的会话数
    updated     INTEGER NOT NULL DEFAULT 0 CHECK (updated >= 0),  -- 续上新消息的会话数
    skipped     INTEGER NOT NULL DEFAULT 0 CHECK (skipped >= 0)   -- 已经导入过、没有新消息的会话数
);

-- 会话
CREATE TABLE IF NOT EXISTS conversation (
    conversation_id INTEGER PRIMARY KEY,
    source_id   INTEGER NOT NULL REFERENCES source(source_id),
    batch_id    INTEGER NOT NULL REFERENCES import_batch(batch_id) ON DELETE CASCADE,
    external_id TEXT NOT NULL CHECK (length(external_id) > 0),   -- 来源平台里的会话编号，查重用
    title       TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 200),
    started_at  TEXT,
    course_id   INTEGER REFERENCES course(course_id) ON DELETE SET NULL,
    point_id    INTEGER REFERENCES knowledge_point(point_id) ON DELETE SET NULL,
    analyzed_at TEXT,                                            -- 最近一次分析的时间；NULL 表示还没分析
    UNIQUE (source_id, external_id),
    CHECK (point_id IS NULL OR course_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS conversation_course ON conversation(course_id, point_id);
CREATE INDEX IF NOT EXISTS conversation_batch ON conversation(batch_id);

-- 消息。batch_id 记录这条消息是哪一批导入的：续导进来的消息属于后来那一批。
CREATE TABLE IF NOT EXISTS message (
    message_id      INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    batch_id        INTEGER NOT NULL REFERENCES import_batch(batch_id) ON DELETE CASCADE,
    seq_no          INTEGER NOT NULL CHECK (seq_no >= 1),
    speaker         TEXT NOT NULL CHECK (speaker IN ('user', 'assistant')),
    content         TEXT NOT NULL CHECK (length(content) > 0),
    created_at      TEXT,
    UNIQUE (conversation_id, seq_no)
);
CREATE INDEX IF NOT EXISTS message_batch ON message(batch_id);

-- 标签。分析抽出的关键词也存成标签，origin 区分来源。
CREATE TABLE IF NOT EXISTS tag (
    tag_id   INTEGER PRIMARY KEY,
    tag_name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(tag_name)) BETWEEN 1 AND 30)
);

CREATE TABLE IF NOT EXISTS conversation_tag (
    conversation_id INTEGER NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    tag_id          INTEGER NOT NULL REFERENCES tag(tag_id) ON DELETE CASCADE,
    origin          TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual', 'analysis')),
    PRIMARY KEY (conversation_id, tag_id)
);
CREATE INDEX IF NOT EXISTS conversation_tag_tag ON conversation_tag(tag_id);

-- 批注：写在某条消息上的笔记、疑问或纠错。老师下发勘误时，在 AI 回答上加一条 author='teacher' 的纠错。
CREATE TABLE IF NOT EXISTS annotation (
    annotation_id INTEGER PRIMARY KEY,
    message_id    INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('note', 'question', 'correction')),
    content       TEXT NOT NULL CHECK (length(trim(content)) BETWEEN 1 AND 2000),
    author        TEXT NOT NULL DEFAULT 'me' CHECK (author IN ('me', 'teacher')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS annotation_message ON annotation(message_id);

-- 复习卡。分析结果就是一张待确认的卡：正面是学生的提问，背面是 AI 的回答，
-- 另记卡在哪（stuck）和结果（outcome）。老师补充的卡没有会话，带下发编号 notice_key。
-- 复习排期用 SM-2：interval_days、ease、streak、lapses。
CREATE TABLE IF NOT EXISTS card (
    card_id             INTEGER PRIMARY KEY,
    card_key            TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),  -- 上传到班级用的编号
    conversation_id     INTEGER REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    question_message_id INTEGER REFERENCES message(message_id) ON DELETE SET NULL,
    answer_message_id   INTEGER REFERENCES message(message_id) ON DELETE SET NULL,
    course_id           INTEGER REFERENCES course(course_id) ON DELETE SET NULL,
    point_id            INTEGER REFERENCES knowledge_point(point_id) ON DELETE SET NULL,
    front               TEXT NOT NULL CHECK (length(trim(front)) BETWEEN 1 AND 1000),
    back                TEXT NOT NULL CHECK (length(trim(back)) BETWEEN 1 AND 8000),
    stuck               TEXT CHECK (stuck IS NULL OR length(stuck) <= 500),
    outcome             TEXT NOT NULL CHECK (outcome IN ('understood', 'stuck', 'ai_wrong')),
    origin              TEXT NOT NULL CHECK (origin IN ('analysis', 'manual', 'teacher')),
    notice_key          TEXT UNIQUE,
    status              TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'dismissed')),
    due_at              TEXT,
    interval_days       INTEGER NOT NULL DEFAULT 0 CHECK (interval_days >= 0),
    ease                REAL NOT NULL DEFAULT 2.5 CHECK (ease >= 1.3),
    streak              INTEGER NOT NULL DEFAULT 0 CHECK (streak >= 0),
    lapses              INTEGER NOT NULL DEFAULT 0 CHECK (lapses >= 0),
    uploaded_at         TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK ((origin = 'teacher') = (notice_key IS NOT NULL)),
    CHECK (origin = 'teacher' OR conversation_id IS NOT NULL),
    CHECK (status <> 'active' OR due_at IS NOT NULL),
    CHECK (point_id IS NULL OR course_id IS NOT NULL)
);
-- 同一个提问只出一张分析卡；学生删掉（dismissed）的也留着，重新分析时不再提出来。
CREATE UNIQUE INDEX IF NOT EXISTS card_one_per_question ON card(question_message_id) WHERE origin = 'analysis';
CREATE INDEX IF NOT EXISTS card_status_due ON card(status, due_at);
CREATE INDEX IF NOT EXISTS card_point ON card(point_id);
CREATE INDEX IF NOT EXISTS card_conversation ON card(conversation_id);

-- 复习记录。my_answer 是翻面前自己写的答案，可以不写。
CREATE TABLE IF NOT EXISTS review_log (
    review_id       INTEGER PRIMARY KEY,
    card_id         INTEGER NOT NULL REFERENCES card(card_id) ON DELETE CASCADE,
    reviewed_at     TEXT NOT NULL DEFAULT (datetime('now')),
    my_answer       TEXT CHECK (my_answer IS NULL OR length(my_answer) <= 4000),
    grade           TEXT NOT NULL CHECK (grade IN ('correct', 'wrong')),
    interval_before INTEGER NOT NULL CHECK (interval_before >= 0),
    interval_after  INTEGER NOT NULL CHECK (interval_after >= 1),
    ease_before     REAL NOT NULL,
    ease_after      REAL NOT NULL CHECK (ease_after >= 1.3)
);
CREATE INDEX IF NOT EXISTS review_log_card ON review_log(card_id, reviewed_at);

-- 老师下发的勘误改了哪张卡、改之前是什么。撤销时按这里的原值恢复。
CREATE TABLE IF NOT EXISTS card_change (
    change_id       INTEGER PRIMARY KEY,
    card_id         INTEGER NOT NULL REFERENCES card(card_id) ON DELETE CASCADE,
    notice_key      TEXT NOT NULL CHECK (length(notice_key) = 32),
    annotation_id   INTEGER REFERENCES annotation(annotation_id) ON DELETE SET NULL,
    back_before     TEXT NOT NULL,
    outcome_before  TEXT NOT NULL CHECK (outcome_before IN ('understood', 'stuck', 'ai_wrong')),
    status_before   TEXT NOT NULL CHECK (status_before IN ('pending', 'active', 'dismissed')),
    due_before      TEXT,
    interval_before INTEGER NOT NULL,
    ease_before     REAL NOT NULL,
    streak_before   INTEGER NOT NULL,
    applied_at      TEXT NOT NULL DEFAULT (datetime('now')),
    undone_at       TEXT
);
-- 同一条勘误对同一张卡只有一次生效的修改；撤销后可以再改。
CREATE UNIQUE INDEX IF NOT EXISTS card_change_live ON card_change(card_id, notice_key) WHERE undone_at IS NULL;

-- 加入的班级。一台电脑只加入一个班级，所以主键固定为 1。
CREATE TABLE IF NOT EXISTS group_membership (
    membership_id INTEGER PRIMARY KEY CHECK (membership_id = 1),
    server_url    TEXT NOT NULL,
    group_id      INTEGER NOT NULL,
    group_name    TEXT NOT NULL,
    alias         TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('student', 'teacher')),
    token         TEXT NOT NULL,
    invite_code   TEXT,
    joined_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 知识点必须属于会话（或卡片）所在的课程。
CREATE TRIGGER IF NOT EXISTS conversation_point_in_course_insert
BEFORE INSERT ON conversation
WHEN NEW.point_id IS NOT NULL
 AND (SELECT course_id FROM knowledge_point WHERE point_id = NEW.point_id) IS NOT NEW.course_id
BEGIN
    SELECT RAISE(ABORT, '知识点不属于这门课');
END;
CREATE TRIGGER IF NOT EXISTS conversation_point_in_course_update
BEFORE UPDATE OF course_id, point_id ON conversation
WHEN NEW.point_id IS NOT NULL
 AND (SELECT course_id FROM knowledge_point WHERE point_id = NEW.point_id) IS NOT NEW.course_id
BEGIN
    SELECT RAISE(ABORT, '知识点不属于这门课');
END;
CREATE TRIGGER IF NOT EXISTS card_point_in_course_insert
BEFORE INSERT ON card
WHEN NEW.point_id IS NOT NULL
 AND (SELECT course_id FROM knowledge_point WHERE point_id = NEW.point_id) IS NOT NEW.course_id
BEGIN
    SELECT RAISE(ABORT, '知识点不属于这门课');
END;
CREATE TRIGGER IF NOT EXISTS card_point_in_course_update
BEFORE UPDATE OF course_id, point_id ON card
WHEN NEW.point_id IS NOT NULL
 AND (SELECT course_id FROM knowledge_point WHERE point_id = NEW.point_id) IS NOT NEW.course_id
BEGIN
    SELECT RAISE(ABORT, '知识点不属于这门课');
END;

-- 消息全文索引（FTS5 外部内容表）。正文只存在 message 里，三个触发器让索引跟着增删改。
CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(
    content, content='message', content_rowid='message_id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS message_fts_insert AFTER INSERT ON message BEGIN
    INSERT INTO message_fts(rowid, content) VALUES (NEW.message_id, NEW.content);
END;
CREATE TRIGGER IF NOT EXISTS message_fts_delete AFTER DELETE ON message BEGIN
    INSERT INTO message_fts(message_fts, rowid, content) VALUES ('delete', OLD.message_id, OLD.content);
END;
CREATE TRIGGER IF NOT EXISTS message_fts_update AFTER UPDATE OF content ON message BEGIN
    INSERT INTO message_fts(message_fts, rowid, content) VALUES ('delete', OLD.message_id, OLD.content);
    INSERT INTO message_fts(rowid, content) VALUES (NEW.message_id, NEW.content);
END;

-- 每个知识点的学习情况：会话数、各结果的卡数、到期卡数、复习答对率。统计页和 Text2SQL 都用它。
DROP VIEW IF EXISTS point_progress;
CREATE VIEW point_progress AS
SELECT co.course_id, co.course_name, kp.point_id, kp.point_name,
       (SELECT COUNT(*) FROM conversation c WHERE c.point_id = kp.point_id) AS conversations,
       COUNT(DISTINCT ca.card_id) FILTER (WHERE ca.status = 'active') AS cards,
       COUNT(DISTINCT ca.card_id) FILTER (WHERE ca.status = 'active' AND ca.outcome = 'stuck') AS stuck_cards,
       COUNT(DISTINCT ca.card_id) FILTER (WHERE ca.status = 'active' AND ca.outcome = 'ai_wrong') AS ai_wrong_cards,
       COUNT(DISTINCT ca.card_id) FILTER (WHERE ca.status = 'active' AND ca.due_at <= datetime('now')) AS due_cards,
       COUNT(rl.review_id) AS reviews,
       ROUND(AVG(rl.grade = 'correct') * 100) AS correct_rate
FROM knowledge_point kp
JOIN course co ON co.course_id = kp.course_id
LEFT JOIN card ca ON ca.point_id = kp.point_id
LEFT JOIN review_log rl ON rl.card_id = ca.card_id
GROUP BY kp.point_id;
