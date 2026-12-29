-- The shop's Postgres table the POS sales posting writes, and the view of its bills' lines.
--
-- Run it once in the shop's database, as a user that may create tables, then let the user the
-- connection "shop-db" writes as (fcon.toml's user) write it. Beside it, create the Postgres
-- package's record of changes, the table public.fcon_change, with the SQL that ships with the
-- package, fcon_connector_postgres/change_table.sql (its README says how); every write records
-- its changes there, and a delivery without it fails before writing anything.
--
--     GRANT SELECT, INSERT, UPDATE, DELETE ON bills, public.fcon_change TO shop_feed;
--     GRANT SELECT ON bill_lines TO shop_feed;

-- A bill rung up at the POS, one row with its lines: the route bills-to-postgres. The lines are kept
-- in the row, so a bill and its lines never disagree.
CREATE TABLE IF NOT EXISTS bills (
    bill text PRIMARY KEY,  -- the POS's bill number: B-0001
    sold_at timestamptz,
    currency text,  -- INR
    total numeric,  -- 369.00
    lines jsonb  -- [{"line": 1, "material": "TEA-001", "name": "Masala tea", "quantity": 2, "price": "120.00", "amount": "240.00"}, ...]
);

-- Each line of each bill, one a row.
CREATE OR REPLACE VIEW bill_lines AS
SELECT
    bills.bill,
    (line ->> 'line')::integer AS line,
    line ->> 'material' AS material,
    line ->> 'name' AS name,
    (line ->> 'quantity')::numeric AS quantity,
    (line ->> 'price')::numeric AS price,
    (line ->> 'amount')::numeric AS amount,
    bills.currency,
    bills.sold_at
FROM bills
CROSS JOIN LATERAL jsonb_array_elements(bills.lines) AS line;
