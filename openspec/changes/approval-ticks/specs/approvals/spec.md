# approvals

## ADDED Requirements

### Requirement: An operator ticks what needs approval
The system SHALL let an operator tick, on a route's page, any number of the common choices, such as every delete or every new record, and a change waits when any ticked choice matches it. Unticking a choice the operator made goes back to the flow's own.

#### Scenario: A ticked delete and a chosen price rule both hold

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 and item 1002 among them at 100.00
And an operator is signed in to the dashboard
When the operator ticks every delete on the page of "tills"
And the operator makes a rule there for a price that changes by more than 50%
And item 1001 of store 12 changes to 200.00, item 1002 changes to 101.00, and the prices are delivered
And item 1003 of store 12 is deleted at the source and the prices are delivered
Then item 1001 waits for approval on "tills", because its "price moves from 100.00 to 200.00, more than 50%"
And item 1003 waits for approval on "tills", because it "would be deleted"
And the tills have item 1002 at 101.00
```

#### Scenario: Unticking goes back to the flow's own

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And an operator is signed in to the dashboard
And the operator has ticked every update on the page of "tills"
When the operator unticks every update there
Then the page shows every update unticked, as the flow's own
When item 1001 of store 12 changes to 101.00 and the prices are delivered
Then the tills have item 1001 at 101.00
```

#### Scenario: With no approval only what the flow requires stays ticked

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow requires approval for every delete
And the operator has set "tills" to no approval
And an operator is signed in to the dashboard
When the operator opens what waits on "tills"
Then the page shows every choice unticked but every delete
And the page says every delete can't be unticked, because the flow requires it
```

### Requirement: A rule is written one way, with symbols
The system SHALL write a rule with symbols, such as "price change > 30%" for a price that moves more than 30% or "price < 1.00" for a price below 1.00, on the pages, at the command line and in a flow. A rule written in the earlier words still holds as before, and is shown with symbols.

#### Scenario: A rule saved in words is shown with symbols

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the operator has set the rule "price moves over 30%" on "tills" at the command line
When item 1001 of store 12 changes to 200.00 and the prices are delivered
Then item 1001 waits for approval on "tills", because its "price moves from 100.00 to 200.00, more than 30%"
And the settings of "tills" show that rule as "price change > 30%"
```

## MODIFIED Requirements

### Requirement: An operator chooses what waits on the route's page
The system SHALL let an operator pick a route's mode, make a rule by choosing its column, its condition and how much waits and typing only its value, switch off or reset each rule and limit, and say where each value comes from and which the flow requires. Beside each rule and each choice it says how many of the last 7 days' changes it would have held, before anything is saved. To someone who may not see personal data it gives no such number for a rule with a limit, where the dataset has personal fields.

#### Scenario: A 30% limit tried before it is saved

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And item 1001 of store 12 has changed to 200.00 and the prices were delivered
And an operator is signed in to the dashboard
When the operator tries a limit of 30% on the price of "tills" on its page
Then the page says the rule would have held 1 change of the last 7 days
And nothing is saved
When the operator saves that limit
Then the page of the route shows the limit from the operator, with who and when
```
