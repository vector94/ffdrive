-- Two more kinds of file read page by page: document (text, web pages, e-books, Office and OpenDocument files) and
-- image. PDFs and PowerPoint decks keep their own kinds.
ALTER TABLE contents DROP CONSTRAINT contents_kind_check;
ALTER TABLE contents ADD CONSTRAINT contents_kind_check
    CHECK (kind IN ('pdf', 'pptx', 'document', 'image', 'recording', 'other'));

-- The pictures embedded in documents: the same picture is stored as one file, and each row says on which page of
-- which file it appears, and where on the page
CREATE TABLE figures (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    content_id  BIGINT NOT NULL REFERENCES contents(id),
    page_number INTEGER NOT NULL,
    image_path  TEXT NOT NULL,
    width       INTEGER NOT NULL,                       -- the picture's own width in pixels
    height      INTEGER NOT NULL,
    bbox        DOUBLE PRECISION[] NOT NULL             -- where it sits on the page: x0, y0, x1, y1, in points
);
CREATE INDEX figures_by_content ON figures (content_id, page_number, id);
