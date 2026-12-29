-- The warehouse's table the flow writes, by its key (the route's upsert needs it unique).
--
-- Run it once in the warehouse's DuckDB file (or MotherDuck database), with the DuckDB package's
-- record of changes, the table main.fcon_change, from the SQL that ships with the package,
-- fcon_connector_duckdb/change_table.sql (README.md, step 5); every write records its changes
-- there, and a delivery without it fails before writing anything.

-- A material of the ERP, as it was at the last read: the route materials-to-duckdb.
CREATE TABLE IF NOT EXISTS materials (
    material VARCHAR PRIMARY KEY,  -- the ERP's material number: TEA-001
    name VARCHAR,  -- Masala tea
    unit VARCHAR,  -- the unit it is sold in: PC
    changed_at TIMESTAMPTZ  -- when it last changed in the ERP
);
