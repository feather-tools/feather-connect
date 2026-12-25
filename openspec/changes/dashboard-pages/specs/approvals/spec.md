# Approvals

## ADDED Requirements

### Requirement: The Holds pages are an approver's
The system SHALL show the holds, and let anyone decide one, only to an operator or above who has been given the right to decide holds: neither the role nor the right is enough alone, an administrator's role included (the owner, 25-Dec-2026).

#### Scenario: An operator who is no approver is refused

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And 40 deletes of store 12 wait for approval on "tills"
And an operator is signed in to the dashboard
When the operator opens the Holds page
Then the operator is refused the page
And an approval of the hold the operator sends is refused
```

### Requirement: The holds that wait come first
The system SHALL list the holds, those waiting first and the oldest of them on top, each with its route, its slice, why it waits, how many changes it holds and how long it has waited, and mark one waiting too long. The list can be narrowed to a route and a state.

#### Scenario: Forty deletes on the Holds page

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And 40 deletes of store 12 wait for approval on "tills"
And an approver who may see personal data is signed in to the dashboard
When the approver opens the Holds page
Then it lists the hold of store 12 on "tills", with 40 changes, because they "would delete 40 of 200 records"
```

### Requirement: A hold's page says what would happen
The system SHALL start a hold's page with how many changes wait, where they go, how many others of the delivery already went and what of the hold was decided before, then show each change as one line, the biggest first, opening to what the source has, what would be sent and what the destination has, and say how the destination's value is known.

#### Scenario: A doubled price waits

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds a price that moves more than 30%
And item 1001 of store 12 has changed to 200.00 and the prices were delivered
And an approver who may see personal data is signed in to the dashboard
When the approver opens the hold on "tills"
Then the page says 1 change waits to go to "tills"
And it shows the price of item 1001 going from 100.00 to 200.00, +100%
And opening item 1001 shows what the source has, what would be sent and what the tills have
```

#### Scenario: An approver without the right to see personal data

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds a price that moves more than 30%
And item 1001 of store 12 has changed to 200.00 and the prices were delivered
And an approver who may not see personal data is signed in to the dashboard
When the approver opens the hold on "tills"
Then the page shows that item 1001 waits, and which rule holds it
And neither 100.00 nor 200.00 is anywhere on the page
```

### Requirement: The flow says what matters most in a record
The system SHALL title a record on a hold's page by the field the flow names, and show first the fields the flow says matter most; without them it shows the record's key and every field that changes.

#### Scenario: Item 1001 shown by its name

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the flow titles an item on "tills" by its name, "Milk 1 l"
And the route "tills" holds a price that moves more than 30%
And item 1001 of store 12 has changed to 200.00 and the prices were delivered
And an approver who may see personal data is signed in to the dashboard
When the approver opens the hold on "tills"
Then the change of item 1001 is titled "Milk 1 l"
```

### Requirement: Changes of a hold decided by group
The system SHALL group a hold's changes by reason, by the route's group field or by record, each group with its count, and let an approver approve or reject one group, one record, a selection or the whole hold.

#### Scenario: The dairy prices approved, the bakery's left waiting

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold the dairy item 1001 and the bakery item 1002 of store 12, each at 100.00
And the route "tills" holds a price that moves more than 30%
And items 1001 and 1002 of store 12 have changed to 200.00 and the prices were delivered
And an approver who may see personal data is signed in to the dashboard
When the approver groups the hold on "tills" by department and approves "dairy"
And the prices are delivered
Then the tills have item 1001 at 200.00
And item 1002 still waits for approval on "tills"
```

### Requirement: A decision is confirmed before anything is sent
The system SHALL say what a decision will do, with how many changes of each kind it covers, before an approver makes it. Deletes are never approved together with other changes, but on their own; of a delivery held as one, which is decided whole, they need a tick of their own.

#### Scenario: A price and forty deletes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds a price that moves more than 30%
And 40 deletes of store 12 and a price of 200.00 for item 1001 wait in one hold on "tills"
And an approver who may see personal data is signed in to the dashboard
When the approver starts to approve the whole hold
Then the confirmation offers to send 1 change, and the 40 deletes on their own
When the approver confirms the change alone, and the prices are delivered
Then the tills have item 1001 at 200.00
And 40 deletes still wait for approval on "tills"
```

#### Scenario: A double click approves once

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds a price that moves more than 30%
And item 1001 of store 12 has changed to 200.00 and the prices were delivered
And an approver who may see personal data is signed in to the dashboard, the server slow to answer
When the approver double-clicks the confirmation of the hold on "tills"
Then the hold on "tills" is approved once
```

### Requirement: An operator chooses what waits on the route's page
The system SHALL let an operator pick a route's mode, set, switch off or reset each of its rules and limits, and say where each value comes from and which the flow requires. Beside each rule it says how many of the last 7 days' changes that rule would have held, before anything is saved. To someone who may not see personal data it gives no such number for a rule with a limit, where the dataset has personal fields.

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

### Requirement: What was sent is shown the same way
The system SHALL show an operator the changes of a delivery already made, held or not, as a hold's page shows them, with nothing to decide. Of a delivery that replaced its slice it SHALL also show the records the replacement removed.

#### Scenario: Yesterday's price seen on its delivery

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And item 1001 of store 12 has changed to 110.00 and the prices were delivered
And an operator who may see personal data is signed in to the dashboard
When the operator opens that delivery from the page of the route "tills"
Then the page shows the price of item 1001 going from 100.00 to 110.00, with nothing to approve
```
