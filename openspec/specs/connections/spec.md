# Connections

## Purpose
A connection is the way a flow reaches one outside system, such as an ERP or a store's till
system, under a name the code gives it, for example erp-prices. The code says which settings a
connection needs, such as a base address, a client id and an API key, and may give a setting a
default; it never holds a secret's value. On the server, an operator sets the values for the
environment the server runs as, tests the connection, and the work that uses it gets those values
when it runs. A secret, such as an API key, can be set or replaced but is never shown again.
Covers R1.9 (for connections), R8.5, R8.6 (the command line), R10.3 (for connections).

## Requirements

### Requirement: See every connection the code names
The system SHALL list every connection the recorded code uses, with what uses it, how many of its settings and secrets have a value, and how its last test went.

#### Scenario: The list shows a connection with a secret not set yet

```gherkin
Given "shop-flows 1.0" has been recorded, its dataset "shop-flows.prices" reading through the connection "erp-prices"
When the operator lists the connections
Then the list shows "erp-prices", used by "shop-flows.prices", with 1 of 2 settings set, 0 of 1 secrets set, and no test yet
```

### Requirement: Each setting shows its value in force and where it comes from
The system SHALL show, for each setting of a connection, the value in force and where it comes from: the code, or an operator with who changed it and when. A setting neither gives is shown as not set.

#### Scenario: The code's base address is in force and the client id is not set

```gherkin
Given "shop-flows 1.0" has been recorded, its code giving the connection "erp-prices" the base address "https://erp.example.test/api" and no client id
When the operator looks at the connection "erp-prices"
Then it shows the base address "https://erp.example.test/api", from the code
And it shows the client id as not set
```

### Requirement: An operator's value overrides the code's until cleared
The system SHALL use an operator's value of a connection's setting instead of the code's, and bring the code's value back when the operator clears it.

#### Scenario: The operator's base address is in force

```gherkin
Given "shop-flows 1.0" has been recorded, its code giving the connection "erp-prices" the base address "https://erp.example.test/api"
When the operator sets the base address of "erp-prices" to "https://erp-test.example.test/api", giving the reason "point the trial at the test system"
Then the connection "erp-prices" shows the base address "https://erp-test.example.test/api", from the operator, with who changed it and when
```

#### Scenario: Clearing the operator's base address brings back the code's

```gherkin
Given "shop-flows 1.0" has been recorded, its code giving the connection "erp-prices" the base address "https://erp.example.test/api"
And the operator has set the base address of "erp-prices" to "https://erp-test.example.test/api"
When the operator clears the base address of "erp-prices", giving the reason "the trial is over"
Then the connection "erp-prices" shows the base address "https://erp.example.test/api", from the code
```

### Requirement: A setting takes only a value of its kind
The system SHALL refuse a value that is not of the setting's kind, or a setting the connection does not have, saying what is expected.

#### Scenario: A batch size in words is refused

```gherkin
Given "shop-flows 1.0" has been recorded, the connection "erp-prices" having a batch size, a whole number
When the operator sets the batch size of "erp-prices" to "many", giving the reason "bigger batches"
Then the change is refused, saying the batch size is a whole number
```

### Requirement: A secret is set or replaced, never shown
The system SHALL let an operator set or replace a connection's secret, and afterwards show only that it is set, who set it and when; no output, log line or audit record ever holds its value.

#### Scenario: The API key shows as set, never its value

```gherkin
Given "shop-flows 1.0" has been recorded, the connection "erp-prices" needing the secret "erp-api-key"
When the operator sets the secret "erp-api-key" of "erp-prices" to "k3y-0f-the-trial", giving the reason "the trial's key"
Then the connection "erp-prices" shows the secret "erp-api-key" as set, with who set it and when
And no output, log line or audit record holds "k3y-0f-the-trial"
```

#### Scenario: Replacing the API key shows the new change

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices"
When the operator sets the secret "erp-api-key" of "erp-prices" to "n3w-key-0f-the-trial", giving the reason "the key was rotated"
Then the connection "erp-prices" shows the secret "erp-api-key" as set, at the time of the second change
```

### Requirement: A secret is stored encrypted
The system SHALL store a secret only encrypted, with a key kept outside the database, and refuse to set one when the server has no such key.

#### Scenario: The database never holds the API key in plain

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" to "k3y-0f-the-trial"
When someone reads every table of the database
Then "k3y-0f-the-trial" is found nowhere
```

#### Scenario: Without the key a secret is refused

```gherkin
Given the server has no key to encrypt secrets with
When the operator sets the secret "erp-api-key" of "erp-prices", giving the reason "the trial's key"
Then the change is refused, saying to give the server a key for secrets first
```

