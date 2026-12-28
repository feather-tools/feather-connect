# approvals Specification

## Purpose
Most changes a route sends need nobody's attention; a few should be seen by a person first, such as
a price that doubles or a store's whole range deleted. The gate looks at each change as the route
would send it, lets the normal ones go at once and makes the unusual ones wait. Waiting changes form
a *hold*: an approver, a person who may decide holds, sees what would change and why it waits, then
approves or rejects it. The flow's designer says in the flow what waits, and an operator can change
that in each environment. An approver is an operator or above with the right to decide holds, and
decides on the dashboard's Holds pages, with the API or with `fcon holds`. Covers R6.7, R6.14 and
R8.3, and part of R9.2.

## Requirements

### Requirement: Normal changes go at once
The system SHALL send a route's changes without waiting for anyone unless they are a mass delete, when neither the flow nor the operator has said more about approval.

#### Scenario: A price change goes straight to the tills

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
When item 1001 of store 12 changes to 200.00 and the prices are delivered
Then the tills have item 1001 at 200.00
And nothing waits for approval on "tills"
```

#### Scenario: A few deletes go straight to the tills

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
When 5 items of store 12 are deleted at the source and the prices are delivered
Then the tills have 195 items of store 12
And nothing waits for approval on "tills"
```

### Requirement: A mass delete waits while the rest goes
The system SHALL hold the deletes of a delivery that would remove more than 10% of what the destination has in that slice, or more than 100 records, and send its other changes. A slice is one part of a dataset, such as one store's prices.

#### Scenario: Forty deletes wait and a new price goes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
When 40 items of store 12 are deleted at the source, item 1001 changes to 110.00, and the prices are delivered
Then the tills have item 1001 at 110.00
And the tills still have 200 items of store 12
And 40 deletes wait for approval on "tills", because they "would delete 40 of 200 records"
```

#### Scenario: Fewer than ten deletes never count as a mass delete

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 20 items of store 12, item 1001 among them at 100.00
When 9 items of store 12 are deleted at the source and the prices are delivered
Then the tills have 11 items of store 12
And nothing waits for approval on "tills"
```

### Requirement: The operator says what a mass delete is
The system SHALL let an operator set, for each route, the number and the share of deletes that make a mass delete, whether passing one of them is enough or both are needed, and how few deletes never wait.

#### Scenario: A route that expects many deletes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the operator has said that a mass delete on "tills" is over 50 records and over 10%
When 40 items of store 12 are deleted at the source and the prices are delivered
Then the tills have 160 items of store 12
```

### Requirement: A route that replaces a whole slice waits whole
The system SHALL hold the whole delivery when anything in it must wait, on a route that replaces a slice at once, since a record left out would be removed from the destination.

#### Scenario: The store's price list waits as one

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", which replaces a store's prices as a whole
And the tills hold 200 items of store 12, item 1001 among them at 100.00
When 40 items of store 12 are deleted at the source, item 1001 changes to 110.00, and the prices are delivered
Then the tills still have item 1001 at 100.00
And the whole delivery waits for approval on "tills", because it "would delete 40 of 200 records"
```

#### Scenario: One doubled price holds the store's price list

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", which replaces a store's prices as a whole
And the tills hold 200 items of store 12, item 1001 and item 1002 among them at 100.00
And the route "tills" holds a price that moves more than 30%
When item 1001 of store 12 changes to 200.00, item 1002 changes to 110.00, and the prices are delivered
Then the tills still have items 1001 and 1002 at 100.00
And the whole delivery waits for approval on "tills", because the "price moves from 100.00 to 200.00, more than 30%" of item 1001
```

#### Scenario: Items the route now leaves out count as deletes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", which replaces a store's prices as a whole and leaves out items not for sale
And the tills hold 200 items of store 12, item 1001 among them at 100.00
When 150 items of store 12 are marked not for sale and the prices are delivered
Then the tills still have 200 items of store 12
And the whole delivery waits for approval on "tills", because it "would delete 150 of 200 records"
```

