# Connections

## Purpose
A connection is the way a flow reaches one outside system, such as an ERP or a store's till
system, under a name the code gives it, for example erp-prices. The code says which settings a
connection needs, such as a base address, a client id and an API key, and may give a setting a
default; it never holds a secret's value. On the server, an operator sets the values for the
environment the server runs as, tests the connection, and the work that uses it gets those values
when it runs. A secret, such as an API key, can be set or replaced but is never shown again.
Covers R1.9 (for connections), R8.5, R8.6 (the command line), R10.3 (for connections).

## ADDED Requirements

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
The system SHALL give the work that runs through a connection the values in force of its settings and its secrets, and only that work, with every secret masked in what the work logs.

#### Scenario: A read uses the operator's base address and the API key, masked in its log

```gherkin
Given the operator has set the base address of "erp-prices" to "https://erp-test.example.test/api" and its secret "erp-api-key" to "k3y-0f-the-trial"
When a run of the flow that reads "shop-flows.prices" ends
Then the read used the base address "https://erp-test.example.test/api" and the key "k3y-0f-the-trial"
And the run's log shows the key only masked
```
