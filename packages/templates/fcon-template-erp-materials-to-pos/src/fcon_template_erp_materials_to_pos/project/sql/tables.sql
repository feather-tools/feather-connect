-- The shop's tables the ERP materials feed writes, each by its key (the routes' upsert needs it unique).
--
-- Run it once in the shop's database, as a user that may create tables, then let the user the
-- connection "shop-db" writes as (fcon.toml's user) write them. Beside them, create the Postgres
-- package's record of changes, the table public.fcon_change, with the SQL that ships with the
-- package, fcon_connector_postgres/change_table.sql (its README says how); every write records
-- its changes there, and a delivery without it fails before writing anything.
--
--     GRANT SELECT, INSERT, UPDATE, DELETE ON materials, prices, public.fcon_change TO shop_feed;
--     GRANT SELECT ON material_prices TO shop_feed;

-- A material the ERP sells: the route materials-to-postgres.
CREATE TABLE IF NOT EXISTS materials (
    material text PRIMARY KEY,  -- the ERP's material number: TEA-001
    name text,  -- Masala tea
    unit text  -- the unit it is sold in: PC
);

-- A material's current price in the ERP, one row per material: the route prices-to-postgres.
-- The sales template's price check (its sql/price_check.sql) compares the tills' prices with it.
CREATE TABLE IF NOT EXISTS prices (
    material text PRIMARY KEY,
    amount numeric,  -- 120.00
    currency text  -- INR
);

-- Each material with its current price, or none yet: the two feeds run apart, so either may be first.
CREATE OR REPLACE VIEW material_prices AS
SELECT materials.material, materials.name, materials.unit, prices.amount, prices.currency
FROM materials
LEFT JOIN prices ON prices.material = materials.material;
