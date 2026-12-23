# SAP Product Feed Template

## Purpose
The *SAP product feed* is a template: a complete flow a developer copies into a project of their
own and then changes freely. It reads SAP S/4HANA's products and selling prices through the
built-in SAP S4 CPI connector package and sends them to a Postgres database, into a table of
products and a table of prices, each written by key. Each dataset is read every 15 minutes by what
changed in SAP since the last read; that is the code's default, and an operator can change it.
Prices are read one *sales area* (a sales organisation and a distribution channel, such as 1000/10)
at a time, through a table of slices the developer edits. The hub keeps every barcode and every
price SAP gives; the database gets each product with its *till barcode*, the main barcode of its
base unit, and only the *general prices*, those for every customer of a sales area. In this
version a product or price deleted in SAP stays in the database. The copy comes with example
settings for the simulated ERP 1 and a local Postgres, the statements that make its two tables,
simulated data for its tests, and a step-by-step guide. The examples use ERP 1, the simulated SAP
S/4HANA, its product FG-1001 "Espresso machine", and the shop's database. Covers R13.11 for this
template, R13.18, and R13.19 for its first destination.

## ADDED Requirements

### Requirement: Products and their prices reach the database
The system SHALL write each product SAP gives, with its till barcode, and its prices in each sales area, into the database's tables of products and prices, from a project started from the template.

#### Scenario: The Espresso machine reaches the shop's database with its barcode and its prices

```gherkin
Given the developer has started a project from the template "sap-product-feed" in an empty folder named "shop-feed"
And the project keeps the example settings it came with, pointing at ERP 1 and the shop's database, whose tables it has made
When the developer runs the flows "products-feed" and "prices-feed"
Then the shop's products hold 5 products, FG-1001 "Espresso machine" with the barcode 8900000010011
And the shop's prices hold FG-1001's prices: 349.00 rupees in 1000/10 until 31 December 2029, 369.00 rupees from 1 January 2030, and 339.00 rupees in 2000/10
```

### Requirement: Only general prices reach the database
The system SHALL send the database only general prices, never a price special to one customer, price list or other condition, while the hub keeps them all.

#### Scenario: One customer's price stays out of the shop's database

```gherkin
Given the developer has started a project from the template "sap-product-feed" in an empty folder named "shop-feed"
And the project keeps the example settings it came with, pointing at ERP 1 and the shop's database, whose tables it has made
And a test has added FG-1001's price of 319.00 rupees for the customer 4711 in the sales area 1000/10, from 1 January 2026, in ERP 1
When the developer runs the flow "prices-feed"
Then the shop's prices hold FG-1001's general price of 349.00 rupees in 1000/10 from 1 January 2026
And the shop's prices hold no price of 319.00 rupees
```
