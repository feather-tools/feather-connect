# pos-simulator Specification

## Purpose
POS 1 is a small, generic simulated point-of-sale app, a plug-in of the simulator app, that the
product's examples and scenarios use. The hub sends it the items a shop sells and their prices, by
each item's material number, the ERP's number for it, and reads back the shop's bills: each bill
with its lines, saying what was sold, how many and at what price, its total being the sum of its
lines. A person rings up a bill and its lines with the simulator's ordinary add form; a bill with no
line yet is not served. A program signs in with a *refresh token*, a long-lived key it was given
once, which it trades for an *access token* that lasts an hour; each call carries the access token.
POS 1 starts with five bills, among them "B-0001" for 369.00 rupees, which sold 2 Masala tea and 1
Coffee grinder. Covers R9.3 and R13.21 (the POS 1 simulator) and R13.4 (its failure scenarios).

## Requirements

### Requirement: Signing in with a refresh token
The system SHALL give a program that trades its refresh token at POS 1's token address an access token lasting an hour, and SHALL turn away a call made without a current one.

#### Scenario: The 5 bills with an access token

```gherkin
Given the simulator is running with POS 1
When a program trades its refresh token for an access token and reads the bills of POS 1
Then it gets 5 bills, among them "B-0001" for 369.00 rupees
And it was told its access token lasts 3600 seconds
```

#### Scenario: No bills without an access token

```gherkin
Given the simulator is running with POS 1
When a program reads the bills of POS 1 without an access token
Then it is told it must sign in, and gets no bill
```

### Requirement: Access tokens a test makes expire
The system SHALL, when a test switches on expired access tokens, turn away every access token given so far, and give working ones to a program that signs in again.

#### Scenario: A new access token reads the 5 bills

```gherkin
Given a program has an access token for POS 1
And a test has made every access token of POS 1 expire now
When the program reads the bills with its access token
Then it is told it must sign in again
And after trading its refresh token again it gets the 5 bills
```

### Requirement: A refresh token a test has refused
The system SHALL, while a test has the refresh token refused, answer the token address as for an unknown refresh token, and keep the access tokens already given working.

#### Scenario: The program is told its refresh token is not accepted

```gherkin
Given a program has an access token for POS 1
And a test has switched on the refresh token being refused, for every call of POS 1
When the program trades its refresh token again
Then it is told the refresh token is not accepted, and gets no access token
And it still gets the 5 bills with the access token it had
```

### Requirement: Bills, each with its lines
The system SHALL serve its bills, each with its lines saying what was sold, a page at a time of the size a program asks, and one bill alone by its number. A bill and a bill line are each a kind of record the user adds with the simulator's ordinary form, and a bill's total is the sum of its lines.

#### Scenario: B-0001 sold 2 Masala tea and 1 Coffee grinder

```gherkin
Given a program has an access token for POS 1
When the program reads the bill "B-0001" alone
Then it gets "B-0001" for 369.00 rupees, with 2 "TEA-001" at 120.00 rupees and 1 "FG-1002" at 129.00 rupees
```

#### Scenario: The 5 bills come in pages of 2, 2 and 1

```gherkin
Given a program has an access token for POS 1
When the program reads the bills 2 to a page
Then it gets 3 pages of 2, 2 and 1 bills, the last saying no more follow
```

### Requirement: Only the bills changed since a time
The system SHALL serve only the bills changed since a time a program gives; a bill whose line was added or changed counts as changed.

#### Scenario: A bill rung up by hand is read with its line

```gherkin
Given a program has an access token for POS 1 and has noted the time
And the user has then added the bill "B-0006" and its line, 3 "TEA-001" at 135.00 rupees, on the control page
When the program reads the bills changed since the noted time
Then it gets "B-0006" alone, for 405.00 rupees, with its one line
```

### Requirement: Items and prices kept by material number
The system SHALL keep each item and each price a program sends it by the item's material number, the ERP's number for it; sending one again replaces it.

#### Scenario: Masala tea's new price replaces its old one

```gherkin
Given a program has an access token for POS 1 and has sent the item "TEA-001" "Masala tea" at 120.00 rupees
When the program sends the price of "TEA-001" as 135.00 rupees
Then POS 1 was sent the item "Masala tea" and one price for "TEA-001", 135.00 rupees
```
