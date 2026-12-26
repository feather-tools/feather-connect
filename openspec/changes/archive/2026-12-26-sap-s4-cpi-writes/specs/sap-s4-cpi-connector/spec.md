# sap-s4-cpi-connector

The SAP S4 CPI connector posts a store's sales into SAP S/4HANA: each sale as a *sales order*,
SAP's record of what was sold to whom, and a *goods movement*, SAP's record of goods leaving a
storage location. Both go through the iFlow's write entry point, after the connector has fetched
SAP's *security token*, which SAP asks for before any change. The examples run one sale through
ERP 1: the sale INV-000001 of 2 PC of FG-1001 "Espresso machine", from plant 1010, storage
location 101A, posted by the flow that posts the sales of "shop-erp".

## ADDED Requirements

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

## MODIFIED Requirements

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

## REMOVED Requirements

### Requirement: The package builds the iFlow the customer imports
**Reason**: its write entry point no longer lets nothing through.
**Migration**: replaced by "The package builds the iFlow archive with both allow-lists".
