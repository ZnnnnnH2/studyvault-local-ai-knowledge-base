-- StudyVault SQLite schema. Used by app.init_db().
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS app_role (
    role_id INTEGER PRIMARY KEY,
    role_code TEXT NOT NULL UNIQUE,
    role_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_user (
    user_id INTEGER PRIMARY KEY,
    role_id INTEGER NOT NULL REFERENCES app_role(role_id) ON DELETE RESTRICT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','DISABLED')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS course (
    course_id INTEGER PRIMARY KEY,
    course_code TEXT NOT NULL UNIQUE,
    course_name TEXT NOT NULL,
    term TEXT,
    instructor_name TEXT,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','ARCHIVED')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS knowledge_point (
    point_id INTEGER PRIMARY KEY,
    course_id INTEGER NOT NULL REFERENCES course(course_id) ON DELETE RESTRICT,
    parent_id INTEGER REFERENCES knowledge_point(point_id) ON DELETE RESTRICT,
    point_name TEXT NOT NULL,
    description TEXT,
    level_no INTEGER NOT NULL DEFAULT 1 CHECK(level_no > 0),
    UNIQUE(course_id, point_name)
);

-- Course-scoped alternate names, for the same rename/merge restore reason as
-- tag_alias. The same spelling may exist as an alias under different courses.
CREATE TABLE IF NOT EXISTS knowledge_point_alias (
    alias_id INTEGER PRIMARY KEY,
    course_id INTEGER NOT NULL REFERENCES course(course_id) ON DELETE CASCADE,
    alias_name TEXT NOT NULL,
    point_id INTEGER NOT NULL REFERENCES knowledge_point(point_id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(course_id, alias_name)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_point_alias_point ON knowledge_point_alias(point_id);

CREATE TABLE IF NOT EXISTS conversation_source (
    source_id INTEGER PRIMARY KEY,
    platform_name TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_path TEXT,
    UNIQUE(platform_name, source_type)
);

CREATE TABLE IF NOT EXISTS import_job (
    import_job_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    source_id INTEGER NOT NULL REFERENCES conversation_source(source_id),
    file_name TEXT NOT NULL,
    source_conversation_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('SUCCESS','SKIPPED','FAILED')),
    total_messages INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    result_code TEXT NOT NULL DEFAULT 'SUCCESS' CHECK(result_code IN ('SUCCESS','SKIPPED_EMPTY','SKIPPED_DUPLICATE','FAILED_PARSE')),
    UNIQUE(owner_id, source_id, file_name, source_conversation_id)
);

CREATE TABLE IF NOT EXISTS conversation (
    conversation_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    course_id INTEGER NOT NULL REFERENCES course(course_id) ON DELETE RESTRICT,
    source_id INTEGER NOT NULL REFERENCES conversation_source(source_id),
    import_job_id INTEGER NOT NULL REFERENCES import_job(import_job_id),
    source_conversation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    visibility TEXT NOT NULL DEFAULT 'PRIVATE' CHECK(visibility IN ('PRIVATE','SHARED')),
    started_at TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(owner_id, source_id, source_conversation_id)
);

CREATE TABLE IF NOT EXISTS conversation_annotation (
    annotation_id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL UNIQUE REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    summary_manual TEXT NOT NULL,
    intent TEXT NOT NULL,
    topics_json TEXT NOT NULL,
    key_points_json TEXT NOT NULL,
    unresolved_questions_json TEXT NOT NULL,
    action_items_json TEXT NOT NULL,
    quality TEXT NOT NULL CHECK(quality IN ('有效','混合','低价值')),
    confidence TEXT NOT NULL CHECK(confidence IN ('high','medium','low')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    source TEXT NOT NULL DEFAULT 'AUTO' CHECK(source IN ('AUTO','MANUAL')),
    review_status TEXT NOT NULL DEFAULT 'PENDING' CHECK(review_status IN ('PENDING','CONFIRMED','REVISED'))
);

CREATE TABLE IF NOT EXISTS message (
    message_id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    seq_no INTEGER NOT NULL,
    speaker TEXT NOT NULL CHECK(speaker IN ('user','assistant','system')),
    content TEXT NOT NULL,
    created_at TEXT,
    UNIQUE(conversation_id, seq_no)
);

CREATE TABLE IF NOT EXISTS tag (
    tag_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    tag_name TEXT NOT NULL,
    UNIQUE(owner_id, tag_name)
);

-- Alternate names kept after a tag is renamed or merged. Imports and snapshot
-- restores resolve the old spelling to the surviving tag instead of creating a
-- second near-duplicate row.
CREATE TABLE IF NOT EXISTS tag_alias (
    alias_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    alias_name TEXT NOT NULL,
    tag_id INTEGER NOT NULL REFERENCES tag(tag_id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(owner_id, alias_name)
);
CREATE INDEX IF NOT EXISTS idx_tag_alias_tag ON tag_alias(tag_id);

CREATE TABLE IF NOT EXISTS conversation_tag (
    conversation_id INTEGER NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tag(tag_id) ON DELETE CASCADE,
    PRIMARY KEY(conversation_id, tag_id)
);

CREATE TABLE IF NOT EXISTS conversation_point (
    conversation_id INTEGER NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    point_id INTEGER NOT NULL REFERENCES knowledge_point(point_id) ON DELETE CASCADE,
    confidence REAL NOT NULL DEFAULT 1 CHECK(confidence >= 0 AND confidence <= 1),
    source TEXT NOT NULL DEFAULT 'rule',
    status TEXT NOT NULL DEFAULT 'PROPOSED' CHECK(status IN ('PROPOSED','CONFIRMED','REJECTED')),
    evidence TEXT,
    confirmed_by INTEGER REFERENCES app_user(user_id) ON DELETE RESTRICT,
    confirmed_at TEXT,
    PRIMARY KEY(conversation_id, point_id)
);

CREATE TABLE IF NOT EXISTS annotation (
    annotation_id INTEGER PRIMARY KEY,
    message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES app_user(user_id),
    annotation_type TEXT NOT NULL CHECK(annotation_type IN ('NOTE','QUESTION','CORRECTION','IMPORTANT')),
    content TEXT NOT NULL,
    is_resolved INTEGER NOT NULL DEFAULT 0 CHECK(is_resolved IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- A message note can discuss several knowledge points directly; the original
-- message remains the evidence.  This is deliberately separate from
-- conversation_point, which says the whole conversation touches a point.
CREATE TABLE IF NOT EXISTS annotation_point (
    annotation_id INTEGER NOT NULL REFERENCES annotation(annotation_id) ON DELETE CASCADE,
    point_id INTEGER NOT NULL REFERENCES knowledge_point(point_id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(annotation_id, point_id)
);
CREATE INDEX IF NOT EXISTS idx_annotation_point_point ON annotation_point(point_id, annotation_id);

-- Independent notes written on a knowledge-point page.  They have no message
-- by design; message-backed notes stay in annotation + annotation_point.
CREATE TABLE IF NOT EXISTS point_note (
    point_note_id INTEGER PRIMARY KEY,
    point_id INTEGER NOT NULL REFERENCES knowledge_point(point_id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES app_user(user_id),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_point_note_point ON point_note(point_id, created_at DESC);

CREATE TABLE IF NOT EXISTS review_card (
    review_card_id INTEGER PRIMARY KEY,
    message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    due_at TEXT NOT NULL,
    interval_days INTEGER NOT NULL DEFAULT 1,
    review_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','SUSPENDED','COMPLETED')),
    last_reviewed_at TEXT,
    ease_factor REAL NOT NULL DEFAULT 2.5 CHECK(ease_factor >= 1.3),
    lapse_count INTEGER NOT NULL DEFAULT 0 CHECK(lapse_count >= 0),
    UNIQUE(owner_id, message_id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id INTEGER PRIMARY KEY,
    actor_id INTEGER NOT NULL REFERENCES app_user(user_id),
    operation TEXT NOT NULL,
    table_name TEXT NOT NULL,
    record_id INTEGER,
    before_data TEXT,
    after_data TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_conversation_course_updated ON conversation(course_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_message_conversation_seq ON message(conversation_id, seq_no);
CREATE INDEX IF NOT EXISTS idx_review_due ON review_card(owner_id, status, due_at);
CREATE INDEX IF NOT EXISTS idx_annotation_message ON annotation(message_id, is_resolved);

-- Additive migration: existing databases gain review history on next startup.
CREATE TABLE IF NOT EXISTS review_log (
    review_log_id INTEGER PRIMARY KEY,
    review_card_id INTEGER NOT NULL REFERENCES review_card(review_card_id) ON DELETE CASCADE,
    reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    grade TEXT NOT NULL CHECK(grade IN ('correct','wrong')),
    interval_before INTEGER NOT NULL,
    interval_after INTEGER NOT NULL,
    streak_before INTEGER NOT NULL,
    streak_after INTEGER NOT NULL,
    due_before TEXT NOT NULL,
    due_after TEXT NOT NULL,
    ease_before REAL,
    ease_after REAL
);
CREATE INDEX IF NOT EXISTS idx_review_log_card_time ON review_log(review_card_id, reviewed_at DESC);
CREATE TABLE IF NOT EXISTS review_grade_receipt (
    review_log_id INTEGER PRIMARY KEY REFERENCES review_log ON DELETE CASCADE,
    ticket TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    lapses_before INTEGER NOT NULL CHECK(lapses_before>=0)
);
CREATE TABLE IF NOT EXISTS review_grade_change (
    request_id TEXT PRIMARY KEY,
    review_log_id INTEGER NOT NULL REFERENCES review_grade_receipt ON DELETE CASCADE,
    prior_ticket TEXT NOT NULL,
    before_grade TEXT NOT NULL CHECK(before_grade IN ('correct','wrong')),
    after_grade TEXT NOT NULL CHECK(after_grade IN ('correct','wrong') AND after_grade<>before_grade),
    changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_review_grade_changes ON review_grade_change(review_log_id);
CREATE INDEX IF NOT EXISTS idx_curation_record ON audit_log(table_name, record_id, operation, audit_id DESC);

-- A platform may serve several models. Keep the model reported for each answer.
CREATE TABLE IF NOT EXISTS message_model (
    message_id INTEGER PRIMARY KEY REFERENCES message(message_id) ON DELETE CASCADE,
    model_name TEXT NOT NULL CHECK(length(trim(model_name)) BETWEEN 1 AND 200)
);

CREATE TABLE IF NOT EXISTS answer_comparison (
    comparison_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    question TEXT NOT NULL,
    answer_a INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    answer_b INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    verdict TEXT CHECK(verdict IN ('A','B','both','neither','unsure')),
    evidence_side TEXT CHECK(evidence_side IN ('A','B')),
    evidence_quote TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(answer_a <> answer_b),
    CHECK((verdict IS NULL AND evidence_side IS NULL AND evidence_quote IS NULL) OR
          (verdict IS NOT NULL AND evidence_side IS NOT NULL AND evidence_quote IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS exam_plan (
    plan_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    course_id INTEGER NOT NULL REFERENCES course(course_id),
    title TEXT NOT NULL, start_date TEXT NOT NULL, exam_date TEXT NOT NULL,
    daily_minutes INTEGER NOT NULL CHECK(daily_minutes BETWEEN 5 AND 720),
    revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>=1),
    CHECK(start_date < exam_date)
);
CREATE TABLE IF NOT EXISTS exam_task (
    task_id INTEGER PRIMARY KEY,
    plan_id INTEGER NOT NULL REFERENCES exam_plan(plan_id) ON DELETE CASCADE,
    study_date TEXT NOT NULL, chapter TEXT NOT NULL, activity TEXT NOT NULL,
    minutes INTEGER NOT NULL CHECK(minutes > 0),
    done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0,1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    UNIQUE(plan_id,study_date,chapter,activity)
);
CREATE TABLE IF NOT EXISTS exam_plan_day (
    plan_id INTEGER NOT NULL REFERENCES exam_plan ON DELETE CASCADE,
    study_date TEXT NOT NULL,
    available_minutes INTEGER NOT NULL CHECK(available_minutes BETWEEN 0 AND 720),
    PRIMARY KEY(plan_id,study_date)
);
CREATE TABLE IF NOT EXISTS exam_plan_chapter (
    plan_id INTEGER NOT NULL REFERENCES exam_plan ON DELETE CASCADE,
    position INTEGER NOT NULL, chapter TEXT NOT NULL,
    PRIMARY KEY(plan_id,position), UNIQUE(plan_id,chapter)
);
CREATE TABLE IF NOT EXISTS exam_plan_calendar (
    plan_id INTEGER PRIMARY KEY REFERENCES exam_plan ON DELETE CASCADE,
    calendar_uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16))))
        CHECK(length(calendar_uid)=32 AND calendar_uid NOT GLOB '*[^0-9a-f]*'),
    changed_at TEXT NOT NULL DEFAULT (strftime('%Y%m%dT%H%M%SZ','now'))
        CHECK(length(changed_at)=16 AND changed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z')
);
CREATE TRIGGER IF NOT EXISTS exam_plan_calendar_change AFTER UPDATE OF revision ON exam_plan BEGIN
    UPDATE exam_plan_calendar SET changed_at=strftime('%Y%m%dT%H%M%SZ','now') WHERE plan_id=NEW.plan_id;
END;
CREATE TABLE IF NOT EXISTS exam_source_question (
    source_question_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    course_id INTEGER NOT NULL REFERENCES course(course_id),
    point_id INTEGER NOT NULL REFERENCES knowledge_point(point_id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('paper','web')),
    source_title TEXT NOT NULL, source_url TEXT, question TEXT NOT NULL,
    UNIQUE(owner_id,course_id,point_id,kind,source_title,question)
);

CREATE TABLE IF NOT EXISTS conversation_state (
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    conversation_id INTEGER NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    is_favorite INTEGER NOT NULL DEFAULT 0 CHECK(is_favorite IN (0,1)),
    last_message_id INTEGER REFERENCES message(message_id) ON DELETE SET NULL,
    last_opened_at TEXT,
    PRIMARY KEY(owner_id, conversation_id)
);
CREATE TABLE IF NOT EXISTS user_preference (
    user_id INTEGER PRIMARY KEY REFERENCES app_user(user_id),
    library_state TEXT NOT NULL DEFAULT '{}'
);

-- Full-text index over message.content. External-content FTS5: the text lives only in
-- message, and the triggers below keep the index in step with inserts, updates and deletes.
CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(
    content, conversation_id UNINDEXED, message_id UNINDEXED,
    content='message', content_rowid='message_id', tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS message_fts_ai AFTER INSERT ON message BEGIN
    INSERT INTO message_fts(rowid, content, conversation_id, message_id) VALUES (new.message_id, new.content, new.conversation_id, new.message_id);
END;
CREATE TRIGGER IF NOT EXISTS message_fts_ad AFTER DELETE ON message BEGIN
    INSERT INTO message_fts(message_fts, rowid, content, conversation_id, message_id) VALUES ('delete', old.message_id, old.content, old.conversation_id, old.message_id);
END;
CREATE TRIGGER IF NOT EXISTS message_fts_au AFTER UPDATE ON message BEGIN
    INSERT INTO message_fts(message_fts, rowid, content, conversation_id, message_id) VALUES ('delete', old.message_id, old.content, old.conversation_id, old.message_id);
    INSERT INTO message_fts(rowid, content, conversation_id, message_id) VALUES (new.message_id, new.content, new.conversation_id, new.message_id);
END;
