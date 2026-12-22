# Simulator

## MODIFIED Requirements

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
