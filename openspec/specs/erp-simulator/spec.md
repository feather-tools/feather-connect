# erp-simulator Specification

## Purpose
ERP 1 is a small, generic simulated ERP, a plug-in of the simulator app, that the product's
examples and scenarios use. It holds materials, each with one current price, and serves them as
plain JSON over a web API, a page at a time and by what changed since a time a program gives. A
program signs in with its client details (a client id and a secret; the simulated ERP takes any)
and gets an access token that lasts an hour, which it sends with each call. A program can also post
a shop's sales to it, each sale under its bill number with the lines it sold; posting the same bill
again replaces the sale. ERP 1 starts with five materials, among them the Masala tea, "TEA-001", at
120.00 rupees, and adds and changes them in manual or automatic mode as every simulated system
does. Covers R9.3 and R13.21 (the ERP 1 simulator) and R13.4 (its failure scenarios).

## Requirements

### Requirement: Only the materials or prices changed since a time
The system SHALL serve only the materials, or the prices, changed since a time a program gives.

#### Scenario: Only Masala tea's new price is read

```gherkin
Given a program has signed in to ERP 1 and has noted the time
And the user has then changed the price of "TEA-001" to 135.00 on the control page
When the program reads the prices changed since the noted time
Then it gets "TEA-001" at 135.00 rupees alone
```

### Requirement: A program signs in with its client details
The system SHALL give a program that sends a client id and secret to ERP 1's token address an access token lasting an hour, and SHALL turn away a call made without a current one.

#### Scenario: No Masala tea without signing in

```gherkin
Given the simulator is running with ERP 1
When a program reads the materials of ERP 1 without signing in
Then it is told it must sign in, and does not get "TEA-001"
```

#### Scenario: Masala tea with an access token

```gherkin
Given the simulator is running with ERP 1
When a program signs in with its client details and reads the materials of ERP 1
Then it gets 5 materials, among them "TEA-001" "Masala tea"
```

### Requirement: Materials and their prices, a page at a time
The system SHALL serve its materials and their prices, one current price per material, a page at a time of the size a program asks, each page saying whether more follow.

#### Scenario: The 5 prices come in pages of 2, 2 and 1

```gherkin
Given a program has signed in to ERP 1
When the program reads the prices 2 to a page
Then it gets 3 pages of 2, 2 and 1 prices, the last saying no more follow
And among them "TEA-001" at 120.00 rupees
```

### Requirement: One material or price read alone
The system SHALL serve one material, or one price, by its material number, and say a material it does not hold is not there.

#### Scenario: A deleted Masala tea is not there

```gherkin
Given a program has signed in to ERP 1
And the user has deleted the material "TEA-001" on the control page
When the program reads the material "TEA-001" alone
Then it is told "TEA-001" is not there
```

### Requirement: A sale is posted with its lines
The system SHALL keep a sale a program posts, with its lines, under the bill number it gives; posting the same bill again replaces it and makes no second sale.

#### Scenario: Bill B-0001 posted twice is one sale

```gherkin
Given a program has signed in to ERP 1
When the program posts the sale of bill "B-0001", 2 "TEA-001" at 120.00 rupees and 1 "FG-1002" at 129.00 rupees, twice
Then ERP 1 was sent one sale of bill "B-0001", for 369.00 rupees
```

### Requirement: A sale naming a material ERP 1 doesn't hold is refused
The system SHALL refuse a sale whose line names a material it does not hold, saying which, and keep nothing of it.

#### Scenario: A sale of TEA-999 is refused

```gherkin
Given a program has signed in to ERP 1
When the program posts the sale of bill "B-0009", 1 "TEA-999" at 50.00 rupees
Then it is refused, the program told ERP 1 holds no material "TEA-999"
And ERP 1 was sent no sale of bill "B-0009"
```
