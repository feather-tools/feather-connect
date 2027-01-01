# deliveries

## ADDED Requirements

### Requirement: A stuck undo is tried again or given up
The system SHALL let an operator try again, or give up, an undo the destination kept refusing, from the delivery's page and always saying why. Giving up leaves the delivery as it was applied, and says the destination may be left half undone.

#### Scenario: The undo of shop 12's postings goes through once tried again

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse refuses every undo
And an operator is signed in to the dashboard
When the user reverses the delivery of version 1, saying "posted to the wrong period", and delivers to the warehouse
Then the page of the delivery shows its undo stuck, saying the warehouse refused it
When the warehouse takes undos again, and the operator tries the undo of version 1 again on its page, saying "period reopened", and delivers to the warehouse
Then the warehouse holds no posting of orders 1001, 1002 and 1003
```

#### Scenario: The stuck undo of shop 12's postings given up

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse refuses every undo
And an operator is signed in to the dashboard
When the user reverses the delivery of version 1, saying "posted to the wrong period", and delivers to the warehouse
And the operator gives up the undo of version 1 on its page without a reason
Then the operator is asked for a reason
When the operator gives up the undo of version 1 on its page, saying "left as posted"
Then the page of the delivery shows it applied, saying "left as posted", and that the warehouse may be left half undone
```
