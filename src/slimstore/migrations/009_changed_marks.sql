-- 管理员可以改一个还在提议中的标记：把降级改成删除、把删除改成降级、改降级的级别和尺寸。改过的标记记下谁改的、
-- 什么时候改的；Slimstore 重新提议时不再动它。
ALTER TABLE cleanup_marks ADD COLUMN changed_by TEXT, ADD COLUMN changed_at TIMESTAMPTZ;
