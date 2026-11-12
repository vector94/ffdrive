-- 每个文件的重要程度，从 0（不重要）到 1（很重要）。大文件拿它来比较：低于 0.5 的才提出降级，
-- 0.5 及以上的留着不动。NULL 表示还没有算出来，这样的大文件不提出降级。
ALTER TABLE files ADD COLUMN importance REAL CHECK (importance >= 0 AND importance <= 1);
