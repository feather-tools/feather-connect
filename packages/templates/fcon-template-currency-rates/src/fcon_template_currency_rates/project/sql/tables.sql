-- The table the flow writes: run it once in the rates' database, as a user that may create tables.
--
-- Then let the user the connection "rates-db" writes as write it:
--
--     GRANT SELECT, INSERT, UPDATE, DELETE ON currency_rate TO rates_feed;

CREATE TABLE IF NOT EXISTS currency_rate (
    rate_id text PRIMARY KEY,  -- USD-INR-2026-12-30
    rate_date date NOT NULL,
    base text NOT NULL,  -- USD
    quote text NOT NULL,  -- INR
    rate numeric NOT NULL  -- what one unit of base is worth in quote
);