### Requirement: Every change gives a reason and is audited
The system SHALL refuse a change to a connection that gives no reason, and record every change and every refusal in the audit log, with who, when and the reason; a setting's old and new value, a secret only as changed.

#### Scenario: The audit log has the change with its reason

```gherkin
Given "shop-flows 1.0" has been recorded
When the operator sets the base address of "erp-prices" to "https://erp-test.example.test/api", giving the reason "point the trial at the test system"
Then the audit log records the base address of "erp-prices" changed from no operator value to "https://erp-test.example.test/api", with the reason "point the trial at the test system"
```

#### Scenario: A change without a reason is refused

```gherkin
Given "shop-flows 1.0" has been recorded
When the operator sets the base address of "erp-prices" to "https://erp-test.example.test/api", giving no reason
Then the change is refused, saying every change to a connection needs a reason
And the audit log records the refusal
```

### Requirement: A change made since it was read is refused
The system SHALL refuse a change that says which version of a value it read when that value has changed since, saying someone else changed it.

#### Scenario: The second of two operators is refused

```gherkin
Given two operators have read the base address of "erp-prices" at the same version
And the first has set it to "https://erp-test.example.test/api"
When the second sets it to "https://erp-other.example.test/api", at the version read
Then the change is refused, saying someone else changed the base address since it was read
And the connection "erp-prices" shows the base address "https://erp-test.example.test/api"
```

### Requirement: Test a connection
The system SHALL test a connection with the values stored for it, say whether it worked or why not, and show the last test's outcome and time with the connection.

#### Scenario: A test with the right key works

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" to the key the ERP accepts
When the operator tests the connection "erp-prices"
Then the test says OK
And the connection "erp-prices" shows its last test as OK, with its time
```

#### Scenario: A test with a wrong key says why it failed

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" to a key the ERP refuses
When the operator tests the connection "erp-prices"
Then the test fails, saying the ERP refused the key
And the connection "erp-prices" shows its last test as failed, with the reason and its time
```

### Requirement: The work that uses a connection gets its values
The system SHALL give the work that runs through a connection the values in force of its settings and its secrets, and only that work, with every secret masked in what the work logs. For a connection made by a connector package, a stream's work gets only the read side's values and an operation's work only the write side's. For a side that signs in with OAuth2, the work gets the current access token in place of the sign-in's secrets, which it never holds. For a side whose kind of sign-in an operator chose, the hub sends the sign-in with each call, and the package's code is never given it.

#### Scenario: A read uses the operator's base address and the API key, masked in its log

```gherkin
Given the operator has set the base address of "erp-prices" to "https://erp-test.example.test/api" and its secret "erp-api-key" to "k3y-0f-the-trial"
When a run of the flow that reads "shop-flows.prices" ends
Then the read used the base address "https://erp-test.example.test/api" and the key "k3y-0f-the-trial"
And the run's log shows the key only masked
```

#### Scenario: The invoices read never holds the write side's key

```gherkin
Given the operator has set the read side's "api-key" of "shop-till" to "r34d-k3y" and the write side's to "wr1te-k3y"
When a run of the flow that reads "shop-flows.invoices" ends
Then the read used the key "r34d-k3y"
And the read was never given "wr1te-k3y"
```

#### Scenario: The invoices read never holds the refresh token

```gherkin
Given the operator has set the read side of "shop-pos" with the client details and refresh token POS 1 accepts
When a run of the flow that reads the invoices of "shop-pos" ends
Then the read held an access token from POS 1
And the read was never given the client secret or the refresh token
And the run's log never shows the access token
```

#### Scenario: The orders read never holds the shop's key

```gherkin
Given the operator has chosen an API key for the read side of "shop-api"
When a run of the flow that reads the orders ends
Then the shop's API got the key with each call
And the settings the read was given hold no key
```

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

### Requirement: Test a connection from its page
The system SHALL let an operator test a connection from its page: a worker hosting a package version that uses the connection runs the test, and the page shows "Testing…" until the outcome, then OK or the reason it failed, and when. With no live worker hosting such a package, the page says so at once and queues nothing; a second press while a test is open sends no second test.

#### Scenario: The page's test with the right key says OK

```gherkin
Given "shop-flows 1.0" has been recorded, the connection "erp-prices" needing the secret "erp-api-key"
And the operator has set the secret "erp-api-key" of "erp-prices" to the ERP's key
And a worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard
When the operator presses Test connection on the page of "erp-prices"
Then the page shows "Testing…"
And the page then shows the last test as OK, with its time
```