#### Scenario: A corrected price list waits behind the wrong one

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", which replaces a store's prices as a whole
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And a delivery that would delete 40 of those items waits for approval on "tills"
And those 40 items are back at the source, item 1001 has changed to 110.00, and the prices are delivered
When an approver rejects the delivery that waits, saying "the file was cut short", and the prices are delivered
Then the tills have 200 items of store 12, item 1001 among them at 110.00
And nothing waits for approval on "tills"
```

#### Scenario: Removing every item of a store is approved

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", which replaces a store's prices as a whole
And a delivery that would delete all 200 items of store 12 waits for approval on "tills"
When an approver approves it, saying "the store has closed", and the prices are delivered
Then the tills have no items of store 12
```

### Requirement: A rule holds the changes it matches
The system SHALL hold each change that matches a rule of its route, with the rule and the values that matched, and send the others. A rule that compares a value lets go a record that is new at the destination and a change that doesn't send that value; it holds a change of a record the destination has when its value there can't be known.

#### Scenario: A price that doubles waits and a small change goes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 and item 1002 among them at 100.00
And the route "tills" holds a price that moves more than 30%
When item 1001 of store 12 changes to 200.00, item 1002 changes to 110.00, and the prices are delivered
Then the tills have item 1002 at 110.00
And the tills still have item 1001 at 100.00
And item 1001 waits for approval on "tills", because its "price moves from 100.00 to 200.00, more than 30%"
```

#### Scenario Outline: Other changes a rule can hold

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds <rule>
When <change> and the prices are delivered
Then item <item> waits for approval on "tills", because <reason>

Examples:
  | rule                       | change                                          | item | reason                                   |
  | a price below 1.00         | item 1001 of store 12 changes to 0.00           | 1001 | its "price is 0.00, below 1.00"          |
  | any change of the unit     | the unit of item 1001 changes from "pc" to "kg" | 1001 | its "unit changes from pc to kg"         |
  | any delete                 | item 1001 of store 12 is deleted at the source  | 1001 | it "would be deleted"                    |
  | any new item               | item 1300 is added to store 12 at 45.00         | 1300 | it "is new at the destination"           |
  | any update                 | item 1001 of store 12 changes to 101.00         | 1001 | it "would be updated"                    |
```

#### Scenario: A new item has no earlier price, so it goes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds a price that moves more than 30%
When item 1300 is added to store 12 at 45.00 and the prices are delivered
Then the tills have item 1300 at 45.00
And nothing waits for approval on "tills"
```

### Requirement: A rule says how much waits
The system SHALL hold only the matching change, its whole group, or the whole delivery, as the rule says; only the change unless it says more.

#### Scenario: One impossible price holds the whole delivery

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 and item 1002 among them at 100.00
And the route "tills" holds the whole delivery for a price below 1.00
When item 1001 of store 12 changes to 0.00, item 1002 changes to 110.00, and the prices are delivered
Then the tills still have items 1001 and 1002 at 100.00
And both changes wait for approval on "tills"
```

### Requirement: A change is compared with what the destination has now
The system SHALL compare a change with the destination's own value where its connector can read it, and otherwise with the last value the route sent, and say which it used.

#### Scenario: A price changed at the tills by hand

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose values the hub can read
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds a price that moves more than 30%
And the store has changed item 1001 to 190.00 at its tills
When item 1001 of store 12 changes to 200.00 and the prices are delivered
Then the tills have item 1001 at 200.00
```

#### Scenario: Tills that can't be read

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose values the hub cannot read
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" holds a price that moves more than 30%
And the store has changed item 1001 to 190.00 at its tills
When item 1001 of store 12 changes to 200.00 and the prices are delivered
Then item 1001 waits for approval on "tills", because its "price moves from 100.00 to 200.00, more than 30%"
And the hold says 100.00 is the last value sent
```

