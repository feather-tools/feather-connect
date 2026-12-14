# Connections

## ADDED Requirements

### Requirement: The Connections pages are an operator's
The system SHALL show the Connections pages only to an operator or an administrator; a viewer who opens one is refused.

#### Scenario: A viewer is refused the Connections page

```gherkin
Given "shop-flows 1.0" has been recorded
And a viewer is signed in to the dashboard
When the viewer opens the Connections page
Then the page is refused
```

### Requirement: The Connections page lists every connection the code names
The system SHALL list, on the Connections page, every connection the recorded code names, with what uses it, how many of its settings and secrets are set, and its last test.

#### Scenario: The operator sees erp-prices in the list

```gherkin
Given "shop-flows 1.0" has been recorded, its dataset "shop-flows.prices" reading through the connection "erp-prices"
And an operator is signed in to the dashboard
When the operator opens the Connections page
Then it lists "erp-prices", used by "shop-flows.prices", with 1 of 2 settings set, 0 of 1 secrets set, and no test yet
```

### Requirement: A connection's page shows each value in force and its source
The system SHALL show, on a connection's page, each setting's value in force with its source (`code`, or `operator: <who>, <when>`) and each secret only as Set or Not set, with who changed it and when.

#### Scenario: The code's base address and an unset key

```gherkin
Given "shop-flows 1.0" has been recorded, its code giving the connection "erp-prices" the base address "https://erp.example.test/api"
And an operator is signed in to the dashboard
When the operator opens the page of the connection "erp-prices"
Then it shows the base address "https://erp.example.test/api" from "code"
And it shows the secret "erp-api-key" as "Not set"
```

### Requirement: An operator edits and clears a setting on the page, with a reason
The system SHALL let an operator edit a setting's value, or clear the operator's value so the code's is in force again, on the connection's page; each change needs a reason and is audited with the old and new values.

#### Scenario: Editing the base address shows the operator as its source

```gherkin
Given "shop-flows 1.0" has been recorded, its code giving the connection "erp-prices" the base address "https://erp.example.test/api"
And an operator is signed in to the dashboard
When the operator edits the base address of "erp-prices" on its page to "https://erp-test.example.test/api", giving the reason "point the trial at the test system"
Then the page shows the base address "https://erp-test.example.test/api" from the operator, with who and when
And the audit log records the base address of "erp-prices" changed from no operator value to "https://erp-test.example.test/api", with the reason "point the trial at the test system"
```

#### Scenario: Clearing brings back the code's base address

```gherkin
Given "shop-flows 1.0" has been recorded, its code giving the connection "erp-prices" the base address "https://erp.example.test/api"
And the operator has set the base address of "erp-prices" to "https://erp-test.example.test/api"
And an operator is signed in to the dashboard
When the operator clears the base address of "erp-prices" on its page, giving the reason "the trial is over"
Then the page shows the base address "https://erp.example.test/api" from "code"
```

#### Scenario: An edit without a reason is refused on the page

```gherkin
Given "shop-flows 1.0" has been recorded
And an operator is signed in to the dashboard
When the operator edits the base address of "erp-prices" on its page to "https://erp-test.example.test/api", giving no reason
Then the page says every change to a connection needs a reason
And the page shows the base address "https://erp.example.test/api" from "code"
```

### Requirement: An operator sets or replaces a secret on the page, never seeing it
The system SHALL let an operator set or replace a secret on the connection's page, with a reason, and afterwards show only that it is set, who set it and when; no page, page source, log line or audit record holds its value.

#### Scenario: Setting the API key on the page

```gherkin
Given "shop-flows 1.0" has been recorded, the connection "erp-prices" needing the secret "erp-api-key"
And an operator is signed in to the dashboard
When the operator sets the secret "erp-api-key" of "erp-prices" on its page to "k3y-0f-the-trial", giving the reason "the trial's key"
Then the page shows the secret "erp-api-key" as "Set", with who set it and when
And no page source, log line or audit record holds "k3y-0f-the-trial"
```

### Requirement: The page and the command show the same values
The system SHALL show on the page a change made with the command line, and in the command a change made on the page.

#### Scenario: A change by command shows on the page

```gherkin
Given "shop-flows 1.0" has been recorded
And the operator has set the base address of "erp-prices" to "https://erp-test.example.test/api"
And an operator is signed in to the dashboard
When the operator opens the page of the connection "erp-prices"
Then the page shows the base address "https://erp-test.example.test/api" from the operator, with who and when
```

#### Scenario: A change on the page shows in the command

```gherkin
Given "shop-flows 1.0" has been recorded
And an operator is signed in to the dashboard
When the operator edits the base address of "erp-prices" on its page to "https://erp-test.example.test/api", giving the reason "point the trial at the test system"
Then the connection "erp-prices" shows the base address "https://erp-test.example.test/api", from the operator, with who changed it and when
```

### Requirement: A page's change made since it was read is refused
The system SHALL refuse a save from a page that read an older version of the value, saying someone else changed it, and show the value in force.

#### Scenario: The second of two operators' pages is refused

```gherkin
Given "shop-flows 1.0" has been recorded
And two operators have the page of the connection "erp-prices" open
And the first saves the base address "https://erp-test.example.test/api", giving the reason "the test system"
When the second saves the base address "https://erp-other.example.test/api", giving the reason "the other system"
Then the second's page says someone else changed the base address since it was read
And the page shows the base address "https://erp-test.example.test/api" from the operator, with who and when
```

#### Scenario: A double click on Save sends one change

```gherkin
Given "shop-flows 1.0" has been recorded
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks Save on an edit of the base address of "erp-prices", giving the reason "the test system"
Then the server receives one change
And the base address of "erp-prices" is at version 1
```
