# sap-s4-cpi-connector

One CPI technical user's *client*, its client id and client secret, serves both sides of an SAP S4
CPI connection unless the operator gives the write side a client of its own: CPI's roles, not the
client, keep a read from posting. Each side still signs in for itself and holds its own access
token. The examples run one sale through ERP 1: the sale INV-000001 of 2 PC of FG-1001, posted by
the flow that posts the sales of "shop-erp", whose read side has been set in full.

## ADDED Requirements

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