### Requirement: The flow's designer writes a precondition
The system SHALL hold each change for which the flow's own code says a person must approve it. An operator's change to a precondition lapses with it, once a new version of the flow no longer has that precondition.

#### Scenario: Clearance items wait

```gherkin
Given the developer's test gives the flow "price-sync" item 1001 at 100.00 and the clearance item 1002 at 20.00 from memory, sent to the destination "tills"
And the route "tills" says clearance items need approval
When the test runs the flow
Then "tills" received item 1001 only
And item 1002 waits for approval on "tills"
```

#### Scenario: The operator switches a precondition off

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow says clearance items need approval
And the tills hold 200 items of store 12, the clearance item 1001 among them at 100.00
And the operator has switched that rule off
When item 1001 of store 12 changes to 90.00 and the prices are delivered
Then the tills have item 1001 at 90.00
```

#### Scenario: A new version of the flow drops its precondition

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow says clearance items need approval
And the tills hold 200 items of store 12, the clearance item 1001 among them at 100.00
And the operator has set that rule to hold the whole department
And a new version of the flow no longer has it
When item 1001 of store 12 changes to 90.00 and the prices are delivered
Then the tills have item 1001 at 90.00
And the settings of "tills" say the operator's change no longer applies
```

### Requirement: The operator changes what waits and goes back to the flow's own
The system SHALL let an operator change a route's approval in one environment, with no new version of the flow, and clear that change so the flow's own applies again.

#### Scenario: A stricter limit for one environment

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow holds a price that moves more than 30%
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the operator has set that limit to 20%
When item 1001 of store 12 changes to 125.00 and the prices are delivered
Then item 1001 waits for approval on "tills", because its "price moves from 100.00 to 125.00, more than 20%"
And the settings of "tills" show 20% as the operator's and 30% as the flow's
```

#### Scenario: Back to the flow's own limit

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow holds a price that moves more than 30%
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the operator has set that limit to 20%, then cleared it
When item 1001 of store 12 changes to 125.00 and the prices are delivered
Then the tills have item 1001 at 125.00
```

### Requirement: A required rule can only be made stricter
The system SHALL refuse an operator's change that loosens a rule the flow's designer marked required or switches it off, and apply that rule in every mode. A mass delete and a precondition can be required too.

#### Scenario: Loosening a required rule is refused

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow requires approval for a price below 1.00
When the operator sets that limit to 0.50
Then the change is refused, because the flow requires at least 1.00
```

#### Scenario: A required rule applies with no approval

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow requires approval for a price below 1.00
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the operator has set "tills" to no approval
When item 1001 of store 12 changes to 0.00 and the prices are delivered
Then item 1001 waits for approval on "tills", because its "price is 0.00, below 1.00"
```

#### Scenario: A new version of the flow asks for more than the operator did

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose flow requires approval for a price below 1.00
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the operator has set that limit to 2.00
And a new version of the flow requires approval for a price below 5.00
When item 1001 of store 12 changes to 3.00 and the prices are delivered
Then item 1001 waits for approval on "tills", because its "price is 3.00, below 5.00"
```

### Requirement: No approval lets everything go
The system SHALL send every change of a route set to no approval, a mass delete included, unless a required rule holds it.

#### Scenario: A store closes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the operator has set "tills" to no approval
When every item of store 12 is deleted at the source and the prices are delivered
Then the tills have no items of store 12
```

### Requirement: Every record waits
The system SHALL hold each change on its own when a route asks for every record to be approved.

#### Scenario: Each price waits for its own decision

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 and item 1002 among them at 100.00
And the operator has set "tills" to approve every record
When items 1001 and 1002 of store 12 change to 110.00 and the prices are delivered
And an approver approves item 1001 only, and the prices are delivered
Then the tills have item 1001 at 110.00
And item 1002 still waits for approval on "tills"
```

### Requirement: Every delivery waits
The system SHALL hold each delivery of a route that asks for every delivery to be approved until an approver decides it; other slices of that route go on meanwhile.

#### Scenario: An approved delivery goes

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse", which needs approval
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and delivered to the warehouse
When an approver approves the hold on version 1, saying "checked the totals", and the user delivers to the warehouse
Then the delivery of version 1 is applied
```

