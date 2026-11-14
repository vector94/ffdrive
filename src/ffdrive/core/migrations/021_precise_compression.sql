-- Precise compression: the last resort for old text and slide files whose chapters, slides or pages repeat in
-- other files of the same place. Each repeated unit is kept once in the place's store (.ffdrive-store/chunks), and
-- the file is replaced by a flag file (NAME.ffpc) from which ffdrive rebuilds it whenever it is opened.

-- What a content holds, split by extraction/chapters.py: the chapters a person sees, and the units stored once.
-- chapters_method says which method split it; another method splits it again. chapters_note: why it could not be.
ALTER TABLE contents ADD COLUMN chapters_method TEXT, ADD COLUMN chapters_note TEXT;
CREATE TABLE content_chapters (
    content_id BIGINT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    ordinal    INTEGER NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('chapter', 'section', 'slide', 'page', 'chunk', 'parts')),
    title      TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    sha256     CHAR(64) NOT NULL,                  -- of its units' SHA-256s in order: equal chapters, equal units
    PRIMARY KEY (content_id, ordinal)
);
CREATE INDEX content_chapters_by_sha ON content_chapters (sha256);
CREATE TABLE content_units (
    content_id   BIGINT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    ordinal      INTEGER NOT NULL,
    chapter      INTEGER NOT NULL,                 -- the content_chapters ordinal it belongs to
    kind         TEXT NOT NULL CHECK (kind IN ('range', 'part', 'stream')),
    part         TEXT,                             -- the zip part, or the PDF stream's object number and generation
    start_byte   BIGINT,                           -- a range: where it starts and ends in the file or its part
    end_byte     BIGINT,
    size_bytes   BIGINT NOT NULL,
    packed_bytes BIGINT NOT NULL,                  -- what it takes inside the file as stored
    sha256       CHAR(64) NOT NULL,
    PRIMARY KEY (content_id, ordinal)
);
CREATE INDEX content_units_by_sha ON content_units (sha256) WHERE size_bytes >= 4096;

-- The units each place's store holds, once; written when a file is compressed, deleted when no flag file names it.
-- named_at: when a flag file on disk was last found naming it, though no record does (cleanup/precise.py,
-- prune_stores); such a chunk is kept and not looked for again for a day.
CREATE TABLE chunk_store (
    place_id     BIGINT NOT NULL REFERENCES places(id) ON DELETE CASCADE,
    sha256       CHAR(64) NOT NULL,
    size_bytes   BIGINT NOT NULL,
    stored_bytes BIGINT NOT NULL,                  -- compressed, in the store
    stored_at    TIMESTAMPTZ NOT NULL,
    named_at     TIMESTAMPTZ,
    PRIMARY KEY (place_id, sha256)
);

-- A file replaced by its flag file: the original as it was, and what its flag file takes from the store.
CREATE TABLE compressed_files (
    file_id         BIGINT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    flag_path       TEXT NOT NULL UNIQUE,
    sha256          CHAR(64) NOT NULL,
    size_bytes      BIGINT NOT NULL,
    content_method  TEXT,
    content_sha256  CHAR(64),
    flag_bytes      BIGINT NOT NULL,
    mark_id         BIGINT REFERENCES cleanup_marks(id),
    compressed_at   TIMESTAMPTZ NOT NULL,
    rebuild_problem TEXT                           -- why it cannot be rebuilt, as the last check found; NULL: it can
);
CREATE TABLE compressed_chunks (
    file_id BIGINT NOT NULL REFERENCES compressed_files(file_id) ON DELETE CASCADE,
    sha256  CHAR(64) NOT NULL,
    PRIMARY KEY (file_id, sha256)
);
CREATE INDEX compressed_chunks_by_sha ON compressed_chunks (sha256);

-- A compressed file is still in its place: present for totals, search and relations, never a copy for duplicates.
ALTER TABLE files DROP CONSTRAINT files_state_check;
ALTER TABLE files ADD CONSTRAINT files_state_check
    CHECK (state IN ('active', 'binned', 'removed', 'empty', 'unreadable', 'compressed'));
ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_action_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_action_check CHECK (action IN ('delete', 'downgrade', 'compress'));
ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_why_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_why_check
    CHECK (why IN ('copy', 'subclip', 'empty', 'large', 'unchanged', 'admin', 'leaver', 'repeated'));

-- Who may open a content counts its compressed copies as present, so it stays searchable by the same people.
CREATE OR REPLACE VIEW content_access AS
SELECT c.id AS content_id, CASE
    WHEN EXISTS (SELECT 1 FROM files f JOIN places pl ON pl.id = f.place_id
                 WHERE f.content_id = c.id AND f.state IN ('active', 'compressed') AND pl.kind <> 'app')
    THEN COALESCE((SELECT array_agg(DISTINCT pr ORDER BY pr) FROM files f JOIN places pl ON pl.id = f.place_id
                     CROSS JOIN LATERAL unnest(pl.acl_principals) AS pr
                    WHERE f.content_id = c.id AND f.state IN ('active', 'compressed') AND pl.kind <> 'app'), '{}')
    WHEN EXISTS (SELECT 1 FROM places pl WHERE pl.id = ANY (c.last_place_ids))
    THEN COALESCE((SELECT array_agg(DISTINCT pr ORDER BY pr) FROM places pl
                     CROSS JOIN LATERAL unnest(pl.acl_principals) AS pr
                    WHERE pl.id = ANY (c.last_place_ids)), '{}')
    WHEN c.last_principals IS NOT NULL THEN c.last_principals
    WHEN EXISTS (SELECT 1 FROM files f JOIN places pl ON pl.id = f.place_id
                 WHERE f.content_id = c.id AND pl.kind <> 'app') THEN '{}'::text[]
    WHEN EXISTS (SELECT 1 FROM files f JOIN places pl ON pl.id = f.place_id
                 WHERE f.content_id = c.id AND f.state = 'active' AND pl.kind = 'app')
    THEN COALESCE((SELECT array_agg(DISTINCT pr ORDER BY pr) FROM files f JOIN places pl ON pl.id = f.place_id
                     CROSS JOIN LATERAL unnest(pl.acl_principals) AS pr
                    WHERE f.content_id = c.id AND f.state = 'active' AND pl.kind = 'app'), '{}')
END AS allowed_principals
FROM contents c;
