-- Records a read refused (slice-table, design decision 2). Expand-only: one
-- column with a default, which the previous release ignores.
--
-- For a dataset read from a table of slices, a record whose key another
-- store holds is refused: neither kept nor counted as read. The count lets a
-- complete read that kept nothing say that other stores hold every key it
-- read, rather than that it read nothing.
ALTER TABLE fcon.version ADD COLUMN records_refused integer NOT NULL DEFAULT 0;
