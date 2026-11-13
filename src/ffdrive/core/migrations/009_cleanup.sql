-- Clean-up: each file has at most one mark not finished yet, to delete it or downgrade it to a level. Once approved,
-- ffdrive carries it out on its day, into the bin (013_bin.sql), from where it can be restored. A mark keeps the
-- file's path and its place's name, so its record outlives a forgotten place (N1.4).
CREATE TABLE cleanup_marks (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_id         BIGINT REFERENCES files(id) ON DELETE SET NULL,
    path            TEXT NOT NULL,
    place_name      TEXT NOT NULL,
    sha256          CHAR(64),                            -- of the bytes when marked; checked again before carrying out
    size_bytes      BIGINT NOT NULL,
    action          TEXT NOT NULL CHECK (action IN ('delete', 'downgrade')),
    level           TEXT CHECK (level IN ('A', 'B', 'C')),  -- named as in the requirements; see cleanup/marks.py
    target          INTEGER CHECK (target IN (1440, 1080, 720, 480, 360)),  -- the size level C shrinks to
    keep_file_id    BIGINT REFERENCES files(id) ON DELETE SET NULL,          -- the copy kept when a copy is deleted
    keep_path       TEXT,
    why             TEXT NOT NULL CHECK (why IN ('copy', 'empty', 'large', 'unchanged', 'admin')),
    reason          TEXT NOT NULL,                       -- why, for the admin
    effects         TEXT NOT NULL,                       -- what is lost, and what stays, once carried out
    freed_bytes     BIGINT NOT NULL,
    freed_estimated BOOLEAN NOT NULL,                    -- level C's space is only known once made: an estimate
    status          TEXT NOT NULL CHECK (status IN ('proposed', 'approved', 'done', 'failed', 'cancelled',
                                                    'declined', 'withdrawn')),
    proposed_by     TEXT NOT NULL,
    proposed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by     TEXT,
    approved_at     TIMESTAMPTZ,
    due_at          TIMESTAMPTZ,                         -- the day to carry it out, once approved
    finished_at     TIMESTAMPTZ,
    outcome         TEXT                                 -- how it went, or why it was not carried out
);
CREATE UNIQUE INDEX cleanup_one_open_mark ON cleanup_marks (file_id) WHERE status IN ('proposed', 'approved');
CREATE INDEX cleanup_due ON cleanup_marks (due_at) WHERE status = 'approved';

-- Every step of each mark: proposed, approved, declined, cancelled, withdrawn, carried out, failed, restored, purged;
-- who did it, and when (N1.4)
CREATE TABLE cleanup_history (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    mark_id BIGINT NOT NULL REFERENCES cleanup_marks(id),
    at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    event   TEXT NOT NULL,
    by_whom TEXT NOT NULL,
    detail  JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX cleanup_history_by_mark ON cleanup_history (mark_id, id);
