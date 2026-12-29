-- The sales report's DuckDB table the POS sales posting writes, and the report of what sold.
--
-- Run it once in the report's DuckDB file (or MotherDuck database), with the DuckDB package's
-- record of changes, the table main.fcon_change, from the SQL that ships with the package,
-- fcon_connector_duckdb/change_table.sql (its README says how); every write records its changes
-- there, and a delivery without it fails before writing anything.

-- A bill rung up at the POS, one row with its lines as JSON: the route bills-to-duckdb.
CREATE TABLE IF NOT EXISTS bills (
    bill VARCHAR PRIMARY KEY,  -- the POS's bill number: B-0001
    sold_at TIMESTAMPTZ,
    currency VARCHAR,  -- INR
    total DECIMAL(18, 2),  -- 369.00
    lines JSON  -- the bill's lines, as the POS gives them
);

-- What sold, by material: the quantity sold and its amount, over every bill.
CREATE OR REPLACE VIEW sales_by_material AS
SELECT
    sold.line ->> 'material' AS material,
    sum(CAST(sold.line ->> 'quantity' AS DECIMAL(18, 3))) AS quantity,
    sum(CAST(sold.line ->> 'amount' AS DECIMAL(18, 2))) AS amount
FROM (SELECT unnest(CAST(lines AS JSON[])) AS line FROM bills) AS sold
GROUP BY material
ORDER BY material;
