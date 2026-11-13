-- Relationships between scanned files, drawn on the Search map. Each row connects two files with a kind, a strength
-- in (0, 1], a plain-English reason, and the source that wrote it ('ffdrive' for automatic runs, or another algorithm
-- or 'test data'). Undirected kinds (same_content, shares_slides, same_topic) store the smaller file id in from_file;
-- version_of points from newer to older, and mentions points from the mentioning file to the mentioned one.
CREATE TABLE relations (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    from_file   BIGINT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    to_file     BIGINT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('same_content', 'version_of', 'shares_slides', 'same_topic', 'mentions')),
    strength    REAL NOT NULL CHECK (strength > 0 AND strength <= 1),
    evidence    TEXT NOT NULL,
    source      TEXT NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL,
    CHECK (from_file <> to_file),
    UNIQUE (from_file, to_file, kind, source)
);
CREATE INDEX relations_from ON relations (from_file);
CREATE INDEX relations_to ON relations (to_file);

-- Each submission by a relation source: how many files it checked (NULL for all) and how many rows changed.
CREATE TABLE relation_runs (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source        TEXT NOT NULL,
    started_at    TIMESTAMPTZ NOT NULL,
    finished_at   TIMESTAMPTZ NOT NULL,
    files_checked INTEGER,
    added         INTEGER NOT NULL,
    updated       INTEGER NOT NULL,
    removed       INTEGER NOT NULL
);

-- Newly scanned or modified files have relations_due = TRUE until an algorithm settles them.
ALTER TABLE files ADD COLUMN relations_due BOOLEAN NOT NULL DEFAULT TRUE;
