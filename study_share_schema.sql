CREATE TABLE IF NOT EXISTS study_material (
    material_id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    title TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS study_material_owner ON study_material(owner_id,material_id);
-- A creation retry returns the same material. A deleted result stays deleted.
CREATE TABLE IF NOT EXISTS study_material_request (
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    request_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL CHECK(length(payload_hash)=64),
    material_id INTEGER REFERENCES study_material ON DELETE SET NULL,
    PRIMARY KEY(owner_id, request_key)
);
CREATE INDEX IF NOT EXISTS study_material_request_material ON study_material_request(material_id);
-- A row is allocated when a source is first listed, quoted or reviewed. Its key
-- disappears with that exact source even if SQLite later reuses its integer ID.
CREATE TABLE IF NOT EXISTS study_source_identity (
    source_key TEXT PRIMARY KEY NOT NULL CHECK(length(source_key)=32),
    material_id INTEGER UNIQUE REFERENCES study_material ON DELETE CASCADE,
    message_id INTEGER UNIQUE REFERENCES message ON DELETE CASCADE,
    conversation_id INTEGER UNIQUE REFERENCES conversation ON DELETE CASCADE,
    annotation_id INTEGER UNIQUE REFERENCES annotation ON DELETE CASCADE,
    point_note_id INTEGER UNIQUE REFERENCES point_note ON DELETE CASCADE,
    review_card_id INTEGER UNIQUE REFERENCES review_card ON DELETE CASCADE,
    CHECK ((material_id IS NOT NULL) + (message_id IS NOT NULL) + (conversation_id IS NOT NULL)
         + (annotation_id IS NOT NULL) + (point_note_id IS NOT NULL) + (review_card_id IS NOT NULL) = 1)
);
-- An outline can list long answer trees without reading every answer body.
-- Opening a turn always checks the identity directly against its saved content.
CREATE TABLE IF NOT EXISTS study_turn_identity (
    turn_id INTEGER PRIMARY KEY REFERENCES qa_turn ON DELETE CASCADE,
    turn_key TEXT NOT NULL CHECK(length(turn_key)=64)
);
CREATE INDEX IF NOT EXISTS study_turn_children ON qa_turn(owner_id,parent_id,turn_id);
CREATE TRIGGER IF NOT EXISTS study_turn_identity_on_update
AFTER UPDATE ON qa_turn BEGIN
    DELETE FROM study_turn_identity WHERE turn_id=OLD.turn_id;
END;
CREATE TABLE IF NOT EXISTS group_client_identity (
    owner_id INTEGER PRIMARY KEY REFERENCES app_user(user_id),
    secret TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_group_membership (
    membership_id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES app_user(user_id),
    server TEXT NOT NULL, group_id INTEGER NOT NULL, name TEXT NOT NULL,
    alias TEXT NOT NULL, invite TEXT NOT NULL, member_token TEXT NOT NULL,
    UNIQUE(owner_id,server,group_id), UNIQUE(owner_id,server,invite)
);
