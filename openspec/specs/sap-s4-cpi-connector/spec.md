# sap-s4-cpi-connector Specification

## Purpose
The built-in *SAP S4 CPI connector package*, shown as "Connector for SAP S/4HANA through SAP
Integration Suite (CPI)", reads products and selling prices from SAP S/4HANA and posts a shop's
sales into it. Its calls go through one *integration flow* (an iFlow) in the customer's SAP
Integration Suite, which passes each call on to SAP's standard APIs and refuses any call off its
*allow-list*, the list of calls it lets through. The iFlow has a read entry point and a write entry
point, each with its own allow-list and its own CPI role; the write entry point lets through only
the postings of sales orders and goods movements, as the write side's own user. The connector signs
in with the client details of a CPI technical user, one *client* for both sides unless the operator gives
the write side its own; each side still holds its own access token. A *sales area* is a sales organisation and a
distribution channel, such as 1000/10. The examples use ERP 1, the simulated SAP S/4HANA, its
product FG-1001 "Espresso machine" and the connection "shop-erp". Each sale is posted once, as a
sales order and a goods movement, the price charged at the till kept; reversing or correcting a
posted sale comes with #216, PATCH with If-Match and $batch with #217. Each stream can read what
changed, list everything and read a record by key; one dataset using all three at once, and products
split by a hash of their number, come with the hub's #164. Covers R13.8 (SAP S4 CPI) and R13.20 (its
connection).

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
The system SHALL check, when the connection is tested, that the iFlow is the version the package needs and that each set side's allow-list lets through every call the package makes on that side; then, on the read side, read SAP's account of what each API holds, and on the write side fetch SAP's security token, changing nothing.

#### Scenario: The test says OK with an iFlow of the version the package needs

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
When the operator tests the connection "shop-erp"
Then the test says OK, with the read side signed in, the streams "products" and "prices" read, and the write side not configured
```

#### Scenario: The test says OK on the write side, its security token fetched

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
When the operator tests the connection "shop-erp"
Then the test says OK on the write side, signed in, ERP 1's call log shows SAP's security token fetched for the sales orders and the goods movements through the write iFlow, and nothing is posted in ERP 1
```

#### Scenario: An older iFlow is named in the test

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And a test has switched on the old iFlow, for ERP 1
When the operator tests the connection "shop-erp"
Then the test fails, saying the iFlow is version 0.9.0 and the package needs 1.1.0, and to import the archive of this package version
```

### Requirement: A sale is posted as a sales order
The system SHALL post each sale a flow sends as a sales order with its items, and keep SAP's number for it.

#### Scenario: INV-000001 becomes sales order 1000000001

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
When a run of the flow that posts the sales of "shop-erp" ends
Then ERP 1 holds sales order 1000000001 for "INV-000001", with 2 PC of FG-1001
And the delivery says INV-000001 was posted as sales order 1000000001
```

### Requirement: A sales order keeps the price charged at the till
The system SHALL post each item of a sales order with the price the store charged, as the pricing condition the flow names, so SAP's own price list does not replace it.

#### Scenario: Sales order 1000000001 holds the 340.00 rupees charged

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001, charged 340.00 rupees each as the condition PPR0
When a run of the flow that posts the sales of "shop-erp" ends
Then ERP 1 holds sales order 1000000001 for "INV-000001", its item for 2 PC of FG-1001 priced 340.00 rupees by the condition PPR0
```

### Requirement: A sale's goods leave stock as a goods movement
The system SHALL post each sale a flow sends as a goods movement too, so the goods sold leave the storage location they were sold from.

#### Scenario: INV-000001 takes 2 Espresso machines out of storage location 101A

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001, from plant 1010, storage location 101A
When a run of the flow that posts the sales of "shop-erp" ends
Then ERP 1 holds material document 4900000001 for "INV-000001", a goods issue of 2 PC of FG-1001 from plant 1010, storage location 101A, with movement type 251
```

### Requirement: A sale is posted once
The system SHALL post a sale only once, however often its delivery is tried again: before sending a sale again that may have reached SAP, it looks for it in SAP and takes the one it finds.

