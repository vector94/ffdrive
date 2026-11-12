CREATE TABLE places (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name           TEXT NOT NULL UNIQUE,
    kind           TEXT NOT NULL CHECK (kind IN ('shared_site', 'personal_drive', 'recording_platform', 'folder', 'app')),
    root           TEXT UNIQUE,                         -- absolute folder; NULL for the app place
    acl_principals TEXT[] NOT NULL DEFAULT '{*}',
    scanned_at     TIMESTAMPTZ
);
CREATE TABLE contents (
    id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sha256               CHAR(64) NOT NULL UNIQUE,
    kind                 TEXT NOT NULL CHECK (kind IN ('pdf', 'pptx', 'recording', 'other')),
    size_bytes           BIGINT NOT NULL,
    added_for_processing BOOLEAN NOT NULL DEFAULT FALSE,
    package_uri          TEXT,
    package_bytes        BIGINT
);
CREATE TABLE files (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    place_id    BIGINT NOT NULL REFERENCES places(id),
    path        TEXT NOT NULL,
    content_id  BIGINT REFERENCES contents(id),       -- NULL for empty files and files that could not be read
    size_bytes  BIGINT NOT NULL,
    owner       TEXT,
    author      TEXT,
    title       TEXT,
    doc_number  TEXT,
    revision    TEXT,
    created_at  TIMESTAMPTZ,
    modified_at TIMESTAMPTZ,
    important   BOOLEAN NOT NULL DEFAULT FALSE,
    state       TEXT NOT NULL DEFAULT 'active'
                CHECK (state IN ('active', 'binned', 'removed', 'empty', 'unreadable')),
    note        TEXT,                                 -- why it is unreadable, e.g. 'password-protected'
    UNIQUE (place_id, path)
);
CREATE INDEX files_content ON files (content_id);
CREATE TABLE content_versions (
    newer_id BIGINT NOT NULL REFERENCES contents(id),
    older_id BIGINT NOT NULL REFERENCES contents(id),
    PRIMARY KEY (newer_id, older_id)
);
CREATE TABLE slides (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    origin_content_id BIGINT NOT NULL REFERENCES contents(id),
    page_number       INTEGER,
    image_path        TEXT,
    phash             TEXT NOT NULL,                  -- 16 hex digits
    text              TEXT NOT NULL,
    use_count         INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE spans (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    content_id BIGINT NOT NULL REFERENCES contents(id),
    slide_id   BIGINT REFERENCES slides(id),
    kind       TEXT NOT NULL,
    start_s    DOUBLE PRECISION NOT NULL,
    end_s      DOUBLE PRECISION NOT NULL,
    thumbnail  TEXT
);
CREATE TABLE sentences (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    content_id BIGINT NOT NULL REFERENCES contents(id),
    start_s    DOUBLE PRECISION NOT NULL,
    end_s      DOUBLE PRECISION NOT NULL,
    text       TEXT NOT NULL,
    unsure     BOOLEAN NOT NULL,
    speaker    TEXT,
    slide_id   BIGINT REFERENCES slides(id)
);
CREATE TABLE steps (
    content_id BIGINT NOT NULL REFERENCES contents(id),
    step       TEXT NOT NULL,
    PRIMARY KEY (content_id, step)
);
