-- The sample table the flow reads, with three orders: run it once in the shop's database, as a user
-- that may create tables. A table of your own needs only a key and a column of change times.
--
-- Then let the user the connection "shop-db" reads as (fcon.toml's user) read it:
--
--     GRANT SELECT ON orders TO warehouse_feed;
--
-- Every change to a row must set its updated_at, or the next read does not see it.

CREATE TABLE IF NOT EXISTS orders (
    order_id bigint PRIMARY KEY,  -- 1001
    customer text,  -- the customer's number: C-001
    total numeric(18, 2),  -- 369.00
    updated_at timestamptz NOT NULL DEFAULT now()  -- when the row last changed: the flow reads by it
);

INSERT INTO orders (order_id, customer, total) VALUES
    (1001, 'C-001', 369.00),
    (1002, 'C-002', 129.00),
    (1003, 'C-001', 59.00)
ON CONFLICT (order_id) DO NOTHING;
