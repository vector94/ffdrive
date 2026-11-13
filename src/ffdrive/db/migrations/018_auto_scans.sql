-- Each scanned place's timed scan and drive-full scan; NULL disables it. last_auto_scan records when, why, and what
-- the app's last automatic scan of that place did.
ALTER TABLE places
    ADD COLUMN scan_every_hours       INTEGER CHECK (scan_every_hours > 0),
    ADD COLUMN scan_when_full_percent INTEGER CHECK (scan_when_full_percent BETWEEN 1 AND 99),
    ADD COLUMN last_auto_scan         TEXT;
