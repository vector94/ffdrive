-- The admin can change a mark still proposed: a downgrade to a deletion, a deletion to a downgrade, or a downgrade's
-- level and size. A changed mark says who changed it and when, and ffdrive's next proposals leave it as it is.
ALTER TABLE cleanup_marks ADD COLUMN changed_by TEXT, ADD COLUMN changed_at TIMESTAMPTZ;
