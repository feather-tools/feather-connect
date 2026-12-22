# sap-s4-cpi-connector Specification

## Purpose
The built-in *SAP S4 CPI connector package*, shown as "Connector for SAP S/4HANA through SAP
Integration Suite (CPI)", reads products and selling prices from SAP S/4HANA. Its calls go through
one *integration flow* (an iFlow) in the customer's SAP Integration Suite, which passes each call
on to SAP's standard APIs and refuses any call off its *allow-list*, the list of calls it lets
through. The iFlow has a read entry point and a write entry point, each with its own allow-list
and its own CPI role; in this version the write entry point lets nothing through. The connector
signs in with the client details of a CPI technical user. A *sales area* is a sales organisation
and a distribution channel, such as 1000/10. The examples use ERP 1, the simulated SAP S/4HANA,
its product FG-1001 "Espresso machine" and the connection "shop-erp". This version reads only;
writes come with #154. Each stream can read what changed, list everything and read a record by
key; one dataset using all three at once, and products split by a hash of their number, come
with the hub's #164. Covers R13.8 (SAP S4 CPI)
and R13.20 (its connection).

## Requirements

### Requirement: Products are read with their name, barcodes, sales areas and tax
The system SHALL read each product as one record: its number, type, base unit and group, its name in the connection's language, every barcode with its unit of measure and whether SAP marks it that unit's main one, each sales area it is sold in with SAP's sales status there, and its tax classification.

#### Scenario: The Espresso machine is read with its barcode and two sales areas

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
When a run of the flow that reads the products of "shop-erp" ends
Then the products hold 5 products
And FG-1001 is "Espresso machine", barcode 8900000010011 for the unit PC, with tax classification 1, sold in the sales area 1000/10, and in 2000/10 with the sales status 02
```

### Requirement: Only what changed since the last read is read again
The system SHALL read the products and the prices SAP changed since the last read stopped, less the dataset's look-back, so a change committed late in SAP is still read.

#### Scenario: Only the Espresso machine's new name is a change

```gherkin
Given a run of the flow that reads the products of "shop-erp" has read the 5 products
And a test has since renamed FG-1001 "Espresso machine Pro" in ERP 1
When the next run of that flow ends
Then the new version of the products holds one change, FG-1001 named "Espresso machine Pro"
```

### Requirement: Prices are the selling prices of one condition type
The system SHALL read each selling price of the connection's condition type, PPR0 unless the operator sets another, as one record per product, sales area and start date, with its amount, the quantity it is for, its currency and end date, keeping every price however far it lies in the past or the future.

#### Scenario: The Espresso machine costs 349.00 rupees until 2030 in sales area 1000/10

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
When a run of the flow that reads the prices of "shop-erp" ends
Then the prices hold FG-1001's prices in the sales area 1000/10: 349.00 rupees until 31 December 2029, and 369.00 rupees from 1 January 2030 with no end
```

#### Scenario: Another condition type reads that type's prices only

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts, and its condition type set to ZPR1
When a run of the flow that reads the prices of "shop-erp" ends
Then the prices hold one price, FG-1001's ZPR1 price of 329.00 rupees in the sales area 1000/10
```

### Requirement: A special price is kept beside the general one
The system SHALL read special prices too, such as one customer's, each as a price of its own that says what it is special for, so it never replaces the general price of the same product, sales area and start date.

#### Scenario: One customer's price for the Espresso machine leaves the general price as it is

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And a test has added FG-1001's price of 319.00 rupees for the customer 4711 in the sales area 1000/10, from 1 January 2026, in ERP 1
When a run of the flow that reads the prices of "shop-erp" ends
Then the prices hold FG-1001's general price of 349.00 rupees in the sales area 1000/10 from 1 January 2026
And beside it, its price of 319.00 rupees from the same day, special for the customer 4711
```

### Requirement: Each sales area's prices can be read apart
The system SHALL read the prices of one sales area alone and give each price its sales organisation and distribution channel, so a flow can split prices by sales area, such as one slice per store.

