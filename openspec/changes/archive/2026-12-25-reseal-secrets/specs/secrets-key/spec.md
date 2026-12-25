# Changing the secrets key

## Purpose
Feather Connect keeps every secret it is given, such as a connection's API key or a package
index's password, encrypted with a key kept outside the database. When that key leaks, or a
person who knew it leaves, an administrator gives the server a new key beside the previous one,
moves every secret to the new key with one command while everything keeps running, and then
removes the previous key. Covers R10.14.

## ADDED Requirements

### Requirement: Every secret moves to the new key
The system SHALL encrypt again under the new key every secret stored under the previous one, whatever it is for, when an administrator asks, so everything keeps working once the previous key is removed.

#### Scenario: The API key still works after the previous key is removed

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" to the key the ERP accepts
And an administrator has added a package index with a password
And the server has been given a new key for secrets, the one before it as the previous key
When the administrator moves the secrets to the new key
Then the command says 2 secrets were moved, and that the previous key can be removed
And with the previous key removed, testing the connection "erp-prices" says OK
```

#### Scenario: Moving the secrets again finds nothing left to move

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" to the key the ERP accepts
And the server has been given a new key for secrets, the one before it as the previous key
And the administrator has moved the secrets to the new key
When the administrator moves the secrets to the new key
Then the command says no secret was left to move, and that the previous key can be removed
```

### Requirement: Moving a secret does not change it
The system SHALL keep showing who set each secret and when, as before its move, since its value is the same.

#### Scenario: The API key still shows the operator's change

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" to the key the ERP accepts
And the connection "erp-prices" shows who set the secret "erp-api-key" and when
And the server has been given a new key for secrets, the one before it as the previous key
When the administrator moves the secrets to the new key
Then the connection "erp-prices" shows the secret "erp-api-key" exactly as before the move
```

### Requirement: A secret no key opens is named, and the rest move
The system SHALL name each secret that neither the new nor the previous key opens, saying what to do, and move all the others.

#### Scenario: An API key set under a lost key is named

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" under a key that is lost since
And an administrator has added a package index with a password
And the server has been given a new key for secrets, the one before it as the previous key
When the administrator moves the secrets to the new key
Then the command says 1 secret was moved
And it names the secret "erp-api-key" of "erp-prices" as one no key opens, to be set again
```

### Requirement: Each move is recorded once, without a secret
The system SHALL record each run in the audit log once, by the administrator named as running it, with the command, the reason given and how many secrets moved; no output, log line or audit record ever holds a secret or a key.

#### Scenario: The audit log has the move with its count

```gherkin
Given the operator has set the secret "erp-api-key" of "erp-prices" to the key the ERP accepts
And the server has been given a new key for secrets, the one before it as the previous key
When the administrator moves the secrets to the new key, giving the reason "a colleague left"
Then the audit log records one move of 1 secret by that administrator, with the command and the reason "a colleague left"
And no output, log line or audit record holds the API key or either key for secrets
```

### Requirement: Without a key nothing is moved
The system SHALL refuse to move the secrets when it has no key for them, saying to give it one.

#### Scenario: The command has no key

```gherkin
Given the server has no key to encrypt secrets with
When the administrator moves the secrets to the new key
Then the move is refused, saying to give the server a key for secrets first
```
