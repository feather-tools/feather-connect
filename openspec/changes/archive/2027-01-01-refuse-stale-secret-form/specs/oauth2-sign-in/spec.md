# oauth2-sign-in

A side's sign-in secrets are entered for its token address and base address. An operator may have
the form for such a secret open while someone else changes one of those addresses; the secret is
then not saved, so it never goes to an address the operator didn't see.

## ADDED Requirements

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
