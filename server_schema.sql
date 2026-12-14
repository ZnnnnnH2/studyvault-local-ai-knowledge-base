-- StudyVault 班级服务数据库（SQLite），server.py 启动时执行。
-- 学生上传复习卡，老师看汇总、下发勘误或补充，学生查看、处理后回执。

PRAGMA foreign_keys = ON;

-- 班级
CREATE TABLE IF NOT EXISTS class_group (
    group_id    INTEGER PRIMARY KEY,
    name        TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 60),
    invite_code TEXT NOT NULL UNIQUE CHECK (length(invite_code) >= 6),
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 成员：老师（含助教）和学生。只存令牌的哈希。
CREATE TABLE IF NOT EXISTS member (
    member_id  INTEGER PRIMARY KEY,
    group_id   INTEGER NOT NULL REFERENCES class_group(group_id) ON DELETE CASCADE,
    alias      TEXT NOT NULL CHECK (length(trim(alias)) BETWEEN 1 AND 30),
    role       TEXT NOT NULL CHECK (role IN ('student', 'teacher')),
    token_hash TEXT NOT NULL UNIQUE CHECK (length(token_hash) = 64),
    joined_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (group_id, alias)
);

-- 学生上传的复习卡：提问、AI 回答、卡在哪、结果。card_key 是学生本机卡片的编号，重复上传会覆盖。
CREATE TABLE IF NOT EXISTS uploaded_card (
    upload_id   INTEGER PRIMARY KEY,
    member_id   INTEGER NOT NULL REFERENCES member(member_id) ON DELETE CASCADE,
    card_key    TEXT NOT NULL CHECK (length(card_key) = 32),
    course      TEXT NOT NULL CHECK (length(trim(course)) BETWEEN 1 AND 60),
    point       TEXT CHECK (point IS NULL OR length(trim(point)) BETWEEN 1 AND 60),
    question    TEXT NOT NULL CHECK (length(trim(question)) BETWEEN 1 AND 1000),
    answer      TEXT NOT NULL CHECK (length(trim(answer)) BETWEEN 1 AND 8000),
    stuck       TEXT CHECK (stuck IS NULL OR length(stuck) <= 500),
    outcome     TEXT NOT NULL CHECK (outcome IN ('understood', 'stuck', 'ai_wrong')),
    asked_at    TEXT,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (member_id, card_key)
);
CREATE INDEX IF NOT EXISTS uploaded_card_topic ON uploaded_card(course, point);

-- 老师的下发。勘误：AI 的错误说法 wrong_claim 和正确说法 body；补充：一张新卡 front / body。
CREATE TABLE IF NOT EXISTS notice (
    notice_id   INTEGER PRIMARY KEY,
    notice_key  TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    group_id    INTEGER NOT NULL REFERENCES class_group(group_id) ON DELETE CASCADE,
    author_id   INTEGER NOT NULL REFERENCES member(member_id),
    kind        TEXT NOT NULL CHECK (kind IN ('erratum', 'supplement')),
    course      TEXT NOT NULL CHECK (length(trim(course)) BETWEEN 1 AND 60),
    point       TEXT CHECK (point IS NULL OR length(trim(point)) BETWEEN 1 AND 60),
    wrong_claim TEXT CHECK (wrong_claim IS NULL OR length(trim(wrong_claim)) BETWEEN 4 AND 300),
    front       TEXT CHECK (front IS NULL OR length(trim(front)) BETWEEN 1 AND 1000),
    body        TEXT NOT NULL CHECK (length(trim(body)) BETWEEN 1 AND 4000),
    basis       TEXT CHECK (basis IS NULL OR length(basis) <= 200),
    upload_id   INTEGER REFERENCES uploaded_card(upload_id) ON DELETE SET NULL,  -- 从哪张上传的卡发起
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK ((kind = 'erratum' AND wrong_claim IS NOT NULL AND front IS NULL)
        OR (kind = 'supplement' AND front IS NOT NULL AND wrong_claim IS NULL))
);
CREATE INDEX IF NOT EXISTS notice_group ON notice(group_id, created_at);

-- 下发给谁、谁看过、谁处理了、改了几张卡。建下发时就为每个收件学生插一行。
-- seen_at：学生打开这条下发（看详情、预览、应用都算）的时间；只拉列表不算。
CREATE TABLE IF NOT EXISTS notice_receipt (
    notice_id     INTEGER NOT NULL REFERENCES notice(notice_id) ON DELETE CASCADE,
    member_id     INTEGER NOT NULL REFERENCES member(member_id) ON DELETE CASCADE,
    seen_at       TEXT,
    applied_at    TEXT,
    cards_changed INTEGER NOT NULL DEFAULT 0 CHECK (cards_changed >= 0),
    PRIMARY KEY (notice_id, member_id)
);
CREATE INDEX IF NOT EXISTS notice_receipt_member ON notice_receipt(member_id, notice_id);

-- 只有老师能下发。
CREATE TRIGGER IF NOT EXISTS notice_author_is_teacher
BEFORE INSERT ON notice
WHEN (SELECT role FROM member WHERE member_id = NEW.author_id AND group_id = NEW.group_id) IS NOT 'teacher'
BEGIN
    SELECT RAISE(ABORT, '只有老师能下发');
END;
-- 回执只能发给同一个班级的学生。
CREATE TRIGGER IF NOT EXISTS notice_receipt_same_group
BEFORE INSERT ON notice_receipt
WHEN (SELECT m.group_id FROM member m WHERE m.member_id = NEW.member_id AND m.role = 'student')
     IS NOT (SELECT n.group_id FROM notice n WHERE n.notice_id = NEW.notice_id)
BEGIN
    SELECT RAISE(ABORT, '只能下发给本班学生');
END;

-- 老师端汇总：每个知识点有几个学生上传过、各结果多少张、最近一次上传、已有几条下发。
DROP VIEW IF EXISTS point_summary;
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
