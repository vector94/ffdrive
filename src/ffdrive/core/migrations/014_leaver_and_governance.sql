-- Clean-up for a departing person's files (8.4), and owner/admin notes on important files (6.2).
ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_why_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_why_check
    CHECK (why IN ('copy', 'empty', 'large', 'unchanged', 'admin', 'leaver'));

ALTER TABLE files ADD COLUMN important_note TEXT;
