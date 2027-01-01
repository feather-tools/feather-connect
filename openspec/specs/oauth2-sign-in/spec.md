# oauth2-sign-in Specification

## Purpose
Some systems sign a program in with OAuth2. The program sends its *client details* (a client id
and a client secret), or a *refresh token* an operator got once from the system, to the system's
*token address*, the address that hands out tokens, and gets back an *access token* that lasts
about an hour, which it sends with each call. A connector package says that its connection signs
in this way. The hub then signs in for every worker and host at once: it asks the system for one
access token per side of a connection, shares it while it lasts, renews it before it runs out,
and keeps the client secret and the refresh token away from the package's code. When the system
turns a token down, the work gets one more try at once with a new one; when the sign-in itself
fails, the side's work stops, saying why and what to fix, until the operator fixes it.
Covers R13.12.

## Requirements

### Requirement: A package says how its connection signs in
The system SHALL record, with a connector package, that its connection signs in with OAuth2, by client details or by refresh token, which of the connection's settings and secrets give the token address, the client details, the refresh token and the base address, and how the access token is sent with each call.

#### Scenario: The catalog shows how "shop-pos" signs in

```gherkin
Given a connector package whose connection signs in to POS 1 with a refresh token, sending the access token as POS 1 asks
When the developer records "shop-flows 1.0", which reads the stream "bills" of that package through the connection "shop-pos"
Then the catalog shows that "shop-pos" signs in with a refresh token, at the token address its settings give
```

### Requirement: A sign-in that names the wrong kind of field is refused
The system SHALL refuse a package whose sign-in names a setting its connection doesn't have, keeps a client secret or refresh token as a plain setting, or whose connection declares a field of its own for the access token.

#### Scenario: A client secret kept as a plain setting is refused

```gherkin
Given a connector package whose connection signs in to POS 1 with a refresh token, its client secret declared as a plain setting
When the developer records "shop-flows 1.0", which reads the stream "bills" of that package through the connection "shop-pos"
Then recording "shop-flows 1.0" is refused, saying the client secret of the sign-in must be a secret
```

#### Scenario: A connection's own access token field is refused

```gherkin
Given a connector package whose connection signs in to POS 1 and also declares a secret named for the access token
When the developer records "shop-flows 1.0"
Then recording "shop-flows 1.0" is refused, saying the access token is the hub's to give and can't be declared
```

### Requirement: One connection signs in one way
The system SHALL refuse to record a package that signs in to a connection differently from a package already recorded for that connection.

#### Scenario: A second package with another token address is refused

```gherkin
Given "shop-flows 1.0" has been recorded, reading bills from POS 1 through the connection "shop-pos"
When the developer records "stock-flows 1.0", whose package signs in to "shop-pos" at another token address
Then recording "stock-flows 1.0" is refused, saying "shop-pos" already signs in another way in "shop-flows"
```

### Requirement: Every worker shares one sign-in per side
The system SHALL ask the system for one access token per side of a connection and use it for every task, on every worker, and for the connection's test, while it has more than 5 minutes left.

#### Scenario: Two reads on two workers sign in once

```gherkin
Given the operator has set the read side of "shop-pos" with the client details and refresh token POS 1 accepts, and two workers are running
When two runs of the flow that reads the bills of "shop-pos" end, one on each worker
Then both runs read the 5 bills
And POS 1 gave one access token
```

#### Scenario: The test and the next read share one token

```gherkin
Given only the read side of "shop-pos" has been set, with the client details and refresh token POS 1 accepts
When the operator tests the connection "shop-pos", and then a run of the flow that reads the bills of "shop-pos" ends
Then the test says OK, with the read side signed in and the write side not configured
And POS 1 gave one access token
```

#### Scenario: The ERP's prices are read with one sign-in by client details

```gherkin
Given a connector package whose connection signs in to ERP 1 with its client details, and the operator has set the read side of "shop-erp" with them
When two runs of the flow that reads the prices of "shop-erp" end
Then both runs read the prices
And ERP 1 signed the program in once
```

### Requirement: A token is renewed before it runs out
The system SHALL try to get a new access token before a task's first call when the one it holds has 5 minutes or less left, and use the one it holds, until it expires, while the token address can't give a new one.

#### Scenario: A token with 4 minutes left is renewed first

```gherkin
Given the read side of "shop-pos" holds an access token with 4 minutes left
When a run of the flow that reads the bills of "shop-pos" ends
Then the run read the 5 bills with a new access token
And the read never sent the old one
```

#### Scenario: A busy token address doesn't stop the read

```gherkin
Given the read side of "shop-pos" holds an access token with 4 minutes left, and its token address answers that it is busy
When a run of the flow that reads the bills of "shop-pos" ends
Then the run read the 5 bills with the token it held
And the connection "shop-pos" doesn't show the read side's sign-in as failed
```

### Requirement: A refresh token the system replaces is kept
The system SHALL keep a new refresh token the system gives with an access token, in place of the one the operator set, and sign in with it from then on.

