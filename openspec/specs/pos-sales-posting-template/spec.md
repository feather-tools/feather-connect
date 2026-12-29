# pos-sales-posting-template Specification

## Purpose
The *POS sales posting* template is a complete flow a developer copies into a project of their own
and then changes freely. It reads the POS's bills, each with its lines, once, and sends them along
three routes, each with its own mapping: to the ERP as sales, over its JSON web API; into a Postgres
database, as tables of bills and bill lines; and into a DuckDB file (or MotherDuck), with a report
of what sold. A sale of more than 10,000 waits for an approver before it is posted to the ERP. With
the ERP's prices in the same database, from the *ERP materials to POS* template, a price check lists
every sale line charged at a price other than the ERP's current one. The bills are read every
5 minutes by what changed in the POS since the last read; that is the code's default, and an
operator can change it. The copy comes with example settings for the simulated POS 1 and ERP 1, a
local Postgres and a DuckDB file, the statements that make its tables, simulated data for its tests,
and a step-by-step guide. The examples use the bill "B-0006", 3 Masala tea at 135.00 rupees. Covers
R13.11 for this template, R13.18, and R13.19.

## Requirements

### Requirement: A sale reaches the ERP, the database and the report
The system SHALL post each bill the POS gives to the ERP as a sale, write it and its lines into the database, and add it to the sales report, from a project started from the template.

#### Scenario: Bill B-0006 reaches all three

```gherkin
Given the developer has started a project from the template "pos-sales-posting" in an empty folder named "shop-sales"
And the project keeps the example settings it came with, pointing at POS 1, ERP 1, the shop's database and a sales report file, whose tables it has made
And the user has rung up the bill "B-0006" in POS 1, 3 "TEA-001" at 135.00 rupees
When the developer runs the flow "sales-posting"
Then ERP 1 was sent the sale of bill "B-0006", for 405.00 rupees
And the shop's database holds the bill "B-0006" and its one line
And the sales report shows "TEA-001" sold 5 for 645.00 rupees, with bill "B-0001"'s 2 the only others
```

### Requirement: A large sale waits for approval before it reaches the ERP
The system SHALL hold, on the template's route to the ERP, a sale of more than 10,000 until an approver approves it.

#### Scenario: Bill B-0007 waits, then reaches the ERP

```gherkin
Given a project started from the template "pos-sales-posting", keeping its example settings
And the user has rung up the bill "B-0007" in POS 1, 30 "FG-1001" at 349.00 rupees, for 10470.00 rupees
When the developer runs the flow "sales-posting"
Then ERP 1 was sent no sale of bill "B-0007", and a hold waits with it
And the shop's database already holds the bill "B-0007"
When an approver approves the hold
Then ERP 1 was sent the sale of bill "B-0007", for 10470.00 rupees
```

### Requirement: The price check shows sales made at another price
The system SHALL list, in the price check, each sale line whose price differs from the ERP's current price for its material, beside that price.

#### Scenario: Masala tea sold at 135.00 against the ERP's 120.00

```gherkin
Given the shop's database holds the ERP's prices, "TEA-001" at 120.00 rupees, from a project started from the template "erp-materials-to-pos"
And the 5 starting bills and the bill "B-0006", 3 "TEA-001" at 135.00 rupees, have reached the shop's database through a project started from the template "pos-sales-posting"
When the developer runs the price check
Then it lists the bill "B-0006"'s line of "TEA-001" at 135.00 rupees, against the ERP's 120.00
And it lists no line of the bill "B-0001"
```
