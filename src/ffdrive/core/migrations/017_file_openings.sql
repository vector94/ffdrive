CREATE TABLE file_openings (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_id BIGINT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    at      TIMESTAMPTZ NOT NULL,
    source  TEXT NOT NULL CHECK (source IN ('access_log', 'viewer')),
    UNIQUE (file_id, source, at)
);
CREATE INDEX file_openings_recent ON file_openings (file_id, at);
