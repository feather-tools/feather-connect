-- How many of an event's seals were lost (#202 group 2 A, #258): the worker died, was stopped, or its database kept
-- failing, and the slice's next seal took its claim back. A slice with one such event waiting seals one event at a
-- time, and an event's third lost seal sets it aside. It only adds a column with a default (convention 15).

ALTER TABLE fcon.inbox_event ADD COLUMN worker_crashes integer NOT NULL DEFAULT 0
    CONSTRAINT inbox_event_worker_crashes CHECK (worker_crashes >= 0);
