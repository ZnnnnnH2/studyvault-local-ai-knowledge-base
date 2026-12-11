-- 闭卷验证（个人库）。问过 AI 不等于自己会：按知识点统计你在 AI 上花了多少，
-- 再看你离开 AI 自己答对过几次。状态不存，由视图按记录算出。

-- “直接要答案”的开头用语。只看每段会话的第一句提问。写成视图而不是表：
-- 它是规则不是数据，不进备份，改规则只需改这里。
DROP VIEW IF EXISTS outsource_phrase;
CREATE VIEW outsource_phrase(phrase) AS VALUES
    ('答案'), ('帮我做'), ('帮我写'), ('帮我解'), ('直接给'), ('这道题'), ('这题'), ('作业'), ('实验报告'), ('写出'), ('给出完整');

-- 一次闭卷作答：题目是你当时问 AI 的原话，作答时看不到 AI 的回答。
CREATE TABLE IF NOT EXISTS closed_book_attempt (
    attempt_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    point_id INTEGER NOT NULL REFERENCES knowledge_point(point_id) ON DELETE CASCADE,
    prompt_message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    answer TEXT NOT NULL CHECK(length(answer) BETWEEN 1 AND 4000),
    outcome TEXT CHECK(outcome IN ('pass','fail')),
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    graded_at TEXT,
    CHECK((outcome IS NULL) = (graded_at IS NULL))
);
CREATE INDEX IF NOT EXISTS closed_book_point ON closed_book_attempt(owner_id, point_id, graded_at);

-- 每个知识点一行：
--   ai_days     在几天里问过 AI；returns 隔了两天以上又回来问的次数（窗口函数 LAG 求相邻两次的间隔）
--   outsourced  开头就是“直接要答案”的会话数
--   pass_days   最后一次问 AI 之后，闭卷答对的不同天数
-- 状态：两天闭卷答对且都在最后一次问 AI 之后 → cleared；答对过但之后又去问了 AI → relapsed；
--       之后答对一天或最近一次没答对 → checking；从没答对过 → owed。
DROP VIEW IF EXISTS point_reliance;
CREATE VIEW point_reliance AS
WITH conv AS (
    SELECT c.owner_id, e.point_id, c.conversation_id, c.started_at,
           LAG(c.started_at) OVER (PARTITION BY c.owner_id, e.point_id ORDER BY c.started_at, c.conversation_id) AS prev_at,
           (SELECT u.content FROM message u WHERE u.conversation_id = c.conversation_id AND u.speaker = 'user'
            ORDER BY u.seq_no LIMIT 1) AS opener,
           (SELECT COUNT(*) FROM message u WHERE u.conversation_id = c.conversation_id AND u.speaker = 'user') AS turns
    FROM conversation c JOIN effective_conversation_point e ON e.conversation_id = c.conversation_id
), ai AS (
    SELECT owner_id, point_id, COUNT(*) AS conversations, SUM(turns) AS turns,
           COUNT(DISTINCT date(started_at)) AS ai_days,
           SUM(prev_at IS NOT NULL AND julianday(started_at) - julianday(prev_at) >= 2) AS returns,
           SUM(EXISTS (SELECT 1 FROM outsource_phrase p WHERE instr(conv.opener, p.phrase) > 0)) AS outsourced,
           MAX(started_at) AS last_ai_at
    FROM conv GROUP BY owner_id, point_id
), reviews AS (
    SELECT r.owner_id, ep.point_id, SUM(l.grade = 'correct') AS review_correct, SUM(l.grade = 'wrong') AS review_wrong
    FROM review_card r JOIN effective_card_point ep ON ep.review_card_id = r.review_card_id
    JOIN review_log l ON l.review_card_id = r.review_card_id
    GROUP BY r.owner_id, ep.point_id
), checks AS (
    SELECT ai.owner_id, ai.point_id,
           COUNT(a.attempt_id) AS attempts,
           COALESCE(SUM(a.outcome = 'pass'), 0) AS passes,
           COUNT(DISTINCT CASE WHEN a.outcome = 'pass' AND julianday(a.graded_at) > julianday(ai.last_ai_at)
                               THEN date(a.graded_at) END) AS pass_days,
           MAX(CASE WHEN a.outcome = 'pass' THEN a.graded_at END) AS last_pass_at
    FROM ai LEFT JOIN closed_book_attempt a
         ON a.owner_id = ai.owner_id AND a.point_id = ai.point_id AND a.outcome IS NOT NULL
    GROUP BY ai.owner_id, ai.point_id
)
SELECT ai.owner_id, ai.point_id, kp.point_name, co.course_name,
       ai.conversations, ai.turns, ai.ai_days, ai.returns, ai.outsourced, ai.last_ai_at,
       COALESCE(rv.review_correct, 0) AS review_correct, COALESCE(rv.review_wrong, 0) AS review_wrong,
       ch.attempts, ch.passes, ch.pass_days, ch.last_pass_at,
       (SELECT a.outcome FROM closed_book_attempt a WHERE a.owner_id = ai.owner_id AND a.point_id = ai.point_id
          AND a.outcome IS NOT NULL ORDER BY a.graded_at DESC, a.attempt_id DESC LIMIT 1) AS last_outcome,
       CASE WHEN ch.pass_days >= 2 THEN 'cleared'
            WHEN ch.passes > 0 AND ch.pass_days = 0 THEN 'relapsed'
            WHEN ch.pass_days = 1 OR ch.attempts > 0 THEN 'checking'
            ELSE 'owed' END AS state
FROM ai
JOIN knowledge_point kp ON kp.point_id = ai.point_id
JOIN course co ON co.course_id = kp.course_id
JOIN checks ch ON ch.owner_id = ai.owner_id AND ch.point_id = ai.point_id
LEFT JOIN reviews rv ON rv.owner_id = ai.owner_id AND rv.point_id = ai.point_id;
