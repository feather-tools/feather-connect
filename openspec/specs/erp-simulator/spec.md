# erp-simulator Specification

## Purpose
ERP 1 is an ERP that a customer often lets other systems reach only through the integration
layer, an integration layer whose integration flows (iFlows) pass calls on to the ERP's
standard APIs. The simulated the ERP system, a plug-in of the simulator app, stands in for that pair:
a program signs in, reads products and their prices through a read iFlow and changes them through
a write iFlow, and each iFlow passes only the APIs on its allow-list. A price is valid from a date,
today or later, to a date or with no end. Before a change, a program fetches a security token
(the ERP's CSRF token) and sends back the version (the ERP's ETag) of the price it read, so a change made
meanwhile by someone else is never overwritten. When a price is added or changed, the simulated
system pushes the change to the hub as a webhook, a call it makes to the hub's address. Every call
the hub makes carries a source header (X-Fcon-Source) that names the flow making it, and the call
log shows it. ERP 1 starts with five products, each with a price in rupees, among them
FG-1001 "Espresso machine" at 349.00 rupees, and at 369.00 rupees from 1 January 2030.
A program can also post what happened elsewhere, such as a shop's sales, through the write iFlow:
a sales order, with the products sold and their quantities, and a goods movement (a material
document), such as products taken out of a storage location when they are sold. ERP 1 gives each
its own number, sales orders from 1000000001 and material documents from 4900000001, refuses one
that names a product it does not hold, and serves both back through the read iFlow.
Covers R9.3 and R13.21 (the ERP 1 simulator), R13.4 (its own failure scenarios) and #132.

## Requirements

### Requirement: Signing in
The system SHALL give a program that signs in a token for its calls, whatever client id and secret it signs in with, and SHALL turn away a call made without one or after its sign-in has expired.

#### Scenario: No Espresso machine without signing in

```gherkin
Given the simulator is running with ERP 1
When a program reads the products through the read iFlow without signing in
Then it is told it must sign in, and does not get FG-1001
```

### Requirement: Products and prices through the read iFlow
The system SHALL serve its products and their prices, each price with the dates it is valid from and to, through the read iFlow to a program that has signed in.

#### Scenario: The Espresso machine is among 5 products

```gherkin
Given the simulator is running with ERP 1
When a program signs in and reads the products through the read iFlow
Then it gets 5 products, among them FG-1001 "Espresso machine"
```

#### Scenario: The Espresso machine costs 369.00 rupees from 2030

```gherkin
Given the simulator is running with ERP 1
When a program signs in and reads the prices through the read iFlow
Then it gets FG-1001's price of 369.00 rupees, valid from 1 January 2030 with no end
```

### Requirement: Automatic mode's prices start within 30 days
The system SHALL, in automatic mode, add prices for the products it holds, each valid from today or from a day up to 30 days ahead.

#### Scenario: Six new prices start within 30 days

```gherkin
Given the simulator is running with ERP 1
When a test makes 3 rounds of automatic changes, adding 2 prices each round
Then a program reading the prices gets 6 new prices, each valid from today or a day up to 30 days ahead
```

### Requirement: Only what changed since a time
The system SHALL serve only the products or prices changed after a time a program gives, in pages of the size the program asks for, so a feed reads each change once.

#### Scenario: Only the Espresso machine's new price is read

```gherkin
Given a test has changed the Espresso machine's price from 349.00 to 359.00 rupees after a time it noted
When a program signs in and reads the prices changed since that time through the read iFlow
Then it gets one price, FG-1001's at 359.00 rupees
```

### Requirement: A price changed through the write iFlow
The system SHALL change a price that a program sends through the write iFlow with the security token it fetched and the version of the price it read.

#### Scenario: The Espresso machine reads 359.00 rupees

```gherkin
Given a program has signed in, fetched a security token and read FG-1001's price of 349.00 rupees with its version
When the program changes that price to 359.00 rupees through the write iFlow, sending the token and the version
Then a program reading that price again gets 359.00 rupees
```

### Requirement: Refused without a security token
The system SHALL refuse a change sent without the security token of the program's sign-in, and leave the price as it was.

#### Scenario: Without a security token the Espresso machine stays at 349.00 rupees

```gherkin
Given a program has signed in and read FG-1001's price of 349.00 rupees with its version
When the program changes that price to 359.00 rupees through the write iFlow, sending the version but no security token
Then it is told the security token is missing or wrong
And a program reading that price again gets 349.00 rupees
```

### Requirement: Refused with an out-of-date version
The system SHALL refuse a change sent with the version of a price that has changed since it was read, and leave the price as the change made meanwhile left it.

#### Scenario: A change made meanwhile keeps the Espresso machine at 355.00 rupees

```gherkin
Given a program has signed in, fetched a security token and read FG-1001's price of 349.00 rupees with its version
And a test has since changed that price to 355.00 rupees
When the program changes that price to 359.00 rupees through the write iFlow, sending the token and the version
Then it is told the price has changed since it was read
And a program reading that price again gets 355.00 rupees
```

### Requirement: ERP 1's own failure scenarios
The system SHALL, while one of its own failure scenarios is on, answer as the ERP and CPI do: a security token that has expired is refused, a security token cannot be fetched, or the iFlow's allow-list refuses every call.

#### Scenario: With an expired security token the Espresso machine stays at 349.00 rupees

