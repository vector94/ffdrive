-- Multimodal recording signatures and sub-clip containment verification (Task 1), plus sub-clip cleanup mark support.
CREATE TABLE recording_signatures (
    content_id    BIGINT PRIMARY KEY REFERENCES contents(id) ON DELETE CASCADE,
    duration_s    DOUBLE PRECISION NOT NULL,
    width         INTEGER,
    height        INTEGER,
    has_audio     BOOLEAN NOT NULL,
    has_video     BOOLEAN NOT NULL,
    audio_hashes  BYTEA NOT NULL,                        -- packed little-endian uint32 pairs: (hash, frame_index)
    audio_voiced  BYTEA NOT NULL,                        -- 1 byte (0/1) per second of sound
    visual_hashes BYTEA NOT NULL,                        -- packed little-endian uint64 perceptual hashes every 2 s
    computed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE recording_subclips (
    child_content_id    BIGINT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    parent_content_id   BIGINT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    offset_s            DOUBLE PRECISION NOT NULL,       -- where child[0] starts inside parent
    end_s               DOUBLE PRECISION NOT NULL,       -- where child ends inside parent
    matched_share       DOUBLE PRECISION NOT NULL,       -- share of rolling windows verified across child
    audio_coverage      DOUBLE PRECISION NOT NULL,
    visual_coverage     DOUBLE PRECISION NOT NULL,
    max_unmatched_s     DOUBLE PRECISION NOT NULL,       -- longest contiguous unmatched active stretch in child
    quality_ok          BOOLEAN NOT NULL,
    extraction_verified BOOLEAN NOT NULL,
    block_reason        TEXT,                            -- NULL only when all 4 gates pass
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (child_content_id, parent_content_id),
    CHECK (child_content_id <> parent_content_id)
);
CREATE INDEX recording_subclips_by_parent ON recording_subclips (parent_content_id);

ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_why_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_why_check
    CHECK (why IN ('copy', 'subclip', 'empty', 'large', 'unchanged', 'admin', 'leaver'));

ALTER TABLE cleanup_marks
    ADD COLUMN keep_offset_s DOUBLE PRECISION,
    ADD COLUMN keep_end_s    DOUBLE PRECISION;