#### Scenario: INV-000001's lost answer leaves one sales order

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
And a test has switched on the answer lost after posting, for ERP 1
When a run of the flow that posts the sales of "shop-erp" ends
Then ERP 1 holds one sales order for "INV-000001", sales order 1000000001, and one material document for it, 4900000001
And the delivery says INV-000001 was posted as sales order 1000000001
```

### Requirement: Two documents for one sale stop the posting
The system SHALL fail the posting, naming both of SAP's numbers, when it looks for a sale that may have reached SAP and finds two documents for it, so the operator can see which to keep.

#### Scenario: Sales orders 1000000001 and 1000000002 for INV-000001 are named

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And a test has posted sales order 1000000001 for "INV-000001" in ERP 1
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
And a test has switched on the answer lost after posting, for ERP 1
When a run of the flow that posts the sales of "shop-erp" ends
Then the posting fails, saying SAP holds two sales orders for INV-000001, 1000000001 and 1000000002
```

### Requirement: A sale the connector can't post is refused
The system SHALL refuse, before calling SAP, a sale whose record it can't post: one without items, or whose number is longer than SAP's reference for it holds, saying why.

#### Scenario: A sale numbered beyond 16 characters is refused for the goods movement

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-0000000000001 of 2 PC of FG-1001
When a run of the flow that posts the sales of "shop-erp" ends
Then the delivery of the goods movements says INV-0000000000001 was refused, because SAP's reference document holds at most 16 characters
And ERP 1 holds no material document
```

### Requirement: A sale SAP refuses is refused alone
The system SHALL refuse a sale SAP refuses with SAP's own message, and still post the other sales sent with it.

#### Scenario: A sale of FG-9999 is refused, and INV-000001 is posted

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001, and the sale INV-000002 of 1 PC of FG-9999
When a run of the flow that posts the sales of "shop-erp" ends
Then the delivery says INV-000002 was refused, with SAP's message that the material FG-9999 does not exist
And ERP 1 holds sales order 1000000001 for "INV-000001", and none for "INV-000002"
```

### Requirement: A posted sale is changed in SAP
The system SHALL never change or delete a sale it has posted: a later version of it, or its delete, is refused, naming SAP's number, so the correction is made in SAP.

#### Scenario: INV-000001 changed to 3 machines is refused, naming sales order 1000000001

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And a run of the flow that posts the sales of "shop-erp" has posted the sale INV-000001 of 2 PC of FG-1001 as sales order 1000000001
And the sale INV-000001 has since changed to 3 PC of FG-1001
When the next run of that flow ends
Then the delivery says INV-000001 was refused, because it was posted as sales order 1000000001 and is changed or cancelled in SAP
And ERP 1 holds sales order 1000000001 for "INV-000001", still with 2 PC of FG-1001
```

### Requirement: A refused security token is fetched again
The system SHALL fetch SAP's security token again when SAP refuses it, and send that sale once more with the new one.

#### Scenario: With the token expired once, INV-000001 is posted once

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
And a test has switched on the security token expiring once, for ERP 1
When a run of the flow that posts the sales of "shop-erp" ends
Then ERP 1 holds one sales order for "INV-000001", sales order 1000000001
```

### Requirement: A security token refused twice stops the posting
The system SHALL fail the posting, saying so, when SAP refuses the security token it fetched again, and never fetch it a third time for that sale.

#### Scenario: With every security token refused, no sales order is made

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
And a test has switched on the security token expiring, for ERP 1
When a run of the flow that posts the sales of "shop-erp" ends
Then the posting fails, saying SAP refused the security token for posting the sales orders, after fetching it again
And ERP 1 holds no sales order
```

### Requirement: A posting the integration layer refuses names it
The system SHALL fail a posting the integration layer refuses, saying it refused it and why, as a refused read does.

#### Scenario: The posting names the integration layer's allow-list

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
And a test has switched on the allow-list refusing every call, for ERP 1
When a run of the flow that posts the sales of "shop-erp" ends
Then the posting fails, saying SAP Integration Suite refused posting the sales orders, because its allow-list does not let the call through
```

