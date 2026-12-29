# Simulator

## MODIFIED Requirements

### Requirement: Manual mode: a person changes the entries
The system SHALL let a person add, change and delete a simulated system's entries with a form; a program reading the system sees the change at once.

#### Scenario: A price changed on the page is read by a program

```gherkin
Given the simulator is running with ERP 1
When the user changes the price of "FG-1002" to 135.00 on the control page
Then a program reading the prices at ERP 1's address gets "FG-1002" at 135.00
```

#### Scenario: A deleted product is gone for a program

```gherkin
Given the simulator is running with ERP 1
When the user deletes the material "FG-1002" on the control page
Then a program reading the materials at ERP 1's address no longer gets "FG-1002"
```

### Requirement: Automatic mode: entries change at a set interval and mix
The system SHALL, in automatic mode, add, change and delete a simulated system's entries at the interval and in the mix that were set, until it is put back in manual mode.

#### Scenario: Products are added every second

```gherkin
Given the simulator is running with ERP 1
When a test puts ERP 1 in automatic mode, adding 2 entries of each kind every second
Then after 3 seconds a program reading the materials gets at least 4 more materials than at the start, "FG-1002" among them
```

#### Scenario: Back in manual mode, the products stay as they are

```gherkin
Given a test has put ERP 1 in automatic mode, adding 2 entries of each kind every second
When the test puts it back in manual mode
Then a program reading the materials twice, 3 seconds apart, gets the same materials both times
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

#### Scenario: A deleted product stays deleted after a restart

```gherkin
Given a test has deleted the material "FG-1002" from ERP 1
When the simulator is stopped and started again
Then a program reading the materials does not get "FG-1002"
```
