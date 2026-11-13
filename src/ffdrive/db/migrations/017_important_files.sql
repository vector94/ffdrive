-- Important files and clean-up reminders: a rule or an upload tick marks a file important so its proposal starts
-- unticked; the admin can also put proposals for a file aside for a chosen number of days or forever.
ALTER TABLE files ADD COLUMN important_rule TEXT;

ALTER TABLE cleanup_marks ADD COLUMN important BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE cleanup_suppressions (
    file_id    BIGINT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    path       TEXT NOT NULL,
    until_at   TIMESTAMPTZ,
    by_whom    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
