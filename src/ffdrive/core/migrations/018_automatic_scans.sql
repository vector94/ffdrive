ALTER TABLE places
    ADD COLUMN scan_every_hours       INTEGER CHECK (scan_every_hours > 0),
    ADD COLUMN size_limit_bytes       BIGINT  CHECK (size_limit_bytes > 0),
    ADD COLUMN scan_when_full_percent INTEGER CHECK (scan_when_full_percent BETWEEN 1 AND 99),
    ADD COLUMN measured_bytes         BIGINT,
    ADD COLUMN measured_at            TIMESTAMPTZ,
    ADD COLUMN last_auto_scan         TEXT;
