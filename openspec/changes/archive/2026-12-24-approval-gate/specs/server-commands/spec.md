# Server Commands

## ADDED Requirements

### Requirement: An approver sees what a hold would change
The system SHALL show an approver each waiting change of a hold with what the destination has, what would be sent and why it waits. An approver who may not see personal data sees the record's key and the kind of rule, not the values.

#### Scenario: The approver looks before deciding

```gherkin
Given item 1001 waits for approval on the route "tills" of "staging", its price moving from 100.00 to 200.00
And an administrator has made the token "lead" for the approver "dana", who may see personal data, with the right to decide holds on "staging"
When the user looks at that hold with that token
Then the user sees item 1001 at 100.00 now and at 200.00 if approved, held because its price moves more than 30%
```

#### Scenario: An approver who may not see personal data

```gherkin
Given item 1001 waits for approval on the route "tills" of "staging", its price moving from 100.00 to 200.00
And an administrator has made the token "lead" for the approver "dana", who may not see personal data, with the right to decide holds on "staging"
When the user looks at that hold with that token
Then the user sees that item 1001 waits because its price moves more than 30%
And the user sees neither price
```

### Requirement: An approver sees how much a hold holds
The system SHALL show, on every page of a hold and in the confirmation of its decision, how many changes the hold holds in all, how many of them are new, updates and deletes, and how many pages it has, and SHALL record the same totals with the decision, since an approver may approve every page without opening each.

#### Scenario: A hold of two pages is approved from its first

```gherkin
Given a hold on the route "tills" of "staging" with 150 price changes, 40 new items and 20 deletes
And an administrator has made the token "lead" for the approver "dana" with the operator role and the right to decide holds on "staging"
When the user looks at that hold with that token, and approves it as shown, saying "checked the totals"
Then the user sees 200 changes on the first of 2 pages, of 210 in all: 40 new, 150 updates and 20 deletes
And the user is told 210 changes were approved: 40 new, 150 updates and 20 deletes
And the audit record of the approval says 210 changes: 40 new, 150 updates and 20 deletes
```

### Requirement: An approver decides part of a hold
The system SHALL let an approver approve or reject the changes of a hold that one rule held, or named records, and leave the others waiting.

#### Scenario: The price changes go and the deletes stay

```gherkin
Given a hold on the route "tills" of "staging" with 3 price changes and 2 deletes
And an administrator has made the token "lead" for the approver "dana" with the operator role and the right to decide holds on "staging"
When the user approves the hold's price changes with that token
Then the 3 price changes are approved by "dana"
And the 2 deletes still wait
```

## MODIFIED Requirements

### Requirement: An approver decides holds from the command line
The system SHALL let a token carrying the right to decide holds, given to a user who may decide them, list an environment's holds and approve or reject one; any other token is refused.

#### Scenario: An approver's token approves a held delivery

```gherkin
Given a dataset of orders on "staging", delivered to the route "warehouse", which needs approval
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and delivered to the warehouse
And an administrator has made the token "lead" for the approver "dana" with the operator role and the right to decide holds on "staging"
When the user lists the holds of "staging" with that token, and approves the hold on version 1, saying "checked the totals"
Then the hold on version 1 is approved by "dana", saying "checked the totals"
```

#### Scenario: An approver's token rejects a held delivery

```gherkin
Given a dataset of orders on "staging", delivered to the route "warehouse", which needs approval
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and delivered to the warehouse
And an administrator has made the token "lead" for the approver "dana" with the operator role and the right to decide holds on "staging"
When the user rejects the hold on version 1 with that token, saying "wrong prices"
Then the hold on version 1 is rejected by "dana", saying "wrong prices"
```

#### Scenario: A token without the right cannot decide

```gherkin
Given a dataset of orders on "staging", delivered to the route "warehouse", which needs approval
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and delivered to the warehouse
And an administrator has made the token "ci" for the approver "dana" with the operator role on "staging"
When the user approves the hold on version 1 with that token, saying "checked the totals"
Then the command fails, saying deciding holds needs the right to decide holds
And the hold on version 1 is still waiting
```

#### Scenario: A token whose user is not an approver cannot decide

```gherkin
Given a dataset of orders on "staging", delivered to the route "warehouse", which needs approval
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and delivered to the warehouse
And an administrator has made the token "ops" for the operator "lee", who is not an approver, with the right to decide holds on "staging"
When the user approves the hold on version 1 with that token, saying "checked the totals"
Then the command fails, saying deciding holds needs the right to decide holds
```
