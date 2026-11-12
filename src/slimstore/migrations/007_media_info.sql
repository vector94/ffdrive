-- Structural media details inspected once per unique content during scanning
-- (dimensions, duration, page/picture sizes, embedded media totals), so large-file
-- detection and clean-up proposals never need to re-probe unchanged files on disk.
-- NULL means the content row came from before this migration and will be filled on
-- the next scan.

ALTER TABLE contents ADD COLUMN media_info JSONB;
