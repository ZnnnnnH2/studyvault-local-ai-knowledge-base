-- 勘误回扫与修订（个人库一侧）。
-- 小组确认一条 AI 错误说法后，个人库在本机找出说了这句话的 AI 回答，
-- 再顺着外键找出由这条回答派生的东西：你写的批注、做的复习卡（以及按错误答案答对过几次）、收进的专题夹。
-- 修订在一个事务里完成：给回答加一条 AI 答错批注，把受影响的复习卡改写答案并重新排期，
-- 每一处改动的原值记在 erratum_fix_change 里，撤销时按原值恢复。

-- 派生关系图：一行是一条“由 src 派生出 dst”的边，全部来自已有外键，不另存。
DROP VIEW IF EXISTS lineage_edge;
CREATE VIEW lineage_edge AS
    SELECT 'message' AS src_type, a.message_id AS src_id, 'annotation' AS dst_type, a.annotation_id AS dst_id FROM annotation a
    UNION ALL
    SELECT 'message', r.message_id, 'review_card', r.review_card_id FROM review_card r
    UNION ALL
    SELECT 'annotation', o.annotation_id, 'review_card', o.review_card_id FROM review_origin o WHERE o.annotation_id IS NOT NULL
    UNION ALL
    SELECT 'message', f.message_id, 'topic_folder', f.folder_id FROM topic_folder_message f;

CREATE TABLE IF NOT EXISTS erratum_fix (
    fix_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    erratum_key TEXT NOT NULL CHECK(length(erratum_key) = 32),
    message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    wrong_claim TEXT NOT NULL,
    correct_claim TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    undone_at TEXT
);
-- 同一条回答对同一条勘误只能有一次生效的修订；撤销后可以再修订。
CREATE UNIQUE INDEX IF NOT EXISTS erratum_fix_live ON erratum_fix(owner_id, erratum_key, message_id) WHERE undone_at IS NULL;
CREATE TABLE IF NOT EXISTS erratum_fix_change (
    fix_id INTEGER NOT NULL REFERENCES erratum_fix ON DELETE CASCADE,
    object_type TEXT NOT NULL CHECK(object_type IN ('annotation','review_card','topic_folder')),
    object_id INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('added','rewritten','flagged')),
    before_json TEXT,
    PRIMARY KEY(fix_id, object_type, object_id)
);
CREATE INDEX IF NOT EXISTS erratum_fix_change_object ON erratum_fix_change(object_type, object_id);
