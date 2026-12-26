# erp-simulator

## ADDED Requirements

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

## MODIFIED Requirements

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

## REMOVED Requirements

### Requirement: Each iFlow says its version and what it lets through
**Reason**: its read iFlow's version is now 1.1.0.
**Migration**: replaced by "Each iFlow names its version and allow-list".
