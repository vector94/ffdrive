-- Importance from use: openings come from imported storage access logs ('audit'), scans seeing a newer access time
-- ('scan'), and opening an item in the viewer ('viewer').
CREATE TABLE file_accesses (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_id BIGINT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    at      TIMESTAMPTZ NOT NULL,
    source  TEXT NOT NULL CHECK (source IN ('audit', 'scan', 'viewer')),
    by_whom TEXT NOT NULL DEFAULT '',
    UNIQUE (file_id, source, at, by_whom)
);
CREATE INDEX file_accesses_recent ON file_accesses (file_id, at);

ALTER TABLE files ADD COLUMN accessed_at TIMESTAMPTZ;

ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_why_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_why_check
    CHECK (why IN ('copy', 'empty', 'large', 'unchanged', 'unimportant', 'admin'));
