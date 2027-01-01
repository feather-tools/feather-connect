-- The scheduler's turn is a lease, by the database's clock, not a session lock (#257, #202 group 1 C): a
-- server whose process froze while its connection lived on no longer keeps every other one from scheduling.
-- The leader row's one new column only adds (convention 15); none while no server has led.

ALTER TABLE fcon.scheduler_leader ADD COLUMN lease_ends_at timestamptz;
