-- The shop's tables the SAP product feed writes, each by its key (the routes' upsert needs it unique).
--
-- Run it once in the shop's database, as a user that may create tables, then let the user the
-- connection "shop-db" writes as (fcon.toml's user) write them. Beside them, create the Postgres
-- package's record of changes, the table public.fcon_change, with the SQL that ships with the
-- package, fcon_connector_postgres/change_table.sql (its README says how); every write records
-- its changes there, and a delivery without it fails before writing anything.
--
--     GRANT SELECT, INSERT, UPDATE, DELETE ON products, prices, public.fcon_change TO shop_feed;

-- A product, with the barcode a till scans: the route products-to-postgres.
CREATE TABLE IF NOT EXISTS products (
    product text PRIMARY KEY,  -- SAP's product number: FG-1001
    name text,  -- its name in the connection's language
    product_type text,
    product_group text,
    base_unit text,  -- the unit it is sold in: PC
    barcode text  -- the base unit's main barcode (EAN), else its first; null when it has none
);

-- A general price of a product in a sales area, one row per validity: the route prices-to-postgres.
-- The price in force on a day is the row whose validity holds that day.
CREATE TABLE IF NOT EXISTS prices (
    price_key text PRIMARY KEY,  -- SAP's price key: FG-1001|1000|10|PPR0|2026-01-01
    product text,
    sales_organization text,
    distribution_channel text,
    valid_from date,
    valid_to date,  -- 9999-12-31 when it has no end
    amount numeric,  -- per per_quantity of quantity_unit: 349.00 per 1 PC
    per_quantity numeric,
    quantity_unit text,
    currency text  -- INR
);
CREATE INDEX IF NOT EXISTS prices_product ON prices (product, sales_organization, distribution_channel, valid_from);
