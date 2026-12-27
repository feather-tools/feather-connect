# erp-simulator Specification

## Purpose
ERP 1 is an ERP that a customer often lets other systems reach only through the integration
layer, an integration layer whose integration flows (iFlows) pass calls on to the ERP's
standard APIs. The simulated the ERP system, a plug-in of the simulator app, stands in for that pair:
a program signs in, reads products and their prices through a read iFlow and changes them, and
posts sales orders and material documents, through a write iFlow, and each iFlow passes only the APIs on its allow-list. A price is valid from a date,
today or later, to a date or with no end. Before a change, a program fetches a security token
(the ERP's CSRF token) and sends back the version (the ERP's ETag) of the price it read, so a change made
meanwhile by someone else is never overwritten. When a price is added or changed, the simulated
system pushes the change to the hub as a webhook, a call it makes to the hub's address. Every call
the hub makes carries a source header (X-Fcon-Source) that names the flow making it, and the call
log shows it; each answer carries that header too, naming who gave it, the integration layer or
the ERP. ERP 1 starts with five products, among them FG-1001 "Espresso machine". A product comes
with its details when a program asks for them: its names by language, its barcode, its tax
classification and the sales areas it is sold in, a *sales area* being a sales organisation and a
distribution channel, such as 1000/10. A product may have several prices, one for each sales area
and period, and one for a single customer: the Espresso machine costs 349.00 rupees in 1000/10,
and 369.00 rupees from 1 January 2030.
A program can also post what happened elsewhere, such as a shop's sales, through the write iFlow:
a sales order, with the products sold and their quantities, and a goods movement (a material
document), such as products taken out of a storage location when they are sold. ERP 1 gives each
its own number, sales orders from 1000000001 and material documents from 4900000001, refuses one
that names a product it does not hold, and serves both back through the read iFlow.
Covers R9.3 and R13.21 (the ERP 1 simulator), R13.4 (its own failure scenarios), #132 and #124.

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
The system SHALL push each price added or changed to the hub's address as an event the hub's webhook receiver takes, naming the price by its product, sales area, condition type and start date, marked as coming from ERP 1 and signed with the webhook secret, and show each push, with the hub's answer, on the control page and to a test.

#### Scenario: The hub hears of the Espresso machine's new price

