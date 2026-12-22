# POS 1 simulator

## MODIFIED Requirements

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
