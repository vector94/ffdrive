-- A new slide's closer reading: its words read at double size, shown to people while matching keeps `text`, and
-- the share of what is drawn on it that those words leave out, from which the slide counts as only partly read.
ALTER TABLE slides ADD COLUMN read_text TEXT, ADD COLUMN unread_share REAL;
