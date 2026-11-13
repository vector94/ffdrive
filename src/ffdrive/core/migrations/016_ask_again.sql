-- NULL means declined for good.
ALTER TABLE cleanup_marks ADD COLUMN ask_again_at TIMESTAMPTZ;
