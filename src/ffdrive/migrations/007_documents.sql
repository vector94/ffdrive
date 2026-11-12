-- Two more kinds of file read page by page: document (text, web pages, e-books, Office and OpenDocument files) and
-- image. PDFs and PowerPoint decks keep their own kinds.
ALTER TABLE contents DROP CONSTRAINT contents_kind_check;
ALTER TABLE contents ADD CONSTRAINT contents_kind_check
    CHECK (kind IN ('pdf', 'pptx', 'document', 'image', 'recording', 'other'));

-- 文档里嵌入的图片：同样的图片只存一个文件，每一行记录它出现在哪个文件的哪一页、页面上的哪个位置
CREATE TABLE figures (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    content_id  BIGINT NOT NULL REFERENCES contents(id),
    page_number INTEGER NOT NULL,
    image_path  TEXT NOT NULL,
    width       INTEGER NOT NULL,                       -- 图片本身的像素宽度
    height      INTEGER NOT NULL,
    bbox        DOUBLE PRECISION[] NOT NULL             -- 页面上的位置 x0, y0, x1, y1，单位是 point
);
CREATE INDEX figures_by_content ON figures (content_id, page_number, id);
