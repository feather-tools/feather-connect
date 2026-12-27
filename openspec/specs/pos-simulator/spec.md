# pos-simulator Specification

## Purpose
POS 1 is a point-of-sale app. The hub sends it the items a shop sells and their prices, and
reads back the invoices the shop's tills make. The POS 1 simulator is a simulated system in the
simulator app: it answers a program at its own address the way POS 1 does, so a connector
pointed at it needs no change, and a person or a test sees and steers it like every other
simulated system (its mode, its failure scenarios, what it holds, what it was sent, the calls it
answered, reset). It is the POS's share of the simulated outside systems the requirements ask for,
with the ways POS 1 itself fails, on purpose.

A few POS 1 words, used below:

- An **organization** is the POS 1 account a program works in; every call names it. The simulated
  POS 1 has one.
- A program signs in with a **refresh token**, a long-lived key it was given once, which it trades
  for an **access token** that lasts an hour; each call carries the access token.
- An **item** is a product the shop sells, known by its **SKU** (the shop's code for it, such as
  "TEA-001"); its **price** is the item's selling rate.
- An **invoice** is a sale, with its number (such as "INV-000001"), its customer and its total.
  Its **line items** say what was sold: each names the item (its id, SKU and name), the
  quantity, the rate and the line's total. A program reads them by reading one invoice alone.

POS 1 starts with 5 invoices, "INV-000001" for 1250.00 among them, which sold 1 "Espresso
machine" (SKU "FG-1001") and 2 "Descaling kit" (SKU "FG-1005"), and adds and
changes invoices in manual or automatic mode as every simulated system does. Like POS 1, it serves
no deletions: a deleted invoice is simply no longer served, so a program reading the invoices
changed since a time never learns that one was deleted.

## Requirements

### Requirement: A program signs in with its refresh token
The system SHALL give a program an access token for the refresh token POS 1 starts with, and answer the program's calls that carry it.

#### Scenario: The program gets the 5 invoices with its access token

```gherkin
Given the simulator is running with POS 1
And a program has got an access token with the POS's refresh token
When the program reads the invoices with its access token
Then it gets the 5 invoices, among them "INV-000001" for 1250.00
```

### Requirement: An access token lasts an hour
The system SHALL tell a program that its access token lasts an hour, and refuse as not authorized a call whose access token is older than that.

#### Scenario: The access token is said to last 3600 seconds

```gherkin
Given the simulator is running with POS 1
When a program gets an access token with the POS's refresh token
Then it is told the access token lasts 3600 seconds
```

### Requirement: A test makes the access tokens expire now
The system SHALL let a test make every access token given so far expire at once: a call carrying one of them is refused as not authorized until the program gets a new access token with its refresh token.

#### Scenario: The expired access token is refused as not authorized

```gherkin
Given a program has an access token for POS 1
And a test has then made the POS's access tokens expire now
When the program reads the invoices with its access token
Then it is told it is not authorized, and gets no invoices
```

#### Scenario: A new access token reads the 5 invoices

```gherkin
Given a test has made a program's access token for POS 1 expire now
And the program has then got a new access token with its refresh token
When the program reads the invoices with its access token
Then it gets the 5 invoices, among them "INV-000001" for 1250.00
```

#### Scenario: Saving the failure scenarios again leaves the new access token working

```gherkin
Given a test has made a program's access token for POS 1 expire now
And the program has then got a new access token with its refresh token
When a test gives every failure scenario of POS 1 a quarter of the calls, in one step, leaving each on or off as it was
Then the program reading the invoices with its new access token gets the 5 invoices
```

### Requirement: A refused refresh token gives no access token
The system SHALL, while a test has the refresh token refused, refuse it the way POS 1 refuses an invalid refresh token, and give no access token.

#### Scenario: The program is told its refresh token is invalid

```gherkin
Given a test has switched on the refresh token being refused, for every call of POS 1
When a program gets an access token with the POS's refresh token
Then it is told the refresh token is invalid, and gets no access token
```

### Requirement: A refused refresh token leaves the access tokens working
The system SHALL, while a test has the refresh token refused, still answer the calls that carry a current access token.

#### Scenario: The program still gets the 5 invoices with its access token

```gherkin
Given a program has an access token for POS 1
And a test has then switched on the refresh token being refused, for every call of POS 1
When the program reads the invoices with its access token
Then it gets the 5 invoices, among them "INV-000001" for 1250.00
```

### Requirement: Calls name the POS's organization
The system SHALL answer only calls that name its organization; a call naming another is told that organization does not exist.

#### Scenario: The program is told the organization 60002 does not exist

```gherkin
Given a program has an access token for POS 1
When the program reads the invoices of the organization 60002
Then it is told the organization does not exist
```

