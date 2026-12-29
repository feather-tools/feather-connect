"""Table to warehouse: the rows of a Postgres table, copied into a warehouse, a DuckDB file or MotherDuck.

One flow, `orders-to-warehouse`, every 15 minutes unless an operator sets another, reads the
dataset `orders`, the table `orders` of the shop's database, by what changed since the last read
(its column `updated_at`, read again 10 minutes back so a row committed late is still read), and
writes each row into the warehouse's table `orders` by its `order_id`, through the route
`orders-to-duckdb`.

The connections are "shop-db" (read; the shop's Postgres) and "warehouse" (write; a DuckDB file, or
MotherDuck): their values are in fcon.toml and fcon.local.toml for a local run, and set by the
operator on a server. A read by change time sees no deletes, so a row deleted from the table stays
in the warehouse. To copy another table, change the table, its key and its column of change times
below, and the warehouse's table in sql/warehouse.sql.
"""

from datetime import timedelta

import fcon_sdk as fc
from fcon_connector_duckdb import package as duckdb
from fcon_connector_postgres import package as postgres

SHOP_CONNECTION, WAREHOUSE_CONNECTION = "shop-db", "warehouse"
SCHEDULE = "every 15m"  # the code's default: an operator changes it, and clears it back, in the catalog
LOOK_BACK = timedelta(minutes=10)  # each read starts again this long before the last change it saw
ORDERS_TO_DUCKDB = "orders-to-duckdb"

orders = fc.Dataset(
    "orders",
    source=postgres.stream(
        "table", connection=SHOP_CONNECTION, table="orders", key="order_id", cursor="updated_at", overlap=LOOK_BACK
    ),
)

orders_to_duckdb = fc.Route(
    duckdb.operation("upsert", connection=WAREHOUSE_CONNECTION, table="orders", key="order_id"), name=ORDERS_TO_DUCKDB
)

orders_to_warehouse = fc.Flow("orders-to-warehouse", orders, to=[orders_to_duckdb], schedule=SCHEDULE)
