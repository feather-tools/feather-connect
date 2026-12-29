# simulator Specification

## Purpose
The simulator is an app of its own, apart from the product, that stands in for outside systems
(an ERP, a point-of-sale app) while flows and connectors are developed, tested and shown. Each
simulated system holds entries (the records it serves, such as a material's price) and answers
a program at its own address the way the real system does, so a connector pointed at it needs no
change. One control page, and the same controls through an API for tests, show and steer every
simulated system: its mode, its failure scenarios (ways it misbehaves on purpose, such as
refusing calls or saying too many calls were made), what it holds, what it was sent, the calls
it answered and the calls a program can make to it. Its scenarios use ERP 1, a simulated ERP
that serves materials and their prices; one of its materials is the Coffee grinder, FG-1002,
priced at 129.00 rupees.
Covers R9.3, R13.4 and R13.9 (for the simulator), R13.21 (the app) and UC-14.

## Requirements

### Requirement: Never in production
The system SHALL refuse to start with production settings, saying why and that it is for development and test environments.

#### Scenario: The simulator refuses to start in production

```gherkin
Given the settings name the production environment
When a developer starts the simulator
Then it does not start
And it says that it never runs in production, only in development and test environments
```

### Requirement: Every simulated system together on one page
The system SHALL show every simulated system it runs together on one control page, each with its address, its mode, whether it fails on purpose, and the entries it holds.

#### Scenario: The page shows ERP 1's prices

```gherkin
Given the simulator is running with ERP 1
When the user opens the control page
Then it shows ERP 1 with its address, in manual mode
And it shows ERP 1's prices, among them "FG-1002" at 129.00
```

#### Scenario: The page shows a system failing on purpose at a glance

```gherkin
Given a test has switched on failed calls, for every call of ERP 1
When the user opens the control page
Then it shows ERP 1 with 1 failure scenario on
```

### Requirement: A simulated system answers at its own address
The system SHALL answer a program at each simulated system's own address the way that system does, so a connector reaches it exactly as it reaches the real one.

#### Scenario: A program gets the same prices as the page

```gherkin
Given the simulator is running with ERP 1
When a program reads the prices at ERP 1's address
Then it gets the prices the page shows, among them "FG-1002" at 129.00
```

### Requirement: Manual mode: a person changes the entries
The system SHALL let a person add, change and delete a simulated system's entries with a form; a program reading the system sees the change at once.

#### Scenario: A price changed on the page is read by a program

```gherkin
Given the simulator is running with ERP 1
When the user changes the price of "FG-1002" to 135.00 on the control page
Then a program reading the prices at ERP 1's address gets "FG-1002" at 135.00
```

#### Scenario: A deleted material is gone for a program

```gherkin
Given the simulator is running with ERP 1
When the user deletes the material "FG-1002" on the control page
Then a program reading the materials at ERP 1's address no longer gets "FG-1002"
```

### Requirement: Automatic mode: entries change at a set interval and mix
The system SHALL, in automatic mode, add, change and delete a simulated system's entries at the interval and in the mix that were set, until it is put back in manual mode.

#### Scenario: Materials are added every second

```gherkin
Given the simulator is running with ERP 1
When a test puts ERP 1 in automatic mode, adding 2 entries of each kind every second
Then after 3 seconds a program reading the materials gets at least 4 more materials than at the start, "FG-1002" among them
```

#### Scenario: Back in manual mode, the materials stay as they are

```gherkin
Given a test has put ERP 1 in automatic mode, adding 2 entries of each kind every second
When the test puts it back in manual mode
Then a program reading the materials twice, 3 seconds apart, gets the same materials both times
```

### Requirement: The page keeps itself current
The system SHALL keep what the open control page shows current as entries change, calls are answered and entries are sent, without the user reloading it.

#### Scenario: A price changed by a test shows on the open page

```gherkin
Given the user has the control page open at ERP 1's prices
When a test changes the price of "FG-1002" to 135.00
Then within 5 seconds the open page shows "FG-1002" at 135.00, without being reloaded
```

### Requirement: Failure scenarios switched on and off
The system SHALL let each failure scenario of a simulated system be switched on, for every call or for a share of them, and off again; while one is on, the calls it applies to are answered the way the real system answers that failure, or are served faulty data.

#### Scenario: Too many calls

```gherkin
Given the simulator is running with ERP 1
When a test switches on the call limit being reached, for every call of ERP 1
Then a program reading the prices is told it made too many calls, and when it may try again
```

#### Scenario: Switched off, the calls are answered again

```gherkin
Given a test has switched on the call limit being reached, for every call of ERP 1
When the test switches it off
Then a program reading the prices gets "FG-1002" at 129.00
```

#### Scenario: Only a share of the calls fail

```gherkin
Given the simulator is running with ERP 1
When a test switches on failed calls, for half of the calls of ERP 1
Then of 40 reads of the prices by a program, some fail and some get "FG-1002" at 129.00
```

#### Scenario: The Coffee grinder's price is served twice

```gherkin
Given the simulator is running with ERP 1
When a test switches on duplicated entries, for every call of ERP 1
Then a program reading the prices gets the price of "FG-1002" twice
```

#### Scenario: The Coffee grinder's price changed a moment ago is not found alone

```gherkin
Given a test has switched on late rows (an entry changed in the last 30 seconds is held back from reads), for every call of ERP 1
And the test has then changed the price of "FG-1002" to 135.00
When a program reads the Coffee grinder's price alone
Then it is told the price is not there
And a program reading the prices does not get the price of "FG-1002"
```

### Requirement: Every failure scenario of a system set at once
The system SHALL let every failure scenario of a simulated system be switched on or off, or given one share of calls, in one step.

#### Scenario: Every failure scenario on, for a quarter of the calls

```gherkin
Given the simulator is running with ERP 1
When a test switches on every failure scenario of ERP 1, for a quarter of the calls
Then every failure scenario of ERP 1 is on, for a quarter of the calls
```

### Requirement: Flaky calls switched off and on again
The system SHALL let a person or a test switch off at once every failure a simulated system shows, keeping each failure scenario as it was set, and switch them back on as they were.

#### Scenario: Flaky calls off, the prices are read again

```gherkin
Given a test has switched on failed calls, for every call of ERP 1
When the test switches off ERP 1's flaky calls
Then a program reading the prices gets "FG-1002" at 129.00
And failed calls are still set on, for every call of ERP 1
```

#### Scenario: Flaky calls on again, the calls fail again

```gherkin
Given a test has switched on failed calls, for every call of ERP 1, and switched off its flaky calls
When the test switches ERP 1's flaky calls back on
Then a program reading the prices is told the call failed
```

### Requirement: What a simulated system was sent
The system SHALL keep the entries a program sent to a simulated system and show them on the control page and to a test, so they can be compared with what another simulated system holds.

#### Scenario: The page shows the item it was sent

```gherkin
Given the simulator is running with POS 1
When a program creates the item "Masala tea" with the SKU "TEA-001" at 120.00
Then the control page shows the item "Masala tea" among what POS 1 was sent
And a test reading what POS 1 was sent gets the item "Masala tea"
```

### Requirement: The calls a simulated system answered
The system SHALL list the calls each simulated system answered, with what was asked, the answer given and the time it took.

#### Scenario: The refused read shows among the calls

```gherkin
Given a test has switched on refused calls, for every call of ERP 1
When a program reads the prices at ERP 1's address
Then the control page lists that read of the prices, answered as refused, with the time it took
```

### Requirement: The calls a program can make, described
The system SHALL describe the calls a program can make to each simulated system, on the control page and as a standard description a developer downloads for their own tools.

#### Scenario: ERP 1's description names its sign-in and its read of the prices

```gherkin
Given the simulator is running with ERP 1
When a developer downloads ERP 1's description of its calls
Then it describes the call that signs in and the call that reads the prices, among others
```

### Requirement: Reset to the starting set
The system SHALL reset a simulated system to its starting set, in manual mode, with every failure scenario switched off and nothing sent or answered.

#### Scenario: Reset brings the Coffee grinder back

```gherkin
Given the user has deleted the material "FG-1002"
When a test resets ERP 1
Then a program reading the materials gets "FG-1002"
```

### Requirement: Kept across a restart
The system SHALL keep what each simulated system holds, was sent and answered, its mode, its failure scenarios and whether its flaky calls are on when the simulator is stopped and started again.

#### Scenario: A deleted material stays deleted after a restart

```gherkin
Given a test has deleted the material "FG-1002" from ERP 1
When the simulator is stopped and started again
Then a program reading the materials does not get "FG-1002"
```

### Requirement: The same seed, the same automatic changes
The system SHALL make the same automatic changes, in the same order, after each reset with the same seed, so a run can be repeated.

#### Scenario: Two runs from one seed end with the same prices

```gherkin
Given a test has reset ERP 1, made 3 rounds of automatic changes, and noted the prices
When the test resets it again and makes 3 rounds of automatic changes
Then a program reading the prices gets the same prices as noted
```
