-- Effective assignment keeps explicit multi-point notes and lets older notes inherit
-- one conversation point. A rejected conversation suggestion is never inherited.
CREATE VIEW IF NOT EXISTS effective_conversation_point AS
SELECT cp.conversation_id, cp.point_id
FROM conversation_point cp
JOIN conversation c ON c.conversation_id=cp.conversation_id
JOIN knowledge_point p ON p.point_id=cp.point_id AND p.course_id=c.course_id
WHERE cp.status IN ('CONFIRMED','PROPOSED')
  AND cp.point_id=(
    SELECT cp2.point_id FROM conversation_point cp2
    JOIN knowledge_point p2 ON p2.point_id=cp2.point_id AND p2.course_id=c.course_id
    WHERE cp2.conversation_id=c.conversation_id AND cp2.status IN ('CONFIRMED','PROPOSED')
    ORDER BY cp2.status='CONFIRMED' DESC, cp2.point_id LIMIT 1
  );

CREATE VIEW IF NOT EXISTS effective_annotation_point AS
SELECT ap.annotation_id, ap.point_id FROM annotation_point ap
UNION ALL
SELECT a.annotation_id, cp.point_id FROM annotation a
JOIN message m ON m.message_id=a.message_id
JOIN effective_conversation_point cp ON cp.conversation_id=m.conversation_id
WHERE NOT EXISTS (SELECT 1 FROM annotation_point ap WHERE ap.annotation_id=a.annotation_id);

CREATE VIEW IF NOT EXISTS effective_card_point AS
SELECT r.review_card_id, ap.point_id FROM review_card r
JOIN review_origin ro ON ro.review_card_id=r.review_card_id
JOIN effective_annotation_point ap ON ap.annotation_id=ro.annotation_id
UNION ALL
SELECT r.review_card_id, cp.point_id FROM review_card r
JOIN message m ON m.message_id=r.message_id
JOIN effective_conversation_point cp ON cp.conversation_id=m.conversation_id
WHERE NOT EXISTS (SELECT 1 FROM review_origin ro
    JOIN effective_annotation_point ap ON ap.annotation_id=ro.annotation_id
    WHERE ro.review_card_id=r.review_card_id);

-- The vocabulary and statistics screens count the same set of source conversations.
CREATE VIEW IF NOT EXISTS point_conversation_evidence AS
SELECT cp.point_id,c.conversation_id FROM conversation_point cp
JOIN conversation c ON c.conversation_id=cp.conversation_id
JOIN knowledge_point kp ON kp.point_id=cp.point_id AND kp.course_id=c.course_id
WHERE cp.status!='REJECTED'
UNION
SELECT ep.point_id,c.conversation_id FROM effective_annotation_point ep
JOIN annotation a ON a.annotation_id=ep.annotation_id
JOIN message m ON m.message_id=a.message_id
JOIN conversation c ON c.conversation_id=m.conversation_id AND c.owner_id=a.author_id;

-- HTTP clients can check the revision without scanning every vocabulary entry.
CREATE TABLE IF NOT EXISTS dependency_revision (
    singleton INTEGER PRIMARY KEY ON CONFLICT REPLACE CHECK(singleton=1),
    revision TEXT NOT NULL,
    last_point_id INTEGER
);
INSERT OR IGNORE INTO dependency_revision(singleton,revision) VALUES(1,hex(randomblob(16)));
CREATE TRIGGER IF NOT EXISTS dependency_point_added AFTER INSERT ON knowledge_point BEGIN
    UPDATE dependency_revision SET revision=hex(randomblob(16)),last_point_id=NEW.point_id WHERE singleton=1;
END;
CREATE TRIGGER IF NOT EXISTS dependency_point_changed AFTER UPDATE OF course_id,point_name ON knowledge_point
WHEN OLD.course_id!=NEW.course_id OR OLD.point_name!=NEW.point_name BEGIN
    UPDATE dependency_revision SET revision=hex(randomblob(16)),last_point_id=NEW.point_id WHERE singleton=1;
END;
CREATE TRIGGER IF NOT EXISTS dependency_point_removed AFTER DELETE ON knowledge_point BEGIN
    UPDATE dependency_revision SET revision=hex(randomblob(16)),last_point_id=NULL WHERE singleton=1;
