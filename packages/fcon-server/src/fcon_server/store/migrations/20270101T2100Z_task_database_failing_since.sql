-- Since when a task's database errors have lasted, so a database error that never clears fails the task after a
-- limit in time, not in tries (#202 group 1 D): set by a database error's retry, cleared by any other ending. It
-- only adds an optional column (convention 15); none while the task's database errors are not going on.

ALTER TABLE fcon.task ADD COLUMN database_failing_since timestamptz;
