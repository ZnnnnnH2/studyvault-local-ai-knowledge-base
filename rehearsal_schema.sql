CREATE TABLE IF NOT EXISTS rehearsal_round (
    round_id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    course_id INTEGER REFERENCES course ON DELETE SET NULL,
    point_id INTEGER REFERENCES knowledge_point ON DELETE SET NULL,
    scope TEXT NOT NULL CHECK(scope IN ('all','due','lapsed','repeat')),
    ordering TEXT NOT NULL CHECK(ordering IN ('due','lapses','oldest')),
    size_limit INTEGER NOT NULL CHECK(size_limit BETWEEN 1 AND 50),
    request_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    stopped INTEGER NOT NULL DEFAULT 0 CHECK(stopped IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_rehearsal_owner ON rehearsal_round(owner_id,created_at DESC);
CREATE TABLE IF NOT EXISTS rehearsal_item (
    round_id TEXT NOT NULL REFERENCES rehearsal_round ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK(position>=1),
    card_id INTEGER REFERENCES review_card(review_card_id) ON DELETE SET NULL,
    outcome TEXT CHECK(outcome IN ('correct','wrong','skip','unavailable')),
    answered_at TEXT,
    PRIMARY KEY(round_id,position), UNIQUE(round_id,card_id)
);
CREATE INDEX IF NOT EXISTS idx_rehearsal_card ON rehearsal_item(card_id);
