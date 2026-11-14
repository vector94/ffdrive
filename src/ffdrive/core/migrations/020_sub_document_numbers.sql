-- Document numbers now keep a sub-document's ending, such as "1/1551-CSA 113 7720-01": before, every sub-document of
-- a number read as the number itself, so separate documents were linked as versions of each other. A file recorded
-- with a document number is marked as not dated yet, so the next scan by hand reads its name and properties again
-- (as it does for files scanned before dates were kept) and records its number and date anew.
UPDATE files SET date_source = 'unknown' WHERE doc_number IS NOT NULL;
