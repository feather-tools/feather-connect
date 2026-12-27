# sign-in-choice Specification

## Purpose
Web APIs sign a program in in different ways: some ask for nothing, some for an *API key* sent in
a header, some for a user and a password, and some for OAuth2, where a program trades its details
for a token. A connector package may offer several of these *kinds*, and an operator chooses one
for each side of a connection, so a test system and a production system can sign in differently
with no change to the flow. The hub keeps what is typed sealed, sends it only to the side's
address, and shows for each side what is chosen and whether it is ready. The examples use the
connection "shop-api" to a shop's web API. Covers R13.12 and R13.20 for connections that offer a
choice.

## Requirements

### Requirement: The operator chooses how a side signs in
The system SHALL let an operator choose, for each side of a connection whose package offers a choice, one of the kinds offered, and keep the kind, the address and the values it needs together.

#### Scenario: The read side signs in with an API key

```gherkin
Given "shop-flows 1.0" has been recorded, reading orders through the connection "shop-api"
And an operator is signed in to the dashboard
When the operator chooses an API key for the read side of "shop-api", with the shop's address, the header "X-Api-Key", the shop's key and the reason "first setup"
Then the page shows the read side as ready, signing in with an API key at the shop's address
And the write side still shows that nothing is chosen
```

### Requirement: The form asks only for what the kind needs
The system SHALL show, as the operator picks a kind, only the values that kind needs.

#### Scenario: A user and password asks for no header

```gherkin
Given "shop-flows 1.0" has been recorded, reading orders through the connection "shop-api"
And an operator is signed in to the dashboard
When the operator picks a user and password for the read side of "shop-api"
Then the form asks for the address, the user, the password and a reason
And it asks for no API key and no client id
```

### Requirement: A flow is the same whichever kind is chosen
The system SHALL make the same calls for a flow whichever kind its connection's side signs in with.

#### Scenario Outline: The orders are read by each kind

```gherkin
Given the shop's API holds the orders 1001 and 1002, and takes <kind>
And the operator has chosen <kind> for the read side of "shop-api", with the values the shop accepts
When a run of the flow that reads the orders ends
Then the dataset "orders" holds the orders 1001 and 1002

Examples:
  | kind                         |
  | no sign-in                   |
  | an API key                   |
  | a user and password          |
  | OAuth2 with client details   |
  | OAuth2 with a refresh token  |
```

### Requirement: A choice made on the page is saved whole or not at all
The system SHALL refuse a choice made on the page that lacks a value its kind needs, or gives no reason, saying what to give and keeping nothing of it.

#### Scenario: A choice without its key changes nothing

```gherkin
Given the operator has chosen no sign-in for the read side of "shop-api"
And an operator is signed in to the dashboard
When the operator chooses an API key for the read side of "shop-api", typing no key
Then the choice is refused, saying to give the API key
And the page shows the read side as it was, with no sign-in
```

### Requirement: A kept secret stays when it isn't typed again
The system SHALL keep a side's secret when the operator changes another value of the same kind at the same address without typing the secret.

#### Scenario: Only the header changes

```gherkin
Given the operator has chosen an API key for the read side of "shop-api", with the header "X-Key" and the shop's key
When the operator changes the header to "X-Api-Key", typing no key, giving the reason "wrong header"
Then a run of the flow that reads the orders signs in with the shop's key in "X-Api-Key"
```

### Requirement: A secret never goes to an address it wasn't typed for
The system SHALL ask for a side's secrets again when its address, or the address that hands out its tokens, changes: the page refuses the new address without them, and a change by command clears them.

#### Scenario: The page refuses a new address without the key

```gherkin
Given the operator has chosen an API key for the read side of "shop-api", with the shop's address and key
And an operator is signed in to the dashboard
When the operator changes the address on the page to another shop's, typing no key, giving the reason "moved"
Then the choice is refused, saying a new address needs the API key again
And the page still shows the shop's address
```

#### Scenario: A new address by command clears the key

