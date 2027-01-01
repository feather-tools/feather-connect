# Server Commands

## Purpose
A developer, an operator, CI or an AI agent reaches a server from the command line on any
machine, without signing in to the dashboard and without the database's address. An
environment is one server with its own database, such as staging or production; the command
line knows each by a name the user gives it. A token is a long secret an administrator makes for
one environment and belongs to one of its users: it carries a role (viewer or operator,
with the same rights as a user of that role; administration is done on the server's
machine or by a signed-in administrator on the dashboard, never with a token, ADR 0050), and never acts above its user and, when needed, the right to see personal data. Every server
command takes the environment's name, sends the token, and answers as text or in the same form
a program reads from the project commands. In a protected environment, such as production,
every change needs a reason, the same rule as for operator settings. Covers R1.5 (in part),
R1.10 and R10.4.

## Requirements

### Requirement: An administrator gives out tokens
The system SHALL let an administrator make a token for one of the environment's users, with a role and, when asked, the right to see personal data.

#### Scenario: The new token shows the environment's name

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
When the user asks for the status of "staging" with that token
Then the answer names the environment "staging"
```

### Requirement: A token never acts above its user
The system SHALL let a token do only what both its own role and its user's role allow, at each request, and refuse it while its user is disabled.

#### Scenario: A token whose user became a viewer cannot retry

```gherkin
Given the flow "shop-flows.orders-sync" on "staging" whose delivery to "crm" failed
And an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
And the administrator has made "build-bot" a viewer
When the user retries the failed delivery with that token
Then the command fails, saying retrying needs an operator
```

#### Scenario: A disabled user's token is refused

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
And the administrator has disabled "build-bot"
When the user asks for the status of "staging" with that token
Then the command fails, saying the token is not valid for "staging"
```

### Requirement: An administrator revokes a token
The system SHALL let an administrator revoke a token, which stops working at once, and record that in the audit log.

#### Scenario: A revoked token is refused

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
And the administrator has revoked the token "ci"
When the user asks for the status of "staging" with that token
Then the command fails, saying the token is not valid for "staging"
And it says to ask an administrator for a new token
And the audit log records the revocation of "ci"
```

### Requirement: An expired token is refused
The system SHALL refuse a token after its expiry, the same way as an unknown or revoked one.

#### Scenario: The token's last day has passed

```gherkin
Given an administrator made the token "ci" for the user "build-bot" with the operator role on "staging" to last 1 day, 2 days ago
When the user asks for the status of "staging" with that token
Then the command fails, saying the token is not valid for "staging"
```

### Requirement: A token is never sent unprotected
The system SHALL refuse to send a token over plain http to any machine but the user's own.

#### Scenario: A plain http address is refused before anything is sent

```gherkin
Given the environment "staging" is set to a plain http address on another machine
When the user asks for the status of "staging"
Then the command fails, saying the address must start with https
And the server receives nothing
```

### Requirement: See an environment's status
The system SHALL show an environment's name, whether it is protected, how many workers are running, and each flow with its last run.

#### Scenario: The status shows a flow's failed run

```gherkin
Given the flow "shop-flows.orders-sync" on "staging" whose last run failed
When the user asks for the status of "staging"
Then the answer shows "shop-flows.orders-sync" with its last run failed
```

### Requirement: See the latest runs
The system SHALL list an environment's latest runs, newest first, of every flow or of one, each with its failed tasks.

#### Scenario: The failed run comes first, with its failed task

```gherkin
Given the flow "shop-flows.orders-sync" on "staging" whose last run failed in its read task
When the user lists the runs of "shop-flows.orders-sync" on "staging"
Then the answer shows the failed run first, with its failed read task
```

### Requirement: Retry a failed delivery
The system SHALL let an operator retry a failed delivery task, which is queued to run again; a failed run itself is final and starts again as a new run.

#### Scenario: The task shows as queued again

```gherkin
Given the flow "shop-flows.orders-sync" on "staging" whose delivery to "crm" failed
And the user has an operator's token for "staging"
When the user retries the failed delivery
Then the answer says the delivery is queued to run again
```

### Requirement: A command beyond the token's role is refused and recorded
The system SHALL refuse a command the token's role does not allow, name the role it needs, and record the refusal in the audit log.

#### Scenario: A viewer's token cannot retry

```gherkin
Given the flow "shop-flows.orders-sync" on "staging" whose delivery to "crm" failed
And the user has a viewer's token for "staging"
When the user retries the failed delivery
Then the command fails, saying retrying needs an operator
And the audit log records the refusal
```

### Requirement: A change in a protected environment needs a reason
The system SHALL refuse a change made by a server command in a protected environment without a reason, and keep the reason on the change's audit record.

#### Scenario: "production" asks for a reason

```gherkin
Given the flow "shop-flows.orders-sync" on the protected environment "production" whose delivery to "crm" failed
And the user has an operator's token for "production"
When the user retries the failed delivery without a reason
Then the command fails, saying "production" needs a reason for every change
```

#### Scenario: The audit log keeps the reason

```gherkin
Given the flow "shop-flows.orders-sync" on the protected environment "production" whose delivery to "crm" failed
And the user has an operator's token for "production"
When the user retries the failed delivery, giving the reason "the shop's server is back"
Then the audit log records the retry with the reason "the shop's server is back"
```

### Requirement: A setting with no value anywhere is found
The system SHALL check a project against an environment as well as offline, reporting each setting with no value in the code or the environment.

#### Scenario: A value set on the environment passes

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And its connector needs the setting "region", with no value in the code
And an earlier version of "shop-flows" is on "staging", where an operator has set "region" to "eu"
When the developer checks the project against "staging"
Then the check passes with no finding
```

#### Scenario: A value set nowhere fails

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And its connector needs the setting "region", with no value in the code
When the developer checks the project against "staging"
Then the check fails, saying "region" has no value on "staging"
```

### Requirement: A program reads every server command's answer
The system SHALL give every server command's answer in the project commands' readable form and exit codes.

#### Scenario: A program reads the environment's name

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
When a program asks for the status of "staging" with that token
Then the answer names the environment "staging"
And the exit code says the command was fine
```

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

### Requirement: A token that may only publish
The system SHALL let an administrator make, for a user who may publish, a token that may publish package versions and do nothing else, so a CI secret that leaks can't change what runs or read any data.

#### Scenario: A publishing token is refused everything else

```gherkin
Given an administrator has made the publishing token "ci-publish" for the user "build-bot" on "staging"
When the user asks for the latest runs of "staging" with that token
Then the command fails, saying the token may only publish
```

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

### Requirement: An approver lists the holds a page at a time
The system SHALL list an environment's holds from the command line a page at a time, those that wait first, oldest on top, and say where the next page starts.

#### Scenario: Thirty holds on two pages

```gherkin
Given 30 holds wait on "staging"
And an administrator has made the token "lead" for the approver "dana" with the operator role and the right to decide holds on "staging"
When a program lists the holds of "staging" with that token, then the next page
Then the first answer gives the 25 oldest holds and where the next page starts
And the second answer gives the other 5, and no next page
```
