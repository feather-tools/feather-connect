# erp-materials-to-pos-template Specification

## Purpose
The *ERP materials to POS* template is a complete flow a developer copies into a project of their
own and then changes freely. It reads the ERP's materials and their prices, each once, and sends
them along two routes: to the POS, over its JSON web API, so the tills sell at the ERP's price; and
into a Postgres database, so the prices the tills charged can be checked against the ERP's. Each
dataset is read every 15 minutes by what changed in the ERP since the last read; that is the code's
default, and an operator can change it. The copy comes with example settings for the simulated
ERP 1 and POS 1 and a local Postgres, the statements that make its tables, simulated data for its
tests, and a step-by-step guide. The examples use Masala tea, the material "TEA-001", at 120.00
rupees. Covers R13.11 for this template, R13.18, and R13.19.

## Requirements

### Requirement: Materials and their prices reach the POS and the database
The system SHALL send each material and its price the ERP gives to the POS as an item and its price, and write each material with its current price into the database, from a project started from the template.

#### Scenario: Masala tea reaches the till and the shop's database

```gherkin
Given the developer has started a project from the template "erp-materials-to-pos" in an empty folder named "shop-feed"
And the project keeps the example settings it came with, pointing at ERP 1, POS 1 and the shop's database, whose tables it has made
When the developer runs the flows "materials-feed" and "prices-feed"
Then POS 1 was sent 5 items, among them "TEA-001" "Masala tea" at 120.00 rupees
And the shop's database holds 5 materials, "TEA-001" "Masala tea" at 120.00 rupees among them
```

### Requirement: Only a changed price is sent again
The system SHALL send the POS and the database, on a later run, only the prices changed in the ERP since the last read.

#### Scenario: Masala tea's new price reaches both

```gherkin
Given the developer has run the flow "prices-feed" of a project started from the template "erp-materials-to-pos"
And the user has then changed the price of "TEA-001" to 135.00 in ERP 1
When the developer runs the flow "prices-feed" again
Then POS 1 was sent the price 135.00 rupees for "TEA-001", and no other price again
And the shop's database holds "TEA-001" at 135.00 rupees
```
