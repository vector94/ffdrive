-- 每个内容的内容指纹：对文件内容的固定形式取 SHA-256，去掉保存或下载时会变的字段；重复文件按它分组
ALTER TABLE contents ADD COLUMN content_sha256 CHAR(64);            -- NULL：还没有算，或者内容读不出来
ALTER TABLE contents ADD COLUMN content_method TEXT;                -- 算出它的方法和版本，比如 pdf-objects-1
ALTER TABLE contents ADD COLUMN left_out JSONB NOT NULL DEFAULT '{}';  -- 去掉的字段和它们的值
ALTER TABLE contents ADD COLUMN content_note TEXT;                  -- 内容读不出来的原因
CREATE INDEX contents_by_content ON contents (content_method, content_sha256);
