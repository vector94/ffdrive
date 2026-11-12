-- The bin (8.6): clean-up never deletes outright. What it takes out of storage waits here, where it can be restored,
-- until its time is over and it is purged. A copy or an empty file waits the 'copies' number of days, an original
-- replaced by a smaller version the 'replaced' number (settings, which the admin can change). One row per mark that
-- put something in the bin; the mark's history says who restored or purged it, and when (N1.4).
CREATE TABLE cleanup_bin (
    mark_id       BIGINT PRIMARY KEY REFERENCES cleanup_marks(id),
    kind          TEXT NOT NULL CHECK (kind IN ('copy', 'replaced')),
    path          TEXT NOT NULL,                       -- where the file was
    bin_path      TEXT NOT NULL,                       -- where it waits, in the data folder's bin
    pointer_path  TEXT,                                -- the pointer to the kept copy left in its place (8.5)
    placed_path   TEXT,                                -- what clean-up put in its place: the smaller version
    placed_sha256 CHAR(64),                            -- the smaller file made in its place, so a restore takes only it
    size_bytes    BIGINT NOT NULL,
    sha256        CHAR(64),                            -- NULL for an empty file
    binned_at     TIMESTAMPTZ NOT NULL,
    restored_at   TIMESTAMPTZ,
    purged_at     TIMESTAMPTZ
);
CREATE INDEX cleanup_bin_held ON cleanup_bin (binned_at) WHERE restored_at IS NULL AND purged_at IS NULL;

-- Settings the admin can change, by name, such as how long the bin keeps files. A missing one has its default.
CREATE TABLE settings (
    name  TEXT PRIMARY KEY,
    value JSONB NOT NULL
);

ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_status_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_status_check
    CHECK (status IN ('proposed', 'approved', 'done', 'failed', 'cancelled', 'declined', 'withdrawn', 'restored'));
