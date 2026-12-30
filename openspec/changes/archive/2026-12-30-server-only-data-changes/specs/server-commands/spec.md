# Server Commands

## MODIFIED Requirements

### Requirement: An operator acts on deliveries with a token
The system SHALL let an operator list a route's deliveries and set-aside records, retry, skip, supersede, replay or reverse a delivery, send a set-aside record again or dismiss it, and see or correct a record's id at the destination, from the command line; the audit log keeps each under the token's user, with the reason given.

#### Scenario: A delivery skipped from the command line

```gherkin
Given the flow "shop-flows.orders-sync" on "staging" whose delivery to "crm" failed
And the user has an operator's token for "staging"
When the user skips that delivery from the command line, saying "sent by hand"
Then the answer says the delivery is skipped
And the audit log records the skip under the token's user, saying "sent by hand"
```