#### Scenario: A rejected delivery is skipped

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse", which needs approval
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and delivered to the warehouse
When an approver rejects the hold on version 1, saying "wrong prices"
Then the delivery of version 1 is skipped, saying "wrong prices"
```

### Requirement: A group is decided as a whole
The system SHALL hold every change of a route that asks for approval by group, one hold per group. A group is a slice, or a value of a field, such as a department.

#### Scenario: One hold per store

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold item 1001 of store 12 and item 2001 of store 14, each at 100.00
And the operator has set "tills" to approve by slice
When items 1001 and 2001 change to 110.00 and the prices are delivered
And an approver approves the hold of store 12, and the prices are delivered
Then the tills have item 1001 at 110.00
And item 2001 still waits for approval on "tills"
```

#### Scenario: The dairy prices are approved and the bakery's wait

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold the dairy item 1001 and the bakery item 1002 of store 12, each at 100.00
And the operator has set "tills" to approve by department
When items 1001 and 1002 of store 12 change to 110.00 and the prices are delivered
And an approver approves the hold of the department "dairy", and the prices are delivered
Then the tills have item 1001 at 110.00
And item 1002 still waits for approval on "tills"
```

### Requirement: Watching a rule before it holds anything
The system SHALL send every change of a route that only watches, and count the changes each rule would have held. A rule the designer marked required still holds.

#### Scenario: Seeing what a limit would have held

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the route "tills" only watches for a price that moves more than 30%
When item 1001 of store 12 changes to 200.00 and the prices are delivered
Then the tills have item 1001 at 200.00
And the delivery says 1 change would have waited
```

### Requirement: Only what follows a waiting change waits behind it
The system SHALL keep every later change of a waiting record behind it, and every later change of a waiting group, slice or delivery behind that, and send all the others.

#### Scenario: Another item's price goes while deletes wait

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And the deletes of 40 other items of store 12 wait for approval on "tills"
When item 1001 of store 12 changes to 110.00 and the prices are delivered
Then the tills have item 1001 at 110.00
And 40 deletes still wait for approval on "tills"
```

#### Scenario: A newer price of the same item waits its turn

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold item 1001 of store 12 at 100.00
And the route "tills" holds a price that moves more than 30%
And item 1001 waits for approval at 200.00
When item 1001 of store 12 changes to 120.00 and the prices are delivered
Then the tills still have item 1001 at 100.00
And item 1001 still waits for approval at 200.00, with 1 later change behind it
```

#### Scenario: A newer change in a waiting department waits its turn

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the operator has set "tills" to approve by department
And the changes of the department "dairy" wait for approval on "tills"
When another item of "dairy" changes to 110.00 and the prices are delivered
Then that item still has its earlier price at the tills
And the hold of "dairy" has 1 later change behind it
```

### Requirement: What waited behind goes next, in order
The system SHALL send what was approved first, and then judge the newest change behind it like any other; older ones behind it are recorded as replaced. After a rejection, the newest change behind is judged at once.

#### Scenario: The approved price goes first, then the newer one

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the route "tills" holds a price that moves more than 30%
And item 1001 of store 12 waits for approval at 200.00, with a later change to 210.00 behind it
When an approver approves the change to 200.00 and the prices are delivered
Then the tills received item 1001 at 200.00 and then at 210.00
And nothing waits for approval on "tills"
```

#### Scenario: A mistyped price is rejected and its correction goes

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold item 1001 of store 12 at 100.00
And the route "tills" holds a price that moves more than 30%
And item 1001 waits for approval at 200.00, with later changes to 130.00 and then to 120.00 behind it
When an approver rejects the change to 200.00, saying "mistyped", and the prices are delivered
Then the tills have item 1001 at 120.00
And the tills never received item 1001 at 200.00 or at 130.00
```

### Requirement: Approving sends exactly what was shown
The system SHALL send an approved change as the approver was shown it, even when what it was made from has changed since.

#### Scenario: The currency rate moved after the change was held

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", which turns each price into euros at the day's rate
And item 1001 waits for approval at 200.00 euros
And the day's rate has changed since
When an approver approves it and the prices are delivered
Then the tills have item 1001 at 200.00 euros
```