### Requirement: Postings go only through the write entry point
The system SHALL make every call of a posting through the iFlow's write entry point, with the write side's sign-in, and only calls on the package's write allow-list.

#### Scenario: ERP 1's call log shows the posting through the write iFlow

```gherkin
Given the write side of "shop-erp" has been set with client details ERP 1 accepts
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
When a run of the flow that posts the sales of "shop-erp" ends
Then every call ERP 1 answered for that run went through the write iFlow: the sales order posted after a security token fetched for it, and the goods movement after its own
```

### Requirement: The package builds the iFlow archive with both allow-lists
The system SHALL build, from the source shipped with the package, the one iFlow archive the customer imports into SAP Integration Suite, its read and write allow-lists holding exactly the calls the package makes through it.

#### Scenario: The archive lets the products and prices through to read, and the sales orders and goods movements to post

```gherkin
When the developer builds the iFlow archive of the SAP S4 CPI package
Then the archive's read entry point lets through the products, the prices and SAP's account of what each API holds
And its write entry point lets through the sales orders and the goods movements, to post them and to look them up, and nothing else
```

### Requirement: Postings reach SAP as the write side's own user
The system SHALL build the iFlow so its write entry point calls SAP as a technical user of its own, allowed only to create and display sales orders and goods movements, while the read entry point keeps its display-only user.

#### Scenario: The archive names a write user apart from the read user

```gherkin
When the developer builds the iFlow archive of the SAP S4 CPI package
Then the archive's write entry point calls SAP as the write user, and its read entry point as the read user
```

### Requirement: The write side signs in with the read side's client unless it has its own
The system SHALL sign the write side in with the read side's client id and client secret while the operator has not set the write side's own, and show them on the connection's page as the read side's.

#### Scenario: The sale is posted with the read side's client

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with ERP 1's addresses only
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
When a run of the flow that posts the sales of "shop-erp" ends
Then ERP 1 holds sales order 1000000001 for "INV-000001", with 2 PC of FG-1001
And the connection "shop-erp" shows the write side's client id and client secret as the read side's
```

#### Scenario: Clearing the write side's own client brings back the read side's

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with a client of its own ERP 1 accepts
When the user clears the write side's client id and client secret on the connection's page, giving the reason "one client again"
Then the connection's page shows the write side's client id and client secret as the read side's
```

### Requirement: The connection's page says when both sides use one client
The system SHALL say on the write side's sign-in line of the connection's page when both sides sign in with the same client id.

#### Scenario: The write side signs in with the same client as the read side

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with ERP 1's addresses only
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
When a run of the flow that posts the sales of "shop-erp" ends
Then the connection's page shows the write side signed in with the same client as the read side
```

### Requirement: Each side signs in for itself with one client
The system SHALL get each side its own access token, even when both sides use one client.

#### Scenario: One client, two tokens

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with ERP 1's addresses only
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
When a run of the flow that reads the products of "shop-erp" ends, and then a run of the flow that posts its sales
Then ERP 1 signed the program in twice, and the read side and the write side each hold a token of their own
```

### Requirement: The read side's client secret goes only to the addresses it was entered for
The system SHALL not sign the write side in with the read side's client secret when the write side's token address or base address is not the read side's.

#### Scenario: A write side at another token address has no client secret

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with ERP 1's base address only, and another token address
And the sales to post hold the sale INV-000001 of 2 PC of FG-1001
When a run of the flow that posts the sales of "shop-erp" ends
Then the posting fails before any call, saying "sign-in failed: the client secret isn't set. Fix the connection's secrets"
And the connection "shop-erp" shows the write side's client secret as not set, the read side's being for other addresses
```

### Requirement: A new read side client starts the write side afresh
The system SHALL drop the write side's access token, failure and pause when the operator changes the read side's client id or client secret.

#### Scenario: A new read side secret ends the write side's sign-in

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with ERP 1's addresses only, and has signed in
When the operator replaces the read side's client secret of "shop-erp", giving the reason "new client secret"
Then the connection "shop-erp" shows the write side not signed in yet
```
