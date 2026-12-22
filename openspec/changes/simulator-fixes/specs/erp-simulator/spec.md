# ERP 1 simulator

## ADDED Requirements

### Requirement: A hub address that can't be used stops the start
The system SHALL refuse to start when the hub's address for ERP 1's price changes can't be used, such as one whose port is not a number, saying which setting is wrong without showing the address, since it may hold a secret.

#### Scenario: An address with a port that is not a number stops the simulator

```gherkin
Given ERP 1 is set to push price changes to "http://hub:invalid/events"
When a developer starts the simulator
Then it does not start
And it says the setting for the hub's address is not a usable address, without showing the address
```

### Requirement: A link to an entry leads back to it
The system SHALL give each product, price and posted document it serves a link that leads back to that entry, even when its key holds a character such as "#" or a space.

#### Scenario: The link to FG#100 leads back to the Frothing jug

```gherkin
Given a test has added the product FG#100 "Frothing jug" to ERP 1
When a program signs in, reads the products through the read iFlow and follows FG#100's link
Then it gets FG#100 "Frothing jug"
```

### Requirement: Automatic mode goes on with no product to price
The system SHALL, in automatic mode, still make a round's other changes when it holds no product to price.

#### Scenario: With no product left, prices are still deleted

```gherkin
Given a test has deleted every product of ERP 1
When a test makes a round of automatic changes that adds 1 entry of each kind, changes 1 and deletes 2 of each kind
Then a program reading the prices gets 2 prices fewer than before, none of them new
```