### Requirement: Invoices changed since a time, page by page
The system SHALL serve a program the invoices changed since a time it gives, one page at a time of the size it asks, each page saying whether more follow.

#### Scenario: The program gets only INV-000001, changed to 1500.00

```gherkin
Given a program has an access token for POS 1 and has noted the time
And a test has then changed the total of "INV-000001" to 1500.00
When the program reads the invoices changed since the noted time
Then it gets "INV-000001" for 1500.00 alone
```

#### Scenario: The 5 invoices come in pages of 2, 2 and 1

```gherkin
Given a program has an access token for POS 1
When the program reads the invoices 2 to a page
Then it gets 3 pages of 2, 2 and 1 invoices, the last saying no more follow
And it gets each of the 5 invoices once
```

### Requirement: A price change is kept as a price POS 1 was sent
The system SHALL keep each change of an item's price as a price POS 1 was sent, beside the item itself, shown on the control page and to a test.

#### Scenario: The item and its new price show among what POS 1 was sent

```gherkin
Given a program has created the item "Masala tea" with the SKU "TEA-001" at 120.00 in POS 1
When the program changes the price of "TEA-001" to 135.00
Then a test reading what POS 1 was sent gets the price 135.00 for "TEA-001", beside the item "Masala tea"
And the control page shows the item "Masala tea" and the price 135.00 for "TEA-001" among what POS 1 was sent
```

### Requirement: An item with an invalid value is refused alone
The system SHALL refuse an item with an invalid value, such as a negative price, telling the program which value is invalid, and keep the other items of the same delivery.

#### Scenario: Ginger tea at -5.00 is refused, Masala tea kept

```gherkin
Given a program has created the item "Masala tea" with the SKU "TEA-001" at 120.00 in POS 1
When the program creates the item "Ginger tea" with the SKU "TEA-002" at -5.00
Then "Ginger tea" is refused, the program told its price is invalid
And POS 1 was sent "Masala tea", and not "Ginger tea"
```

### Requirement: Items refused on purpose
The system SHALL, while a test has items refused, refuse the item calls it applies to the way POS 1 refuses an invalid value, and keep none of those items.

#### Scenario: Masala tea is refused and not kept

```gherkin
Given a test has switched on items being refused, for every call of POS 1
When a program creates the item "Masala tea" with the SKU "TEA-001" at 120.00
Then "Masala tea" is refused, the program told one of its values is invalid
And POS 1 was sent no item
```

### Requirement: The daily call limit
The system SHALL, while a test has the daily limit reached, answer a program's calls the way POS 1 does when too many were made in a day, saying to try again after midnight UTC.

#### Scenario: The read is told to try again after midnight UTC

```gherkin
Given a program has an access token for POS 1
And a test has then switched on the daily limit being reached, for every call of POS 1
When the program reads the invoices with its access token
Then it is told it made too many calls today, and to try again after midnight UTC
```

### Requirement: Failures told in the POS's words
The system SHALL answer a call that a failure scenario hits in the POS's error format, a code and a message, whether the scenario is the POS's own or one every simulated system has.

#### Scenario: A failed call is told in the POS's words

```gherkin
Given a program has an access token for POS 1
And a test has then switched on failed calls, for every call of POS 1
When the program reads the invoices with its access token
Then it is told the call failed, in the POS's words: a code and a message
```

### Requirement: One invoice with its line items
The system SHALL serve one invoice that a program names by its id, with its line items, and tell a program that names an id POS 1 does not hold that the invoice does not exist.

#### Scenario: INV-000001 sold 1 Espresso machine and 2 Descaling kits

```gherkin
Given a program has an access token for POS 1
When the program reads the invoice "INV-000001" alone
Then it gets "INV-000001" with 2 line items
And a line item sells 1 "Espresso machine", SKU "FG-1001", at 1000.00, 1000.00 in all
And a line item sells 2 "Descaling kit", SKU "FG-1005", at 125.00, 250.00 in all
```

#### Scenario: The program is told invoice 460000000099999 does not exist

```gherkin
Given a program has an access token for POS 1
When the program reads the invoice 460000000099999 alone
Then it is told the invoice does not exist
```

### Requirement: A new invoice sells the items POS 1 holds
The system SHALL give each invoice it adds line items that sell items POS 1 holds, each at the item's rate.

#### Scenario: The new invoice sells Masala tea at 120.00

```gherkin
Given a program has created the item "Masala tea" with the SKU "TEA-001" at 120.00 in POS 1
When a test makes a round of automatic changes adding 1 invoice
Then a program reading the new invoice alone gets one line item, selling "Masala tea", SKU "TEA-001", at 120.00
```
