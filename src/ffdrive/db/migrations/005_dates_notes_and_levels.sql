-- Where each file's date came from, the speaker notes of deck slides, and what kind of package a content has.
ALTER TABLE files
    ADD COLUMN doc_date TIMESTAMPTZ,
    ADD COLUMN date_source TEXT NOT NULL DEFAULT 'unknown'
        CHECK (date_source IN ('metadata', 'filename', 'file_mtime', 'unknown'));

ALTER TABLE slides
    ADD COLUMN notes TEXT NOT NULL DEFAULT '';

ALTER TABLE contents
    ADD COLUMN package_level TEXT CHECK (package_level IN ('A', 'B', 'C', 'pdf')),
    ADD COLUMN motion_warning BOOLEAN NOT NULL DEFAULT FALSE;