END;
CREATE TRIGGER IF NOT EXISTS dependency_course_renamed AFTER UPDATE OF course_name ON course
WHEN OLD.course_name!=NEW.course_name BEGIN
    UPDATE dependency_revision SET revision=hex(randomblob(16)),last_point_id=NULL WHERE singleton=1;
END;

CREATE TABLE IF NOT EXISTS syllabus_chapter (
    course_id INTEGER NOT NULL REFERENCES course(course_id) ON DELETE CASCADE,
    chapter_no INTEGER NOT NULL CHECK(chapter_no BETWEEN 0 AND 99),
    title TEXT NOT NULL,
    keywords_json TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY(course_id,chapter_no)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_conversation_chapter_scope ON conversation(conversation_id,owner_id,course_id);
CREATE TABLE IF NOT EXISTS syllabus_conversation (
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    course_id INTEGER NOT NULL,
    chapter_no INTEGER NOT NULL,
    conversation_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(owner_id,course_id,chapter_no,conversation_id),
    FOREIGN KEY(course_id,chapter_no) REFERENCES syllabus_chapter(course_id,chapter_no) ON DELETE CASCADE,
    FOREIGN KEY(conversation_id,owner_id,course_id) REFERENCES conversation(conversation_id,owner_id,course_id)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS idx_syllabus_conversation_source ON syllabus_conversation(conversation_id);
CREATE TRIGGER IF NOT EXISTS syllabus_conversation_moved AFTER UPDATE OF owner_id,course_id ON conversation
WHEN NEW.owner_id!=OLD.owner_id OR NEW.course_id!=OLD.course_id
BEGIN
    DELETE FROM syllabus_conversation WHERE conversation_id=NEW.conversation_id;
END;
CREATE TABLE IF NOT EXISTS topic_folder (
    folder_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(owner_id,name_key)
);
CREATE TABLE IF NOT EXISTS topic_folder_message (
    folder_id INTEGER NOT NULL REFERENCES topic_folder(folder_id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(folder_id,message_id)
);
CREATE INDEX IF NOT EXISTS idx_topic_folder_message ON topic_folder_message(message_id);
CREATE INDEX IF NOT EXISTS idx_topic_folder_order ON topic_folder_message(folder_id,added_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS idx_message_indexable ON message(conversation_id,message_id)
    WHERE length(trim(content))>0;
CREATE TABLE IF NOT EXISTS message_embedding (
    message_id INTEGER NOT NULL REFERENCES message(message_id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    vector BLOB NOT NULL,
    PRIMARY KEY(message_id,model)
);
CREATE TRIGGER IF NOT EXISTS message_embedding_invalidate AFTER UPDATE OF content ON message
WHEN OLD.content IS NOT NEW.content BEGIN
    DELETE FROM message_embedding WHERE message_id=NEW.message_id;
END;

CREATE TABLE IF NOT EXISTS saved_library_search (
    search_id TEXT PRIMARY KEY NOT NULL,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    q TEXT NOT NULL DEFAULT '',
    search_mode TEXT NOT NULL DEFAULT 'keyword' CHECK(search_mode IN ('keyword','hybrid')),
    course_id INTEGER REFERENCES course(course_id) ON DELETE SET NULL,
    course_label TEXT,
    source_id INTEGER REFERENCES conversation_source(source_id) ON DELETE SET NULL,
    source_label TEXT,
    point_id INTEGER REFERENCES knowledge_point(point_id) ON DELETE SET NULL,
    point_label TEXT,
    annotation_status TEXT NOT NULL DEFAULT '' CHECK(annotation_status IN ('','open','resolved')),
    review_status TEXT NOT NULL DEFAULT '' CHECK(review_status IN ('','due','active','none')),
    favorites_only INTEGER NOT NULL DEFAULT 0 CHECK(favorites_only IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    tag_id INTEGER REFERENCES tag(tag_id) ON DELETE SET NULL,
    tag_label TEXT,
    UNIQUE(owner_id,name_key)
);
CREATE INDEX IF NOT EXISTS idx_saved_search_recent ON saved_library_search(owner_id,updated_at DESC,name_key);
