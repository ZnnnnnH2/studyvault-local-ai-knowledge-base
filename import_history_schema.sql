-- One batch groups the conversations accepted together in an upload, scan or restore.
CREATE TABLE IF NOT EXISTS import_batch (
    batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    token TEXT NOT NULL,
    label TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0,1)),
    UNIQUE(owner_id, token)
);
CREATE TABLE IF NOT EXISTS import_item (
    item_id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES import_batch ON DELETE CASCADE,
    conversation_id INTEGER NOT NULL REFERENCES conversation ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    branch_json TEXT,
    UNIQUE(batch_id, conversation_id, file_name)
);
CREATE INDEX IF NOT EXISTS idx_import_item_conversation ON import_item(conversation_id, item_id);
CREATE TABLE IF NOT EXISTS message_origin (
    item_id INTEGER NOT NULL REFERENCES import_item ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES message ON DELETE CASCADE,
    PRIMARY KEY(item_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_message_origin_message ON message_origin(message_id, item_id);

-- The file association alone cannot tell whether a previous, now deleted batch
-- introduced a message. Record each committed write's decision in its transaction.
CREATE TABLE IF NOT EXISTS import_receipt (
    receipt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES import_item(item_id) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK(mode IN ('CREATE','UPDATE','APPEND','SNAPSHOT')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_import_receipt_item ON import_receipt(item_id,receipt_id);
CREATE TABLE IF NOT EXISTS import_receipt_archive (
    receipt_id INTEGER PRIMARY KEY REFERENCES import_receipt ON DELETE CASCADE,
    archive_name TEXT NOT NULL,
    member_name TEXT NOT NULL,
    upload_position INTEGER NOT NULL CHECK(upload_position>=1)
);
CREATE TABLE IF NOT EXISTS import_receipt_chatgpt_state (
    receipt_id INTEGER PRIMARY KEY REFERENCES import_receipt ON DELETE CASCADE,
    archived INTEGER NOT NULL CHECK(archived IN (0,1)),
    previous_archived INTEGER CHECK(previous_archived IN (0,1))
);
CREATE TABLE IF NOT EXISTS import_receipt_row (
    receipt_id INTEGER NOT NULL REFERENCES import_receipt(receipt_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    file_position INTEGER,
    message_id INTEGER REFERENCES message(message_id) ON DELETE SET NULL,
    seq_at_import INTEGER NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('ADDED','MATCHED','RETAINED')),
    before_main INTEGER CHECK(before_main IN (0,1)),
    after_main INTEGER CHECK(after_main IN (0,1)),
    parent_changed INTEGER NOT NULL CHECK(parent_changed IN (0,1)),
    PRIMARY KEY(receipt_id,ordinal)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_import_receipt_message ON import_receipt_row(message_id);
CREATE INDEX IF NOT EXISTS idx_receipt_outcome ON import_receipt_row(receipt_id,outcome,ordinal);
CREATE INDEX IF NOT EXISTS idx_receipt_branch_change ON import_receipt_row(receipt_id,ordinal)
    WHERE parent_changed=1 OR (before_main IS NOT NULL AND after_main IS NOT NULL AND before_main<>after_main)
       OR (before_main IS NULL AND after_main=0);
CREATE TABLE IF NOT EXISTS import_receipt_identity (
    receipt_id INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    PRIMARY KEY(receipt_id,ordinal),
    FOREIGN KEY(receipt_id,ordinal) REFERENCES import_receipt_row(receipt_id,ordinal) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS import_inferred_path (
    item_id INTEGER PRIMARY KEY REFERENCES import_item ON DELETE CASCADE,
    tip_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_receipt_model (
    receipt_id INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    model_name TEXT NOT NULL,
    PRIMARY KEY(receipt_id,ordinal),
    FOREIGN KEY(receipt_id,ordinal) REFERENCES import_receipt_row(receipt_id,ordinal) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS imported_message_key (
    conversation_id INTEGER NOT NULL REFERENCES conversation ON DELETE CASCADE,
    external_key TEXT NOT NULL,
    message_id INTEGER NOT NULL UNIQUE REFERENCES message ON DELETE CASCADE,
    PRIMARY KEY(conversation_id, external_key)
);
CREATE TABLE IF NOT EXISTS review_origin (
    review_card_id INTEGER PRIMARY KEY REFERENCES review_card ON DELETE CASCADE,
    annotation_id INTEGER REFERENCES annotation ON DELETE SET NULL
);
CREATE VIEW IF NOT EXISTS archived_conversation AS
    SELECT i.conversation_id FROM import_item i JOIN import_batch b USING(batch_id)
    GROUP BY i.conversation_id HAVING MAX(1 - b.archived) = 0;

CREATE TABLE IF NOT EXISTS imported_branch_link (
    message_id INTEGER PRIMARY KEY REFERENCES message ON DELETE CASCADE,
    parent_id INTEGER REFERENCES message ON DELETE SET NULL,
    question_id INTEGER REFERENCES message ON DELETE SET NULL,
    depth INTEGER NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_imported_branch_parent ON imported_branch_link(parent_id);
CREATE VIEW IF NOT EXISTS active_chat_message AS
    SELECT m.*, COALESCE(link.depth,m.seq_no) AS path_order FROM message m
    LEFT JOIN imported_branch_link link USING(message_id)
    WHERE link.active=1 OR link.message_id IS NULL;
CREATE VIEW IF NOT EXISTS message_question AS
    SELECT m.message_id,
        CASE WHEN l.message_id IS NOT NULL THEN l.question_id
        ELSE (SELECT u.message_id FROM message u WHERE u.conversation_id=m.conversation_id
              AND u.seq_no<m.seq_no AND u.speaker='user' ORDER BY u.seq_no DESC LIMIT 1) END AS question_id
    FROM message m LEFT JOIN imported_branch_link l USING(message_id) WHERE m.speaker='assistant';

-- A saved answer is one node in a private materials-Q&A conversation.
CREATE TABLE IF NOT EXISTS qa_turn (
    turn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    root_id INTEGER REFERENCES qa_turn ON DELETE CASCADE,
    parent_id INTEGER REFERENCES qa_turn ON DELETE CASCADE,
    request_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    question TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK ((root_id IS NULL) = (parent_id IS NULL)),
    UNIQUE(owner_id, request_key)
);
CREATE INDEX IF NOT EXISTS idx_qa_turn_owner_tree ON qa_turn(owner_id,root_id,turn_id);

-- Anki merges by GUID and note modification time. Only exported cards need
-- revisions. Multiple text edits within the same second advance separately.
CREATE TABLE IF NOT EXISTS anki_card_revision (
    review_card_id INTEGER PRIMARY KEY REFERENCES review_card ON DELETE CASCADE,
    modified INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS update_anki_card_revision AFTER UPDATE OF question, answer ON review_card
WHEN OLD.question IS NOT NEW.question OR OLD.answer IS NOT NEW.answer
BEGIN
    UPDATE anki_card_revision SET modified=MAX(modified+1,unixepoch()) WHERE review_card_id=NEW.review_card_id;
END;
