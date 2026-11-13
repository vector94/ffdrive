-- No bin: clean-up deletes a copy or an empty file outright, and a file replaced by a smaller version is gone once
-- the smaller one stands in its place. Nothing can be restored, so no mark is ever 'restored' and no file 'binned'.
-- A file that was waiting in the bin when this runs stays on disk, in the data folder under bin/<mark id>/: its row
-- becomes removed and keeps the note that says it was moved there. A mark restored earlier put its file back, so it
-- counts as cancelled.
UPDATE files SET state = 'removed' WHERE state = 'binned';
ALTER TABLE files DROP CONSTRAINT files_state_check;
ALTER TABLE files ADD CONSTRAINT files_state_check CHECK (state IN ('active', 'removed', 'empty', 'unreadable'));

UPDATE cleanup_marks SET status = 'cancelled', outcome = 'put back from the bin' WHERE status = 'restored';
-- The outcome of a replaced recording names only the smaller version put in its place (cleanup/stats.py reads it).
UPDATE cleanup_marks SET outcome = split_part(outcome, '; the recording is in the bin', 1)
    WHERE outcome LIKE 'replaced by %; the recording is in the bin';
ALTER TABLE cleanup_marks DROP CONSTRAINT cleanup_marks_status_check;
ALTER TABLE cleanup_marks ADD CONSTRAINT cleanup_marks_status_check
    CHECK (status IN ('proposed', 'approved', 'done', 'failed', 'cancelled', 'declined', 'withdrawn'));

DROP TABLE cleanup_bin;
DELETE FROM settings WHERE name = 'bin_days';  -- the settings table itself stays, for the admin's other settings