#### Scenario: Both lines of one order

```gherkin
Given a dataset of orders delivered to the route "ledger", which sends each order as one line per item
And the lines "1001 pen" and "1001 ink" wait for approval on "ledger"
When an approver approves them and the orders are delivered
Then "ledger" has the lines "1001 pen" and "1001 ink"
```

### Requirement: Approved changes go in their original order
The system SHALL send the changes approved together in the order they would have gone without waiting.

#### Scenario: Three held prices approved at once

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And items 1003, 1001 and 1002 of store 12 changed in that order, and wait for approval
When an approver approves them all and the prices are delivered
Then the tills received items 1003, 1001 and 1002 in that order
```

### Requirement: An approval holds only for the value that was seen
The system SHALL ask again, showing the new value, when the destination's own value has changed since the approver saw it, wherever the hub can read it.

#### Scenario: The store changed the price while the approval was on its way

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose values the hub can read
And item 1001 of store 12 waits for approval, at 100.00 now and at 200.00 if approved
And the store has changed item 1001 to 150.00 at its tills
When an approver approves it and the prices are delivered
Then the tills still have item 1001 at 150.00
And item 1001 waits for approval on "tills" again, at 150.00 now and at 200.00 if approved
```

#### Scenario: The tills already have the new price

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills", whose values the hub can read
And item 1001 of store 12 waits for approval, at 100.00 now and at 200.00 if approved
And the store has changed item 1001 to 200.00 at its tills
When an approver approves it and the prices are delivered
Then nothing is sent for item 1001
And nothing waits for approval on "tills"
```

### Requirement: Rejecting leaves the destination as it was
The system SHALL never send a rejected change, and keep a rejected record set aside with the approver's reason. A record set aside is kept apart until someone sends it again or dismisses it.

#### Scenario: A mistaken mass delete is rejected

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And 40 deletes of store 12 wait for approval on "tills"
When an approver rejects them, saying "wrong flag in the price list"
Then the tills still have 200 items of store 12
And 40 records of "tills" are set aside, saying "wrong flag in the price list"
```

#### Scenario: Sending a rejected record again asks again

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And an approver has rejected the delete of item 1001 of store 12
When an operator sends that record again and the prices are delivered
Then the delete of item 1001 waits for approval on "tills"
```

### Requirement: A hold waits until someone decides
The system SHALL never approve a hold because nobody answered, and mark it as waiting too long once it passes the route's limit, a day unless set.

#### Scenario: A hold over the weekend

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
And the tills hold 200 items of store 12, item 1001 among them at 100.00
And 40 deletes of store 12 wait for approval on "tills"
When 3 days pass
Then the tills still have 200 items of store 12
And the hold is marked as waiting too long
```

### Requirement: A reason where it matters
The system SHALL ask an approver for a reason to reject, to approve a delete or a mass delete, and to approve anything in a protected environment, one where every change needs a reason.

#### Scenario Outline: When an approver has to say why

```gherkin
Given <waiting> waits for approval on "tills" in <environment>
When an approver <decides> it without a reason
Then the decision is <answer>

Examples:
  | waiting           | environment             | decides  | answer                          |
  | a price change    | "staging"               | approves | taken                           |
  | a price change    | "staging"               | rejects  | refused, asking for a reason    |
  | a delete          | "staging"               | approves | refused, asking for a reason    |
  | a price change    | the protected "production" | approves | refused, asking for a reason |
```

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
Then two changes wait for approval on "tills": item 1001, because its "price moves from 100.00 to 200.00, more than 50%", and item 1003, because it "would be deleted"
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
