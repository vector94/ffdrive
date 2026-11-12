-- Clean-up: each file has at most one mark not finished yet, to delete it or downgrade it to a level. Once approved,
-- ffdrive carries it out on its day, into the bin (013_bin.sql), from where it can be restored. A mark keeps the
-- file's path and its place's name, so its record outlives a forgotten place (N1.4).
CREATE TABLE cleanup_marks (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_id         BIGINT REFERENCES files(id) ON DELETE SET NULL,
    path            TEXT NOT NULL,
    place_name      TEXT NOT NULL,
    sha256          CHAR(64),                            -- 标记时的字节 SHA-256；执行前再算一次，必须相同
    size_bytes      BIGINT NOT NULL,
    action          TEXT NOT NULL CHECK (action IN ('delete', 'downgrade')),
    level           TEXT CHECK (level IN ('A', 'B', 'C')),  -- named as in the requirements; see cleanup/marks.py
    target          INTEGER CHECK (target IN (1440, 1080, 720, 480, 360)),  -- the size level C shrinks to
    keep_file_id    BIGINT REFERENCES files(id) ON DELETE SET NULL,          -- 删除一份副本时保留的那一份
    keep_path       TEXT,
    why             TEXT NOT NULL CHECK (why IN ('copy', 'empty', 'large', 'unchanged', 'admin')),
    reason          TEXT NOT NULL,                       -- 给管理员看的原因
    effects         TEXT NOT NULL,                       -- 执行以后失去什么、留下什么
    freed_bytes     BIGINT NOT NULL,
    freed_estimated BOOLEAN NOT NULL,                    -- level C's space is only known once made: an estimate
    status          TEXT NOT NULL CHECK (status IN ('proposed', 'approved', 'done', 'failed', 'cancelled',
                                                    'declined', 'withdrawn')),
    proposed_by     TEXT NOT NULL,
    proposed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by     TEXT,
    approved_at     TIMESTAMPTZ,
    due_at          TIMESTAMPTZ,                         -- 批准以后执行的日期
    finished_at     TIMESTAMPTZ,
    outcome         TEXT                                 -- 执行的结果，或者没有执行的原因
);
CREATE UNIQUE INDEX cleanup_one_open_mark ON cleanup_marks (file_id) WHERE status IN ('proposed', 'approved');
CREATE INDEX cleanup_due ON cleanup_marks (due_at) WHERE status = 'approved';

-- 每个标记的每一步：提出、批准、拒绝、取消、撤回、执行、失败，谁做的，什么时候（N1.4）
CREATE TABLE cleanup_history (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    mark_id BIGINT NOT NULL REFERENCES cleanup_marks(id),
    at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    event   TEXT NOT NULL,
    by_whom TEXT NOT NULL,
    detail  JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX cleanup_history_by_mark ON cleanup_history (mark_id, id);
