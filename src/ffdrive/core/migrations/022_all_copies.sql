-- The administrator may delete every copy of a group of duplicates on the Clean-up page ('all_copies'): ffdrive never
-- proposes that itself, as it never deletes the only copy of anything (N1.1).
ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_why_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_why_check
    CHECK (why IN ('copy', 'subclip', 'empty', 'large', 'unchanged', 'admin', 'leaver', 'repeated', 'all_copies'));