```gherkin
Given a program has signed in, fetched a security token and read FG-1001's price of 349.00 rupees with its version
And a test has switched on the security token expiring, for ERP 1
When the program changes that price to 359.00 rupees through the write iFlow, sending the token and the version
Then it is told the security token is missing or wrong
And a program reading that price again gets 349.00 rupees
```

#### Scenario: No security token to change the Espresso machine while its fetch fails

```gherkin
Given a test has switched on the security token fetch failing, for ERP 1
When a program signs in and fetches a security token to change FG-1001's price
Then it is told the fetch failed, and gets no security token
```

#### Scenario: No Espresso machine while the allow-list refuses every call

```gherkin
Given a test has switched on the allow-list refusing every call, for ERP 1
When a program signs in and reads the products through the read iFlow
Then it is refused by the integration layer, and does not get FG-1001
```

### Requirement: Only the allowed APIs pass
The system SHALL refuse, as CPI does, a call for an API that is not on the iFlow's allow-list.

#### Scenario: The business partners are refused

```gherkin
Given the simulator is running with ERP 1
When a program signs in and reads the business partners through the read iFlow
Then it is refused by the integration layer, and gets no business partners
```

### Requirement: Price changes pushed to the hub
The system SHALL push each price added or changed to the hub's address as a webhook, marked as coming from ERP 1, and show each push, with the hub's answer, on the control page and to a test.

#### Scenario: The hub hears of the Espresso machine's new price

```gherkin
Given the simulator is running with ERP 1, set to push price changes to a test's receiver
When a test changes the Espresso machine's price from 349.00 to 359.00 rupees
Then within 5 seconds the receiver gets a price change for FG-1001 at 359.00 rupees, marked as coming from ERP 1
And a test reading the events ERP 1 sent gets that price change, with the receiver's answer
And the control page shows that price change among the events ERP 1 sent, with the receiver's answer
```

### Requirement: Each call shown with its source
The system SHALL show, with each call ERP 1 answered, the source the caller named.

#### Scenario: The read of the Espresso machine shows "product-feed" as its source

```gherkin
Given the simulator is running with ERP 1
When a program signs in and reads FG-1001 through the read iFlow, naming "product-feed" as its source
Then a test reading ERP 1's calls gets that read of FG-1001, from "product-feed"
```

### Requirement: A sale posted as a sales order
The system SHALL make a sales order, with its items, that a program posts through the write iFlow with the security token it fetched: it gives the order ERP 1's next sales order number and its items the numbers 10, 20 and on, and serves the order with its items through the read iFlow and to a test.

#### Scenario: A sale of 2 Espresso machines becomes sales order 1000000001

```gherkin
Given a program has signed in and fetched a security token for ERP 1
When the program posts a sales order for 2 PC of FG-1001, ordered as "INV-000001", through the write iFlow, sending the token
Then it is told the new sales order 1000000001, with item 10 for 2 PC of FG-1001
And a program reading sales order 1000000001 with its items through the read iFlow gets "INV-000001" and 2 PC of FG-1001
And a test reading what ERP 1 holds gets sales order 1000000001 for "INV-000001", and its item for 2 PC of FG-1001
```

### Requirement: A goods movement posted as a material document
The system SHALL make a material document, with its items, that a program posts through the write iFlow with the security token it fetched: it gives the document ERP 1's next material document number and the year it is posted in, numbers its items 1, 2 and on, and serves the document with its items through the read iFlow and to a test.

#### Scenario: Taking 2 Espresso machines out of stock becomes material document 4900000001

```gherkin
Given a program has signed in and fetched a security token for ERP 1
When the program posts a goods issue of 2 PC of FG-1001 from plant 1010, storage location 101A, with movement type 251, through the write iFlow, sending the token
Then it is told the new material document 4900000001 of this year, with item 1 for 2 PC of FG-1001
And a program reading material document 4900000001 of this year with its items through the read iFlow gets movement type 251 for 2 PC of FG-1001 from plant 1010
And a test reading what ERP 1 holds gets material document 4900000001, and its item for 2 PC of FG-1001
```

### Requirement: A posting naming a product ERP 1 does not hold is refused whole
The system SHALL refuse a sales order or a goods movement that names a material ERP 1 does not hold, telling the program which, and make nothing of it, not even its other items.

#### Scenario: A sales order naming FG-9999 is refused, and no sales order is made

```gherkin
Given a program has signed in and fetched a security token for ERP 1
When the program posts a sales order for 1 PC of FG-1001 and 1 PC of FG-9999 through the write iFlow, sending the token
Then it is told the material FG-9999 does not exist
And a program reading the sales orders through the read iFlow gets none
```

### Requirement: A posting without a security token is refused
The system SHALL refuse a sales order or a goods movement sent without the security token of the program's sign-in, and make nothing of it.

#### Scenario: Without a security token no sales order is made

```gherkin
Given a program has signed in to ERP 1
When the program posts a sales order for 2 PC of FG-1001 through the write iFlow, sending no security token
Then it is told the security token is missing or wrong
And a program reading the sales orders through the read iFlow gets none
```

### Requirement: Postings meet the failure scenarios too
The system SHALL apply its failure scenarios, its own and those every simulated system has, to a posting as to every other call, and make nothing of a posting that a failure answered.

#### Scenario: While calls fail, no sales order is made

```gherkin
Given a program has signed in and fetched a security token for ERP 1
And a test has then switched on failed calls, for ERP 1
When the program posts a sales order for 2 PC of FG-1001 through the write iFlow, sending the token
Then it is told ERP 1 failed to answer the call
And a test reading what ERP 1 holds gets no sales order
```
