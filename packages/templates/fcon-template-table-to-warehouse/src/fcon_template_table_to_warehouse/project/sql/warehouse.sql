-- The warehouse's table the flow writes, by its key (the route's upsert needs it unique).
--
-- Run it once in the warehouse's DuckDB file (or MotherDuck database), with the DuckDB package's
-- record of changes, the table main.fcon_change, from the SQL that ships with the package,
-- fcon_connector_duckdb/change_table.sql (README.md, step 5); every write records its changes
-- there, and a delivery without it fails before writing anything.

-- An order of the shop's table orders, as it was at the last read: the route orders-to-duckdb.
CREATE TABLE IF NOT EXISTS orders (
    order_id BIGINT PRIMARY KEY,  -- 1001
    customer VARCHAR,  -- C-001
    total DECIMAL(18, 2),  -- 369.00
    updated_at TIMESTAMPTZ  -- when the row last changed in the shop's table
);
