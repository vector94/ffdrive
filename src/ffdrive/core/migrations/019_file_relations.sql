-- Relationships between scanned files, drawn on the Search map. Each row connects two files with a kind, a strength
-- in (0, 1], a plain-English reason, and the source that wrote it ('ffdrive' by default). Undirected kinds
-- (same_content, shares_slides) store the smaller file id in from_file; version_of points from newer to older,
-- mentions points from the mentioning file to the mentioned one, and part_of points from the sub-clip to its parent.
CREATE TABLE relations (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    from_file   BIGINT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    to_file     BIGINT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('same_content', 'version_of', 'shares_slides', 'mentions', 'part_of')),
    strength    REAL NOT NULL CHECK (strength > 0 AND strength <= 1),
    evidence    TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'ffdrive',
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (from_file <> to_file),
    UNIQUE (from_file, to_file, kind, source)
);
CREATE INDEX relations_from ON relations (from_file);
CREATE INDEX relations_to ON relations (to_file);