#### Scenario: The page's test with a wrong key says why it failed

```gherkin
Given "shop-flows 1.0" has been recorded, the connection "erp-prices" needing the secret "erp-api-key"
And the operator has set the secret "erp-api-key" of "erp-prices" to "not-the-erp-key"
And a worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard
When the operator presses Test connection on the page of "erp-prices"
Then the page then shows the last test as failed, saying the ERP refused the key, with its time
```

#### Scenario: With no worker hosting the package the page says so

```gherkin
Given "shop-flows 1.0" has been recorded
And no worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard
When the operator presses Test connection on the page of "erp-prices"
Then the page says no running worker hosts a package that uses "erp-prices"
And no test is queued
```

#### Scenario: A double click on Test connection sends one test

```gherkin
Given "shop-flows 1.0" has been recorded
And a worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks Test connection on the page of "erp-prices"
Then one test of "erp-prices" is queued
```

### Requirement: A connection's read and write sides are set apart
The system SHALL keep a package's connection's settings and secrets for its read side and its write side apart, so setting one side never sets the other, and the list counts what is set on both sides together.

#### Scenario: Only the write side's key shows as set

```gherkin
Given "shop-flows 1.0" has been recorded, reading the stream "invoices" and writing the operation "prices" of the till connector package through the connection "shop-till"
When the operator sets the write side's secret "api-key" of "shop-till", giving the reason "the till's price user"
Then the connection "shop-till" shows the write side's "api-key" as set
And it shows the read side's "api-key" as not set
And the list of connections shows "shop-till" with 1 of 2 secrets set
```

### Requirement: A side that isn't set stops the call before it is made
The system SHALL fail a call that needs a side with no values before calling the other system, saying "read not configured" or "write not configured" and which connection to set.

#### Scenario: Prices wait for the write side

```gherkin
Given only the read side of "shop-till" has been set
When a run of the flow that sends prices through the operation "prices" delivers them
Then the delivery fails with "write not configured", naming the connection "shop-till"
And the till system was not called
```

### Requirement: The self-check says how each side, stream and operation went
The system SHALL report, when a package's connection is tested, a line for each side, each stream and each operation, and show those lines with the connection's last test.

#### Scenario: Every line is OK and no price changed

```gherkin
Given both sides of "shop-till" have been set with keys the till accepts
When the operator tests the connection "shop-till"
Then the test says OK, with a line each: the read side signed in, the write side signed in, the stream "invoices" read, the operation "prices" checked without writing
And the till system holds the same prices as before
```

#### Scenario: A connection with only its read side set tests its reads

```gherkin
Given only the read side of "shop-till" has been set, with a key the till accepts
When the operator tests the connection "shop-till"
Then the test says OK, with the read side signed in, the stream "invoices" read, and the write side not configured
```

#### Scenario: An operation that can't try a harmless write is only signed in

```gherkin
Given both sides of "shop-till" have been set, and the operation "stock" has no write that changes nothing
When the operator tests the connection "shop-till"
Then the line for the operation "stock" says it was not tried, because it can't be checked without writing
```

### Requirement: The self-check warns when both sides share credentials
The system SHALL warn, when a package's connection is tested, that writes are not separated from reads if both sides use the same credentials. For sides that sign in with OAuth2, the same client id on both sides is the same credentials, except for a package whose write side signs in with the read side's client unless given its own.

#### Scenario: Both sides set with one key

```gherkin
Given both sides of "shop-till" have been set with the same key
When the operator tests the connection "shop-till"
Then the test says OK with a warning that writes are not separated from reads
```

#### Scenario: Both sides sign in with one client id

```gherkin
Given both sides of "shop-pos" have been set with the same client id, each with its own refresh token POS 1 accepts
When the operator tests the connection "shop-pos"
Then the test says OK with a warning that writes are not separated from reads
```

#### Scenario: One client by the package's choice draws no warning

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with ERP 1's addresses only
When the operator tests the connection "shop-erp"
Then the test says OK on both sides, with no warning that writes are not separated from reads
```

### Requirement: A webhook's secret is one of its connection's secrets
The system SHALL list the secret a dataset's webhook is signed with among the secrets of that dataset's connection, so the operator sets it there like any other secret.

#### Scenario: The list counts the webhook's secret

```gherkin
Given "shop-flows 1.0" has been recorded, its dataset "shop-flows.orders" sent by a webhook through the connection "shop-orders"
When the operator lists the connections
Then the list shows "shop-orders", used by "shop-flows.orders", with 0 of 1 secrets set
```
