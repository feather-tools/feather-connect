# table-to-warehouse-template Specification

## Purpose
The *table to warehouse* template is a complete flow a developer copies into a project of their own
and then changes freely. It reads a Postgres table by what changed since the last read and keeps a
copy of each row in a warehouse: a DuckDB file, or a MotherDuck database. The flow runs every 15
minutes; that is the code's default, and an operator can change it. The copy comes with a sample
table of three orders to make in a local Postgres, example settings for a developer's machine, the
statements that make the warehouse's table, simulated rows for its tests, and a step-by-step guide.
The examples use order 1001, of 369.00. Covers R1.7 and R13.11 for this template.

## Requirements

### Requirement: Table to warehouse
The system SHALL copy each row of the table into the warehouse, from a project started from the template.

#### Scenario: Order 1001 reaches the warehouse

```gherkin
Given the developer has started a project from the template "table-to-warehouse" in an empty folder named "orders-warehouse"
And the project keeps the example settings it came with, pointing at the shop's database, whose sample orders it has made, and at the warehouse it has made
When the developer runs the flow "orders-to-warehouse"
Then the warehouse holds 3 orders, order 1001 of 369.00 among them
```
