-- 体检：导入后由本机规则从对话里找出的错题候选。
-- 候选只是建议：学生确认后才写成 annotation（错题本只读 annotation），
-- 拒绝的候选保留，避免下次体检再提同一处，也让"确认率"可以直接算出来。
CREATE TABLE IF NOT EXISTS mistake_candidate (
    candidate_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    annotation_type TEXT NOT NULL CHECK(annotation_type IN ('QUESTION','CORRECTION')),
    rule TEXT NOT NULL CHECK(rule IN ('pushback_admitted','self_corrected','ends_confused','repeated_confusion','group_recheck','ai_extracted','rule_extracted')),
    evidence TEXT NOT NULL CHECK(length(evidence) BETWEEN 1 AND 400),
    suggestion TEXT NOT NULL CHECK(length(suggestion) BETWEEN 1 AND 600),
    status TEXT NOT NULL DEFAULT 'PROPOSED' CHECK(status IN ('PROPOSED','CONFIRMED','REJECTED')),
    annotation_id INTEGER UNIQUE REFERENCES annotation(annotation_id) ON DELETE SET NULL,
    detected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    decided_at TEXT,
    UNIQUE(owner_id, message_id, annotation_type),
    CHECK(status = 'PROPOSED' OR decided_at IS NOT NULL),
    CHECK(annotation_id IS NULL OR status = 'CONFIRMED')
);
CREATE INDEX IF NOT EXISTS mistake_candidate_owner_status ON mistake_candidate(owner_id, status, candidate_id);
CREATE INDEX IF NOT EXISTS mistake_candidate_message ON mistake_candidate(message_id);