```gherkin
Given the simulator is running with ERP 1, set to push price changes to a test's receiver
When a test changes the Espresso machine's price from 349.00 to 359.00 rupees
Then within 5 seconds the receiver gets an event naming FG-1001's PPR0 price in the sales area 1000/10 from 1 January 2026, marked as coming from ERP 1 and signed with the webhook secret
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
The system SHALL apply its failure scenarios, its own and those every simulated system has, to a posting as to every other call, and make nothing of a posting that a failure answered, except while the answer is lost after posting.

#### Scenario: While calls fail, no sales order is made

```gherkin
Given a program has signed in and fetched a security token for ERP 1
And a test has then switched on failed calls, for ERP 1
When the program posts a sales order for 2 PC of FG-1001 through the write iFlow, sending the token
Then it is told ERP 1 failed to answer the call
And a test reading what ERP 1 holds gets no sales order
```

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

### Requirement: Each answer says who gave it
The system SHALL mark each answer as from the integration layer, when the integration layer refused the call or could not pass it on, or as from the ERP, when the ERP answered, a refusal included.

#### Scenario: The ERP's refusal of the products is marked as the ERP's

```gherkin
Given a test has switched on the ERP refusing the products, for ERP 1
When a program signs in and reads the products through the read iFlow
Then it is refused with the ERP's message that the user has no authorization for the products, the answer marked as from the ERP
```

### Requirement: A posted document is found by its reference
The system SHALL serve, through the write iFlow too, the sales orders ordered under a reference and the material documents posted with a reference document, so a program can find what it posted.

#### Scenario: Sales order 1000000001 is found by "INV-000001"

```gherkin
Given a program has signed in and fetched a security token for ERP 1
And the program has posted a sales order for 2 PC of FG-1001, ordered as "INV-000001", through the write iFlow
When the program reads the sales orders ordered as "INV-000001" through the write iFlow
Then it gets sales order 1000000001
```

#### Scenario: Material document 4900000001 is found by "INV-000001"

```gherkin
Given a program has signed in and fetched a security token for ERP 1
And the program has posted a goods issue of 2 PC of FG-1001 with the reference document "INV-000001" through the write iFlow
When the program reads the material documents with the reference document "INV-000001" through the write iFlow
Then it gets material document 4900000001 of this year
```

### Requirement: A sales order item keeps the price it was posted with
The system SHALL keep, with each item of a sales order, the pricing conditions a program posts it with, and serve them with the item.

#### Scenario: Sales order 1000000001's item is priced 340.00 rupees

```gherkin
Given a program has signed in and fetched a security token for ERP 1
When the program posts a sales order for 2 PC of FG-1001 at 340.00 rupees each by the condition PPR0, ordered as "INV-000001", through the write iFlow, sending the token
Then a program reading sales order 1000000001 with its items and their prices gets item 10 for 2 PC of FG-1001, priced 340.00 rupees by the condition PPR0
```

### Requirement: The security token comes with a session
The system SHALL give a program that fetches a security token a session with it, as the ERP does, which the program sends back with its changes.

#### Scenario: The security token arrives with a session

```gherkin
Given the simulator is running with ERP 1
When a program signs in and fetches a security token through the write iFlow
Then it gets the security token and a session to send back with it
```

### Requirement: A posting's answer can be lost
The system SHALL, while the failure scenario "answer lost after posting" is on, make the next document a program posts and then answer as the integration layer does when the ERP did not answer in time, as when the ERP commits just as the integration layer gives up; the scenario then switches itself off.

#### Scenario: With the answer lost, sales order 1000000001 is made all the same

```gherkin
Given a program has signed in and fetched a security token for ERP 1
And a test has switched on the answer lost after posting, for ERP 1
When the program posts a sales order for 2 PC of FG-1001, ordered as "INV-000001", through the write iFlow, sending the token
Then it is told the ERP did not answer in time
And a test reading what ERP 1 holds gets sales order 1000000001 for "INV-000001"
```

### Requirement: A security token can expire once
The system SHALL, while the failure scenario "security token expires once" is on, refuse the next posting's security token as expired, and then switch the scenario off, so a program that fetches a new token can post.

#### Scenario: A new security token posts sales order 1000000001

```gherkin
Given a program has signed in and fetched a security token for ERP 1
And a test has switched on the security token expiring once, for ERP 1
When the program posts a sales order for 2 PC of FG-1001, sending the token, is told the token is missing or wrong, fetches a new one and posts again with it
Then it is told the new sales order 1000000001
```

### Requirement: Each iFlow names its version and allow-list
The system SHALL answer a program that asks an iFlow about itself with the iFlow's version and its allow-list.

#### Scenario: The read iFlow is version 1.1.0 and lets the products and prices through

```gherkin
Given the simulator is running with ERP 1
When a program signs in and asks the read iFlow about itself
Then it gets the version 1.1.0, and an allow-list that lets through the products and the prices
```

#### Scenario: The old iFlow says it is version 0.9.0

```gherkin
Given a test has switched on the old iFlow, for ERP 1
When a program signs in and asks the read iFlow about itself
Then it gets the version 0.9.0
```

### Requirement: A hub address that can't be used stops the start
The system SHALL refuse to start when the hub's address for ERP 1's price changes can't be used, such as one whose port is not a number, saying which setting is wrong without showing the address, since it may hold a secret.

#### Scenario: An address with a port that is not a number stops the simulator

```gherkin
Given ERP 1 is set to push price changes to "http://hub:invalid/events"
When a developer starts the simulator
Then it does not start
And it says the setting for the hub's address is not a usable address, without showing the address
```

### Requirement: A link to an entry leads back to it
The system SHALL give each product, price and posted document it serves a link that leads back to that entry, even when its key holds a character such as "#" or a space.

#### Scenario: The link to FG#100 leads back to the Frothing jug

```gherkin
Given a test has added the product FG#100 "Frothing jug" to ERP 1
When a program signs in, reads the products through the read iFlow and follows FG#100's link
Then it gets FG#100 "Frothing jug"
```

### Requirement: Automatic mode goes on with no product to price
The system SHALL, in automatic mode, still make a round's other changes when it holds no product to price.

#### Scenario: With no product left, prices are still deleted

```gherkin
Given a test has deleted every product of ERP 1
When a test makes a round of automatic changes that adds 1 entry of each kind, changes 1 and deletes 2 of each kind
Then a program reading the prices gets 2 prices fewer than before, none of them new
```