#### Scenario: The replaced refresh token is used next time

```gherkin
Given the read side of "shop-pos" signs in at a token address that gives a new refresh token with each access token
When two runs of the flow that reads the bills of "shop-pos" end, the second after the first run's token has run out
Then the second run signed in with the refresh token the first sign-in was given
And the connection "shop-pos" still shows the read side's refresh token as set, never its value
```

### Requirement: Tokens are kept encrypted
The system SHALL keep every access token and every refresh token the system gives encrypted, for its tenant, connection and side, as it keeps an operator's secrets.

#### Scenario: The database holds no token in plain

```gherkin
Given the read side of "shop-pos" has signed in
When someone reads the server's database
Then neither the access token nor the refresh token of "shop-pos" can be found in it in plain
```

### Requirement: A rejected token gets one more try at once
The system SHALL, when the system turns down the access token a task sent, get a new one and run the task once more at once, counting it as none of the task's or the delivery's tries, and sending nothing twice.

#### Scenario: Expired tokens don't stop the read

```gherkin
Given the read side of "shop-pos" holds an access token, and a test has made every access token of POS 1 expire now
When a run of the flow that reads the bills of "shop-pos" ends
Then the run read the 5 bills
And the read spent no try
```

#### Scenario: Expired tokens don't stop a price delivery

```gherkin
Given the write side of "shop-pos" holds an access token, and a test has made every access token of POS 1 expire now
When a run of the flow that sends the price 135.00 of "TEA-001" through the write side of "shop-pos" ends
Then POS 1 was sent the price 135.00 for "TEA-001" once
And the delivery spent no try
```

### Requirement: A token turned down twice stops the side for 5 minutes
The system SHALL fail a task whose new access token is turned down too, saying "the system refused the sign-in: check the connection's client details", and send no task of that side to the system for 5 minutes.

#### Scenario: The read fails again and the side pauses

```gherkin
Given the read side of "shop-pos" signs in at a token address whose access tokens POS 1 always turns down
When a run of the flow that reads the bills of "shop-pos" ends
Then the read fails with "the system refused the sign-in: check the connection's client details"
And a second run within 5 minutes fails the same way without calling POS 1
```

### Requirement: A failed sign-in stops the side's work at once
The system SHALL, when the system refuses the sign-in itself, fail the side's tasks at once with "sign-in failed", the reason and "Fix the connection's secrets", without calling the system.

#### Scenario: A refused refresh token fails the read

```gherkin
Given a test has switched on the refresh token being refused, for every call of POS 1, and the read side of "shop-pos" holds no access token
When a run of the flow that reads the bills of "shop-pos" ends
Then the read fails with "sign-in failed: the refresh token or grant is not accepted. Fix the connection's secrets"
And POS 1 was asked for its bills no time
```

### Requirement: A failed sign-in is tried again at most every 5 minutes
The system SHALL ask the token address again for a side whose sign-in failed no sooner than 5 minutes after the failure.

#### Scenario: The next try waits 5 minutes

```gherkin
Given the read side of "shop-pos" failed its sign-in 2 minutes ago
When a run of the flow that reads the bills of "shop-pos" ends
Then the read fails with "sign-in failed: the system refused the sign-in. Fix the connection's secrets"
And POS 1 was asked for no new token
And a run 4 minutes later asks POS 1 for a token again
```

### Requirement: Only a reason the hub recognises is shown
The system SHALL show, for a refused sign-in, the reason the system gave only when it is one of the standard OAuth2 reasons, in the hub's own words, and otherwise "the system refused the sign-in".

#### Scenario: A refused client is named

```gherkin
Given the read side of "shop-pos" signs in at a token address that refuses its client as unknown
When a run of the flow that reads the bills of "shop-pos" ends
Then the read fails with "sign-in failed: the client is not accepted. Fix the connection's secrets"
```

### Requirement: A side asks for at most 5 tokens in 10 minutes
The system SHALL call a side's token address at most 5 times in any 10 minutes, counting calls that failed, and reschedule a task that has no good token until a call may be made, without spending its tries.

#### Scenario: A sixth call waits for the oldest to be 10 minutes old

```gherkin
Given the token address of the read side of "shop-pos" was called 5 times from 10:00 to 10:04, each answering that it is busy, and the side holds no good token
When a run of the flow that reads the bills of "shop-pos" starts at 10:05
Then the token address is not called again, and the read is put off until 10:10
And the read spends no try
```

### Requirement: Short-lived tokens are refused
The system SHALL refuse, as a failed sign-in, an access token that lasts 5 minutes or less, saying so.

#### Scenario: A 5-minute token is refused

```gherkin
Given the read side of "shop-pos" signs in at a token address that gives access tokens lasting 300 seconds
When a run of the flow that reads the bills of "shop-pos" ends
Then the read fails with "sign-in failed: the system's tokens last 5 minutes or less, which isn't supported. Fix the connection's secrets"
```

