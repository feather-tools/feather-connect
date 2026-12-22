# erp-simulator

ERP 1 grows to what the SAP S4 CPI connector reads, in the shape SAP gives it: a product's
details as its related records, a price's sales area, reads that start after a key, each iFlow's
own description, answers that say who gave them, two more failure scenarios, and price pushes the
hub's webhook receiver takes.

## ADDED Requirements

### Requirement: A product's details come with it when asked
The system SHALL serve, with a product when a program asks for them, its names by language, its barcode, each sales area it is sold in with its sales status there, and its tax classification, each as the ERP's own related records.

#### Scenario: The Espresso machine comes with its barcode and two sales areas

```gherkin
Given the simulator is running with ERP 1
When a program signs in and reads FG-1001 with its details through the read iFlow
Then it gets FG-1001 named "Espresso machine" in English, with barcode 8900000010011, tax classification 1, the sales area 1000/10, and the sales area 2000/10 with the sales status 02
```

### Requirement: Each price names its sales area
The system SHALL serve each price with its sales organisation and distribution channel.

#### Scenario: The Espresso machine has a price in two sales areas

```gherkin
Given the simulator is running with ERP 1
When a program signs in and reads the prices through the read iFlow
Then it gets FG-1001's price of 349.00 rupees in the sales area 1000/10 and its price of 339.00 rupees in the sales area 2000/10
```

### Requirement: A read can start after a key
The system SHALL serve, in the order a program asks for, only the entries whose key comes after the one it gives, so a program reads a long list page by page without missing or repeating an entry while the list changes.

#### Scenario: The products after FG-1003 are FG-1004 and FG-1005

```gherkin
Given the simulator is running with ERP 1
When a program signs in and reads the products after FG-1003 through the read iFlow, in the order of their numbers
Then it gets FG-1004 and FG-1005, in that order
```

### Requirement: Each iFlow says its version and what it lets through
The system SHALL answer a program that asks an iFlow about itself with the iFlow's version and its allow-list.

#### Scenario: The read iFlow is version 1.0.0 and lets the products and prices through

```gherkin
Given the simulator is running with ERP 1
When a program signs in and asks the read iFlow about itself
Then it gets the version 1.0.0, and an allow-list that lets through the products and the prices
```

#### Scenario: The old iFlow says it is version 0.9.0

```gherkin
Given a test has switched on the old iFlow, for ERP 1
When a program signs in and asks the read iFlow about itself
Then it gets the version 0.9.0
```

### Requirement: Each answer says who gave it
The system SHALL mark each answer as from the integration layer, when the integration layer refused the call or could not pass it on, or as from the ERP, when the ERP answered, a refusal included.

#### Scenario: The ERP's refusal of the products is marked as the ERP's

```gherkin
Given a test has switched on the ERP refusing the products, for ERP 1
When a program signs in and reads the products through the read iFlow
Then it is refused with the ERP's message that the user has no authorization for the products, the answer marked as from the ERP
```

## MODIFIED Requirements

### Requirement: Price changes pushed to the hub
The system SHALL push each price added or changed to the hub's address as an event the hub's webhook receiver takes, naming the price by its product, sales area, condition type and start date, marked as coming from ERP 1 and signed with the webhook secret, and show each push, with the hub's answer, on the control page and to a test.

#### Scenario: The hub hears of the Espresso machine's new price

```gherkin
Given the simulator is running with ERP 1, set to push price changes to a test's receiver
When a test changes the Espresso machine's price from 349.00 to 359.00 rupees
Then within 5 seconds the receiver gets an event naming FG-1001's PPR0 price in the sales area 1000/10 from 1 January 2026, marked as coming from ERP 1 and signed with the webhook secret
And a test reading the events ERP 1 sent gets that price change, with the receiver's answer
And the control page shows that price change among the events ERP 1 sent, with the receiver's answer
```
