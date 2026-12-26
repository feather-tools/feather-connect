# 0057. The operator chooses a connection's sign-in, among the kinds its connector package offers

- Status: accepted (the owner, 26-Dec-2026)
- Date: 2026-12-26
- Decision-makers: the project owner
- Decided in: issue #210 (`openspec/changes/http-connector`)

## Context and Problem Statement

A connector package declares one fixed kind of sign-in (`sign_in=OAuth2(...)`, ADR 0044), or none,
in which case its own code sends whatever secrets its settings name. A connector for any JSON web
API can't know the kind: one API takes a key in a header, another a user and password, another
OAuth2, and a test system may take another kind than production. Who chooses the kind, where is
the choice kept, and what sends the secret?

## Considered Options

- The package declares the kinds it offers, naming the fields each needs; the operator picks one
  for each side, kept as a setting of the side; the kit's signed-in calls send it.
- The developer names the kind in the flow's code.
- One connector package for each kind.
- Any kind, described by the operator as headers with secrets in them.

## Decision Outcome

Chosen option: "the package declares the kinds, the operator picks one for each side". The flow
stays the same when test and production differ, the page can ask for exactly what a kind needs,
and one place, the kit's signed-in call, keeps the rule that a secret goes only to the side's
address, over https. The kind is a plain setting (`read.sign_in`), so it is audited, versioned
and set by the command line as any other, with no new table.

### Consequences

- Good, because ADR 0044's rules hold unchanged for OAuth2: the worker signs in, and package code
  gets only the access token.
- Good, because Zakya and later connectors can offer a choice, or keep one fixed kind, with the
  same parts.
- Bad, because a key, or a user and password, is itself the secret each call carries, so the package's host
  is handed it, unlike an OAuth2 client secret; the web client sends it, and it is not among the
  settings the package's code reads.
- Bad, because the kinds are a fixed list: a rarer one waits for a change to the kit.

## More Information

The flow naming the kind was rejected: moving from test to production would change code. A package
for each kind was rejected: it multiplies packages and changes the flow too. Free headers were
rejected: a secret in a free text can't be told from a plain value, so it could be shown or logged.
