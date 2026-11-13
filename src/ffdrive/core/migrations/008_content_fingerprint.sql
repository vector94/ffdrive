-- Each content's fingerprint: the SHA-256 of a fixed form of the file's content, leaving out the fields that change
-- when a file is saved or downloaded. Duplicates are found by it.
ALTER TABLE contents ADD COLUMN content_sha256 CHAR(64);            -- NULL: not made yet, or the content cannot be read
ALTER TABLE contents ADD COLUMN content_method TEXT;                -- the method and its version, such as pdf-objects-1
ALTER TABLE contents ADD COLUMN left_out JSONB NOT NULL DEFAULT '{}';  -- the fields left out, and their values
ALTER TABLE contents ADD COLUMN content_note TEXT;                  -- why the content cannot be read
CREATE INDEX contents_by_content ON contents (content_method, content_sha256);
