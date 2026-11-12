-- Search: the pieces searched and cited, their vectors, who may open them, the outbox that keeps the search index in
-- step, and the log of every question.

-- A piece: one slide and what was said with it (a recording), or one page or slide (a PDF or deck).
CREATE TABLE pieces (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    content_id    BIGINT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    ordinal       INTEGER NOT NULL,                -- order within its content
    slide_id      BIGINT REFERENCES slides(id) ON DELETE SET NULL,
    page_number   INTEGER,                         -- the page or slide; for a recording, the shown slide's page
    start_s       DOUBLE PRECISION,                -- recordings
    end_s         DOUBLE PRECISION,
    speaker       TEXT,
    slide_text    TEXT NOT NULL DEFAULT '',        -- template lines left out; a deck slide's notes after it
    spoken_text   TEXT NOT NULL DEFAULT '',
    resolved_text TEXT NOT NULL,                   -- context header, then slide and spoken text
    exact_codes   TEXT[] NOT NULL DEFAULT '{}',
    source_date   TIMESTAMPTZ,
    date_source   TEXT NOT NULL DEFAULT 'unknown'
                  CHECK (date_source IN ('metadata', 'filename', 'file_mtime', 'unknown')),
    superseded_in BIGINT REFERENCES contents(id) ON DELETE SET NULL,
    successor_id  BIGINT REFERENCES pieces(id) ON DELETE SET NULL,
    UNIQUE (content_id, ordinal)
);

CREATE INDEX pieces_superseded_in ON pieces (superseded_in) WHERE superseded_in IS NOT NULL;
CREATE INDEX pieces_successor ON pieces (successor_id) WHERE successor_id IS NOT NULL;

CREATE TABLE piece_vectors (
    piece_id  BIGINT PRIMARY KEY REFERENCES pieces(id) ON DELETE CASCADE,
    model     TEXT NOT NULL,
    text_vec  REAL[] NOT NULL,
    image_vec REAL[]
);

ALTER TABLE contents ADD COLUMN last_place_ids BIGINT[],   -- the storage places of its last active copies
                     ADD COLUMN last_principals TEXT[];    -- who could open it just before those places were forgotten

-- Who may open a content, first match wins:
--   1. the storage places holding an active copy;
--   2. when none is left, the places that held its last active copies, with their permissions as they are now;
--   3. when those places were forgotten too, the permissions kept just before;
--   4. seen in storage but nothing kept: nobody;
--   5. only ever added in the app: the app's place.
-- An empty list means nobody. The app's own place, open to everyone, never decides for a file seen in storage.
CREATE VIEW content_access AS
SELECT c.id AS content_id, CASE
    WHEN EXISTS (SELECT 1 FROM files f JOIN places pl ON pl.id = f.place_id
                 WHERE f.content_id = c.id AND f.state = 'active' AND pl.kind <> 'app')
    THEN COALESCE((SELECT array_agg(DISTINCT pr ORDER BY pr) FROM files f JOIN places pl ON pl.id = f.place_id
                     CROSS JOIN LATERAL unnest(pl.acl_principals) AS pr
                    WHERE f.content_id = c.id AND f.state = 'active' AND pl.kind <> 'app'), '{}')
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

CREATE VIEW piece_access AS
SELECT p.id AS piece_id, a.allowed_principals
FROM pieces p JOIN content_access a ON a.content_id = p.content_id
WHERE a.allowed_principals IS NOT NULL;

-- Contents present in storage today remember where.
UPDATE contents c SET last_place_ids = s.ids FROM (
    SELECT f.content_id, array_agg(DISTINCT f.place_id) AS ids FROM files f JOIN places pl ON pl.id = f.place_id
    WHERE f.state = 'active' AND pl.kind <> 'app' AND f.content_id IS NOT NULL GROUP BY f.content_id) s
WHERE c.id = s.content_id;

-- Written in the same transaction as the change it reflects; a worker applies it to the search index.
CREATE TABLE outbox (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    op           TEXT NOT NULL CHECK (op IN ('upsert_piece', 'delete_piece')),
    piece_id     BIGINT NOT NULL,                 -- no foreign key: a deleted piece is still to be removed
    payload      JSONB NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at TIMESTAMPTZ
);
CREATE INDEX outbox_unprocessed ON outbox (id) WHERE processed_at IS NULL;

-- Every search and question, step by step (design/logging.md).
CREATE TABLE question_log (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trace_id        TEXT NOT NULL UNIQUE,
    asked_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor           TEXT NOT NULL CHECK (actor IN ('user', 'agent', 'benchmark')),
    principals      TEXT[] NOT NULL,
    query           TEXT NOT NULL,
    mode            TEXT NOT NULL CHECK (mode IN ('search', 'ask')),
    steps           JSONB NOT NULL DEFAULT '[]',
    status          TEXT NOT NULL CHECK (status IN ('answered', 'nothing_found', 'passages', 'failed')),
    answer          TEXT,
    shown_piece_ids BIGINT[] NOT NULL DEFAULT '{}',
    cited_piece_ids BIGINT[] NOT NULL DEFAULT '{}',
    duration_ms     INTEGER NOT NULL
);
