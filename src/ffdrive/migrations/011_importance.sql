-- How important each file is, from 0 (not at all) to 1 (very). A large file is proposed for a downgrade only below
-- 0.5; from 0.5 up it is left alone. NULL: not known yet, and such a large file is not proposed for a downgrade.
ALTER TABLE files ADD COLUMN importance REAL CHECK (importance >= 0 AND importance <= 1);