#### Scenario: The Espresso machine's prices fall in two stores' slices

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the flow reads the prices of "shop-erp" one slice per store, the store "north" in the sales area 1000/10 and "south" in 2000/10
When a run of that flow ends
Then the slice "north" holds FG-1001's two prices in 1000/10, and the slice "south" holds its price of 339.00 rupees
```

### Requirement: A price SAP pushes is read at once
The system SHALL read a price named in a push from SAP's integration layer, so it reaches the hub without waiting for the next read.

#### Scenario: ERP 1's push of the Espresso machine's new price is read

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the prices of "shop-erp" take ERP 1's pushes, the webhook secret set in the hub and in ERP 1
When a test changes FG-1001's price in the sales area 1000/10 from 349.00 to 359.00 rupees in ERP 1
Then within 30 seconds the prices hold FG-1001's price of 359.00 rupees in the sales area 1000/10
```

### Requirement: Every product and price can be listed
The system SHALL list every product and every price for a scheduled full comparison, so what SAP changed without a change time, or no longer holds, is found; SAP pushes no deletes.

#### Scenario: The Espresso machine, gone from ERP 1, is deleted from the products

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the products of "shop-erp" are compared in full on their schedule, and hold FG-1001
And a test has deleted FG-1001 in ERP 1
When the products' scheduled comparison runs
Then within 60 seconds FG-1001 is deleted from the products
```

#### Scenario: The Espresso machine's 2030 price, gone from ERP 1, is deleted

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the prices of "shop-erp" take ERP 1's pushes, and hold FG-1001's price of 369.00 rupees from 1 January 2030
And a test has deleted that price in ERP 1
When the prices' scheduled comparison runs
Then within 60 seconds FG-1001's price from 1 January 2030 is deleted from the prices
```

### Requirement: Reads go only through the read entry point
The system SHALL make every call of a read through the iFlow's read entry point, only calls that read and are on the package's read allow-list, so a read can never change SAP.

#### Scenario: ERP 1's call log shows only reads through the read iFlow

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
When a run of the flow that reads the products of "shop-erp" ends, and then a run of the flow that reads its prices
Then every call ERP 1 answered for those runs was a read through the read iFlow, of the products or the prices
```

### Requirement: A refused read says who refused it
The system SHALL fail a read the integration layer or SAP refuses, saying which of them refused it and, for SAP, SAP's own message.

#### Scenario: The products read names the integration layer

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And a test has switched on the allow-list refusing every call, for ERP 1
When a run of the flow that reads the products of "shop-erp" ends
Then the read fails, saying SAP Integration Suite refused reading the products, because its allow-list does not let the call through
```

#### Scenario: The products read gives SAP's own message

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And a test has switched on the ERP refusing the products, for ERP 1
When a run of the flow that reads the products of "shop-erp" ends
Then the read fails, saying SAP refused reading the products, with SAP's message that the user has no authorization for the products
```

### Requirement: Testing the connection checks the iFlow
The system SHALL check, when the connection is tested, that the iFlow is the version the package needs and that its read allow-list lets through every call the package makes, then read SAP's account of what each API holds, changing nothing.

#### Scenario: The test says OK with an iFlow of the version the package needs

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
When the operator tests the connection "shop-erp"
Then the test says OK, with the read side signed in, the streams "products" and "prices" read, and the write side not configured
```

#### Scenario: An older iFlow is named in the test

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And a test has switched on the old iFlow, for ERP 1
When the operator tests the connection "shop-erp"
Then the test fails, saying the iFlow is version 0.9.0 and the package needs 1.0.0, and to import the archive of this package version
```

### Requirement: The package builds the iFlow the customer imports
The system SHALL build, from the source shipped with the package, the one iFlow archive the customer imports into SAP Integration Suite, its read allow-list holding exactly the calls the package makes and its write allow-list empty.

#### Scenario: The archive lets the products and prices through, and no write

```gherkin
When the developer builds the iFlow archive of the SAP S4 CPI package
Then the archive's read entry point lets through the products, the prices and SAP's account of what each API holds
And its write entry point lets nothing through
```
