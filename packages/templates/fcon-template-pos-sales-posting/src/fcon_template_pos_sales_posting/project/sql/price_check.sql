-- The price check: each sale line charged at a price other than the ERP's current price for its
-- material, beside that price. Run it in the shop's Postgres database whenever you like:
--
--     psql -d shop -f sql/price_check.sql
--
-- It needs the ERP's prices in the same database: the table prices, which a project started from
-- the template erp-materials-to-pos writes. It compares with the ERP's price now, not the price on
-- the day of the sale: a line sold before a price change is listed once the price has changed. A
-- material the ERP has no price for is not listed.

SELECT
    bill_lines.bill,
    bill_lines.line,
    bill_lines.material,
    bill_lines.name,
    bill_lines.price AS sold_at_price,
    prices.amount AS erp_price,
    bill_lines.currency,
    bill_lines.sold_at
FROM bill_lines
JOIN prices ON prices.material = bill_lines.material
WHERE bill_lines.price <> prices.amount
ORDER BY bill_lines.bill, bill_lines.line;