```gherkin
Given the operator has chosen an API key for the read side of "shop-api", with the shop's address and key
When the operator changes the address with the command line to another shop's, giving the reason "moved"
Then the connection "shop-api" shows the read side's API key as not set
And the next read of the orders fails before any call, saying to set the API key
```

### Requirement: Another kind removes the old one's secrets
The system SHALL remove a side's secrets of the old kind when the operator chooses another, and record it in the audit log.

#### Scenario: The API key is gone once a user and password is chosen

```gherkin
Given the operator has chosen an API key for the read side of "shop-api"
When the operator chooses a user and password for it, giving the reason "the shop's new sign-in"
Then the connection "shop-api" holds no API key for the read side
And the audit log shows the API key removed, with no value of it
```

### Requirement: A key or a password goes only to the side's address
The system SHALL send a side's key, or its user and password, only to the side's address, and stop a call that a redirect would take elsewhere.

#### Scenario: A redirect elsewhere stops the read

```gherkin
Given the operator has chosen an API key for the read side of "shop-api"
And the shop's API sends the call for its orders on to another address
When a run of the flow that reads the orders ends
Then the read fails, saying a signed-in call may go only to the side's address
And the other address was never sent the key
```

### Requirement: A side that signs in needs https
The system SHALL refuse a plain http address for a side that signs in, unless the server is set up for development. A side with no sign-in may use one.

#### Scenario: A plain http address is refused

```gherkin
Given the server is not set up for development
And an operator is signed in to the dashboard
When the operator chooses an API key for the read side of "shop-api" at a plain http address
Then the choice is refused, saying the address must start with https
```

### Requirement: A secret stays hidden in every form it is sent in
The system SHALL mask what a side signs in with in everything a call leaves behind: as typed, as the call sends it, and where the other system repeats it in its answer.

#### Scenario: The password is found nowhere

```gherkin
Given the operator has chosen a user and password for the read side of "shop-api"
When a run of the flow that reads the orders ends, its code logging everything it was given
Then no page, log line or audit record holds the password, plain or as the call sent it
```

#### Scenario: A refusal that repeats the key

```gherkin
Given the operator has chosen an API key for the write side of "shop-api"
And the shop's API refuses a price with a message that repeats the key it was sent
When a flow delivers that price through "shop-api"
Then the price is set aside with the message, the key masked in it
```

### Requirement: A side that lacks a value stops before it calls
The system SHALL fail the work of a side whose chosen kind lacks a value, before calling the other system, saying what to set.

#### Scenario: The orders wait for the key

```gherkin
Given the operator has chosen an API key for the read side of "shop-api" with the command line, and set its address and not its key
When a run of the flow that reads the orders ends
Then the read fails, saying the API key of the read side of "shop-api" isn't set
And the shop's API was not called
```

### Requirement: A refused key says so
The system SHALL fail the work of a side whose key, or user and password, the other system refuses, saying which to check.

#### Scenario: A wrong key fails the read

```gherkin
Given the operator has chosen an API key for the read side of "shop-api", with a key the shop refuses
When a run of the flow that reads the orders ends
Then the read fails, saying the shop refused the API key of the read side of "shop-api"
```

### Requirement: The command line sets a choice one value at a time
The system SHALL let an operator choose a side's kind and set each of its values with the command line, each change with its own reason, and count the side as ready once nothing its kind needs is missing.

#### Scenario: The side is ready once its key is set

```gherkin
Given the operator has chosen an API key for the read side of "shop-api" with the command line, and set its address and not its key
When the operator sets the read side's API key with the command line, giving the reason "the shop's key"
Then a run of the flow that reads the orders signs in with that key
```

### Requirement: A choice that names the wrong kind of field is refused
The system SHALL refuse to record a package whose choice keeps a key or a password as a plain setting, or names one its connection doesn't have.

#### Scenario: A key kept as a plain setting is refused

```gherkin
Given a connector package that offers an API key, its key declared as a plain setting
When the developer records "shop-flows 1.0", which reads orders through that package
Then recording "shop-flows 1.0" is refused, saying the API key must be a secret
```