### Requirement: Sign-in secrets go only to the token address over https
The system SHALL send the client secret and the refresh token only to the side's token address, over https, following no redirect; plain http is allowed only on a server set up for development with simulated systems. A token address that breaks this is a failed sign-in.

#### Scenario: A plain http token address is refused

```gherkin
Given the server is not set up for development, and the token address of the read side of "shop-pos" is a plain http address
When a run of the flow that reads the bills of "shop-pos" ends
Then the read fails with "sign-in failed: the token address must use https. Fix the connection's settings"
And nothing was sent to the token address
```

### Requirement: The access token goes only to the base address
The system SHALL send the access token only to the side's base address, over https, and refuse a call or a redirect that would take it elsewhere.

#### Scenario: The token is never sent to another address

```gherkin
Given the read side of "shop-pos" holds an access token, and the package's code asks for a page at an address other than the side's base address
When a run of the flow that reads the bills of "shop-pos" ends
Then the read fails, saying a signed-in call may go only to the side's base address
And nothing was sent to the other address
```

### Requirement: The connection's page shows each side's sign-in
The system SHALL show, on the page of a connection that signs in with OAuth2, for each side, until when its sign-in is good, or when it failed and why.

#### Scenario: One side signed in, the other failed

```gherkin
Given the read side of "shop-pos" holds an access token good until 11:40, and the write side's last sign-in was refused at 10:42
When the operator opens the connection "shop-pos"
Then its page shows the read side signed in until 11:40
And it shows the write side's sign-in failed at 10:42, the system having refused the sign-in
```

### Requirement: Each sign-in is audited
The system SHALL record in the audit log each new access token a side gets and each failed sign-in, naming the connection and the side, never a token or a secret.

#### Scenario: The audit log shows the failure

```gherkin
Given a test has switched on the refresh token being refused, for every call of POS 1
When a run of the flow that reads the bills of "shop-pos" ends
Then the audit log shows the read side of "shop-pos" failed its sign-in, its refresh token not accepted
And the audit record holds no token or secret
```

### Requirement: Changing the sign-in starts it afresh
The system SHALL drop a side's access token, and its failure or pause, when the operator changes any of the side's sign-in settings or secrets, so the next task signs in with the new values.

#### Scenario: A new client secret ends the failed sign-in

```gherkin
Given the read side of "shop-pos" has failed its sign-in
When the operator replaces the read side's client secret with one POS 1 accepts, giving the reason "new client secret"
Then the connection "shop-pos" no longer shows the read side's sign-in as failed
And the next run of the flow that reads the bills of "shop-pos" reads the 5 bills
```

### Requirement: A replaced refresh token outlives other edits
The system SHALL keep a refresh token the system gave through the operator's other edits of the side, dropping it only when the operator sets a new refresh token or changes how the side signs in.

#### Scenario: A new client secret keeps the system's refresh token

```gherkin
Given the read side of "shop-pos" signs in at a token address that gives a new refresh token with each access token, and has signed in once
When the operator replaces the read side's client secret, and a run of the flow that reads the bills of "shop-pos" ends
Then the run signed in with the refresh token the first sign-in was given
```

### Requirement: Changing an address asks for the sign-in's secrets again
The system SHALL clear a side's client secret and refresh token when the operator changes the side's token address or base address, so they are entered again for the new address.

#### Scenario: A new token address clears the secrets

```gherkin
Given the operator has set the read side of "shop-pos" with the client details and refresh token POS 1 accepts
When the operator changes the read side's token address, giving the reason "moved to the EU accounts server"
Then the connection "shop-pos" shows the read side's client secret and refresh token as not set
And the next run of the flow that reads the bills of "shop-pos" fails before any call with "sign-in failed: the client secret and refresh token aren't set. Fix the connection's secrets"
```

### Requirement: One refresh token serves one side
The system SHALL refuse to save a refresh token that another side of any connection already signs in with.

#### Scenario: The same refresh token on the write side is refused

```gherkin
Given the operator has set the read side's refresh token of "shop-pos"
When the operator sets the write side's refresh token of "shop-pos" to the same value
Then it is refused, saying that refresh token is already used by the read side of "shop-pos"
And the write side's refresh token stays not set
```

### Requirement: A secret is not saved for an address that changed meanwhile
The system SHALL refuse to save a side's sign-in secret from a page when the side's token address or base address has changed since the operator opened the form, saying the addresses were changed by someone else, and to check them and enter the secret again.

#### Scenario: The address changes while a client secret is being entered

```gherkin
Given the read side's client secret of "shop-pos" is not set, and an operator has opened the form to set it
And another operator has changed the read side's token address, giving the reason "moved to the EU accounts server"
When the first operator saves the client secret, giving the reason "a new client secret"
Then the page says the addresses of the read side were changed by someone else, and to check them and enter the secret again
And the page shows the new token address
And the read side's client secret stays not set
```
