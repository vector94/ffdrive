-- The processing log: one entry for each decision a processing step made on a file, as a plain line with the
-- numbers behind it. A run that resumes after a stop keeps its run_id, so its entries stay together.
CREATE TABLE process_log (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    content_id BIGINT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    run_id     TEXT NOT NULL,
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    step       TEXT NOT NULL,
    event      TEXT NOT NULL,
    message    TEXT NOT NULL,
    data       JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX process_log_by_content ON process_log (content_id, id);
